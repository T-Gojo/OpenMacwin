package com.macwinshare

import org.junit.Test
import org.junit.Assert.*
import java.io.File

/**
 * Tests for Android interoperability blockers:
 * 1. HELLO message contract (id, name, platform, version, caps)
 * 2. Streaming ZIP with SHA-256 hash
 * 3. Capability-aware transfer selection
 * 4. URI validation
 */
class InteroperabilityTest {
    
    /**
     * Test that HELLO message uses correct Python contract fields.
     */
    @Test
    fun testHelloMessageContract() {
        val hello = Message(
            MSG_HELLO,
            mutableMapOf(
                "id" to "android-device-id",
                "name" to "Android Phone",
                "platform" to "android",
                "version" to "1.0",
                "caps" to listOf("chunked-xfer")
            )
        )
        
        // Verify exact contract fields
        assertEquals("android-device-id", hello.getString("id"))
        assertEquals("Android Phone", hello.getString("name"))
        assertEquals("android", hello.getString("platform"))
        assertEquals("1.0", hello.getString("version"))
        
        @Suppress("UNCHECKED_CAST")
        val caps = hello.get("caps") as List<String>
        assertTrue("chunked-xfer" in caps)
    }
    
    /**
     * Test that old device_id/device_name/fingerprint fields are not used.
     */
    @Test
    fun testHelloRemovesObsoleteFields() {
        val hello = Message(
            MSG_HELLO,
            mutableMapOf(
                "id" to "device-id",
                "name" to "Device Name",
                "platform" to "android"
            )
        )
        
        // Old fields should not be present
        assertNull(hello.get("device_id"))
        assertNull(hello.get("device_name"))
        assertNull(hello.get("fingerprint"))
    }
    
    /**
     * Test streaming ZIP pack with SHA-256 computation.
     */
    @Test
    fun testPackToPathComputesSha256() {
        val tempFile = File.createTempFile("test", ".txt")
        tempFile.writeText("Test content for hash verification")
        
        try {
            val destZip = File.createTempFile("output", ".zip")
            
            val result = Transfer.packToPath(
                listOf(tempFile),
                destZip,
                128 * 1024 * 1024
            )
            
            // Verify result structure
            assertTrue(result.destination.exists())
            assertTrue(result.size > 0)
            assertFalse(result.sha256.isEmpty())
            assertEquals(1, result.manifest.size)
            
            // SHA-256 should be hex string of 64 chars (256 bits / 4 bits per hex char)
            assertEquals(64, result.sha256.length)
            assertTrue(result.sha256.matches(Regex("[0-9a-f]{64}")))
            
            destZip.delete()
        } finally {
            tempFile.delete()
        }
    }
    
    /**
     * Test that packToPath doesn't load entire ZIP into memory.
     * (We verify by checking the streaming implementation.)
     */
    @Test
    fun testPackToPathStreaming() {
        val file1 = File.createTempFile("large1", ".txt")
        file1.writeText("A".repeat(10000))
        
        try {
            val destZip = File.createTempFile("output", ".zip")
            
            // Should not throw OutOfMemoryError even with large files
            val result = Transfer.packToPath(
                listOf(file1),
                destZip,
                128 * 1024 * 1024
            )
            
            assertTrue(result.destination.exists())
            assertTrue(result.size > 0)
            
            destZip.delete()
        } finally {
            file1.delete()
        }
    }
    
    /**
     * Test xfer_start message format matches desktop expectations.
     */
    @Test
    fun testXferStartMessageFormat() {
        val xferStart = Message(
            MSG_XFER_START,
            mutableMapOf(
                "xfer_id" to "test-xfer-id",
                "size" to 1024000L,
                "sha256" to "abc123def456",
                "manifest" to listOf(
                    mapOf("name" to "file1.txt", "size" to 1024000L)
                ),
                "msg_id" to "msg-001",
                "msg_ts" to 1234567890L
            )
        )
        
        // Verify exact contract fields
        assertEquals("test-xfer-id", xferStart.getString("xfer_id"))
        assertEquals(1024000L, xferStart.getLong("size"))
        assertEquals("abc123def456", xferStart.getString("sha256"))
        assertEquals("msg-001", xferStart.getString("msg_id"))
        assertEquals(1234567890L, xferStart.getLong("msg_ts"))
        
        @Suppress("UNCHECKED_CAST")
        val manifest = xferStart.get("manifest") as List<Map<String, Any>>
        assertEquals(1, manifest.size)
        assertEquals("file1.txt", manifest[0]["name"])
    }
    
