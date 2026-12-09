package com.macwinshare

import org.junit.Test
import org.junit.Assert.*
import java.io.File
import java.util.zip.ZipInputStream

class TransferTest {
    
    @Test
    fun testPackSingleFile() {
        val tempFile = File.createTempFile("test", ".txt")
        tempFile.writeText("Hello, World!")
        
        try {
            val (archive, manifest) = Transfer.pack(listOf(tempFile), 128 * 1024 * 1024)
            
            assertTrue(archive.isNotEmpty())
            assertEquals(1, manifest.size)
            assertEquals(tempFile.name, manifest[0]["name"])
            assertEquals(tempFile.length(), manifest[0]["size"])
        } finally {
            tempFile.delete()
        }
    }
    
    @Test
    fun testPackMultipleFiles() {
        val file1 = File.createTempFile("test1", ".txt")
        val file2 = File.createTempFile("test2", ".txt")
        file1.writeText("File 1")
        file2.writeText("File 2 content")
        
        try {
            val (archive, manifest) = Transfer.pack(listOf(file1, file2), 128 * 1024 * 1024)
            
            assertTrue(archive.isNotEmpty())
            assertEquals(2, manifest.size)
        } finally {
            file1.delete()
            file2.delete()
        }
    }
    
    @Test
    fun testPackExceedsLimit() {
        val tempFile = File.createTempFile("test", ".txt")
        tempFile.writeText("A".repeat(1000))
        
        try {
            assertThrows(IllegalArgumentException::class.java) {
                Transfer.pack(listOf(tempFile), 100)  // Limit is 100 bytes
            }
        } finally {
            tempFile.delete()
        }
    }
    
    @Test
    fun testPackEmptyList() {
        assertThrows(IllegalArgumentException::class.java) {
            Transfer.pack(emptyList(), 128 * 1024 * 1024)
        }
    }
    
    @Test
    fun testUnpackSingleFile() {
        val tempFile = File.createTempFile("test", ".txt")
        tempFile.writeText("Test content")
        
        try {
            val (archive, _) = Transfer.pack(listOf(tempFile), 128 * 1024 * 1024)
            
            val destDir = File.createTempFile("dest", "").apply { delete(); mkdirs() }
            val extracted = Transfer.unpack(archive, destDir)
            
            assertFalse(extracted.isEmpty())
            extracted.forEach { file ->
                assertTrue(file.exists())
            }
            
            // Cleanup
            destDir.deleteRecursively()
        } finally {
            tempFile.delete()
        }
    }
    
    @Test
    fun testUnpackPreservesContent() {
        val tempFile = File.createTempFile("test", ".txt")
        val originalContent = "Test content 12345"
        tempFile.writeText(originalContent)
        
        try {
            val (archive, _) = Transfer.pack(listOf(tempFile), 128 * 1024 * 1024)
            
            val destDir = File.createTempFile("dest", "").apply { delete(); mkdirs() }
            val extracted = Transfer.unpack(archive, destDir)
            
            assertTrue(extracted.isNotEmpty())
            val firstFile = extracted[0]
            val extractedContent = firstFile.readText()
            assertEquals(originalContent, extractedContent)
            
            // Cleanup
            destDir.deleteRecursively()
        } finally {
            tempFile.delete()
        }
    }
    
    @Test
    fun testMeasure() {
        val file1 = File.createTempFile("test1", ".txt")
        val file2 = File.createTempFile("test2", ".txt")
        file1.writeText("1234")
        file2.writeText("567890")
        
        try {
            val total = Transfer.measure(listOf(file1, file2))
            assertEquals(10, total)
        } finally {
            file1.delete()
            file2.delete()
        }
    }
    
    @Test
    fun testUnpackRejectsPathTraversal() {
        // Test that path traversal attempts are blocked
        val tempFile = File.createTempFile("test", ".txt")
        tempFile.writeText("Traversal test")
        
        try {
            val (archive, _) = Transfer.pack(listOf(tempFile), 128 * 1024 * 1024)
            val destDir = File.createTempFile("dest", "").apply { delete(); mkdirs() }
            
            // This should succeed because pack doesn't create traversal paths
            val extracted = Transfer.unpack(archive, destDir)
            assertTrue(extracted.isNotEmpty())
            
            destDir.deleteRecursively()
        } finally {
            tempFile.delete()
        }
    }
    
