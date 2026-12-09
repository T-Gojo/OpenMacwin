package com.macwinshare.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.macwinshare.MainActivity
import com.macwinshare.engine.EngineState
import com.macwinshare.engine.ShareEngine
import com.macwinshare.quick.QuickSendActivity
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch

const val NOTIFICATION_CHANNEL_ID = "macwinshare_sync"
const val NOTIFICATION_ID = 1001
const val TAG = "SyncService"
const val ACTION_START = "com.macwinshare.SYNC_START"
const val ACTION_STOP = "com.macwinshare.SYNC_STOP"
const val ACTION_RELOAD = "com.macwinshare.SYNC_RELOAD"

class SyncService : Service() {

    private val scope = CoroutineScope(Dispatchers.Default + SupervisorJob())
    private var foreground = false
    private lateinit var engine: ShareEngine
    private lateinit var notifier: IncomingNotifier
    private lateinit var clipboard: ClipboardWriter
    private var multicastLock: WifiManager.MulticastLock? = null
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    private var clipboardWatcher: ClipboardWatcher? = null

    override fun onCreate() {
        super.onCreate()
        Log.d(TAG, "Service created")
        createNotificationChannel()
        notifier = IncomingNotifier(this)
        notifier.createChannel()
        clipboard = ClipboardWriter(this)
        engine = ShareEngine.getInstance(this)
        // The engine has nowhere to deliver inbound payloads on its own. The
        // service is the right owner: it outlives every activity, so a peer can
        // send while the app is nowhere on screen.
        //
        // Text and images land on the clipboard immediately - no tap, no app on
        // screen - because clipboard *writes* are permitted from the background.
        // The notification is a receipt, and the fallback if the write is
        // refused by an OEM policy. Files still need consent: they leave the
        // sandbox for shared storage, which is the user's call.
        engine.onTextReceived = { text ->
            val wrote = clipboard.writeText(text)
            notifier.notifyText(text, autoCopied = wrote)
        }
        engine.onImageReceived = { png ->
            val wrote = clipboard.writeImage(png)
            notifier.notifyImage(png.size, autoCopied = wrote)
        }
        engine.onFilesReceived = { files -> notifier.notifyFiles(files) }
        observeStatus()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // A null intent is a START_STICKY restart after the process was killed:
        // the user never turned sharing off, so carry on.
        val action = intent?.action ?: ACTION_START

        if (action == ACTION_STOP) {
            SharingPrefs.setEnabled(this, false)
            Log.d(TAG, "Service stopping engine")
            shutdown()
            engine.stopAsync()
            stopSelf()
            return START_NOT_STICKY
        }

        // Every path that keeps the service alive must call startForeground
        // promptly, or Android kills the app for a late foreground start.
        if (!enterForeground()) {
            stopSelf()
            return START_NOT_STICKY
        }
        SharingPrefs.setEnabled(this, true)
        acquireNetworkHooks()
        // Re-armed on every start, not just the first: on Android 13+ the log
        // stream it relies on can only be granted while the app is on screen,
        // so a boot-time attempt fails and the next app open has to retry.
        (clipboardWatcher ?: ClipboardWatcher(this).also { clipboardWatcher = it }).ensureRunning()

        scope.launch {
            try {
                if (action == ACTION_RELOAD) {
                    engine.reloadConfig(restart = true)
                } else {
                    // Idempotent: a no-op when already running. The old service
                    // kept its own "running" flag, which stayed true after the
                    // engine failed or was stopped elsewhere, so later Start
                    // taps were silently ignored.
                    engine.start()
                    engine.requestReconnect()
                }
            } catch (e: Exception) {
                Log.e(TAG, "Failed to start engine: ${e.message}", e)
            }
        }
        return START_STICKY
    }

    override fun onDestroy() {
        Log.d(TAG, "Service destroyed")
        shutdown()
        engine.onTextReceived = null
        engine.onImageReceived = null
        engine.onFilesReceived = null
        // stopAsync runs on the engine's own scope; launching it on ours and
        // then cancelling ours immediately used to drop the stop on the floor,
        // leaving sockets bound with no service behind them.
        engine.stopAsync()
        scope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun enterForeground(): Boolean {
        if (foreground) return true
        return try {
            val notification = buildNotification(EngineState.STARTING, 0)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE,
                )
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
            foreground = true
            true
        } catch (e: Exception) {
            // ForegroundServiceStartNotAllowedException on 12+ when started from
            // a context the system no longer allows; next app open retries.
            Log.w(TAG, "Could not enter foreground: ${e.message}")
            false
        }
    }

