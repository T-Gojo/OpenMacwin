package com.macwinshare.engine

import android.content.ContentResolver
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import android.util.Log
import java.io.ByteArrayOutputStream

private const val IMG_TAG = "ClipImage"

/**
 * Turns an image the user copied (a gallery photo, a screenshot) into the PNG
 * the desktops expect for an image clip, small enough to send.
 *
 * Phone photos are big: a 50 MP shot is a 200 MB bitmap and a PNG far past
 * memory limit. So the decode is bounded to [MAX_PIXELS] up front, and
 * the PNG is shrunk step by step until it fits. A PNG that already fits is
 * sent as it is.
 */
object ClipImage {
    /** Decoded size cap: 16 MP is 64 MB as ARGB, safe on any phone we run on. */
    const val MAX_PIXELS = 16_000_000L
    /** Each retry keeps this share of the side length (about 56% of the pixels). */
    const val SHRINK = 0.75
    const val MIN_SIDE = 320

    /** Width and height after fitting [w] x [h] under [maxPixels], keeping the aspect. */
    fun fitPixels(w: Int, h: Int, maxPixels: Long = MAX_PIXELS): Pair<Int, Int> {
        val px = w.toLong() * h
        if (px <= maxPixels) return w to h
        val scale = Math.sqrt(maxPixels.toDouble() / px)
        return maxOf(1, (w * scale).toInt()) to maxOf(1, (h * scale).toInt())
    }

    fun pngFitting(resolver: ContentResolver, uri: Uri, mime: String?, maxBytes: Long): ByteArray? {
        try {
            if (mime == "image/png") {
                val size = sizeOf(resolver, uri)
                if (size in 1..maxBytes) {
                    resolver.openInputStream(uri)?.use { return it.readBytes() }
                }
            }
            var bitmap = decode(resolver, uri) ?: return null
            while (true) {
                val png = ByteArrayOutputStream().use { out ->
                    if (!bitmap.compress(Bitmap.CompressFormat.PNG, 100, out)) {
                        bitmap.recycle(); return null
                    }
                    out.toByteArray()
                }
                if (png.size <= maxBytes) {
                    bitmap.recycle()
                    return png
                }
                val w = (bitmap.width * SHRINK).toInt()
                val h = (bitmap.height * SHRINK).toInt()
                if (minOf(w, h) < MIN_SIDE) {
                    bitmap.recycle()
                    Log.w(IMG_TAG, "image still ${png.size} bytes at ${bitmap.width}x${bitmap.height}")
                    return null
                }
                Log.d(IMG_TAG, "PNG ${png.size} bytes over $maxBytes; shrinking to ${w}x$h")
                val smaller = Bitmap.createScaledBitmap(bitmap, w, h, true)
                bitmap.recycle()
                bitmap = smaller
            }
        } catch (e: Exception) {
            Log.w(IMG_TAG, "could not read $uri as an image: ${e.message}")
        } catch (e: OutOfMemoryError) {
            Log.w(IMG_TAG, "out of memory decoding $uri")
        }
        return null
    }

    /** Decodes at most [MAX_PIXELS]; ImageDecoder also applies EXIF rotation and reads HEIC. */
    private fun decode(resolver: ContentResolver, uri: Uri): Bitmap? {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            val source = ImageDecoder.createSource(resolver, uri)
            return ImageDecoder.decodeBitmap(source) { decoder, info, _ ->
                val (w, h) = fitPixels(info.size.width, info.size.height)
                if (w != info.size.width) decoder.setTargetSize(w, h)
                decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE  // compress() needs it
            }
        }
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        resolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, bounds) }
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
        var sample = 1
        while (bounds.outWidth.toLong() / sample * (bounds.outHeight / sample) > MAX_PIXELS) sample *= 2
        val opts = BitmapFactory.Options().apply { inSampleSize = sample }
        return resolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, opts) }
    }

    fun sizeOf(resolver: ContentResolver, uri: Uri): Long = try {
        resolver.query(uri, arrayOf(OpenableColumns.SIZE), null, null, null)?.use { c ->
            if (c.moveToFirst() && !c.isNull(0)) c.getLong(0) else -1L
        } ?: -1L
    } catch (e: Exception) {
        -1L
    }

    fun displayName(resolver: ContentResolver, uri: Uri): String? = try {
        resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst() && !c.isNull(0)) c.getString(0) else null
        }
    } catch (e: Exception) {
        null
    }
}
