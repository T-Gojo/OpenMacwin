package com.macwinshare

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** docs/PAIRING.md: the mwspair:// link a computer shows as a QR code. */
class PairingLinkTest {
    @Test
    fun parsesTheDesktopsLink() {
        val link = PairingLink.parse(
            "mwspair://pair?c=ABCDE-FGHIJ-KLMNO-PQRST&i=a1b2&n=Studio%27s%20Mac"
        )!!
        assertEquals("ABCDE-FGHIJ-KLMNO-PQRST", link.code)
        assertEquals("a1b2", link.deviceId)
        assertEquals("Studio's Mac", link.name)
    }

    @Test
    fun decodesUtf8AndKeepsThePlusSign() {
        val link = PairingLink.parse("mwspair://pair?c=my%2Bcode%20x&i=id-1&n=Caf%C3%A9+PC")!!
        assertEquals("my+code x", link.code)
        assertEquals("Café+PC", link.name)
    }

    @Test
    fun nameFallsBackToTheDeviceId() {
        assertEquals("dev9", PairingLink.parse("mwspair://pair?c=CODE1234&i=dev9")!!.name)
    }

    @Test
    fun toleratesWhitespaceCaseAndParameterOrder() {
        val link = PairingLink.parse("  MWSPAIR://pair?n=Mac&i=x&c=%20CODE1234%20\n")!!
        assertEquals("CODE1234", link.code)
        assertEquals("x", link.deviceId)
    }

    @Test
    fun rejectsWhatIsNotAPairingLink() {
        assertNull(PairingLink.parse("ABCDE-FGHIJ-KLMNO-PQRST"))
        assertNull(PairingLink.parse("https://example.com/?c=a&i=b"))
        assertNull(PairingLink.parse("mwspair://pair?i=x"))           // no code
        assertNull(PairingLink.parse("mwspair://pair?c=CODE1234"))    // no device id
        assertNull(PairingLink.parse("mwspair://pair?c=%ZZ&i=x"))     // bad escape
        assertNull(PairingLink.parse("mwspair://pair?c=AB%2&i=x"))    // truncated escape
        assertTrue(PairingLink.looksLikeLink(" mwspair://pair?c=1"))
    }
}
