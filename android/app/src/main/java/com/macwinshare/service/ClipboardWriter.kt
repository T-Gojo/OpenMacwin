package com.macwinshare.service

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.net.Uri
import android.util.Log
import androidx.core.content.FileProvider
import java.io.File

private const val WRITER_TAG = "ClipboardWriter"
private const val IMAGE_CACHE_DIR = "clip_images"
private const val IMAGE_CACHE_KEEP = 8

/**
 * Puts an inbound payload straight onto the Android clipboard.
 *
 * Writing is allowed from the background (the WRITE_CLIPBOARD app-op defaults to
 * allow), unlike reading, which API 29+ restricts to the focused app or the
 * active IME. That asymmetry is why receiving can be fully hands-off while
 * sending still needs one deliberate gesture from the user.
 */
class ClipboardWriter(private val context: Context) {

    private val clipboard: ClipboardManager? =
        context.getSystemService(ClipboardManager::class.java)

    fun writeText(text: String): Boolean {
        val cm = clipboard ?: return false
        return try {
            cm.setPrimaryClip(ClipData.newPlainText("MacWinShare", text))
            Log.d(WRITER_TAG, "clipboard set from inbound text (${text.length} chars)")
            true
        } catch (e: Exception) {
            Log.w(WRITER_TAG, "could not set text clip: ${e.message}")
            false
        }
    }

    /**
     * Write PNG bytes as an image clip.
     *
     * The clipboard cannot hold raw bytes, so the image is staged in cache and
     * shared by content URI. Pasting apps reach it through the FileProvider, to
     * which the clipboard grants read access for as long as the clip is current.
     */
    fun writeImage(png: ByteArray): Boolean {
        val cm = clipboard ?: return false
        return try {
            val uri = stageImage(png) ?: return false
            cm.setPrimaryClip(ClipData.newUri(context.contentResolver, "MacWinShare image", uri))
            Log.d(WRITER_TAG, "clipboard set from inbound image (${png.size} bytes) -> $uri")
            true
        } catch (e: Exception) {
            Log.w(WRITER_TAG, "could not set image clip: ${e.message}")
            false
        }
    }

    private fun stageImage(png: ByteArray): Uri? {
        val dir = File(context.cacheDir, IMAGE_CACHE_DIR).apply { mkdirs() }
        pruneOldImages(dir)

        // Name by content hash so the same image pasted twice reuses one file
        // instead of growing the cache without bound.
        val file = File(dir, "clip_${png.contentHashCode().toUInt()}.png")
        if (!file.exists() || file.length() != png.size.toLong()) {
            file.writeBytes(png)
        }

        return try {
            FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)
        } catch (e: IllegalArgumentException) {
            Log.e(WRITER_TAG, "FileProvider rejected ${file.path}: ${e.message}")
            null
        }
    }

    /** Keep the cache small; a stale clip URI is worthless once it is replaced. */
    private fun pruneOldImages(dir: File) {
        val files = dir.listFiles()?.sortedByDescending { it.lastModified() } ?: return
        files.drop(IMAGE_CACHE_KEEP).forEach { it.delete() }
    }
}