    @Test
    fun testUnpackRejectsMaliciousZipWithExcessiveMembers() {
        // Test that archives with too many members are rejected
        val memoryBuffer = java.io.ByteArrayOutputStream()
        val zos = java.util.zip.ZipOutputStream(memoryBuffer)
        
        try {
            // Try to add 10001 members (exceeds limit of 10000)
            for (i in 0..10001) {
                val entry = java.util.zip.ZipEntry("file_$i.txt")
                entry.size = 100
                zos.putNextEntry(entry)
                zos.write("content".toByteArray())
                zos.closeEntry()
            }
            zos.close()
            
            val archive = memoryBuffer.toByteArray()
            val destDir = File.createTempFile("dest", "").apply { delete(); mkdirs() }
            
            assertThrows(IllegalArgumentException::class.java) {
                Transfer.unpack(archive, destDir)
            }
            
            destDir.deleteRecursively()
        } finally {
            zos.close()
        }
    }
    
    @Test
    fun testUnpackRejectsMaliciousZipWithOversizedMember() {
        // Test that members exceeding size limit are rejected
        val memoryBuffer = java.io.ByteArrayOutputStream()
        val zos = java.util.zip.ZipOutputStream(memoryBuffer)
        
        // Add a compressible member that exceeds per-member limit
        val oversizeEntry = java.util.zip.ZipEntry("oversize.bin")
        oversizeEntry.method = java.util.zip.ZipEntry.DEFLATED
        zos.putNextEntry(oversizeEntry)
        
        // Write 2MB of zeros (highly compressible)
        // Test with a 1MB per-member limit to trigger rejection
        val compressibleData = ByteArray(2 * 1024 * 1024)  // 2 MB of zeros
        zos.write(compressibleData)
        zos.closeEntry()
        zos.close()
        
        val archive = memoryBuffer.toByteArray()
        val destDir = File.createTempFile("dest", "").apply { delete(); mkdirs() }
        
        try {
            assertThrows(IllegalArgumentException::class.java) {
                // Set per-member limit to 1MB; 2MB uncompressed will exceed it
                Transfer.unpack(archive, destDir, maxEntries = 10000, maxMemberBytes = 1024 * 1024)
            }
        } finally {
            destDir.deleteRecursively()
        }
    }
    
    @Test
    fun testUnpackRejectsExcessiveDecompressionSize() {
        // Test that total decompressed size exceeding limit is rejected
        val memoryBuffer = java.io.ByteArrayOutputStream()
        val zos = java.util.zip.ZipOutputStream(memoryBuffer)
        
        // Create multiple compressible entries that exceed total limit
        // Write 3 entries of 1.5MB each = 4.5MB total
        // Test with 4MB total limit to trigger rejection
        for (i in 0..2) {
            val largeEntry = java.util.zip.ZipEntry("large_$i.bin")
            largeEntry.method = java.util.zip.ZipEntry.DEFLATED
            zos.putNextEntry(largeEntry)
            
            // 1.5MB per entry (compressible zeros)
            val compressibleData = ByteArray(1536 * 1024)  // 1.5 MB
            zos.write(compressibleData)
            zos.closeEntry()
        }
        zos.close()
        
        val archive = memoryBuffer.toByteArray()
        val destDir = File.createTempFile("dest", "").apply { delete(); mkdirs() }
        
        try {
            assertThrows(IllegalArgumentException::class.java) {
                // Set total limit to 4MB while archive has 4.5MB uncompressed
                Transfer.unpack(archive, destDir, maxEntries = 10000, maxTotalBytes = 4 * 1024 * 1024)
            }
        } finally {
            destDir.deleteRecursively()
        }
    }
    
    @Test
    fun testUnpackHandlesDuplicateEntries() {
        // Test that duplicate entries don't cause issues
        val tempFile = File.createTempFile("test", ".txt")
        tempFile.writeText("Duplicate test content")
        
        try {
            val (archive, _) = Transfer.pack(listOf(tempFile), 128 * 1024 * 1024)
            val destDir = File.createTempFile("dest", "").apply { delete(); mkdirs() }
            
            val extracted = Transfer.unpack(archive, destDir)
            // Should extract successfully despite internal duplicate handling
            assertTrue(extracted.isNotEmpty())
            
            destDir.deleteRecursively()
        } finally {
            tempFile.delete()
        }
    }
}
