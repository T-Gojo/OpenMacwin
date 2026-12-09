package com.macwinshare.service

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.ComponentName
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.Point
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import com.macwinshare.Message
import com.macwinshare.engine.ShareEngine
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min

private const val RC_TAG = "RemoteControl"

/**
 * Dedicated opt-in AccessibilityService enabling Mac -> Android cursor, tap,
 * drag, scroll, pinch-zoom, navigation, and keyboard control over LAN Wi-Fi.
 *
 * Uses `TYPE_ACCESSIBILITY_OVERLAY` for the floating macOS-style pointer so it
 * renders smoothly over every app and system panel without extra overlay prompts.
 */
class RemoteControlService : AccessibilityService() {

    private val mainHandler = Handler(Looper.getMainLooper())
    private var windowManager: WindowManager? = null
    private var cursorView: CursorPointerView? = null
    private var cursorParams: WindowManager.LayoutParams? = null
    private var cursorVisible = false

    // Current remote cursor position in physical screen pixels.
    private var curX = 0f
    private var curY = 0f

    // Left-button drag / tap / long-press tracking.
    private var leftDown = false
    private var downX = 0f
    private var downY = 0f
    private var downAtMs = 0L

    // Coalesced wheel scrolling so high-rate trackpad notches turn into smooth swipes.
    private var pendingScrollDx = 0
    private var pendingScrollDy = 0
    private var scrollFlushRunnable: Runnable? = null

