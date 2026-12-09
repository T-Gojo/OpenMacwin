package com.macwinshare.service

import android.Manifest
import android.app.ActivityManager
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import com.macwinshare.engine.ShareEngine
import com.macwinshare.engine.clipFingerprint
import com.macwinshare.quick.QuickSendActivity
import java.io.BufferedReader
import java.io.InputStreamReader

private const val WATCH_TAG = "ClipboardWatcher"
private const val DEBOUNCE_MS = 750L
// How long an unverified stream gets before an app open replaces it, so the
// resume that follows answering the log-access prompt doesn't re-prompt.
private const val RETRY_AFTER_MS = 8_000L
private const val VERIFY_DELAY_MS = 2_000L

/**
 * Sends the phone's clipboard to the computer as soon as something is copied.
 *
 * Android 9 and older: a clip-changed listener can read the clipboard from the
 * background, so this is a plain listener.
 *
 * Android 10+: background reads are forbidden, and the listener is not even
 * called for a background app. What the system does instead is log
 *   "ClipboardService: Denying clipboard access to <package>, ..."
 * every time it withholds a change from a registered listener. With READ_LOGS
 * (granted once over adb, never by a dialog) that line is the copy event; the
 * watcher then briefly brings up [QuickSendActivity], which is allowed to read
 * because it holds focus. Launching that from the background needs "Display
 * over other apps". This is the same mechanism KDE Connect uses; there is no
 * sanctioned API that does better.
 *
 * Android 17 no longer logs the line for us, but still does for every other
 * app with a listener, all at once; [CopyBurst] reads a copy out of that, so
 * no accessibility service is needed there either.
 *
 * Without both grants this stays a no-op and the notification button / tile
 * remain the way to send.
 */
class ClipboardWatcher(private val context: Context) {

    private val clipboard = context.getSystemService(ClipboardManager::class.java)
    private val engine = ShareEngine.getInstance(context)
    private var listener: ClipboardManager.OnPrimaryClipChangedListener? = null
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var logcat: Process? = null
    @Volatile private var logThread: Thread? = null
    // Set once the current stream shows a line only system_server could have
    // logged. On Android 13+ a stream whose access was refused does not end: it
    // stays open showing only our own lines, so "alive" proves nothing.
    @Volatile private var streamVerified = false
    @Volatile private var streamStartedAt = 0L

