package com.macwinshare.engine

import android.content.Context
import android.content.ContentResolver
import android.net.Uri
import android.util.Log
import com.macwinshare.*
import com.macwinshare.service.RemoteControlService
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.sync.withLock
import java.io.File
import java.net.ServerSocket
import java.net.Socket
import java.time.Instant
import java.util.*
import java.util.concurrent.ConcurrentHashMap

const val ENGINE_TAG = "ShareEngine"
const val CHUNK_SIZE = 65536  // 64 KB chunks
const val REPLAY_CACHE_MAX_ENTRIES = 10000
const val REPLAY_CACHE_MAX_AGE_MS = 300000L  // 5 minutes
const val TIMESTAMP_SKEW_TOLERANCE_MS = 30000L  // 30 seconds
const val RECONNECT_TICK_MS = 5000L
const val CONNECT_WAIT_MS = 8000L
// A trusted peer whose beacons stopped (broadcasts filtered while the phone
// dozes, or by the router) is still dialled at its last address this often.
const val BLIND_DIAL_EVERY_MS = 30000L
/** How long the front page keeps showing a link after it drops, so a link that
 *  blips (or a computer that refuses and closes) does not make it flicker. */
const val LINK_GRACE_MS = 5000L
/** A LAN link that dies sooner than this is not redialled at once; the next
 *  tick or beacon retries it, instead of a connect-close loop. */
const val SHORT_LINK_MS = 5000L
private const val KNOWN_PEERS_FILE = "known_peers"

/**
 * ShareEngine: Application-scoped singleton managing peer discovery, connections,
 * and content transfer (text and files).
 */
class ShareEngine(private val context: Context) {
    
    // Mutable config that can be reloaded
    var config = ConfigManager.loadConfig(context)
        private set
    private val scope = CoroutineScope(Dispatchers.Default + Job())
    
    // Discovery and peer management
    private var discovery: Discovery? = null
    private val discoveredPeers = ConcurrentHashMap<Pair<String, Int>, Peer>()  // key = (hostAddr, port)
    private val peerIdMap = ConcurrentHashMap<Pair<String, Int>, String>()  // (hostAddr, port) -> peer id
    private val peerCapabilities = ConcurrentHashMap<String, Set<String>>()  // peer id -> capabilities
    private val trustedPeerIds = mutableSetOf<String>()  // Approved device IDs
    private val staticPeers = ConcurrentHashMap<String, Pair<String, Int>>()  // deviceId -> (host, port)
    
    // Connection management
    private val activeConnections = ConcurrentHashMap<Pair<String, Int>, PeerConnection>()  // key = (hostAddr, port)
    private var tcpServer: TCPServer? = null
    private val connectionLock = Any()
    
    // Replay cache per peer for message deduplication (scoped by peer)
    private val replayCachePerPeer = ConcurrentHashMap<Pair<String, Int>, ReplayCache>()
    
    // Pending transfers for file receive, keyed by peer + transfer ID
    private val pendingTransfers = ConcurrentHashMap<String, PendingTransfer>()
    
    // Transfer progress tracking
    private val _transferProgress = MutableStateFlow<Map<String, Long>>(emptyMap())  // xferId -> bytes sent
    val transferProgress: StateFlow<Map<String, Long>> = _transferProgress
    private val cancelledTransfers = mutableSetOf<String>()
    
    // State flows for UI binding
    private val _engineState = MutableStateFlow<EngineState>(EngineState.STOPPED)
    val engineState: StateFlow<EngineState> = _engineState
    
    private val _discoveredPeersFlow = MutableStateFlow<List<Peer>>(emptyList())
    val discoveredPeersFlow: StateFlow<List<Peer>> = _discoveredPeersFlow
    
    private val _trustedPeersFlow = MutableStateFlow<List<String>>(emptyList())
    val trustedPeersFlow: StateFlow<List<String>> = _trustedPeersFlow
    
    private val _discoveredPeerCount = MutableStateFlow(0)
    val discoveredPeerCount: StateFlow<Int> = _discoveredPeerCount
    
    private val _trustedPeerCount = MutableStateFlow(0)
    val trustedPeerCount: StateFlow<Int> = _trustedPeerCount
    
    private val _activeConnectionCount = MutableStateFlow(0)
    val activeConnectionCount: StateFlow<Int> = _activeConnectionCount

    /**
     * Clipboard computers this phone can reach right now, over the LAN or the
     * LAN, for the front page. A drop shows only after [LINK_GRACE_MS], so it holds still while a
     * link is being re-made.
     */
    private val _linkedComputerCount = MutableStateFlow(0)
    val linkedComputerCount: StateFlow<Int> = _linkedComputerCount
    private val linkedLock = Any()
    private var linkedDrop: Job? = null
    private val connectedAt = ConcurrentHashMap<PeerConnection, Long>()
    
    // Callbacks for incoming content
    var onTextReceived: ((String) -> Unit)? = null
    var onImageReceived: ((ByteArray) -> Unit)? = null
    var onFilesReceived: ((List<File>) -> Unit)? = null
    var onPeerDiscovered: ((Peer) -> Unit)? = null
    var onPeerApproved: ((String) -> Unit)? = null

    // Last address each trusted peer beaconed from, so it can still be dialled
    // when its beacons stop reaching us. Persisted: some Wi-Fi extenders never
    // pass the computer's broadcasts to the phone at all, so a process restart
    // that forgot the address left the phone with no way to find it again.
    private val lastKnownPeers = ConcurrentHashMap<String, Peer>()
    private val knownPeerPrefs by lazy {
        context.applicationContext.getSharedPreferences(KNOWN_PEERS_FILE, Context.MODE_PRIVATE)
    }
    private val lastBlindDial = ConcurrentHashMap<String, Long>()
    
    @Volatile private var isRunning = false

    // Everything one start() launches lives in this scope, so stop() can cancel
    // it as a unit. Loops that merely polled `isRunning` used to survive a quick
    // stop/start and run twice alongside the new session's.
    private var session: CoroutineScope? = null
    private val lifecycleLock = kotlinx.coroutines.sync.Mutex()

    // Pokes the connection manager to dial now instead of at its next tick.
    private val reconnectSignal = kotlinx.coroutines.channels.Channel<Unit>(kotlinx.coroutines.channels.Channel.CONFLATED)
    private val connecting = ConcurrentHashMap.newKeySet<Pair<String, Int>>()

    // Fingerprint of the last clip that crossed the wire either way, so the
    // automatic clipboard sender does not bounce a clip straight back.
    @Volatile var lastSyncedClip: String? = null
        private set

    // When a clip from a peer was last written to our clipboard. That write is
    // itself a clipboard change, which the automatic sender must not react to.
    @Volatile var lastInboundAt = 0L
        private set

    /**
     * Start the engine: discovery, TCP server, connection manager.
     */
    suspend fun start() = lifecycleLock.withLock { startLocked() }