    private fun shutdown() {
        clipboardWatcher?.stop()
        clipboardWatcher = null
        releaseNetworkHooks()
        if (foreground) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            foreground = false
        }
    }

    /**
     * Two things the engine needs from the OS that only a long-lived component
     * should hold:
     *
     * - A multicast lock. With the screen off most Wi-Fi chips filter broadcast
     *   frames to save power, so the phone stops hearing the computer's beacons
     *   and the computer stops hearing the phone's.
     * - Network callbacks. The manifest CONNECTIVITY_CHANGE receiver this
     *   replaces has not been delivered to apps since Android 7. One watches
     *   Wi-Fi/Ethernet for the LAN links; the other watches the default
     *   network changes so LAN links reconnect cleanly when Wi-Fi switches.
     */
    private fun acquireNetworkHooks() {
        if (multicastLock == null) {
            try {
                val wifi = applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
                multicastLock = wifi?.createMulticastLock("macwinshare-discovery")?.apply {
                    setReferenceCounted(false)
                    acquire()
                }
            } catch (e: Exception) {
                Log.w(TAG, "Multicast lock unavailable: ${e.message}")
            }
        }

        if (networkCallback == null) {
            val cm = getSystemService(ConnectivityManager::class.java) ?: return
            val callback = object : ConnectivityManager.NetworkCallback() {
                // The callback fires once on registration for the current
                // network; only a genuinely different network warrants
                // tearing the links down.
                private var current: Network? = null
                private var seenOne = false

                override fun onAvailable(network: Network) {
                    if (network == current) {
                        engine.requestReconnect()
                        return
                    }
                    val hadOne = seenOne
                    current = network
                    seenOne = true
                    // Any arrival after the first is a change, including the
                    // same Wi-Fi coming back after a drop. That case used to
                    // count as "first" (current had been cleared on loss) and
                    // only nudged the manager, leaving dead sockets in place
                    // and discovery on the old interface.
                    if (hadOne) engine.onNetworkChanged() else engine.requestReconnect()
                }

                override fun onLost(network: Network) {
                    if (network == current) {
                        current = null
                        engine.onLanLost()
                    }
                }
            }
            try {
                val request = NetworkRequest.Builder()
                    .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                    .addTransportType(NetworkCapabilities.TRANSPORT_ETHERNET)
                    // A LAN with no internet (travel router, hotspot without
                    // data) is still a LAN.
                    .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    .build()
                cm.registerNetworkCallback(request, callback)
                networkCallback = callback
            } catch (e: Exception) {
                Log.w(TAG, "Could not watch network changes: ${e.message}")
            }
        }
    }

    private fun releaseNetworkHooks() {
        try { multicastLock?.takeIf { it.isHeld }?.release() } catch (_: Exception) {}
        multicastLock = null
        networkCallback?.let { cb ->
            try { getSystemService(ConnectivityManager::class.java)?.unregisterNetworkCallback(cb) } catch (_: Exception) {}
        }
        networkCallback = null
    }

    /** Keep the ongoing notification honest about whether sending will work. */
    private fun observeStatus() {
        scope.launch {
            combine(engine.engineState, engine.linkedComputerCount) { state, peers -> state to peers }
                .distinctUntilChanged()
                .collect { (state, peers) ->
                    if (!foreground) return@collect
                    val manager = getSystemService(NotificationManager::class.java) ?: return@collect
                    manager.notify(NOTIFICATION_ID, buildNotification(state, peers))
                }
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                NOTIFICATION_CHANNEL_ID,
                "OpenMacwin Sync",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Clipboard and file synchronization"
                setShowBadge(false)
            }

            val manager = getSystemService(NotificationManager::class.java)
            manager?.createNotificationChannel(channel)
        }
    }

    private fun buildNotification(state: EngineState, peers: Int): Notification {
        val intent = Intent(this, MainActivity::class.java)
        val pendingIntent = PendingIntent.getActivity(
            this,
            0,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        // One tap from the shade, no Quick Settings tile setup needed.
        val sendPending = PendingIntent.getActivity(
            this,
            1,
            QuickSendActivity.intent(this).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val status = when {
            state == EngineState.RUNNING && peers == 1 -> "Connected to 1 computer"
            state == EngineState.RUNNING && peers > 1 -> "Connected to $peers computers"
            state == EngineState.RUNNING -> "Looking for your computer…"
            state == EngineState.ERROR -> "Could not start - open the app to retry"
            else -> "Starting…"
        }

        return NotificationCompat.Builder(this, NOTIFICATION_CHANNEL_ID)
            .setContentTitle("MacWinShare")
            .setContentText(status)
            .setSmallIcon(com.macwinshare.R.drawable.ic_notification)
            .setContentIntent(pendingIntent)
            .addAction(0, "Send clipboard", sendPending)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }

    companion object {
        /** Start (or keep) sharing. Safe to call from any foreground context. */
        fun start(context: Context, action: String = ACTION_START) {
            ContextCompat.startForegroundService(
                context,
                Intent(context, SyncService::class.java).setAction(action),
            )
        }
    }
}

/**
 * Whether the user wants sharing on. Kept apart from the encrypted config: it
 * is not secret, and the boot receiver should not pay for a Keystore unwrap
 * just to learn whether to start.
 */
object SharingPrefs {
    private const val FILE = "sharing_state"
    private const val KEY_ENABLED = "enabled"
    private const val KEY_BATTERY_ASKED = "battery_asked"

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    // On by default: a freshly installed app that waits for a Start tap is the
    // "open it and turn it on several times" experience this replaces.
    fun isEnabled(context: Context) = prefs(context).getBoolean(KEY_ENABLED, true)
    fun setEnabled(context: Context, enabled: Boolean) =
        prefs(context).edit().putBoolean(KEY_ENABLED, enabled).apply()

    fun batteryPromptShown(context: Context) = prefs(context).getBoolean(KEY_BATTERY_ASKED, false)
    fun markBatteryPromptShown(context: Context) =
        prefs(context).edit().putBoolean(KEY_BATTERY_ASKED, true).apply()
}
