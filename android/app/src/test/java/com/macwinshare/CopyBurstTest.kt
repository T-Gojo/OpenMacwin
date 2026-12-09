package com.macwinshare

import com.macwinshare.service.CopyBurst
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CopyBurstTest {

    // As logcat -v brief prints them on an Android 17 phone after one copy.
    private fun denied(pkg: String) =
        "E/ClipboardService( 4481): Denying clipboard access to $pkg, " +
            "application is not in focus nor is it a system service for user 0"

    @Test
    fun otherAppsDeniedTogetherIsACopy() {
        val b = CopyBurst("com.macwinshare")
        assertFalse(b.feed(denied("com.google.android.gms"), 1000))
        assertTrue(b.feed(denied("com.android.chrome"), 1001))
        // The rest of the same burst does not count twice.
        assertFalse(b.feed(denied("com.example.bank"), 1001))
    }

    @Test
    fun oneAppReadingInTheBackgroundIsNot() {
        val b = CopyBurst("com.macwinshare")
        assertFalse(b.feed(denied("com.example.poller"), 1000))
        assertFalse(b.feed(denied("com.example.poller"), 1002))
        assertFalse(b.feed(denied("com.example.poller"), 5000))
    }

    @Test
    fun linesFarApartAreSeparateEvents() {
        val b = CopyBurst("com.macwinshare")
        assertFalse(b.feed(denied("com.google.android.gms"), 1000))
        assertFalse(b.feed(denied("com.android.chrome"), 1000 + CopyBurst.WINDOW_MS + 1))
    }

    @Test
    fun aLineNamingUsIsACopyOnItsOwn() {
        val b = CopyBurst("com.macwinshare")
        assertTrue(b.feed(denied("com.macwinshare"), 1000))
    }

    @Test
    fun otherLogLinesAreIgnored() {
        val b = CopyBurst("com.macwinshare")
        assertFalse(b.feed("I/ActivityTaskManager( 4481): START u0 {act=android.intent.action.MAIN}", 1000))
        assertEquals("com.android.chrome", CopyBurst.deniedPackage(denied("com.android.chrome")))
    }
}