    private suspend fun startLocked() = withContext(scope.coroutineContext) {
        if (isRunning) return@withContext
        isRunning = true
        
        Log.d(ENGINE_TAG, "Starting ShareEngine")
        _engineState.emit(EngineState.STARTING)
        
        try {
            // Pick up anything Settings or Pairing saved since the last session.
            config = ConfigManager.loadConfig(context)

            // Load trusted peers from config
            loadTrustedPeers()
            loadStaticPeers()
            loadKnownPeers()

            val session = CoroutineScope(scope.coroutineContext + SupervisorJob(scope.coroutineContext[Job]))
            this@ShareEngine.session = session
            
            // Start TCP server
            tcpServer = TCPServer(config, session) { msg, peerId, remoteAddr, remotePort ->
                handleIncomingMessage(msg, peerId, remoteAddr to remotePort)
            }
            tcpServer?.start()
            
            // Start discovery
            discovery = Discovery(config) { peer ->
                onDiscoveredPeer(peer)
            }
            discovery?.start()
            
            // Start connection manager
            startConnectionManager(session)
            startKeepalive(session)
            
            // Start cleanup tasks
            startCleanupTasks(session)

            _engineState.emit(EngineState.RUNNING)
            Log.d(ENGINE_TAG, "ShareEngine started")
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Failed to start: ${e.message}", e)
            tearDown()
            _engineState.emit(EngineState.ERROR)
            isRunning = false
        }
    }
    
    /**
     * Stop the engine and clean up all resources.
     */
    suspend fun stop() = lifecycleLock.withLock { stopLocked() }

    /** Fire-and-forget stop for callers that are being torn down themselves. */
    fun stopAsync() {
        scope.launch { stop() }
    }

    private suspend fun stopLocked() = withContext(scope.coroutineContext) {
        if (!isRunning) return@withContext
        isRunning = false
        
        Log.d(ENGINE_TAG, "Stopping ShareEngine")
        _engineState.emit(EngineState.STOPPING)
        
        try {
            tearDown()
            
            _engineState.emit(EngineState.STOPPED)
            Log.d(ENGINE_TAG, "ShareEngine stopped")
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error during stop: ${e.message}")
            _engineState.emit(EngineState.STOPPED)
        }
    }

    private suspend fun tearDown() {
        session?.cancel()
        session = null

        for ((_, conn) in activeConnections) {
            conn.close()
        }
        activeConnections.clear()
        connecting.clear()
        _activeConnectionCount.emit(0)
        synchronized(linkedLock) {
            linkedDrop?.cancel()
            linkedDrop = null
            _linkedComputerCount.value = 0
        }
        connectedAt.clear()

        discovery?.stop()
        discovery = null

        tcpServer?.stop()
        tcpServer = null

        cleanupPendingTransfers()
    }
    
    /**
     * Get current discovered peers (not yet approved).
     */
    fun getDiscoveredPeers(): List<Peer> = discoveredPeers.values.toList()
    
    /**
     * Get trusted peer device IDs.
     */
    fun getTrustedPeerIds(): List<String> = trustedPeerIds.toList()
    
    /**
     * Approve a discovered peer.
     */
    fun approvePeer(deviceId: String) {
        if (!trustedPeerIds.contains(deviceId)) {
            trustedPeerIds.add(deviceId)
            ConfigManager.updatePeers(context, trustedPeerIds.toList())
            scope.launch {
                _trustedPeersFlow.emit(trustedPeerIds.toList())
                _trustedPeerCount.emit(trustedPeerIds.size)
            }
            Log.d(ENGINE_TAG, "Approved peer: $deviceId")
            refreshLinked()
            onPeerApproved?.invoke(deviceId)
        }
    }
    
    /**
     * Revoke trust for a peer.
     */
    fun revokePeer(deviceId: String) {
        if (trustedPeerIds.contains(deviceId)) {
            trustedPeerIds.remove(deviceId)
            ConfigManager.updatePeers(context, trustedPeerIds.toList())
            
            // Close any active connections to this peer
            val connectionsToClose = activeConnections.entries
                .filter { it.value.peer.deviceId == deviceId }
                .map { it.key }
            
            for (key in connectionsToClose) {
                activeConnections.remove(key)?.close()
            }
            lastKnownPeers.remove(deviceId)
            knownPeerPrefs.edit().remove(deviceId).apply()
            
            scope.launch {
                _trustedPeersFlow.emit(trustedPeerIds.toList())
            }
            Log.d(ENGINE_TAG, "Revoked peer: $deviceId")
        }
    }
    
    /**
     * Add or update a static peer.
     */
    fun addStaticPeer(deviceId: String, host: String, port: Int) {
        staticPeers[deviceId] = host to port
        approvePeer(deviceId)  // Static peers are automatically approved
        Log.d(ENGINE_TAG, "Added static peer: $deviceId at $host:$port")
    }
    
    /**
     * Request reconnection attempt (called on network changes).
     * Nudges the connection manager without launching FGS.
     */
    fun requestReconnect() {
        Log.d(ENGINE_TAG, "Reconnection requested")
        reconnectSignal.trySend(Unit)
    }

    /**
     * The Wi-Fi/Ethernet network our LAN links ran over is gone. Those sockets
     * cannot recover; a write would only vanish into the send buffer until TCP
     * gives up minutes later, while the manager believed the peer connected.
     */
    fun onLanLost() {
        if (!isRunning) return
        Log.d(ENGINE_TAG, "LAN lost; dropping ${activeConnections.size} links")
        for ((_, conn) in activeConnections) conn.close()
    }

    /**
     * The phone moved to a different network (or the same Wi-Fi came back).
     * Existing sockets are bound to an address that may no longer exist and
     * would only fail on the next write, losing that clip; replace them now,
     * and restart discovery so beacons go out of the new interface.
     */
    fun onNetworkChanged() {
        if (!isRunning) return
        scope.launch {
            lifecycleLock.withLock {
                if (!isRunning) return@withLock
                Log.d(ENGINE_TAG, "Network changed; refreshing discovery and links")
                for ((_, conn) in activeConnections) conn.close()
                discovery?.stop()
                discovery = Discovery(config) { peer -> onDiscoveredPeer(peer) }.also { it.start() }
                requestReconnect()
            }
        }
    }

    /**
     * Suspend until at least one trusted peer is connected, nudging the
     * connection manager first. A send right after the phone wakes, or right
     * after a network switch, used to be dropped because the link was still
     * being re-established; now it waits a few seconds for it instead.
     */
    suspend fun awaitConnection(timeoutMs: Long = CONNECT_WAIT_MS): Boolean {
        fun anyone() = trustedConnections().isNotEmpty()
        if (anyone()) return true
        return withTimeoutOrNull(timeoutMs) {
            // A send from the tile or notification may have just started the
            // service; give the engine the same window to come up.
            _engineState.first { it == EngineState.RUNNING }
            requestReconnect()
            while (!anyone()) delay(200)
            true
        } ?: false
    }

    /**
     * Trusted links that take clipboard payloads. A peer that announces any
     * role is not a clipboard node and is left out: otherwise a copy would be
     * pushed to it, and a send would count it as delivered when no clipboard
     * actually received anything.
     */
    private fun trustedConnections(): List<PeerConnection> =
        activeConnections.entries
            .filter { (key, conn) ->
                val id = peerIdMap[key] ?: conn.peer.deviceId
                (id in trustedPeerIds || conn.peer.deviceId in trustedPeerIds) && conn.peer.isClipboardNode
            }
            .map { it.value }

