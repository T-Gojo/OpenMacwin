package com.macwinshare

import android.util.Log
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.DataInputStream
import java.io.IOException
import java.io.DataOutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.time.Instant
import java.util.concurrent.atomic.AtomicBoolean

const val TAG = "Networking"
const val BEACON_MAGIC = "MWSD"
const val PEER_TIMEOUT_MILLIS = 20000L   // matches discovery.PEER_TIMEOUT on the desktop
const val ANNOUNCE_INTERVAL_MILLIS = 3000L  // matches discovery.ANNOUNCE_EVERY
const val CONNECT_TIMEOUT_MILLIS = 4000L
const val KEEPALIVE_INTERVAL_MILLIS = 10000L  // matches node.KEEPALIVE_EVERY; the desktop times out after 120 s
const val ECHO_MEMORY_SECONDS = 3.0
// How long written data may sit unacknowledged before the kernel kills an
// outbound link. Three keepalives' worth: long enough for a Wi-Fi roam.
const val TCP_USER_TIMEOUT_MILLIS = 30000

/**
 * Our HELLO, with the fields the Python and desktop peers read: id, name,
 * platform, version, caps, and optional screen [width, height] when remote
 * Mac cursor & keyboard control is active.
 */
fun helloMessage(config: Config, screen: Pair<Int, Int>? = null): Message {
    val header = mutableMapOf<String, Any>(
        "id" to config.deviceId,
        "name" to config.deviceName,
        "platform" to "android",
        "version" to "1.0",
        "caps" to listOf("chunked-xfer")
    )
    if (screen != null && screen.first > 0 && screen.second > 0) {
        header["screen"] = listOf(screen.first, screen.second)
    }
    return Message(MSG_HELLO, header)
}

/**
 * Make a link with unacknowledged data die after [timeoutMs] (TCP_USER_TIMEOUT,
 * Linux option 18). Without it, a link whose far end vanished - laptop lid
 * shut, phone moved to another network - keeps accepting our keepalive writes
 * into its send buffer for the ~15 minutes TCP retransmits, and all that time
 * the engine counts it as connected and never redials. Best effort: the option
 * is absent on some kernels, and then we fall back to the old behaviour.
 */
fun setTcpUserTimeout(socket: Socket, timeoutMs: Int) {
    try {
        android.os.ParcelFileDescriptor.fromSocket(socket).use { pfd ->
            android.system.Os.setsockoptInt(
                pfd.fileDescriptor, android.system.OsConstants.IPPROTO_TCP, 18 /* TCP_USER_TIMEOUT */, timeoutMs
            )
        }
    } catch (e: Throwable) {
        Log.d(TAG, "TCP_USER_TIMEOUT unavailable: ${e.message}")
    }
}

/**
 * Represents a discovered peer.
 */
data class Peer(
    val deviceId: String,
    val deviceName: String,
    val hostAddr: String,
    val port: Int,
    val fingerprint: String,
    val lastSeen: Long = System.currentTimeMillis(),
    val platform: String = "",
    // Empty for clipboard nodes. A peer that announces any role (an old
    // single-purpose desktop app) gets no clipboard and is not dialled.
    val role: String = ""
) {
    val isClipboardNode: Boolean get() = role.isEmpty()

    val key: Pair<String, Int> get() = hostAddr to port
    
    override fun toString(): String = "$deviceName @ $hostAddr:$port"
}

/**
 * UDP discovery beacon sender and listener.
 */
