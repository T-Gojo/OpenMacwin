package com.macwinshare.receiver

import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import java.io.File

/**
 * Handles file approval/cancellation actions from incoming files notification.
 * Uses goAsync for safe async processing without blocking broadcast.
 */
class FileApprovalReceiver : BroadcastReceiver() {
    
    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action
        val filePaths = intent.getStringArrayExtra(EXTRA_FILE_PATHS) ?: return
        
        val pendingDir = File(context.filesDir, "incoming_files")
        
        // Validate all paths are descendants of app pending directory
        if (!filePaths.all { File(it).canonicalPath.startsWith(pendingDir.canonicalPath) }) {
            Log.w("FileApprovalReceiver", "Path validation failed; ignoring request")
            return
        }
        
        // Use goAsync for safe async execution
        val result = goAsync()
        val appContext = context  // Capture for use in finally
        
        when (action) {
            ACTION_APPROVE_FILES -> {
                CoroutineScope(Dispatchers.IO).launch {
                    try {
                        approveFiles(appContext, filePaths)
                    } finally {
                        result.finish()
                    }
                }
            }
            ACTION_CANCEL_FILES -> {
                CoroutineScope(Dispatchers.IO).launch {
                    try {
                        cancelFiles(appContext, filePaths)
                    } finally {
                        result.finish()
                    }
                }
            }
            else -> result.finish()
        }
    }
    
    /**
     * Approve files: publish to MediaStore Downloads, delete source only after success.
     */
    private suspend fun approveFiles(context: Context, filePaths: Array<String>) {
        try {
            for (filePath in filePaths) {
                val file = File(filePath)
                if (!file.exists()) continue
                
                var publishedSuccessfully = false
                
                // Insert into MediaStore Downloads
                val values = android.content.ContentValues().apply {
                    put(MediaStore.Downloads.DISPLAY_NAME, file.name)
                    put(MediaStore.Downloads.MIME_TYPE, getMimeType(file.name))
                    put(MediaStore.Downloads.RELATIVE_PATH, "Download/MacWinShare")
                    // Mark as pending if available (Android 10+)
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        put(MediaStore.Downloads.IS_PENDING, 1)
                    }
                }
                
                try {
                    val resolver = context.contentResolver
                    val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                    
                    if (uri != null) {
                        try {
                            resolver.openOutputStream(uri)?.use { output ->
                                file.inputStream().use { input ->
                                    input.copyTo(output)
                                }
                            }
                            
                            // Mark as no longer pending
                            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                                val updateValues = android.content.ContentValues().apply {
                                    put(MediaStore.Downloads.IS_PENDING, 0)
                                }
                                resolver.update(uri, updateValues, null, null)
                            }
                            
                            publishedSuccessfully = true
                            Log.d("FileApprovalReceiver", "Published to Downloads: ${file.name}")
                        } catch (e: Exception) {
                            Log.w("FileApprovalReceiver", "Failed to write to MediaStore: ${e.message}")
                            // Delete incomplete entry
                            resolver.delete(uri, null, null)
                        }
                    }
                } catch (e: Exception) {
                    Log.w("FileApprovalReceiver", "Failed to insert into MediaStore: ${e.message}")
                }
                
                // Delete source only after successful publish
                if (publishedSuccessfully) {
                    try {
                        file.delete()
                        Log.d("FileApprovalReceiver", "Deleted source file: ${file.name}")
                    } catch (e: Exception) {
                        Log.w("FileApprovalReceiver", "Failed to delete source: ${e.message}")
                    }
                }
            }
        } catch (e: Exception) {
            Log.e("FileApprovalReceiver", "Error approving files: ${e.message}")
        } finally {
            // Cancel notifications
            val notificationManager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            notificationManager?.cancel(NOTIFICATION_TAG, NOTIFICATION_ID)
        }
    }
    
    /**
     * Cancel files: delete pending temp files and cancel notifications.
     */
    private suspend fun cancelFiles(context: Context, filePaths: Array<String>) {
        try {
            for (filePath in filePaths) {
                val file = File(filePath)
                if (file.exists()) {
                    file.delete()
                    Log.d("FileApprovalReceiver", "Deleted pending file: ${file.name}")
                }
            }
        } catch (e: Exception) {
            Log.e("FileApprovalReceiver", "Error cancelling files: ${e.message}")
        } finally {
            // Cancel notifications
            val notificationManager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            notificationManager?.cancel(NOTIFICATION_TAG, NOTIFICATION_ID)
        }
    }
    
    /**
     * Guess MIME type from filename.
     */
    private fun getMimeType(filename: String): String {
        val ext = filename.substringAfterLast('.', "").lowercase()
        return when (ext) {
            "pdf" -> "application/pdf"
            "doc", "docx" -> "application/msword"
            "xls", "xlsx" -> "application/vnd.ms-excel"
            "txt" -> "text/plain"
            "jpg", "jpeg" -> "image/jpeg"
            "png" -> "image/png"
            "gif" -> "image/gif"
            "zip" -> "application/zip"
            else -> "application/octet-stream"
        }
    }
    
    companion object {
        const val ACTION_APPROVE_FILES = "com.macwinshare.APPROVE_FILES"
        const val ACTION_CANCEL_FILES = "com.macwinshare.CANCEL_FILES"
        const val EXTRA_FILE_PATHS = "file_paths"
        const val NOTIFICATION_TAG = "file_approval"
        const val NOTIFICATION_ID = 2001
    }
}