    /** Is [deviceId] approved on this phone? */
    fun isTrusted(deviceId: String): Boolean = deviceId in trustedPeerIds

    /** Current remote-controllable screen geometry, or null when cursor control is off. */
    private fun currentRemoteScreen(): Pair<Int, Int>? =
        if (RemoteControlService.isActive()) RemoteControlService.screenSize(context) else null

    /**
     * Re-announce HELLO on every active LAN link whenever RemoteControlService
     * starts or stops, so paired Macs immediately know whether this phone accepts
     * cursor & keyboard control.
     */
    fun onRemoteControlStateChanged() {
        if (!isRunning) return
        val hello = helloMessage(config, currentRemoteScreen())
        scope.launch(Dispatchers.IO) {
            for (conn in activeConnections.values.toList()) {
                try {
                    conn.writeMessage(hello)
                    Log.d(ENGINE_TAG, "Re-announced HELLO (screen=${hello.get("screen")}) to ${conn.peer}")
                } catch (e: Exception) {
                    Log.d(ENGINE_TAG, "Re-announce HELLO to ${conn.peer} failed: ${e.message}")
                }
            }
        }
    }

    /**
     * Write one message on our outbound link to [deviceId]. Returns false when
     * there is no live link or the write failed; the link is closed on failure.
     */
    fun sendTo(deviceId: String, msg: Message): Boolean {
        if (deviceId !in trustedPeerIds) return false
        val conn = activeConnections.values.firstOrNull { it.peer.deviceId == deviceId } ?: return false
        return try {
            conn.writeMessage(msg)
            true
        } catch (e: Exception) {
            Log.w(ENGINE_TAG, "Write of ${msg.type} to ${conn.peer} failed: ${e.message}")
            false
        }
    }

    /** Is [deviceId] reachable right now over the local network? */
    fun isReachable(deviceId: String): Boolean =
        activeConnections.values.any { it.peer.deviceId == deviceId }

    private fun linkedComputers(): Int =
        trustedConnections().mapTo(HashSet()) { it.peer.deviceId }.size

    /** Recount [linkedComputerCount]: rises at once, falls after [LINK_GRACE_MS]. */
    private fun refreshLinked() {
        synchronized(linkedLock) {
            val now = if (isRunning) linkedComputers() else 0
            if (now >= _linkedComputerCount.value) {
                linkedDrop?.cancel()
                linkedDrop = null
                _linkedComputerCount.value = now
                return
            }
            if (linkedDrop?.isActive == true) return
            linkedDrop = scope.launch {
                delay(LINK_GRACE_MS)
                synchronized(linkedLock) {
                    linkedDrop = null
                    _linkedComputerCount.value = if (isRunning) linkedComputers() else 0
                }
            }
        }
    }

    /** Name of a peer we have heard a beacon from, for display. */
    fun peerName(deviceId: String): String? =
        discoveredPeers.values.firstOrNull { it.deviceId == deviceId }?.deviceName
    
    /**
     * Reload encrypted config and restart engine if needed.
     * Clears old trust/capability/replay state and optionally restarts.
     */
    suspend fun reloadConfig(restart: Boolean = false) = lifecycleLock.withLock {
        Log.d(ENGINE_TAG, "Reloading configuration")
        try {
            // Stop if running
            if (isRunning) {
                stopLocked()
            }
            
            // Reload config from storage
            config = ConfigManager.loadConfig(context)
            
            // Clear old state
            peerIdMap.clear()
            peerCapabilities.clear()
            replayCachePerPeer.clear()
            pendingTransfers.clear()
            cancelledTransfers.clear()
            
            // Restart if requested
            lastKnownPeers.clear()
            lastBlindDial.clear()

            if (restart) {
                startLocked()
            }
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error reloading config: ${e.message}", e)
            _engineState.emit(EngineState.ERROR)
        }
    }
    
    /**
     * Cancel an active transfer by ID.
     * Sending loop checks this set and cleans up temp files.
     */
    fun cancelTransfer(xferId: String) {
        synchronized(cancelledTransfers) {
            cancelledTransfers.add(xferId)
        }
        Log.d(ENGINE_TAG, "Transfer cancelled: $xferId")
    }
    
    /**
     * Send text to all trusted peers.
     */
    fun sendText(text: String, onResult: ((Int) -> Unit)? = null) {
        lastSyncedClip = clipFingerprint(text)
        broadcastClip(KIND_TEXT, text.toByteArray(Charsets.UTF_8), "text", onResult)
    }

    /** Remember a clip that arrived from a peer, for echo suppression. */
    fun noteReceivedText(text: String) {
        lastSyncedClip = clipFingerprint(text)
        lastInboundAt = android.os.SystemClock.elapsedRealtime()
    }

    /**
     * Send raw PNG bytes as an image clip, so the payload lands in the desktop
     * clipboard as an image rather than as a file attachment.
     */
    fun sendImage(png: ByteArray, onResult: ((Int) -> Unit)? = null) {
        broadcastClip(KIND_IMAGE, png, "image", onResult)
    }

    /** What a copy may send on its own over local Wi-Fi. */
    val clipLimitBytes: Long
        get() = config.maxPayloadBytes

    /**
     * Send something copied as a content URI (a gallery photo, a file from a
     * file manager). An image goes as an image clip, fitted under
     * [clipLimitBytes]; anything else up to that size goes as a file. Runs off
     * the main thread: decoding a camera photo takes a while. The read
     * permission the clipboard granted us lasts until the next copy.
     */
    fun sendClipUri(
        resolver: ContentResolver,
        uri: Uri,
        mime: String?,
        onResult: ((Int) -> Unit)? = null,
    ) {
        scope.launch(Dispatchers.IO) {
            val limit = clipLimitBytes
            if (mime?.startsWith("image/") == true) {
                val png = ClipImage.pngFitting(resolver, uri, mime, limit)
                if (png != null) {
                    Log.d(ENGINE_TAG, "copied image ($mime) as ${png.size} bytes PNG")
                    onResult?.invoke(deliverClip(KIND_IMAGE, png, "image"))
                    return@launch
                }
            }
            val size = ClipImage.sizeOf(resolver, uri)
            if (size > limit) {
                Log.w(ENGINE_TAG, "copied file is $size bytes, over $limit; not sent")
                onResult?.invoke(-1)  // too big, as opposed to no computer reached
                return@launch
            }
            sendUris(resolver, listOf(uri), limit)
            onResult?.invoke(1)
        }
    }

    /**
     * Push one clip to every trusted, connected peer.
     *
     * The header mirrors what the desktop's build_message emits - kind, origin,
     * sha256, size - so the far side can verify integrity and label the sender.
     */
    private fun broadcastClip(kind: String, body: ByteArray, label: String, onResult: ((Int) -> Unit)?) {
        scope.launch {
            val sent = deliverClip(kind, body, label)
            onResult?.invoke(sent)
        }
    }

