package com.macwinshare.service

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import androidx.core.app.NotificationCompat
import com.macwinshare.R
import com.macwinshare.receiver.FileApprovalReceiver
import com.macwinshare.receiver.TextCopyReceiver
import java.io.File

const val INCOMING_CHANNEL_ID = "macwinshare_incoming"
private const val NOTIFIER_TAG = "IncomingNotifier"

/**
 * Surfaces content that arrived from a desktop peer.
 *
 * Android will not let a background app read the clipboard (API 29+ restricts
 * reads to the focused app or the active IME), and writing without the user
 * asking for it would be just as rude in reverse. So an inbound payload becomes
 * a notification with an explicit action: the user taps "Copy" and
 * [TextCopyReceiver] does the clipboard write, or taps "Save" and
 * [FileApprovalReceiver] publishes into Downloads.
 */
class IncomingNotifier(private val context: Context) {

    private val manager: NotificationManager? =
        context.getSystemService(NotificationManager::class.java)

    fun createChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val channel = NotificationChannel(
            INCOMING_CHANNEL_ID,
            "Incoming content",
            NotificationManager.IMPORTANCE_DEFAULT,
        ).apply {
            description = "Text and files received from a paired computer"
        }
        manager?.createNotificationChannel(channel)
    }

    /**
     * Post an inbound text payload with a Copy action.
     *
     * The full text rides on the action intent rather than being stashed in the
     * engine, so tapping Copy still works after the process is restarted.
     */
    fun notifyText(text: String, autoCopied: Boolean = false) {
        if (text.isEmpty()) return

        val copyIntent = Intent(context, TextCopyReceiver::class.java).apply {
            action = TextCopyReceiver.ACTION_COPY_TEXT
            putExtra(TextCopyReceiver.EXTRA_TEXT, text)
        }
        // A distinct request code per payload keeps a new notification from
        // reusing the previous payload's extras.
        val requestCode = text.hashCode()
        val copyPending = PendingIntent.getBroadcast(
            context,
            requestCode,
            copyIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val preview = text.lineSequence().firstOrNull { it.isNotBlank() } ?: text
        val notification = NotificationCompat.Builder(context, INCOMING_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(if (autoCopied) "Copied to clipboard" else "Text received")
            .setContentText(preview.take(120))
            .setStyle(NotificationCompat.BigTextStyle().bigText(text.take(2000)))
            .setContentIntent(copyPending)
            .setAutoCancel(true)
            // Already on the clipboard: keep the action as a re-copy for when
            // something else has overwritten the clip since.
            .addAction(0, if (autoCopied) "Copy again" else "Copy", copyPending)
            .build()

        manager?.notify(TEXT_NOTIFICATION_TAG, TEXT_NOTIFICATION_ID, notification)
        Log.d(NOTIFIER_TAG, "posted inbound text notification (${text.length} chars)")
    }

    /**
     * Receipt for an image that has already been placed on the clipboard.
     *
     * There is no Copy action: re-staging the bytes would mean holding the whole
     * image in a PendingIntent extra, and the clip is already set.
     */
    fun notifyImage(byteCount: Int, autoCopied: Boolean) {
        val notification = NotificationCompat.Builder(context, INCOMING_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(if (autoCopied) "Image copied to clipboard" else "Image received")
            .setContentText(
                if (autoCopied) "Paste it anywhere (${byteCount / 1024} KB)"
                else "Could not reach the clipboard (${byteCount / 1024} KB)"
            )
            .setAutoCancel(true)
            .build()

        manager?.notify(IMAGE_NOTIFICATION_TAG, IMAGE_NOTIFICATION_ID, notification)
        Log.d(NOTIFIER_TAG, "posted inbound image notification ($byteCount bytes)")
    }

    /**
     * Post an inbound file set with Save and Discard actions.
     *
     * Files are already unpacked into the app's private `incoming_files` dir;
     * nothing reaches shared storage until the user approves.
     */
    fun notifyFiles(files: List<File>) {
        if (files.isEmpty()) return

        val paths = files.map { it.absolutePath }.toTypedArray()

        fun broadcast(action: String, requestCode: Int): PendingIntent {
            val intent = Intent(context, FileApprovalReceiver::class.java).apply {
                this.action = action
                putExtra(FileApprovalReceiver.EXTRA_FILE_PATHS, paths)
            }
            return PendingIntent.getBroadcast(
                context,
                requestCode,
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
        }

        val stamp = paths.contentHashCode()
        val approve = broadcast(FileApprovalReceiver.ACTION_APPROVE_FILES, stamp)
        val cancel = broadcast(FileApprovalReceiver.ACTION_CANCEL_FILES, stamp + 1)

        val summary = if (files.size == 1) {
            files.first().name
        } else {
            "${files.size} files: " + files.take(3).joinToString(", ") { it.name }
        }

        val notification = NotificationCompat.Builder(context, INCOMING_CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(if (files.size == 1) "File received" else "${files.size} files received")
            .setContentText(summary.take(120))
            .setStyle(NotificationCompat.BigTextStyle().bigText(summary))
            .setAutoCancel(false)
            .addAction(0, "Save to Downloads", approve)
            .addAction(0, "Discard", cancel)
            .build()

        // FileApprovalReceiver dismisses this exact tag/id once it is done.
        manager?.notify(
            FileApprovalReceiver.NOTIFICATION_TAG,
            FileApprovalReceiver.NOTIFICATION_ID,
            notification,
        )
        Log.d(NOTIFIER_TAG, "posted inbound file notification (${files.size} files)")
    }

    companion object {
        const val TEXT_NOTIFICATION_TAG = "incoming_text"
        const val TEXT_NOTIFICATION_ID = 2002
        const val IMAGE_NOTIFICATION_TAG = "incoming_image"
        const val IMAGE_NOTIFICATION_ID = 2003
    }
}
