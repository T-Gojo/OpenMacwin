package com.macwinshare

import com.macwinshare.service.RemoteControlService
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class RemoteControlTest {

    @Test
    fun helloMessageIncludesScreenOnlyWhenProvided() {
        val cfg = Config(
            deviceId = "phone-1",
            deviceName = "Pixel 9",
            secret = "test-secret",
        )
        val withoutScreen = helloMessage(cfg)
        assertNull(withoutScreen.get("screen"))

        val withScreen = helloMessage(cfg, 1264 to 2780)
        assertEquals(listOf(1264, 2780), withScreen.get("screen"))
    }

    @Test
    fun macKeyCodeMappingCoversLettersDigitsAndPunctuation() {
        assertEquals('a', RemoteControlService.macKeyCodeToChar(0x00, shift = false, caps = false))
        assertEquals('A', RemoteControlService.macKeyCodeToChar(0x00, shift = true, caps = false))
        assertEquals('A', RemoteControlService.macKeyCodeToChar(0x00, shift = false, caps = true))
        assertEquals('a', RemoteControlService.macKeyCodeToChar(0x00, shift = true, caps = true))
        assertEquals(' ', RemoteControlService.macKeyCodeToChar(0x31, shift = false, caps = false))
        assertEquals('1', RemoteControlService.macKeyCodeToChar(0x12, shift = false, caps = false))
        assertEquals('!', RemoteControlService.macKeyCodeToChar(0x12, shift = true, caps = false))
        assertEquals('/', RemoteControlService.macKeyCodeToChar(0x2C, shift = false, caps = false))
        assertEquals('?', RemoteControlService.macKeyCodeToChar(0x2C, shift = true, caps = false))
        assertNull(RemoteControlService.macKeyCodeToChar(0xFF, shift = false, caps = false))
    }
}