    fun ensureRunning() {
        if (listener == null) {
            val l = ClipboardManager.OnPrimaryClipChangedListener { onClipChanged() }
            clipboard?.addPrimaryClipChangedListener(l)
            listener = l
        }
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q || !canAutoSend(context)) return
        if (logThread?.isAlive != true) {
            startLogWatch()
        } else if (!streamVerified) {
            // Started from the background (boot, sticky restart), access was
            // refused without a prompt. Now that the app may be on screen, a
            // fresh stream gets the prompt - but give the current one a moment
            // to verify first, in case this start is the resume after "Allow".
            main.postDelayed(::retryUnverified, VERIFY_DELAY_MS)
        }
    }

    fun stop() {
        main.removeCallbacksAndMessages(null)
        listener?.let { clipboard?.removePrimaryClipChangedListener(it) }
        listener = null
        stopLogWatch()
    }

    private fun startLogWatch() {
        streamVerified = false
        streamStartedAt = SystemClock.elapsedRealtime()
        logThread = Thread(::watchLog, "ClipboardLogWatch").apply { isDaemon = true; start() }
    }

    private fun stopLogWatch() {
        logcat?.destroy()
        logcat = null
        logThread?.interrupt()
        logThread = null
    }

    private fun retryUnverified() {
        if (listener == null || streamVerified || !inForeground()) return
        if (SystemClock.elapsedRealtime() - streamStartedAt < RETRY_AFTER_MS) return
        Log.d(WATCH_TAG, "log stream never saw system lines; restarting it while on screen")
        stopLogWatch()
        startLogWatch()
    }

    private fun inForeground(): Boolean {
        val info = ActivityManager.RunningAppProcessInfo()
        ActivityManager.getMyMemoryState(info)
        return info.importance <= ActivityManager.RunningAppProcessInfo.IMPORTANCE_FOREGROUND
    }

    /**
     * Below Android 10 this is the whole mechanism. On 10+ it only fires while
     * one of our own windows has focus, where reading is allowed anyway.
     */
    private fun onClipChanged() {
        val text = try {
            clipboard?.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)
                ?.coerceToText(context)?.toString()
        } catch (e: Exception) {
            null
        }
        if (text.isNullOrEmpty()) return
        if (clipFingerprint(text) == engine.lastSyncedClip) return  // came from the computer
        Log.d(WATCH_TAG, "clipboard changed; sending ${text.length} chars")
        engine.sendText(text)
    }

    private fun watchLog() {
        val pkg = context.packageName
        val me = Thread.currentThread()
        var proc: Process? = null
        try {
            // -T 1 starts at the tail; anything older than our start is history.
            // ActivityTaskManager is only there as proof of access: it logs from
            // system_server on every app launch, and -T 1 replays its last line
            // at once, so a stream that can see it can see the denials too.
            proc = ProcessBuilder(
                "logcat", "-v", "brief", "-T", "1",
                "ClipboardService:E", "ActivityTaskManager:I", "*:S",
            )
                .redirectErrorStream(true)
                .start()
            logcat = proc
            val startedAt = SystemClock.elapsedRealtime()
            val burst = CopyBurst(pkg)
            BufferedReader(InputStreamReader(proc.inputStream)).use { reader ->
                while (!me.isInterrupted) {
                    val line = reader.readLine() ?: break
                    if (!streamVerified && logThread === me &&
                        (line.contains("/ClipboardService") || line.contains("/ActivityTaskManager"))
                    ) {
                        streamVerified = true
                        Log.d(WATCH_TAG, "clipboard log watch has system log access")
                    }
                    val now = SystemClock.elapsedRealtime()
                    if (now - startedAt < 500) continue
                    if (!burst.feed(line, now)) continue
                    requestAutoSend(context)
                }
            }
        } catch (e: Exception) {
            Log.w(WATCH_TAG, "log watch ended: ${e.message}")
        } finally {
            // Only clear the shared handle if a restart hasn't replaced it.
            proc?.destroy()
            if (logcat === proc) logcat = null
        }
        // Ending is rare (logcat killed); a refused Android 13+ prompt instead
        // leaves the stream open but unverified. Either way the next service
        // start with the app on screen tries again.
        Log.d(WATCH_TAG, "clipboard log watch stopped")
    }

    companion object {
        @Volatile private var lastTrigger = 0L

        /**
         * A copy just happened somewhere on the phone: briefly bring up
         * [QuickSendActivity], which may read the clipboard because it holds
         * focus. Shared by the log watch and [CopyDetectorService].
         */
        fun requestAutoSend(context: Context) {
            val engine = ShareEngine.getInstance(context)
            val now = SystemClock.elapsedRealtime()
            // Our own write of a clip that just arrived from the computer.
            if (now - engine.lastInboundAt < 2000) return
            // One copy can raise several signals (log lines, overlay events).
            if (now - lastTrigger < DEBOUNCE_MS) return
            lastTrigger = now
            try {
                context.startActivity(
                    QuickSendActivity.intent(context)
                        .putExtra(QuickSendActivity.EXTRA_AUTO, true)
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NO_ANIMATION),
                )
            } catch (e: Exception) {
                Log.w(WATCH_TAG, "could not open the clipboard reader: ${e.message}")
            }
        }

        fun hasLogAccess(context: Context) =
            context.checkSelfPermission(Manifest.permission.READ_LOGS) == PackageManager.PERMISSION_GRANTED

        fun hasOverlay(context: Context) = Settings.canDrawOverlays(context)

        /** Both grants present, or an Android version that needs neither. */
        fun canAutoSend(context: Context) =
            Build.VERSION.SDK_INT < Build.VERSION_CODES.Q || (hasLogAccess(context) && hasOverlay(context))
    }
}