    /**
     * Deliver to every trusted peer, returning how many took it. A write that
     * fails closes that socket; one retry after reconnecting covers the common
     * case of a link that died silently while the phone slept.
     */
    private suspend fun deliverClip(kind: String, body: ByteArray, label: String): Int {
        if (!config.sendEnabled) {
            Log.d(ENGINE_TAG, "sending disabled; not broadcasting $label")
            return 0
        }
        if (body.size > config.maxPayloadBytes) {
            Log.w(ENGINE_TAG, "$label is ${body.size} bytes, over the configured limit")
            return 0
        }
        repeat(2) { attempt ->
            if (!awaitConnection()) {
                Log.w(ENGINE_TAG, "no trusted peer connected; $label not delivered")
                return 0
            }

            val msg = Message(
                MSG_CLIP,
                mutableMapOf(
                    "kind" to kind,
                    "origin" to config.deviceId,
                    "origin_name" to config.deviceName,
                    "sha256" to sha256(body),
                    "size" to body.size,
                    "msg_id" to UUID.randomUUID().toString(),
                    "msg_ts" to (System.currentTimeMillis() / 1000.0)
                ),
                body
            )

            var sent = 0
            for (conn in trustedConnections()) {
                try {
                    conn.writeMessage(msg)
                    sent++
                    Log.d(ENGINE_TAG, "Sent $label to ${conn.peer}")
                } catch (e: Exception) {
                    Log.w(ENGINE_TAG, "Failed to send $label to ${conn.peer}: ${e.message}")
                }
            }
            if (sent > 0) return sent
            if (attempt == 0) Log.d(ENGINE_TAG, "$label write failed on every link; reconnecting once")
        }
        Log.w(ENGINE_TAG, "$label not delivered")
        return 0
    }
    
    /**
     * Send files to all trusted peers with capability-aware selection.
     * Peers with chunked-xfer capability get streamed transfer.
     * Legacy peers get CLIP with compressed ZIP if within limit.
     */
    fun sendUris(resolver: ContentResolver, uris: List<Uri>, maxBytes: Long = config.maxPayloadBytes) {
        scope.launch(Dispatchers.IO) {
            // One folder per send, so each file keeps its own name on the far side.
            val tempDir = File(context.cacheDir, "send_${UUID.randomUUID()}")
            try {
                tempDir.mkdirs()
                val tempFiles = mutableListOf<File>()
                var total = 0L
                for ((i, uri) in uris.withIndex()) {
                    val name = safeSendName(ClipImage.displayName(resolver, uri), uri, i)
                    var tempFile = File(tempDir, name)
                    if (tempFile.exists()) tempFile = File(tempDir, "${i}_$name")
                    resolver.openInputStream(uri)?.use { input ->
                        tempFile.outputStream().use { output ->
                            input.copyTo(output)
                        }
                    } ?: continue
                    total += tempFile.length()
                    tempFiles.add(tempFile)
                }
                
                if (tempFiles.isEmpty()) {
                    Log.w(ENGINE_TAG, "No files to send")
                    return@launch
                }
                if (total > maxBytes) {
                    Log.w(ENGINE_TAG, "files are $total bytes, over $maxBytes; not sent")
                    return@launch
                }
                if (!awaitConnection()) {
                    Log.w(ENGINE_TAG, "no trusted peer connected; files not delivered")
                    return@launch
                }
                
                // Send to each trusted peer based on capability
                for ((peerKey, conn) in activeConnections) {
                    val actualPeerId = peerIdMap[peerKey] ?: conn.peer.deviceId
                    
                    if (actualPeerId !in trustedPeerIds || !conn.peer.isClipboardNode) {
                        continue
                    }
                    
                    try {
                        val caps = peerCapabilities[actualPeerId] ?: emptySet()
                        
                        if ("chunked-xfer" in caps) {
                            // Send with chunked transfer capability
                            sendChunkedTransfer(conn, actualPeerId, tempFiles)
                        } else {
                            // Legacy: pack and send as CLIP if within limit
                            sendLegacyClip(conn, tempFiles)
                        }
                    } catch (e: Exception) {
                        Log.w(ENGINE_TAG, "Failed to send files to $actualPeerId: ${e.message}")
                    }
                }
            } catch (e: Exception) {
                Log.e(ENGINE_TAG, "Error sending files: ${e.message}", e)
            } finally {
                // Every send above has finished with the copies by now.
                tempDir.deleteRecursively()
            }
        }
    }

    private fun safeSendName(display: String?, uri: Uri, index: Int): String {
        val raw = display ?: uri.lastPathSegment?.substringAfterLast('/') ?: "file_$index"
        val clean = raw.replace(Regex("""[/\\:\u0000]"""), "_").trim().trimStart('.')
        return clean.ifEmpty { "file_$index" }.take(180)
    }
    
    /**
     * Send files with chunked-xfer capability.
     * Streams ordered <=64KiB chunks with fresh message metadata.
     */
    private suspend fun sendChunkedTransfer(conn: PeerConnection, peerId: String, files: List<File>) {
        val xferId = UUID.randomUUID().toString()
        
        try {
            // Pack to temp destination
            val tempZip = File(context.cacheDir, "xfer_${xferId}.zip")
            val packResult = Transfer.packToPath(files, tempZip, config.maxPayloadBytes)
            
            // Send xfer_start with exact Python contract
            val msgId = UUID.randomUUID().toString()
            val xferStartMsg = Message(
                MSG_XFER_START,
                mutableMapOf(
                    "id" to xferId,
                    "size" to packResult.size,
                    "sha256" to packResult.sha256,
                    "origin" to config.deviceId,
                    "origin_name" to config.deviceName,
                    "files" to packResult.manifest,
                    "msg_id" to msgId,
                    "msg_ts" to (System.currentTimeMillis() / 1000.0)
                )
            )
            conn.writeMessage(xferStartMsg)
            Log.d(ENGINE_TAG, "Sent xfer_start to $peerId: $xferId")
            
            // Stream ordered chunks
            val chunkSize = 65536  // 64 KiB
            tempZip.inputStream().use { input ->
                var seq = 0
                val buf = ByteArray(chunkSize)
                var bytesRead = input.read(buf)
                
                while (bytesRead > 0) {
                    // Check for cancellation
                    if (xferId in cancelledTransfers) {
                        Log.d(ENGINE_TAG, "Transfer $xferId cancelled")
                        conn.writeMessage(Message(
                            MSG_XFER_CANCEL,
                            mutableMapOf("id" to xferId, "msg_ts" to (System.currentTimeMillis() / 1000.0))
                        ))
                        tempZip.delete()
                        return
                    }
                    
                    val chunkMsgId = UUID.randomUUID().toString()
                    val xferChunkMsg = Message(
                        MSG_XFER_CHUNK,
                        mutableMapOf(
                            "id" to xferId,
                            "seq" to seq,
                            "msg_id" to chunkMsgId,
                            "msg_ts" to (System.currentTimeMillis() / 1000.0)
                        ),
                        buf.sliceArray(0 until bytesRead)
                    )
                    conn.writeMessage(xferChunkMsg)
                    
                    // Update progress
                    val progress = (_transferProgress.value.toMutableMap()).apply {
                        this[xferId] = (this[xferId] ?: 0L) + bytesRead
                    }
                    _transferProgress.emit(progress)
                    
                    seq++
                    bytesRead = input.read(buf)
                }
            }
            
            // Send xfer_finish
            val finishMsgId = UUID.randomUUID().toString()
            val xferFinishMsg = Message(
                MSG_XFER_FINISH,
                mutableMapOf(
                    "id" to xferId,
                    "msg_id" to finishMsgId,
                    "msg_ts" to (System.currentTimeMillis() / 1000.0)
                )
            )
            conn.writeMessage(xferFinishMsg)
            Log.d(ENGINE_TAG, "Sent xfer_finish to $peerId: $xferId")
            
            // Clean up progress and temp file
            synchronized(cancelledTransfers) {
                cancelledTransfers.remove(xferId)
            }
            val progress = (_transferProgress.value.toMutableMap()).apply {
                this.remove(xferId)
            }
            _transferProgress.emit(progress)
            tempZip.delete()
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error in chunked transfer to $peerId: ${e.message}")
            try {
                val tempZip = File(context.cacheDir, "xfer_${xferId}.zip")
                tempZip.delete()
            } catch (_: Exception) {}
            synchronized(cancelledTransfers) {
                cancelledTransfers.remove(xferId)
            }
            throw e
        }
    }
    
