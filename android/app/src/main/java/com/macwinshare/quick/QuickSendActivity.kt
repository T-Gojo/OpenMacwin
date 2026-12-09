package com.macwinshare.quick

import android.app.Activity
import android.content.ClipboardManager
import android.content.Context
import android.net.Uri
import android.os.Bundle
import android.util.Log
import android.widget.Toast
import com.macwinshare.engine.EngineState
import com.macwinshare.engine.ShareEngine
import com.macwinshare.engine.clipFingerprint
import com.macwinshare.service.SyncService

private const val QUICK_TAG = "QuickSend"

/**
 * Invisible, single-shot activity that ships the current clipboard to the peers.
 *
 * It exists purely to satisfy Android's clipboard rule: since API 29 only the
 * focused app (or the active IME) may read the clipboard, so a service or a tile
 * cannot do this on its own. Becoming a real - if transparent - foreground
 * activity for a fraction of a second is the sanctioned way to get that read.
 *
 * The read happens in [onWindowFocusChanged] rather than onResume: resume can
 * arrive before the window actually holds focus, and reading a moment too early
 * returns null on exactly the versions this works around.
 */
class QuickSendActivity : Activity() {

    private var handled = false
    private val auto by lazy { intent.getBooleanExtra(EXTRA_AUTO, false) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (auto) overridePendingTransition(0, 0)
        // No setContentView: the theme is translucent and there is nothing to show.
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (!hasFocus || handled) return
        handled = true
        try {
            sendClipboard()
        } finally {
            finish()
            if (auto) overridePendingTransition(0, 0)
        }
    }

    private fun sendClipboard() {
        val engine = ShareEngine.getInstance(this)

        // Not running is no longer a dead end: we are a foreground activity, so
        // we may start the service, and the engine waits for the link to come
        // up before sending instead of refusing.
        if (engine.engineState.value != EngineState.RUNNING) {
            SyncService.start(this)
        }

        val clip = getSystemService(ClipboardManager::class.java)?.primaryClip
        if (clip == null || clip.itemCount == 0) {
            // Null here usually means the read was refused, not that the
            // clipboard is empty - worth distinguishing for the user.
            if (!auto) toast("Clipboard is empty or unreadable")
            return
        }

        val item = clip.getItemAt(0)
        val uri: Uri? = item.uri
        val text = item.text?.toString()

        when {
            // Our own FileProvider URI is an image that just came from the
            // computer; sending it back would only echo.
            uri != null && uri.authority == "$packageName.fileprovider" -> return
            uri != null -> sendUri(engine, uri)
            !text.isNullOrEmpty() -> {
                if (auto && clipFingerprint(text) == engine.lastSyncedClip) return
                engine.sendText(text, reporter("Sent text to your computer"))
            }
            else -> if (!auto) toast("Nothing sendable on the clipboard")
        }
    }

    /**
     * The send completes after this activity has finished, so report through
     * the application context. In automatic mode success stays silent - a toast
     * on every copy would be noise - but a failure is still worth a word.
     */
    private fun reporter(success: String): (Int) -> Unit {
        val app = applicationContext
        val quiet = auto
        return { delivered ->
            val message = when {
                delivered > 0 && quiet -> null
                delivered > 0 -> success
                delivered < 0 -> "Too big to send on copy (over 25 MB) - use Share instead"
                else -> "Couldn't reach your computer - is it on the same Wi-Fi?"
            }
            if (message != null) {
                android.os.Handler(android.os.Looper.getMainLooper()).post {
                    Toast.makeText(app, message, Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    /**
     * A copied photo or file. The engine does the slow part (decoding a camera
     * photo, copying a file) in the background, so this window can close at
     * once; the clipboard's read grant on [uri] outlives it.
     */
    private fun sendUri(engine: ShareEngine, uri: Uri) {
        val mime = contentResolver.getType(uri)
        val image = mime?.startsWith("image/") == true
        engine.sendClipUri(
            contentResolver,
            uri,
            mime,
            reporter(if (image) "Sent image to your computer" else "Sent file to your computer"),
        )
        if (!auto && !image) toast("Sending file to your computer")
    }

    private fun toast(message: String) {
        Log.d(QUICK_TAG, message)
        Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
    }

    companion object {
        /** Set by [ClipboardWatcher]: a copy just happened, send it without fuss. */
        const val EXTRA_AUTO = "com.macwinshare.extra.AUTO"

        fun intent(context: Context) = android.content.Intent(context, QuickSendActivity::class.java)
    }
}