    // Held Mac modifier state (Shift / Cmd / Option / Control).
    private var shiftDown = false
    private var cmdDown = false
    private var ctrlDown = false
    private var optDown = false
    private var capsLock = false

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
        windowManager = getSystemService(WINDOW_SERVICE) as? WindowManager
        Log.i(RC_TAG, "RemoteControlService connected (${screenSize(this)})")
        try {
            ShareEngine.getInstance(this).onRemoteControlStateChanged()
        } catch (e: Exception) {
            Log.d(RC_TAG, "ShareEngine notify skipped: ${e.message}")
        }
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // Passive: we only act on incoming encrypted MSG_INPUT frames from the paired Mac.
    }

    override fun onInterrupt() {}

    override fun onDestroy() {
        super.onDestroy()
        if (instance === this) instance = null
        mainHandler.post { removeCursorOverlay() }
        try {
            ShareEngine.getInstance(this).onRemoteControlStateChanged()
        } catch (_: Exception) {}
        Log.i(RC_TAG, "RemoteControlService destroyed")
    }

    fun handleInput(msg: Message) {
        val ev = msg.getString("ev", "")
        if (ev.isEmpty()) return
        mainHandler.post { dispatchInputOnMain(ev, msg) }
    }

    private fun dispatchInputOnMain(ev: String, msg: Message) {
        val (sw, sh) = screenSize(this)
        when (ev) {
            "enter" -> {
                curX = msg.getInt("x", sw / 2).toFloat().coerceIn(0f, (sw - 1).toFloat())
                curY = msg.getInt("y", sh / 2).toFloat().coerceIn(0f, (sh - 1).toFloat())
                resetModifiers()
                leftDown = false
                showOrMoveCursor(curX, curY)
            }
            "leave" -> {
                resetModifiers()
                leftDown = false
                hideCursorOverlay()
            }
            "move" -> {
                curX = msg.getInt("x", curX.toInt()).toFloat().coerceIn(0f, (sw - 1).toFloat())
                curY = msg.getInt("y", curY.toInt()).toFloat().coerceIn(0f, (sh - 1).toFloat())
                showOrMoveCursor(curX, curY)
            }
            "btn" -> {
                val button = msg.getInt("b", 1)
                val down = (msg.get("d") as? Boolean) ?: false
                handleButton(button, down)
            }
            "wheel" -> {
                val dx = msg.getInt("dx", 0)
                val dy = msg.getInt("dy", 0)
                queueScroll(dx, dy)
            }
            "zoom" -> {
                val notches = msg.getInt("n", 0)
                if (notches != 0) performPinch(notches > 0)
            }
            "key" -> {
                val macKeyCode = msg.getInt("k", -1)
                val down = (msg.get("d") as? Boolean) ?: false
                handleMacKey(macKeyCode, down)
            }
            "paste" -> {
                performFocusedNodeAction(AccessibilityNodeInfo.ACTION_PASTE)
            }
        }
    }

    // ---- Pointer overlay ----------------------------------------------------

    private fun showOrMoveCursor(x: Float, y: Float) {
        val wm = windowManager ?: return
        val density = resources.displayMetrics.density
        val sizePx = (28 * density).toInt().coerceAtLeast(32)
        if (cursorView == null) {
            val view = CursorPointerView(this)
            val params = WindowManager.LayoutParams(
                sizePx,
                sizePx,
                WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                    WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                    WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN or
                    WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
                PixelFormat.TRANSLUCENT,
            ).apply {
                gravity = Gravity.TOP or Gravity.START
                this.x = x.toInt()
                this.y = y.toInt()
            }
            try {
                wm.addView(view, params)
                cursorView = view
                cursorParams = params
                cursorVisible = true
            } catch (e: Exception) {
                Log.w(RC_TAG, "Could not add cursor overlay: ${e.message}")
            }
            return
        }
        val params = cursorParams ?: return
        params.x = x.toInt()
        params.y = y.toInt()
        cursorView?.visibility = View.VISIBLE
        cursorVisible = true
        try {
            wm.updateViewLayout(cursorView, params)
        } catch (e: Exception) {
            Log.d(RC_TAG, "updateViewLayout failed: ${e.message}")
        }
    }

    private fun hideCursorOverlay() {
        cursorVisible = false
        cursorView?.visibility = View.GONE
    }

    private fun removeCursorOverlay() {
        cursorView?.let { v ->
            try {
                windowManager?.removeView(v)
            } catch (_: Exception) {}
        }
        cursorView = null
        cursorParams = null
        cursorVisible = false
    }

    // ---- Gestures: tap, long-press, drag, scroll, pinch ---------------------

    private fun handleButton(button: Int, down: Boolean) {
        when (button) {
            1 -> { // Left button -> tap, long-press, or drag
                if (down) {
                    leftDown = true
                    downX = curX
                    downY = curY
                    downAtMs = SystemClock.uptimeMillis()
                    cursorView?.setPressedVisual(true)
                } else if (leftDown) {
                    leftDown = false
                    cursorView?.setPressedVisual(false)
                    val elapsed = SystemClock.uptimeMillis() - downAtMs
                    val dist = hypot((curX - downX).toDouble(), (curY - downY).toDouble())
                    when {
                        dist >= 22.0 -> performSwipe(downX, downY, curX, curY, elapsed.coerceIn(140L, 420L))
                        elapsed >= 450L -> performTap(curX, curY, 620L)
                        else -> performTap(curX, curY, 40L)
                    }
                }
            }
            2 -> { // Right click -> Android Back
                if (down) performGlobalAction(GLOBAL_ACTION_BACK)
            }
            3 -> { // Middle click -> Android Home
                if (down) performGlobalAction(GLOBAL_ACTION_HOME)
            }
        }
    }

    private fun performTap(x: Float, y: Float, durationMs: Long) {
        val path = Path().apply { moveTo(x, y) }
        val stroke = GestureDescription.StrokeDescription(path, 0, durationMs)
        dispatchGesture(GestureDescription.Builder().addStroke(stroke).build(), null, null)
    }

    private fun performSwipe(x1: Float, y1: Float, x2: Float, y2: Float, durationMs: Long) {
        val (sw, sh) = screenSize(this)
        val path = Path().apply {
            moveTo(x1.coerceIn(2f, (sw - 2).toFloat()), y1.coerceIn(2f, (sh - 2).toFloat()))
            lineTo(x2.coerceIn(2f, (sw - 2).toFloat()), y2.coerceIn(2f, (sh - 2).toFloat()))
        }
        val stroke = GestureDescription.StrokeDescription(path, 0, durationMs)
        dispatchGesture(GestureDescription.Builder().addStroke(stroke).build(), null, null)
    }

    private fun queueScroll(dx: Int, dy: Int) {
        pendingScrollDx += dx
        pendingScrollDy += dy
        scrollFlushRunnable?.let { mainHandler.removeCallbacks(it) }
        val r = Runnable {
            val ndx = pendingScrollDx
            val ndy = pendingScrollDy
            pendingScrollDx = 0
            pendingScrollDy = 0
            if (ndx == 0 && ndy == 0) return@Runnable
            val (sw, sh) = screenSize(this)
            val stepY = (sh * 0.14f).coerceIn(140f, 420f)
            val stepX = (sw * 0.18f).coerceIn(120f, 360f)
            // Natural finger swipe direction: positive wheel up drags content down (+Y), negative drags up (-Y).
            val deltaY = (ndy * stepY).coerceIn(-sh * 0.55f, sh * 0.55f)
            val deltaX = (ndx * stepX).coerceIn(-sw * 0.55f, sw * 0.55f)
            val startX = curX.coerceIn(sw * 0.15f, sw * 0.85f)
            val startY = curY.coerceIn(sh * 0.2f, sh * 0.8f)
            val endX = (startX + deltaX).coerceIn(24f, (sw - 24).toFloat())
            val endY = (startY + deltaY).coerceIn(48f, (sh - 48).toFloat())
            if (abs(endX - startX) > 4f || abs(endY - startY) > 4f) {
                performSwipe(startX, startY, endX, endY, 170L)
            }
        }
        scrollFlushRunnable = r
        mainHandler.postDelayed(r, 65L)
    }

    private fun performPinch(zoomIn: Boolean) {
        val (sw, sh) = screenSize(this)
        val cx = curX.coerceIn(sw * 0.25f, sw * 0.75f)
        val cy = curY.coerceIn(sh * 0.25f, sh * 0.75f)
        val near = 70f
        val far = 210f
        val p1 = Path().apply {
            if (zoomIn) {
                moveTo(cx - near, cy)
                lineTo(cx - far, cy)
            } else {
                moveTo(cx - far, cy)
                lineTo(cx - near, cy)
            }
        }
        val p2 = Path().apply {
            if (zoomIn) {
                moveTo(cx + near, cy)
                lineTo(cx + far, cy)
            } else {
                moveTo(cx + far, cy)
                lineTo(cx + near, cy)
            }
        }
        val g = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(p1, 0, 180L))
            .addStroke(GestureDescription.StrokeDescription(p2, 0, 180L))
            .build()
        dispatchGesture(g, null, null)
    }

    // ---- Keyboard translation (macOS virtual keycodes -> Android actions) ---

    private fun resetModifiers() {
        shiftDown = false
        cmdDown = false
        ctrlDown = false
        optDown = false
    }

    private fun handleMacKey(kc: Int, down: Boolean) {
        when (kc) {
            0x38, 0x3C -> { shiftDown = down; return }
            0x37, 0x36 -> { cmdDown = down; return }
            0x3B, 0x3E -> { ctrlDown = down; return }
            0x3A, 0x3D -> { optDown = down; return }
            0x39 -> { if (down) capsLock = !capsLock; return }
        }
        if (!down) return

        // Global navigation & clipboard shortcuts
        if (cmdDown || ctrlDown) {
            when (kc) {
                0x04 -> { performGlobalAction(GLOBAL_ACTION_HOME); return }     // Cmd+H -> Home
                0x30 -> { performGlobalAction(GLOBAL_ACTION_RECENTS); return }  // Cmd+Tab -> Recents
                0x09 -> { performFocusedNodeAction(AccessibilityNodeInfo.ACTION_PASTE); return } // Cmd+V
                0x08 -> { performFocusedNodeAction(AccessibilityNodeInfo.ACTION_COPY); return }  // Cmd+C
                0x07 -> { performFocusedNodeAction(AccessibilityNodeInfo.ACTION_CUT); return }   // Cmd+X
                0x00 -> { selectAllFocused(); return }                                           // Cmd+A
                0x25 -> { performGlobalAction(GLOBAL_ACTION_LOCK_SCREEN); return }               // Cmd+L
            }
            return
        }

        when (kc) {
            0x35 -> { performGlobalAction(GLOBAL_ACTION_BACK); return }         // Escape -> Back
            0x33 -> { deleteBackwardFocused(); return }                         // Backspace
            0x24, 0x4C -> { submitOrNewlineFocused(); return }                  // Return / Enter
            0x30 -> { insertTextFocused("\t"); return }                         // Tab
        }

        val ch = macKeyCodeToChar(kc, shiftDown, capsLock)
        if (ch != null) {
            insertTextFocused(ch.toString())
        }
    }

    private fun focusedInput(): AccessibilityNodeInfo? {
        return findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
    }

    private fun performFocusedNodeAction(action: Int) {
        val node = focusedInput() ?: return
        try {
            node.performAction(action)
        } finally {
            node.recycle()
        }
    }

    private fun selectAllFocused() {
        val node = focusedInput() ?: return
        try {
            val len = node.text?.length ?: 0
            val args = Bundle().apply {
                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, 0)
                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, len)
            }
            node.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, args)
        } finally {
            node.recycle()
        }
    }

    private fun insertTextFocused(addition: String) {
        val node = focusedInput() ?: return
        try {
            val existing = if (node.isShowingHintText) "" else (node.text?.toString() ?: "")
            val selStart = node.textSelectionStart.let { if (it in 0..existing.length) it else existing.length }
            val selEnd = node.textSelectionEnd.let { if (it in selStart..existing.length) it else selStart }
            val updated = existing.substring(0, selStart) + addition + existing.substring(selEnd)
            val setArgs = Bundle().apply {
                putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, updated)
            }
            if (node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, setArgs)) {
                val caret = selStart + addition.length
                val selArgs = Bundle().apply {
                    putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, caret)
                    putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, caret)
                }
                node.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, selArgs)
            }
        } finally {
            node.recycle()
        }
    }

    private fun deleteBackwardFocused() {
        val node = focusedInput() ?: return
        try {
            val existing = if (node.isShowingHintText) "" else (node.text?.toString() ?: "")
            if (existing.isEmpty()) return
            val selStart = node.textSelectionStart.let { if (it in 0..existing.length) it else existing.length }
            val selEnd = node.textSelectionEnd.let { if (it in selStart..existing.length) it else selStart }
            val (updated, caret) = if (selEnd > selStart) {
                (existing.substring(0, selStart) + existing.substring(selEnd)) to selStart
            } else if (selStart > 0) {
                (existing.substring(0, selStart - 1) + existing.substring(selStart)) to (selStart - 1)
            } else {
                return
            }
            val setArgs = Bundle().apply {
                putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, updated)
            }
            if (node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, setArgs)) {
                val selArgs = Bundle().apply {
                    putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, caret)
                    putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, caret)
                }
                node.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, selArgs)
            }
        } finally {
            node.recycle()
        }
    }

    private fun submitOrNewlineFocused() {
        val node = focusedInput() ?: return
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                if (node.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)) {
                    return
                }
            }
        } finally {
            node.recycle()
        }
        insertTextFocused("\n")
    }

    companion object {
        @Volatile
        var instance: RemoteControlService? = null
            private set

        fun isActive(): Boolean = instance != null

        fun isEnabled(context: Context): Boolean {
            val enabled = Settings.Secure.getString(
                context.contentResolver,
                Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
            ) ?: return false
            val me = ComponentName(context, RemoteControlService::class.java)
            return enabled.split(':').any { ComponentName.unflattenFromString(it) == me }
        }

        fun handleRemoteInput(msg: Message) {
            instance?.handleInput(msg)
        }

        @Suppress("DEPRECATION")
        fun screenSize(context: Context): Pair<Int, Int> {
            val wm = context.getSystemService(WINDOW_SERVICE) as? WindowManager
            if (wm != null) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    val b = wm.maximumWindowMetrics.bounds
                    if (b.width() > 0 && b.height() > 0) return b.width() to b.height()
                } else {
                    val pt = Point()
                    wm.defaultDisplay?.getRealSize(pt)
                    if (pt.x > 0 && pt.y > 0) return pt.x to pt.y
                }
            }
            val dm = context.resources.displayMetrics
            return max(1, dm.widthPixels) to max(1, dm.heightPixels)
        }

        /** Map US-ANSI macOS virtual keycodes to characters for direct typing on Android. */
        fun macKeyCodeToChar(kc: Int, shift: Boolean, caps: Boolean): Char? {
            val letter = when (kc) {
                0x00 -> 'a'; 0x0B -> 'b'; 0x08 -> 'c'; 0x02 -> 'd'; 0x0E -> 'e'
                0x03 -> 'f'; 0x05 -> 'g'; 0x04 -> 'h'; 0x22 -> 'i'; 0x26 -> 'j'
                0x28 -> 'k'; 0x25 -> 'l'; 0x2E -> 'm'; 0x2D -> 'n'; 0x1F -> 'o'
                0x23 -> 'p'; 0x0C -> 'q'; 0x0F -> 'r'; 0x01 -> 's'; 0x11 -> 't'
                0x20 -> 'u'; 0x09 -> 'v'; 0x0D -> 'w'; 0x07 -> 'x'; 0x10 -> 'y'
                0x06 -> 'z'
                else -> null
            }
            if (letter != null) {
                return if (shift xor caps) letter.uppercaseChar() else letter
            }
            return when (kc) {
                0x31 -> ' '
                0x1D -> if (shift) ')' else '0'
                0x12 -> if (shift) '!' else '1'
                0x13 -> if (shift) '@' else '2'
                0x14 -> if (shift) '#' else '3'
                0x15 -> if (shift) '$' else '4'
                0x17 -> if (shift) '%' else '5'
                0x16 -> if (shift) '^' else '6'
                0x1A -> if (shift) '&' else '7'
                0x1C -> if (shift) '*' else '8'
                0x19 -> if (shift) '(' else '9'
                0x1B -> if (shift) '_' else '-'
                0x18 -> if (shift) '+' else '='
                0x21 -> if (shift) '{' else '['
                0x1E -> if (shift) '}' else ']'
                0x2A -> if (shift) '|' else '\\'
                0x29 -> if (shift) ':' else ';'
                0x27 -> if (shift) '"' else '\''
                0x2B -> if (shift) '<' else ','
                0x2F -> if (shift) '>' else '.'
                0x2C -> if (shift) '?' else '/'
                0x32 -> if (shift) '~' else '`'
                else -> null
            }
        }
    }
}