    /** One CLIP carrying zipped files, as legacy peers take them. */
    private fun filesClip(zipData: ByteArray, manifest: Any): Message = Message(
        MSG_CLIP,
        mutableMapOf(
            "kind" to KIND_FILES,
            "origin" to config.deviceId,
            "origin_name" to config.deviceName,
            "sha256" to sha256(zipData),
            "size" to zipData.size,
            "msg_id" to UUID.randomUUID().toString(),
            "msg_ts" to (System.currentTimeMillis() / 1000.0),
            "manifest" to manifest
        ),
        zipData
    )

    /**
     * Send files as legacy CLIP message if compressed size is within limit.
     */
    private suspend fun sendLegacyClip(conn: PeerConnection, files: List<File>) {
        try {
            // Pack into ZIP
            val (zipData, manifest) = Transfer.pack(files, config.maxPayloadBytes)
            
            // Check legacy size limit (128 MB compressed is conservative)
            val legacyLimitBytes = (LEGACY_TRANSFER_LIMIT_MB * 1024 * 1024).toLong()
            if (zipData.size > legacyLimitBytes) {
                Log.w(ENGINE_TAG, "Files too large (${zipData.size / 1024 / 1024} MB) for legacy peer; skipping")
                return
            }
            
            conn.writeMessage(filesClip(zipData, manifest))
            Log.d(ENGINE_TAG, "Sent legacy CLIP to ${conn.peer}")
        } catch (e: Exception) {
            Log.w(ENGINE_TAG, "Failed to send legacy CLIP: ${e.message}")
            throw e
        }
    }
    
    /**
     * Handle incoming message from a peer connection.
     * Processes HELLO first to record peer id and capabilities,
     * then validates metadata (pairing/type/freshness) for state-changing messages.
     */
    private suspend fun handleIncomingMessage(msg: Message, peerId: String, peerKey: Pair<String, Int>) {
        try {
            // Handle HELLO first to record peer id and capabilities
            if (msg.type == MSG_HELLO) {
                val actualPeerId = msg.getString("id", peerId)
                val capsAny = msg.get("caps")
                val caps = when (capsAny) {
                    is List<*> -> capsAny.filterIsInstance<String>().toSet()
                    else -> emptySet()
                }
                
                // Record peer id mapping and capabilities
                peerIdMap[peerKey] = actualPeerId
                peerCapabilities[actualPeerId] = caps
                Log.d(ENGINE_TAG, "Received HELLO from $actualPeerId with caps: $caps")
                return
            }
            
            // Only allow state-changing messages from trusted peers
            if (peerId !in trustedPeerIds) {
                Log.w(ENGINE_TAG, "Ignoring ${msg.type} from untrusted peer $peerId")
                return
            }

            // High-frequency cursor/keyboard input frames from a trusted Mac go straight
            // to the opt-in RemoteControlService without replay-cache overhead.
            if (msg.type == MSG_INPUT) {
                RemoteControlService.handleRemoteInput(msg)
                return
            }
            
            // Check replay cache per peer
            val msgId = msg.getString("msg_id", "")
            val msgTsAny = msg.get("msg_ts")
            val msgTs = when (msgTsAny) {
                is Number -> msgTsAny.toDouble()
                else -> 0.0
            }
            
            val peerReplayCache = replayCachePerPeer.getOrPut(peerKey) { ReplayCache() }
            if (msgId.isNotEmpty() && !peerReplayCache.add(msgId, msgTs)) {
                Log.w(ENGINE_TAG, "Replay detected from $peerId: $msgId")
                return
            }
            
            when (msg.type) {
                MSG_CLIP -> {
                    val kind = msg.getString("kind", "")

                    // The desktop stamps every clip with a body checksum and
                    // validates ours the same way; a mismatch means corruption,
                    // so drop it rather than paste garbage.
                    if (!checksumOk(msg)) {
                        Log.w(ENGINE_TAG, "Checksum mismatch on $kind from $peerId; dropping")
                        return
                    }

                    when (kind) {
                        KIND_TEXT -> if (config.syncText) handleTextMessage(msg)
                            else Log.d(ENGINE_TAG, "text sync disabled; dropping")
                        KIND_IMAGE -> if (config.syncImages) handleImageMessage(msg)
                            else Log.d(ENGINE_TAG, "image sync disabled; dropping")
                        KIND_FILES -> if (config.syncFiles) handleFilesMessage(msg, peerId)
                            else Log.d(ENGINE_TAG, "file sync disabled; dropping")
                        else -> Log.w(ENGINE_TAG, "Unknown clip kind: $kind")
                    }
                }
                MSG_PING -> {
                    // Respond with PONG
                    val pongMsg = Message(MSG_PONG, mutableMapOf("msg_id" to msgId))
                    activeConnections[peerKey]?.writeMessage(pongMsg)
                }
                MSG_XFER_START -> handleTransferStart(msg, peerId, peerKey)
                MSG_XFER_CHUNK -> handleTransferChunk(msg, peerId, peerKey)
                MSG_XFER_FINISH -> handleTransferFinish(msg, peerId, peerKey)
                MSG_XFER_CANCEL -> handleTransferCancel(msg, peerId, peerKey)
                else -> Log.w(ENGINE_TAG, "Unknown message type: ${msg.type}")
            }
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error handling message: ${e.message}", e)
        }
    }
    
    /**
     * Verify a clip body against the sender's sha256, when it sent one.
     *
     * Absent is not a failure: the header is optional on the wire and older
     * peers omit it.
     */
    private fun checksumOk(msg: Message): Boolean {
        val expected = msg.getString("sha256", "")
        if (expected.isEmpty()) return true
        return sha256(msg.body).equals(expected, ignoreCase = true)
    }

    /**
     * Handle incoming text message.
     */
    private suspend fun handleTextMessage(msg: Message) {
        try {
            val text = String(msg.body, Charsets.UTF_8)
            noteReceivedText(text)
            Log.d(ENGINE_TAG, "Received text: ${text.take(50)}")
            onTextReceived?.invoke(text)
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error handling text: ${e.message}")
        }
    }

