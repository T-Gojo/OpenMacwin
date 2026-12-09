package com.macwinshare.service

import android.accessibilityservice.AccessibilityService
import android.content.ComponentName
import android.content.Context
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import android.view.accessibility.AccessibilityEvent

private const val DETECT_TAG = "CopyDetector"
private const val SYSTEMUI = "com.android.systemui"

/**
 * Class name SystemUI uses for the clipboard overlay on AOSP / Pixel.
 * Samsung, OnePlus, and other skins may differ; the [CLIPBOARD_KEYWORDS]
 * list catches those variants via the event text or content description.
 */
private const val CLIPBOARD_OVERLAY_CLASS =
    "com.android.systemui.clipboardoverlay.ClipboardOverlayView"

/** Substrings that appear in the overlay's accessibility-announced text. */
private val CLIPBOARD_KEYWORDS = listOf("copied", "clipboard", "copied to clipboard")

/** After the overlay appears, auto-dismiss takes about 3–4 s. */
private const val OVERLAY_LINGER_MS = 5_000L

/**
 * Optional fallback for noticing copies made in other apps. The
 * [ClipboardWatcher] log watch covers Android 10-17 without it (on 17 by way
 * of [CopyBurst], since the line naming us is gone); this is for a phone
 * where no other app's listener shows up in the log either.
 *
 * What every Android 13+ copy does
 * show is SystemUI's clipboard overlay, and an accessibility service can see
 * that window appear. This service reads nothing but SystemUI's window
 * events — never the clipboard, never other apps' screens — and on a copy
 * hands off to [ClipboardWatcher.requestAutoSend], whose focused activity
 * does the actual read. Accessibility services may start activities from
 * the background, so this path needs no overlay permission either.
 *
 * **Banking-app compatibility:** the service is configured with
 * `canRetrieveWindowContent="false"` and without
 * `flagRetrieveInteractiveWindows` so that it never appears as a
 * screen-reading threat. Detection relies entirely on event metadata
 * (class name, text, content description) rather than walking the view
 * tree.
 *
 * Enabled by the user in Accessibility settings, or over adb.
 */
class CopyDetectorService : AccessibilityService() {

    /**
     * Timestamp of the last overlay-appear event. Used to distinguish a
     * genuine content update (re-copy while the overlay is still visible)
     * from stale events, since we can no longer query the window tree.
     */
    private var overlayShownAt = 0L

    override fun onAccessibilityEvent(event: AccessibilityEvent) {
        if (event.packageName != SYSTEMUI) return
        when (event.eventType) {
            AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED,
            AccessibilityEvent.TYPE_WINDOWS_CHANGED -> {
                if (looksLikeClipboardOverlay(event)) {
                    overlayShownAt = SystemClock.elapsedRealtime()
                    onCopy("overlay appeared")
                }
            }
            AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED -> {
                // A second copy while the overlay is still up only updates
                // it; SystemUI re-announces through a live region each time.
                if (isOverlayStillVisible() && looksLikeClipboardContent(event)) {
                    onCopy("overlay updated")
                }
            }
        }
    }

    // ---- detection helpers (event metadata only, no view-tree walk) ----

    /**
     * Checks whether [event] looks like SystemUI's clipboard overlay
     * appearing.  Uses the class name first (fast, exact on AOSP/Pixel),
     * then falls back to keyword matching in the announced text for OEM
     * skins that use a different class name.
     */
    private fun looksLikeClipboardOverlay(event: AccessibilityEvent): Boolean {
        val cls = event.className?.toString().orEmpty()
        if (cls == CLIPBOARD_OVERLAY_CLASS || cls.contains("clipboard", ignoreCase = true)) {
            return true
        }
        return eventTextMatchesClipboard(event)
    }

    /**
     * For TYPE_WINDOW_CONTENT_CHANGED: the overlay is a live region,
     * so a re-copy updates its text. We only care if the overlay is
     * still plausibly on screen.
     */
    private fun looksLikeClipboardContent(event: AccessibilityEvent): Boolean =
        eventTextMatchesClipboard(event)

    private fun eventTextMatchesClipboard(event: AccessibilityEvent): Boolean {
        val combined = buildString {
            event.text.forEach { append(it).append(' ') }
            event.contentDescription?.let { append(it) }
        }.lowercase()
        return CLIPBOARD_KEYWORDS.any { it in combined }
    }

    /**
     * Without `flagRetrieveInteractiveWindows` we cannot query the live
     * window list. Instead we use a time window: the SystemUI clipboard
     * overlay auto-dismisses after ~3–4 seconds, so any content-change
     * event within [OVERLAY_LINGER_MS] of the last appearance is treated
     * as belonging to the same overlay session.
     */
    private fun isOverlayStillVisible(): Boolean =
        overlayShownAt > 0 &&
            SystemClock.elapsedRealtime() - overlayShownAt < OVERLAY_LINGER_MS

    private fun onCopy(why: String) {
        Log.d(DETECT_TAG, "copy detected ($why)")
        ClipboardWatcher.requestAutoSend(this)
    }

    override fun onInterrupt() {}

    companion object {
        fun isEnabled(context: Context): Boolean {
            val enabled = Settings.Secure.getString(
                context.contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
            ) ?: return false
            val me = ComponentName(context, CopyDetectorService::class.java)
            return enabled.split(':').any { ComponentName.unflattenFromString(it) == me }
        }
    }
}
