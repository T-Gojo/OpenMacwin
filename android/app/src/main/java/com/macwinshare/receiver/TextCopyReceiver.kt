package com.macwinshare.receiver

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.ClipboardManager
import android.content.ClipData
import android.util.Log

/**
 * Handles explicit copy action from incoming text notification.
 */
class TextCopyReceiver : BroadcastReceiver() {
    
    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action
        
        if (action == ACTION_COPY_TEXT) {
            val text = intent.getStringExtra(EXTRA_TEXT) ?: return
            
            try {
                val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                val clip = ClipData.newPlainText("clipboard", text)
                clipboard.setPrimaryClip(clip)
                
                Log.d("TextCopyReceiver", "Text copied to clipboard")
            } catch (e: Exception) {
                Log.e("TextCopyReceiver", "Failed to copy to clipboard: ${e.message}")
            }
        }
    }
    
    companion object {
        const val ACTION_COPY_TEXT = "com.macwinshare.COPY_TEXT"
        const val EXTRA_TEXT = "text"
    }
}