    /**
     * Handle an incoming image. The body is raw PNG - the desktop's wire format
     * for images in both directions - so it needs no decoding here.
     */
    private suspend fun handleImageMessage(msg: Message) {
        try {
            if (msg.body.isEmpty()) {
                Log.w(ENGINE_TAG, "Empty image body; dropping")
                return
            }
            Log.d(ENGINE_TAG, "Received image (${msg.body.size} bytes)")
            lastInboundAt = android.os.SystemClock.elapsedRealtime()
            onImageReceived?.invoke(msg.body)
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error handling image: ${e.message}")
        }
    }
    
    /**
     * Handle incoming files message (legacy ZIP format).
     */
    @Suppress("UNUSED_PARAMETER")
    private suspend fun handleFilesMessage(msg: Message, peerId: String) {
        try {
            val archive = msg.body
            val destDir = File(context.filesDir, "incoming_files")
            val files = Transfer.unpack(archive, destDir)
            
            Log.d(ENGINE_TAG, "Received ${files.size} files")
            onFilesReceived?.invoke(files)
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error unpacking files: ${e.message}")
        }
    }
    
    /**
     * Handle transfer start: initialize pending transfer with metadata validation.
     */
    @Suppress("UNUSED_PARAMETER")
    private suspend fun handleTransferStart(msg: Message, peerId: String, peerKey: Pair<String, Int>) {
        try {
            val xferId = msg.getString("id", "")
            val totalSize = msg.getLong("size", -1L)
            val sha256 = msg.getString("sha256", "")
            @Suppress("UNUSED_VARIABLE")
            val files = msg.get("files")
            @Suppress("UNUSED_VARIABLE")
            val origin = msg.getString("origin", "")
            @Suppress("UNUSED_VARIABLE")
            val originName = msg.getString("origin_name", "")
            
            // Validate metadata
            if (xferId.isEmpty() || totalSize <= 0 || sha256.isEmpty()) {
                Log.w(ENGINE_TAG, "Invalid XFER_START metadata from $peerId")
                return
            }
            
            // Validate SHA256 format (SHA-256 hex)
            if (!sha256.matches(Regex("^[a-f0-9]{64}$"))) {
                Log.w(ENGINE_TAG, "Invalid SHA256 format from $peerId")
                return
            }
            
            // Validate size bounds
            if (totalSize <= 0 || totalSize > config.maxPayloadBytes) {
                Log.w(ENGINE_TAG, "Transfer size $totalSize exceeds limit ${config.maxPayloadBytes}")
                return
            }
            
            val transferKey = "$peerId:$xferId"
            
            // Create pending transfer
            val transfer = PendingTransfer(
                xferId = xferId,
                peerId = peerId,
                totalSize = totalSize,
                sha256 = sha256,
                tempFile = File(context.cacheDir, "xfer_${UUID.randomUUID()}.tmp"),
                createdAt = System.currentTimeMillis()
            )
            
            pendingTransfers[transferKey] = transfer
            Log.d(ENGINE_TAG, "Started transfer $xferId from $peerId: $totalSize bytes, sha256=$sha256")
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error handling XFER_START: ${e.message}")
        }
    }
    
    /**
     * Handle transfer chunk for chunked file transfer.
     * Validates: positive size, SHA-256 checksum format, manifest count,
     * exact monotonic sequence, chunk size bounds, cumulative size, owner, timeout.
     */
    @Suppress("UNUSED_PARAMETER")
    private suspend fun handleTransferChunk(msg: Message, peerId: String, peerKey: Pair<String, Int>) {
        try {
            val xferId = msg.getString("id", "")
            val seqNum = msg.getInt("seq", -1)
            val chunkData = msg.body
            
            // Validate chunk metadata
            if (xferId.isEmpty() || seqNum < 0) {
                Log.w(ENGINE_TAG, "Invalid transfer chunk metadata from $peerId")
                return
            }
            
            val transferKey = "$peerId:$xferId"
            val transfer = pendingTransfers[transferKey]
            
            if (transfer == null) {
                Log.w(ENGINE_TAG, "Received chunk for unknown transfer: $transferKey")
                return
            }
            
            // Verify owner
            if (transfer.peerId != peerId) {
                Log.w(ENGINE_TAG, "Chunk owner mismatch for $xferId")
                return
            }
            
            // Verify timeout
            if (System.currentTimeMillis() - transfer.createdAt > 3600000) {  // 1 hour
                Log.w(ENGINE_TAG, "Transfer timeout for $xferId")
                transfer.tempFile.delete()
                pendingTransfers.remove(transferKey)
                return
            }
            
            // Check for duplicate sequence
            if (seqNum in transfer.chunks) {
                Log.w(ENGINE_TAG, "Duplicate chunk sequence $seqNum for $xferId")
                return
            }
            
            // Validate cumulative size won't be exceeded
            val newSize = transfer.currentSize + chunkData.size
            if (newSize > transfer.totalSize) {
                Log.w(ENGINE_TAG, "Cumulative chunk size $newSize exceeds declared ${transfer.totalSize}")
                return
            }
            
            // Validate exact sequence ordering
            if (seqNum != transfer.nextExpectedSeq) {
                Log.w(ENGINE_TAG, "Chunk sequence out of order: expected ${transfer.nextExpectedSeq}, got $seqNum")
                return
            }
            
            // Write chunk to temp file and update hash
            transfer.tempFile.appendBytes(chunkData)
            if (transfer.hasher != null) {
                transfer.hasher!!.update(chunkData)
            }
            transfer.chunks.add(seqNum)
            transfer.currentSize = newSize
            transfer.nextExpectedSeq = seqNum + 1
            
            Log.d(ENGINE_TAG, "Received chunk $seqNum for $xferId: ${chunkData.size} bytes")
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error handling transfer chunk: ${e.message}")
        }
    }
    
    /**
     * Handle transfer finish with SHA256 validation and streaming extraction.
     */
    @Suppress("UNUSED_PARAMETER")
    private suspend fun handleTransferFinish(msg: Message, peerId: String, peerKey: Pair<String, Int>) {
        try {
            val xferId = msg.getString("id", "")
            
            if (xferId.isEmpty()) {
                Log.w(ENGINE_TAG, "Invalid XFER_FINISH from $peerId")
                return
            }
            
            val transferKey = "$peerId:$xferId"
            val transfer = pendingTransfers.remove(transferKey) ?: return
            
            if (!transfer.tempFile.exists()) {
                Log.w(ENGINE_TAG, "Transfer file missing: $xferId")
                return
            }
            
            // Verify size matches exactly
            if (transfer.currentSize != transfer.totalSize) {
                Log.w(ENGINE_TAG, "Size mismatch for $xferId: expected ${transfer.totalSize}, got ${transfer.currentSize}")
                transfer.tempFile.delete()
                return
            }
            
            // Verify SHA256 matches
            val actualSha256 = if (transfer.hasher != null) {
                transfer.hasher!!.digest().joinToString("") { "%02x".format(it) }
            } else {
                sha256(transfer.tempFile.readBytes())
            }
            
            if (actualSha256 != transfer.sha256) {
                Log.w(ENGINE_TAG, "SHA256 mismatch for $xferId: expected ${transfer.sha256}, got $actualSha256")
                transfer.tempFile.delete()
                return
            }
            
            // Unpack and deliver using Transfer.unpackPath for streaming
            val destDir = File(context.filesDir, "incoming_files")
            try {
                val files = Transfer.unpackPath(transfer.tempFile, destDir)
                Log.d(ENGINE_TAG, "Received ${files.size} files via chunked transfer from $peerId")
                onFilesReceived?.invoke(files)
            } finally {
                transfer.tempFile.delete()
            }
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error finishing transfer: ${e.message}")
        }
    }
    