/**
 * Crisp macOS-style vector pointer arrow drawn on top of the Android screen
 * while the Mac controls the phone.
 */
private class CursorPointerView(context: Context) : View(context) {
    private var pressed = false

    private val fillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#11131A")
        style = Paint.Style.FILL
    }
    private val strokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        style = Paint.Style.STROKE
        strokeJoin = Paint.Join.ROUND
        strokeCap = Paint.Cap.ROUND
    }
    private val ringPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#666366F1")
        style = Paint.Style.FILL
    }
    private val arrowPath = Path()

    fun setPressedVisual(isDown: Boolean) {
        if (pressed != isDown) {
            pressed = isDown
            invalidate()
        }
    }

    override fun onDraw(canvas: Canvas) {
        val s = min(width, height).toFloat()
        if (s <= 0f) return
        if (pressed) {
            canvas.drawCircle(s * 0.22f, s * 0.22f, s * 0.2f, ringPaint)
        }
        arrowPath.reset()
        arrowPath.moveTo(s * 0.10f, s * 0.08f)
        arrowPath.lineTo(s * 0.10f, s * 0.80f)
        arrowPath.lineTo(s * 0.30f, s * 0.62f)
        arrowPath.lineTo(s * 0.46f, s * 0.90f)
        arrowPath.lineTo(s * 0.58f, s * 0.84f)
        arrowPath.lineTo(s * 0.42f, s * 0.56f)
        arrowPath.lineTo(s * 0.68f, s * 0.56f)
        arrowPath.close()

        strokePaint.strokeWidth = max(2.2f, s * 0.085f)
        canvas.drawPath(arrowPath, fillPaint)
        canvas.drawPath(arrowPath, strokePaint)
    }
}