class Discovery(
    private val config: Config,
    private val onPeerFound: (Peer) -> Unit
) {
    @Volatile private var running = false
    @Volatile private var sendSocket: DatagramSocket? = null
    @Volatile private var listenSocket: DatagramSocket? = null

    fun start() {
        if (running) return
        running = true

        Thread(::announceLoop, "DiscoveryBeacon").apply { isDaemon = true }.start()
        Thread(::listenLoop, "DiscoveryListen").apply { isDaemon = true }.start()
    }

    fun stop() {
        running = false
        // Both sockets must be closed here. The listener used to be a local that
        // only closed once its blocking receive() returned, so a stop/start left
        // the UDP port held and the next session could never bind it - which is
        // why sharing sometimes needed toggling several times before peers showed.
        sendSocket?.close()
        sendSocket = null
        listenSocket?.close()
        listenSocket = null
    }

    private fun announceLoop() {
        while (running) {
            try {
                val socket = sendSocket ?: DatagramSocket().apply { broadcast = true }
                    .also { sendSocket = it }
                // Reseal every time. AES-GCM tolerates no nonce reuse under a
                // fixed key, and a beacon frozen at startup is also trivially
                // replayable by anyone who captured one packet.
                val beacon = buildBeacon()
                for (addr in broadcastAddresses()) {
                    try {
                        socket.send(DatagramPacket(beacon, beacon.size, addr, config.udpPort))
                    } catch (e: Exception) {
                        Log.d(TAG, "Announce to $addr failed: ${e.message}")
                    }
                }
                Thread.sleep(ANNOUNCE_INTERVAL_MILLIS)
            } catch (e: InterruptedException) {
                break
            } catch (e: Exception) {
                Log.w(TAG, "Announce error: ${e.message}")
                if (!running) break
                // A socket that errored may be bound to an interface that is
                // gone; drop it so the next pass opens a fresh one.
                sendSocket?.close()
                sendSocket = null
                try { Thread.sleep(1000) } catch (_: InterruptedException) { break }
            }
        }
    }

    /**
     * Limited broadcast alone is unreliable on Android: several Wi-Fi drivers
     * route 255.255.255.255 out of the wrong interface, or not at all. The
     * subnet-directed address of every up, non-loopback interface goes too.
     */
    private fun broadcastAddresses(): Set<InetAddress> {
        val out = linkedSetOf<InetAddress>(InetAddress.getByName("255.255.255.255"))
        try {
            for (nif in NetworkInterface.getNetworkInterfaces() ?: return out) {
                if (!nif.isUp || nif.isLoopback) continue
                for (ia in nif.interfaceAddresses) {
                    ia.broadcast?.let { out.add(it) }
                }
            }
        } catch (e: Exception) {
            Log.d(TAG, "Could not enumerate interfaces: ${e.message}")
        }
        return out
    }

    private fun listenLoop() {
        val buf = ByteArray(4096)

        while (running) {
            val socket = try {
                DatagramSocket(null).apply {
                    reuseAddress = true
                    broadcast = true
                    bind(InetSocketAddress(config.udpPort))
                }
            } catch (e: Exception) {
                // Retry rather than give up: the port may still be held for a
                // moment by a socket from the previous session.
                Log.w(TAG, "Listen bind failed, retrying: ${e.message}")
                try { Thread.sleep(1000) } catch (_: InterruptedException) { return }
                continue
            }
            listenSocket = socket
            if (!running) {
                socket.close()
                return
            }

            try {
                while (running) {
                    try {
                        val packet = DatagramPacket(buf, buf.size)
                        socket.receive(packet)

                        val data = packet.data.sliceArray(0 until packet.length)
                        // `continue`, not `return`: one address-less packet must not
                        // tear down discovery for the rest of the session.
                        val hostAddr = packet.address.hostAddress ?: continue
                        parsePeer(data, hostAddr)?.let { peer ->
                            onPeerFound(peer)
                        }
                    } catch (e: Exception) {
                        if (!running || socket.isClosed) break
                        Log.w(TAG, "Listen error: ${e.message}")
                    }
                }
            } finally {
                socket.close()
            }
        }
    }

    private fun buildBeacon(): ByteArray {
        // MWSD beacon: MAGIC (4 bytes) + Crypto.seal(key, compact JSON, aad=MAGIC)
        // JSON: {id, name, platform: 'android', port}
        val magicBytes = BEACON_MAGIC.toByteArray(Charsets.UTF_8)
        val key = Crypto.deriveKey(config.secret)

        // Built with Gson, not interpolation: the default device name comes from
        // Build.MODEL, and a quote or backslash in it would emit invalid JSON
        // that the desktop silently drops as unparseable.
        val obj = com.google.gson.JsonObject().apply {
            addProperty("id", config.deviceId)
            addProperty("name", config.deviceName)
            addProperty("platform", "android")
            addProperty("port", config.tcpPort)
        }
        val plaintext = com.google.gson.Gson().toJson(obj).toByteArray(Charsets.UTF_8)
        
        // Seal with AAD = MAGIC
        val sealed = Crypto.seal(key, plaintext, magicBytes)
        
        return magicBytes + sealed
    }
    
    private fun parsePeer(data: ByteArray, host: String): Peer? {
        try {
            if (data.size < 4 + Crypto.NONCE_LEN + Crypto.TAG_LEN) return null
            
            val magic = String(data.sliceArray(0..3), Charsets.UTF_8)
            if (magic != BEACON_MAGIC) return null
            
            // Extract sealed portion (after magic)
            val sealed = data.sliceArray(4 until data.size)
            
            // Decrypt with AAD = MAGIC
            val key = Crypto.deriveKey(config.secret)
            val plaintext = try {
                Crypto.openSealed(key, sealed, magic.toByteArray(Charsets.UTF_8))
            } catch (e: Exception) {
                Log.w(TAG, "Failed to decrypt beacon from $host: ${e.message}")
                return null  // Wrong secret
            }
            
            // Parse JSON: {id, name, platform, port}
            val jsonStr = String(plaintext, Charsets.UTF_8)
            val gson = com.google.gson.Gson()
            val jsonObj = try {
                gson.fromJson(jsonStr, com.google.gson.JsonObject::class.java)
            } catch (e: Exception) {
                Log.w(TAG, "Failed to parse beacon JSON: ${e.message}")
                return null
            }
            
            val deviceId = jsonObj.get("id")?.asString ?: return null
            val deviceName = jsonObj.get("name")?.asString ?: return null

            // Our own broadcast loops back to the listen socket. Without this the
            // phone discovers itself and tries to open a TCP session to its own
            // server; the desktop drops self-beacons the same way.
            if (deviceId == config.deviceId) return null
            val platform = jsonObj.get("platform")?.takeIf { it.isJsonPrimitive }?.asString.orEmpty()
            val role = jsonObj.get("role")?.takeIf { it.isJsonPrimitive }?.asString.orEmpty()
            val port = jsonObj.get("port")?.asInt ?: return null
            
            if (port <= 0 || port > 65535) return null
            if (deviceId.isEmpty() || deviceName.isEmpty()) return null
            
            // Calculate fingerprint for display
            val fingerprint = Crypto.fingerprint(config.secret)
            
            return Peer(deviceId, deviceName, host, port, fingerprint, platform = platform, role = role)
        } catch (e: Exception) {
            Log.w(TAG, "Error parsing beacon: ${e.message}")
            return null
        }
    }
}