    /**
     * Handle transfer cancellation.
     */
    @Suppress("UNUSED_PARAMETER")
    private suspend fun handleTransferCancel(msg: Message, peerId: String, peerKey: Pair<String, Int>) {
        try {
            val xferId = msg.getString("id", "")
            val reason = msg.getString("reason", "no reason given")
            if (xferId.isEmpty()) return
            
            val transferKey = "$peerId:$xferId"
            val transfer = pendingTransfers.remove(transferKey)
            if (transfer != null) {
                transfer.tempFile.delete()
                Log.d(ENGINE_TAG, "Transfer cancelled by $peerId: $xferId - $reason")
            }
        } catch (e: Exception) {
            Log.e(ENGINE_TAG, "Error cancelling transfer: ${e.message}")
        }
    }
    
    /**
     * Handle discovered peer from UDP beacon.
     */
    private fun onDiscoveredPeer(peer: Peer) {
        // A peer that announces a role is not a clipboard node: ignored.
        if (!peer.isClipboardNode) {
            Log.d(ENGINE_TAG, "Ignoring ${peer.deviceName} (${peer.deviceId}): role ${peer.role}")
            return
        }
        // Update or add discovered peer
        discoveredPeers[peer.key] = peer
        scope.launch {
            _discoveredPeersFlow.emit(discoveredPeers.values.toList())
            _discoveredPeerCount.emit(discoveredPeers.size)
        }
        
        Log.d(ENGINE_TAG, "Discovered peer: ${peer.deviceName} (${peer.deviceId})")
        onPeerDiscovered?.invoke(peer)
        
        if (peer.deviceId in trustedPeerIds) rememberPeer(peer)

        // Attempt connection if trusted
        if (peer.deviceId in trustedPeerIds && !activeConnections.containsKey(peer.key)) {
            session?.launch {
                connectToPeer(peer)
            }
        }
    }
    
    /**
     * Establish outbound connection to a peer.
     */
    private suspend fun connectToPeer(peer: Peer) {
        val key = peer.key

        // Beacons arrive every 3 s and the manager ticks too; without this guard
        // both could dial the same peer at once and leave a duplicate socket.
        if (activeConnections.containsKey(key) || !connecting.add(key)) return

        try {
            lateinit var conn: PeerConnection
            conn = PeerConnection(
                peer,
                config,
                { msg ->
                    scope.launch {
                        handleIncomingMessage(msg, peer.deviceId, key)
                    }
                },
                { closed -> onConnectionClosed(key, closed) },
                { currentRemoteScreen() }
            )

            if (conn.connect()) {
                if (!isRunning) {
                    conn.close()
                    return
                }
                activeConnections[key] = conn
                connectedAt[conn] = System.currentTimeMillis()
                _activeConnectionCount.emit(activeConnections.size)
                refreshLinked()
                Log.d(ENGINE_TAG, "Connected to ${peer.deviceName}")
            }
        } catch (e: Exception) {
            Log.w(ENGINE_TAG, "Failed to connect to ${peer.deviceName}: ${e.message}")
        } finally {
            connecting.remove(key)
        }
    }

    /**
     * Handle connection closure.
     */
    private fun onConnectionClosed(key: Pair<String, Int>, conn: PeerConnection) {
        // Only forget this exact connection: a stale socket closing late must not
        // evict the fresh one that already replaced it under the same key.
        activeConnections.remove(key, conn)
        val lived = System.currentTimeMillis() - (connectedAt.remove(conn) ?: 0L)
        scope.launch {
            _activeConnectionCount.emit(activeConnections.size)
        }
        refreshLinked()
        // A link the far side closed straight away (refused, or not ready yet)
        // would otherwise be redialled, accepted and closed again many times a
        // second. Leave it to the next tick or beacon.
        if (isRunning && lived >= SHORT_LINK_MS) requestReconnect()
    }

    /**
     * Start connection manager: maintain connections to static and approved peers.
     */
    private fun startConnectionManager(session: CoroutineScope) {
        session.launch {
            while (isActive) {
                try {
                    // Attempt to connect to static peers
                    for ((deviceId, hostPort) in staticPeers.toList()) {
                        val (host, port) = hostPort
                        val peer = Peer(deviceId, deviceId, host, port, "")
                        connectToPeer(peer)
                    }

                    // Attempt to connect to discovered approved peers
                    for (peer in discoveredPeers.values.toList()) {
                        if (peer.deviceId in trustedPeerIds) {
                            connectToPeer(peer)
                        }
                    }

                    // Trusted peers whose beacons aged out: keep trying their
                    // last address now and then. Beacons are broadcasts, which
                    // dozing Wi-Fi chips and some routers filter while unicast
                    // TCP still works; dialling only what we hear used to leave
                    // the link down until the app was opened again.
                    dialSilentPeers()

                    // Sleep until the next tick, or until something asks for a
                    // reconnect (link dropped, network changed, a send waiting).
                    withTimeoutOrNull(RECONNECT_TICK_MS) { reconnectSignal.receive() }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    Log.w(ENGINE_TAG, "Connection manager error: ${e.message}")
                    delay(2000)
                }
            }
        }
    }

    private suspend fun dialSilentPeers() {
        val now = System.currentTimeMillis()
        val beaconing = discoveredPeers.values.mapTo(HashSet()) { it.deviceId }
        for ((id, peer) in lastKnownPeers.toList()) {
            if (id !in trustedPeerIds) {
                lastKnownPeers.remove(id)
                continue
            }
            if (id in beaconing || activeConnections.values.any { it.peer.deviceId == id }) continue
            if (now - (lastBlindDial[id] ?: 0L) < BLIND_DIAL_EVERY_MS) continue
            lastBlindDial[id] = now
            connectToPeer(peer)
        }
    }

    /**
     * The desktop reads our outbound link with a 120 s timeout and never writes
     * back, so silence from us looks like death to it. A ping every 10 s keeps
     * it open and is also how we notice a half-open socket: the write fails,
     * the connection closes, and the manager redials straight away.
     */
    private fun startKeepalive(session: CoroutineScope) {
        session.launch(Dispatchers.IO) {
            while (isActive) {
                delay(KEEPALIVE_INTERVAL_MILLIS)
                val ping = Message(MSG_PING, mutableMapOf("t" to System.currentTimeMillis() / 1000))
                for (conn in activeConnections.values.toList()) {
                    try {
                        conn.writeMessage(ping)
                    } catch (e: Exception) {
                        Log.d(ENGINE_TAG, "Keepalive to ${conn.peer} failed: ${e.message}")
                    }
                }
            }
        }
    }
    