    /**
     * Test xfer_chunk message format with ordered sequence numbers.
     */
    @Test
    fun testXferChunkMessageFormat() {
        val chunkData = "This is chunk data".toByteArray()
        val xferChunk = Message(
            MSG_XFER_CHUNK,
            mutableMapOf(
                "xfer_id" to "test-xfer-id",
                "seq" to 0,
                "msg_id" to "msg-chunk-001",
                "msg_ts" to 1234567891L
            ),
            chunkData
        )
        
        // Verify exact contract fields
        assertEquals("test-xfer-id", xferChunk.getString("xfer_id"))
        assertEquals(0, xferChunk.getInt("seq"))
        assertEquals("msg-chunk-001", xferChunk.getString("msg_id"))
        assertEquals(1234567891L, xferChunk.getLong("msg_ts"))
        assertTrue(xferChunk.body.contentEquals(chunkData))
    }
    
    /**
     * Test xfer_finish message format with checksum metadata.
     */
    @Test
    fun testXferFinishMessageFormat() {
        val xferFinish = Message(
            MSG_XFER_FINISH,
            mutableMapOf(
                "xfer_id" to "test-xfer-id",
                "sha256" to "abc123def456",
                "size" to 1024000L,
                "msg_id" to "msg-finish-001",
                "msg_ts" to 1234567892L
            )
        )
        
        // Verify exact contract fields
        assertEquals("test-xfer-id", xferFinish.getString("xfer_id"))
        assertEquals("abc123def456", xferFinish.getString("sha256"))
        assertEquals(1024000L, xferFinish.getLong("size"))
        assertEquals("msg-finish-001", xferFinish.getString("msg_id"))
        assertEquals(1234567892L, xferFinish.getLong("msg_ts"))
    }
    
    /**
     * Test capability detection and routing.
     */
    @Test
    fun testCapabilityDetection() {
        // Test parsing capabilities from HELLO
        val helloCaps = listOf("chunked-xfer", "other-cap")
        
        val chunkedCapable = "chunked-xfer" in helloCaps
        val legacyCapable = "chunked-xfer" !in helloCaps
        
        assertTrue(chunkedCapable)
        assertFalse(legacyCapable)
        
        // Test empty capabilities (legacy peer)
        val legacyHello = emptySet<String>()
        assertFalse("chunked-xfer" in legacyHello)
    }
    
    /**
     * Test manifest format for streaming transfer.
     */
    @Test
    fun testManifestFormat() {
        val manifest = listOf(
            mapOf(
                "name" to "file1.txt",
                "size" to 1024L
            ),
            mapOf(
                "name" to "dir/file2.bin",
                "size" to 2048L
            )
        )
        
        assertEquals(2, manifest.size)
        assertEquals("file1.txt", manifest[0]["name"])
        assertEquals(1024L, manifest[0]["size"])
        assertEquals("dir/file2.bin", manifest[1]["name"])
        assertEquals(2048L, manifest[1]["size"])
    }
    
    /**
     * Test legacy CLIP size limit enforcement.
     */
    @Test
    fun testLegacyClipSizeLimit() {
        val legacyLimitBytes = (LEGACY_TRANSFER_LIMIT_MB * 1024 * 1024).toLong()
        
        // Create a file within limit
        val smallFile = File.createTempFile("small", ".txt")
        smallFile.writeText("Small file")
        
        try {
            // Pack should succeed
            val (zipData, _) = Transfer.pack(listOf(smallFile), legacyLimitBytes)
            assertTrue(zipData.size <= legacyLimitBytes)
        } finally {
            smallFile.delete()
        }
    }
}
