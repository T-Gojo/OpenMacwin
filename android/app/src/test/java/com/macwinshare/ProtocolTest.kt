package com.macwinshare

import org.junit.Test
import org.junit.Assert.*
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream

class ProtocolTest {
    
    @Test
    fun testEncodeMessage() {
        val msg = Message(
            MSG_HELLO,
            mutableMapOf("device_id" to "test123"),
            ByteArray(0)
        )
        val key = ByteArray(32) { it.toByte() }
        
        val encoded = Protocol.encode(msg, key)
        
        // Check frame structure: MAGIC (4) | sealed_len (4) | sealed
        assertEquals(MAGIC, String(encoded.sliceArray(0..3), Charsets.UTF_8))
        assertTrue(encoded.size > 8)
    }
    
    @Test
    fun testDecodeMessage() {
        val originalMsg = Message(
            MSG_CLIP,
            mutableMapOf(
                "kind" to KIND_TEXT,
                "size" to 13L
            ),
            "Hello, World!".toByteArray()
        )
        val key = ByteArray(32) { it.toByte() }
        
        val encoded = Protocol.encode(originalMsg, key)
        val input = ByteArrayInputStream(encoded)
        val decoded = Protocol.readMessage(input, key, 128 * 1024 * 1024)
        
        assertEquals(originalMsg.type, decoded.type)
        assertEquals(originalMsg.get("kind"), decoded.get("kind"))
        assertArrayEquals(originalMsg.body, decoded.body)
    }
    
    @Test
    fun testRoundTrip() {
        val key = ByteArray(32) { it.toByte() }
        val originalMsg = Message(
            MSG_PING,
            mutableMapOf("timestamp" to 1234567890L),
            ByteArray(0)
        )
        
        val encoded = Protocol.encode(originalMsg, key)
        val input = ByteArrayInputStream(encoded)
        val decoded = Protocol.readMessage(input, key, 128 * 1024 * 1024)
        
        assertEquals(originalMsg.type, decoded.type)
        // Compare as numbers since Gson may convert to Double or BigDecimal
        val original = (originalMsg.get("timestamp") as Number).toLong()
        val decodedNum = decoded.get("timestamp") as? Number
        assertEquals(original, decodedNum?.toLong())
    }
    
    @Test
    fun testBadMagic() {
        val key = ByteArray(32) { it.toByte() }
        val badFrame = "XXXX".toByteArray() + ByteArray(4) + ByteArray(32)
        val input = ByteArrayInputStream(badFrame)
        
        assertThrows(ProtocolError::class.java) {
            Protocol.readMessage(input, key, 128 * 1024 * 1024)
        }
    }
    
    @Test
    fun testPayloadTooLarge() {
        val key = ByteArray(32) { it.toByte() }
        val magicBytes = MAGIC.toByteArray(Charsets.UTF_8)
        val sealedLen = ByteArray(4) { 255.toByte() }  // Huge number
        val frame = magicBytes + sealedLen
        val input = ByteArrayInputStream(frame)
        
        assertThrows(PayloadTooLarge::class.java) {
            Protocol.readMessage(input, key, 100)
        }
    }
    
    @Test
    fun testMessageWithLargeBody() {
        val key = ByteArray(32) { it.toByte() }
        val largeBody = ByteArray(10 * 1024) { (it % 256).toByte() }
        val msg = Message(
            MSG_CLIP,
            mutableMapOf("kind" to KIND_FILES),
            largeBody
        )
        
        val encoded = Protocol.encode(msg, key)
        val input = ByteArrayInputStream(encoded)
        val decoded = Protocol.readMessage(input, key, 128 * 1024 * 1024)
        
        assertArrayEquals(largeBody, decoded.body)
    }
    
    @Test
    fun testGetStringHelper() {
        val msg = Message(
            MSG_HELLO,
            mutableMapOf("name" to "Device1")
        )
        assertEquals("Device1", msg.getString("name"))
        assertEquals("default", msg.getString("missing", "default"))
    }
    
    @Test
    fun testGetIntHelper() {
        val msg = Message(
            MSG_CLIP,
            mutableMapOf("size" to 42)
        )
        assertEquals(42, msg.getInt("size"))
        assertEquals(0, msg.getInt("missing"))
    }
    
    @Test
    fun testMultipleMessages() {
        val key = ByteArray(32) { it.toByte() }
        val maxBytes = 128 * 1024 * 1024
        
        val msg1 = Message(MSG_HELLO, mutableMapOf("id" to "1"))
        val msg2 = Message(MSG_PING, mutableMapOf("ts" to "2"))
        val msg3 = Message(MSG_PONG, mutableMapOf("ts" to "3"))
        
        val encoded = Protocol.encode(msg1, key) +
                      Protocol.encode(msg2, key) +
                      Protocol.encode(msg3, key)
        
        val input = ByteArrayInputStream(encoded)
        val decoded1 = Protocol.readMessage(input, key, maxBytes)
        val decoded2 = Protocol.readMessage(input, key, maxBytes)
        val decoded3 = Protocol.readMessage(input, key, maxBytes)
        
        assertEquals(MSG_HELLO, decoded1.type)
        assertEquals(MSG_PING, decoded2.type)
        assertEquals(MSG_PONG, decoded3.type)
    }
}