/**
 * TCP connection to a peer with encryption, keepalive, and replay cache.
 */
class PeerConnection(
    val peer: Peer,
    private val config: Config,
    private val onMessageReceived: (Message) -> Unit,
    private val onClosed: (PeerConnection) -> Unit,
    private val screenProvider: () -> Pair<Int, Int>? = { null }
) {
    @Volatile private var socket: Socket? = null
    @Volatile private var running = false
    private val closed = AtomicBoolean(false)
    private val writeLock = Any()
    @Volatile var lastActivity = System.currentTimeMillis()
        private set

    suspend fun connect(): Boolean = withContext(Dispatchers.IO) {
        try {
            socket = Socket().apply {
                connect(InetSocketAddress(peer.hostAddr, peer.port), CONNECT_TIMEOUT_MILLIS.toInt())
                // No read timeout: the desktop treats our outbound socket as a
                // one-way stream and never writes to it, so a 60 s timeout tore
                // the link down every minute and left a gap where sends were
                // lost. Liveness comes from our keepalive writes instead.
                soTimeout = 0
                keepAlive = true
                tcpNoDelay = true
            }
            setTcpUserTimeout(socket!!, TCP_USER_TIMEOUT_MILLIS)
            running = true

            writeMessage(helloMessage(config, screenProvider()))

            // Start read loop
            Thread(::readLoop, "ReadLoop-${peer.deviceId}").apply { isDaemon = true }.start()
            true
        } catch (e: Exception) {
            Log.w(TAG, "Connect to $peer failed: ${e.message}")
            running = false
            try { socket?.close() } catch (_: Exception) {}
            socket = null
            false
        }
    }

    /**
     * Write one frame. Throws if the link is dead, after closing it, so callers
     * can tell a delivered clip from a dropped one and retry on a fresh socket.
     */
    fun writeMessage(msg: Message) {
        val socket = socket ?: throw IOException("not connected to $peer")
        try {
            val key = Crypto.deriveKey(config.secret)
            // Serialised: a keepalive and a file chunk written from different
            // coroutines would otherwise interleave and corrupt both frames.
            synchronized(writeLock) {
                Protocol.writeMessage(socket.getOutputStream(), msg, key)
            }
            lastActivity = System.currentTimeMillis()
        } catch (e: Exception) {
            Log.w(TAG, "Write to $peer failed: ${e.message}")
            close()
            throw e as? IOException ?: IOException(e.message, e)
        }
    }

    fun close() {
        running = false
        try { socket?.close() } catch (_: Exception) {}
        socket = null
        if (closed.compareAndSet(false, true)) onClosed(this)
    }

    fun isAlive(): Boolean = socket?.isConnected == true && running

    private fun readLoop() {
        val socket = socket ?: return
        val key = Crypto.deriveKey(config.secret)
        val maxBytes = config.maxPayloadBytes.coerceAtMost(Int.MAX_VALUE.toLong()).toInt()

        try {
            while (running) {
                val msg = Protocol.readMessage(socket.getInputStream(), key, maxBytes)
                lastActivity = System.currentTimeMillis()

                // Replay cache is handled per-peer in ShareEngine; just pass through
                when (msg.type) {
                    MSG_PONG -> {  // Response to keepalive
                    }
                    else -> onMessageReceived(msg)
                }
            }
        } catch (e: Exception) {
            if (running) {
                Log.w(TAG, "Read error from $peer: ${e.message}")
            }
        } finally {
            close()
        }
    }
}

/**
 * Helper functions for binary encoding.
 */
private fun byteOf(value: Int): Byte = (value and 0xFF).toByte()
private fun intToBytes(value: Int): ByteArray = byteArrayOf(
    (value shr 24).toByte(),
    (value shr 16).toByte(),
    (value shr 8).toByte(),
    value.toByte()
)
private fun bytesToInt(bytes: ByteArray): Int {
    if (bytes.size < 4) return 0
    return ((bytes[0].toInt() and 0xFF) shl 24) or
           ((bytes[1].toInt() and 0xFF) shl 16) or
           ((bytes[2].toInt() and 0xFF) shl 8) or
           (bytes[3].toInt() and 0xFF)
}