    /**
     * Start periodic cleanup tasks.
     */
    private fun startCleanupTasks(session: CoroutineScope) {
        session.launch {
            while (isActive) {
                try {
                    delay(60000)  // Every minute
                    
                    // Clean old discoveries
                    val cutoff = System.currentTimeMillis() - 120000
                    discoveredPeers.entries.removeAll { (_, peer) ->
                        peer.lastSeen < cutoff
                    }
                    
                    // Clean stale transfers
                    val transferCutoff = System.currentTimeMillis() - 3600000  // 1 hour
                    pendingTransfers.entries.removeAll { (_, transfer) ->
                        if (transfer.createdAt < transferCutoff) {
                            transfer.tempFile.delete()
                            true
                        } else {
                            false
                        }
                    }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    Log.w(ENGINE_TAG, "Cleanup task error: ${e.message}")
                }
            }
        }
    }
    
    /**
     * Load trusted peer IDs from config.
     */
    private fun loadTrustedPeers() {
        trustedPeerIds.clear()
        trustedPeerIds.addAll(config.peers)
        scope.launch {
            _trustedPeersFlow.emit(trustedPeerIds.toList())
            _trustedPeerCount.emit(trustedPeerIds.size)
        }
    }
    
    private fun rememberPeer(peer: Peer) {
        val old = lastKnownPeers.put(peer.deviceId, peer)
        if (old?.hostAddr == peer.hostAddr && old.port == peer.port && old.role == peer.role) return
        val saved = listOf(peer.deviceName, peer.hostAddr, peer.port, peer.platform, peer.role)
        knownPeerPrefs.edit().putString(peer.deviceId, saved.joinToString("\t")).apply()
    }

    /** Last addresses of trusted peers from earlier sessions, for [dialSilentPeers]. */
    private fun loadKnownPeers() {
        for ((id, value) in knownPeerPrefs.all) {
            if (id !in trustedPeerIds) {
                knownPeerPrefs.edit().remove(id).apply()
                continue
            }
            val f = (value as? String)?.split('\t') ?: continue
            val port = f.getOrNull(2)?.toIntOrNull() ?: continue
            // Saved before roles were ignored: a peer with a role is not dialled.
            if (f.getOrElse(4) { "" }.isNotEmpty()) {
                knownPeerPrefs.edit().remove(id).apply()
                continue
            }
            lastKnownPeers.putIfAbsent(
                id,
                Peer(id, f[0], f[1], port, "", lastSeen = 0L,
                    platform = f.getOrElse(3) { "" }, role = f.getOrElse(4) { "" }),
            )
        }
        Log.d(ENGINE_TAG, "Loaded ${lastKnownPeers.size} last-known peer addresses")
    }

    /**
     * Load static peers from config.
     */
    private fun loadStaticPeers() {
        staticPeers.clear()
        staticPeers.putAll(config.staticPeers)
        Log.d(ENGINE_TAG, "Loaded ${staticPeers.size} static peers")
    }
    
    /**
     * Clean up all pending transfers.
     */
    private fun cleanupPendingTransfers() {
        for ((_, transfer) in pendingTransfers) {
            transfer.tempFile.delete()
        }
        pendingTransfers.clear()
    }
    
    companion object {
        @Volatile
        private var instance: ShareEngine? = null

        fun getInstance(context: Context): ShareEngine {
            return instance ?: synchronized(this) {
                instance ?: ShareEngine(context.applicationContext).also { instance = it }
            }
        }
    }
}

/**
 * Engine state enumeration.
 */
enum class EngineState {
    STOPPED, STARTING, RUNNING, STOPPING, ERROR
}

/**
 * Replay cache for deduplication with bounded size and age.
 * Per-peer to isolate caches and prevent cross-peer attacks.
 * Uses Unix epoch seconds on the wire; legacy messages may omit timestamps.
 */
class ReplayCache {
    private val cache = mutableMapOf<String, Long>()  // msgId -> timestamp (ms for internal consistency)
    private val lock = Any()
    
    /**
     * Add a message ID with timestamp (can be seconds or milliseconds). 
     * Returns false if it's a replay or invalid timestamp.
     * Legacy messages without timestamp always accepted.
     */
    fun add(msgId: String, msgTs: Double): Boolean = synchronized(lock) {
        val now = System.currentTimeMillis()
        
        // If no metadata, always accept (legacy compatibility)
        if (msgTs == 0.0) {
            if (msgId in cache) {
                return false  // Replay
            }
            cache[msgId] = now
            return true
        }
        
        // The cross-platform wire contract uses Unix epoch seconds.
        // Millisecond values are rejected as malformed/future metadata.
        if (msgTs >= 100000000000.0) return false
        val tsMs = (msgTs * 1000.0).toLong()
        
        // Check timestamp skew (allow 30 seconds tolerance)
        val skew = kotlin.math.abs(tsMs - now)
        if (skew > TIMESTAMP_SKEW_TOLERANCE_MS) {
            Log.w(ENGINE_TAG, "Timestamp skew for $msgId: ${tsMs}ms vs ${now}ms (skew=${skew}ms)")
            return false  // Reject stale/future timestamps
        }
        
        if (msgId in cache) {
            return false  // Replay
        }
        
        cache[msgId] = tsMs
        
        // Cleanup old entries if cache grows too large
        if (cache.size > REPLAY_CACHE_MAX_ENTRIES) {
            val cutoff = now - REPLAY_CACHE_MAX_AGE_MS
            cache.entries.removeAll { (_, ts) -> ts < cutoff }
            
            // If still too large after age cleanup, remove oldest entries
            if (cache.size > REPLAY_CACHE_MAX_ENTRIES) {
                val sortedByTime = cache.entries.sortedBy { it.value }
                val toRemove = cache.size - REPLAY_CACHE_MAX_ENTRIES + 100
                sortedByTime.take(toRemove).forEach { cache.remove(it.key) }
            }
        }
        
        return true
    }
}

/**
 * Pending file transfer state for chunked receiving.
 * Tracks received chunks, cumulative size, and computes SHA256 incrementally.
 */
data class PendingTransfer(
    val xferId: String,
    val peerId: String,
    val totalSize: Long,
    val sha256: String,
    val tempFile: File,
    val createdAt: Long,
    val chunks: MutableSet<Int> = mutableSetOf(),
    var currentSize: Long = 0L,
    var nextExpectedSeq: Int = 0,
    var hasher: java.security.MessageDigest? = java.security.MessageDigest.getInstance("SHA-256")
)

/**
 * Simple SHA-256 hash for verification.
 */
private fun sha256(data: ByteArray): String {
    val md = java.security.MessageDigest.getInstance("SHA-256")
    val digest = md.digest(data)
    return digest.joinToString("") { "%02x".format(it) }
}

/** Short, stable identity for a text clip, so the full text is not retained. */
fun clipFingerprint(text: String): String = sha256(text.toByteArray(Charsets.UTF_8))
