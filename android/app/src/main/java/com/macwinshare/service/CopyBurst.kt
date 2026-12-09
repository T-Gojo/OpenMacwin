package com.macwinshare.service

/**
 * Reads a copy event out of ClipboardService's log lines, without needing an
 * accessibility service.
 *
 * When something is copied, the system notifies every app with a clipboard
 * listener at once, and logs one line for each app that isn't in focus:
 *
 *     E/ClipboardService( 4481): Denying clipboard access to com.android.chrome, application is not in focus ...
 *
 * Android 17 stopped logging that line for us, but it still logs it for the
 * other listeners (Google Play services, Chrome and the like), all within a
 * millisecond. A single background app trying to read the clipboard logs one
 * line for itself. So: a line naming us, or [MIN_PACKAGES] different apps
 * inside [WINDOW_MS], is a copy; one app on its own is not.
 *
 * Free of Android so it runs in JVM unit tests.
 */
class CopyBurst(private val ownPackage: String) {
    private val seen = LinkedHashMap<String, Long>()

    /** True when [line], arriving at [nowMs], completes a copy event. */
    fun feed(line: String, nowMs: Long): Boolean {
        val pkg = deniedPackage(line) ?: return false
        if (pkg == ownPackage) {
            seen.clear()
            return true
        }
        seen.entries.removeAll { nowMs - it.value > WINDOW_MS }
        seen[pkg] = nowMs
        if (seen.size >= MIN_PACKAGES) {
            seen.clear()
            return true
        }
        return false
    }

    companion object {
        const val WINDOW_MS = 150L
        const val MIN_PACKAGES = 2
        private val DENIED = Regex("""Denying clipboard access to ([A-Za-z0-9_.]+)""")

        fun deniedPackage(line: String): String? = DENIED.find(line)?.groupValues?.get(1)
    }
}
