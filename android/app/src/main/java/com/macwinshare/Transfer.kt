package com.macwinshare

import android.content.ContentResolver
import android.net.Uri
import java.io.File
import java.io.InputStream
import java.nio.file.Files
import java.nio.file.Path
import java.util.zip.ZipEntry
import java.util.zip.ZipInputStream
import java.util.zip.ZipOutputStream

const val LEGACY_TRANSFER_LIMIT_MB = 128  // Conservative legacy limit
const val MAX_ZIP_MEMBER_SIZE = 100 * 1024 * 1024L  // 100 MB per file
const val MAX_ZIP_TOTAL_SIZE = 2L * 1024 * 1024 * 1024  // 2 GB total

/**
 * Result of streaming ZIP pack operation: destination path, total size, SHA-256 hash, manifest.
 */
data class PackResult(
    val destination: File,
    val size: Long,
    val sha256: String,
    val manifest: List<Map<String, Any>>
)

/**
 * File transfer utilities: packing selections into ZIP and extracting with safety.
 */
object Transfer {
    
    fun measure(paths: List<File>): Long {
        var total = 0L
        for (file in paths) {
            if (file.isFile) {
                total += file.length()
            } else if (file.isDirectory) {
                total += measureDir(file)
            }
        }
        return total
    }
    
    private fun measureDir(dir: File): Long {
        var total = 0L
        val stack = mutableListOf(dir)
        while (stack.isNotEmpty()) {
            val current = stack.removeAt(0)
            current.listFiles()?.forEach { child ->
                if (child.isFile) {
                    total += child.length()
                } else if (child.isDirectory) {
                    stack.add(child)
                }
            }
        }
        return total
    }
    
    /**
     * Pack files to a destination path, streaming ZIP output without reading into memory.
     * Computes and returns manifest, total size, and SHA-256 hash without loading the ZIP.
     * maxBytes: maximum total uncompressed size (legacy conservative limit).
     */
    fun packToPath(paths: List<File>, destination: File, maxBytes: Long): PackResult {
        if (paths.isEmpty()) {
            throw IllegalArgumentException("No files to send")
        }
        
        // Flatten and collect files
        val entries = mutableListOf<Pair<File, String>>()
        for (path in paths) {
            if (path.isFile) {
                entries.add(path to path.name)
            } else if (path.isDirectory) {
                collectDirFiles(path, "", entries)
            }
        }
        
        if (entries.isEmpty()) {
            throw IllegalArgumentException("Nothing to send")
        }
        
        // Check total size
        val rawTotal = entries.sumOf { it.first.length() }
        if (rawTotal > maxBytes) {
            throw IllegalArgumentException("Total size ${rawTotal / 1024 / 1024} MB exceeds limit ${maxBytes / 1024 / 1024} MB")
        }
        
        // Create ZIP and compute SHA-256 in a single pass
        val manifest = mutableListOf<Map<String, Any>>()
        val md = java.security.MessageDigest.getInstance("SHA-256")
        var totalSize = 0L
        
        destination.parentFile?.mkdirs()
        destination.outputStream().use { fos ->
            // Wrap output stream to compute SHA-256 as we write
            val digestOut = object : java.io.OutputStream() {
                override fun write(b: Int) {
                    fos.write(b)
                    md.update(b.toByte())
                    totalSize++
                }
                
                override fun write(b: ByteArray, off: Int, len: Int) {
                    fos.write(b, off, len)
                    md.update(b, off, len)
                    totalSize += len
                }
            }
            
            ZipOutputStream(digestOut).use { zos ->
                for ((file, arcName) in entries) {
                    try {
                        val entry = ZipEntry(arcName)
                        entry.size = file.length()
                        zos.putNextEntry(entry)
                        
                        file.inputStream().use { fis ->
                            fis.copyTo(zos, 8192)
                        }
                        
                        zos.closeEntry()
                        manifest.add(mapOf(
                            "name" to arcName,
                            "size" to file.length()
                        ))
                    } catch (e: Exception) {
                        destination.delete()
                        throw e
                    }
                }
            }
        }
        
        val sha256Hex = md.digest().joinToString("") { "%02x".format(it) }
        return PackResult(destination, totalSize, sha256Hex, manifest)
    }
    
    /**
     * Pack files into a ZIP archive. Returns (archive bytes, manifest).
     * maxBytes: maximum total uncompressed size (legacy conservative limit).
     */
    fun pack(paths: List<File>, maxBytes: Long): Pair<ByteArray, List<Map<String, Any>>> {
        if (paths.isEmpty()) {
            throw IllegalArgumentException("No files to send")
        }
        
        // Flatten and collect files
        val entries = mutableListOf<Pair<File, String>>()
        for (path in paths) {
            if (path.isFile) {
                entries.add(path to path.name)
            } else if (path.isDirectory) {
                collectDirFiles(path, "", entries)
            }
        }
        
        if (entries.isEmpty()) {
            throw IllegalArgumentException("Nothing to send")
        }
        
        // Check total size
        val rawTotal = entries.sumOf { it.first.length() }
        if (rawTotal > maxBytes) {
            throw IllegalArgumentException("Total size ${rawTotal / 1024 / 1024} MB exceeds limit ${maxBytes / 1024 / 1024} MB")
        }
        
        // Create ZIP
        val manifest = mutableListOf<Map<String, Any>>()
        val tempFile = File.createTempFile("mws", ".zip")
        
        try {
            tempFile.outputStream().use { fos ->
                ZipOutputStream(fos).use { zos ->
                    for ((file, arcName) in entries) {
                        try {
                            val entry = ZipEntry(arcName)
                            entry.size = file.length()
                            zos.putNextEntry(entry)
                            
                            file.inputStream().use { fis ->
                                fis.copyTo(zos, 8192)
                            }
                            
                            zos.closeEntry()
                            manifest.add(mapOf(
                                "name" to arcName,
                                "size" to file.length()
                            ))
                        } catch (e: Exception) {
                            // Skip unreadable files
                        }
                    }
                }
            }
            
            if (manifest.isEmpty()) {
                throw IllegalArgumentException("Every file in the selection was unreadable")
            }
            
            return tempFile.readBytes() to manifest
        } finally {
            tempFile.delete()
        }
    }
    
    private fun collectDirFiles(dir: File, prefix: String, entries: MutableList<Pair<File, String>>) {
        dir.listFiles()?.forEach { child ->
            val arcName = if (prefix.isEmpty()) child.name else "$prefix/${child.name}"
            if (child.isFile) {
                entries.add(child to arcName)
            } else if (child.isDirectory) {
                collectDirFiles(child, arcName, entries)
            }
        }
    }
    
    /**
     * Safely extract a ZIP archive from a file with bounded extraction.
     * Returns list of extracted top-level paths.
     * Enforces: max member count, per-member and total actual decompressed bytes,
     * canonical path containment, and duplicate output avoidance.
     *
     * @param archiveFile ZIP file to extract
     * @param destRoot destination directory
     * @param maxEntries maximum number of entries (default: 10000)
     * @param maxMemberBytes maximum decompressed bytes per member (default: 100 MB)
     * @param maxTotalBytes maximum total decompressed bytes (default: 2 GB)
     */
    fun unpackPath(
        archiveFile: File,
        destRoot: File,
        maxEntries: Int = 10000,
        maxMemberBytes: Long = MAX_ZIP_MEMBER_SIZE,
        maxTotalBytes: Long = MAX_ZIP_TOTAL_SIZE
    ): List<File> {
        if (!destRoot.exists()) {
            destRoot.mkdirs()
        }
        
        val written = mutableSetOf<String>()  // Track written paths to avoid duplicates
        val topLevel = mutableListOf<File>()
        var totalDecompressed = 0L
        var memberCount = 0
        
        try {
            // Build list of usable members in first pass
            val usableMembers = mutableListOf<Pair<String, File>>()  // (zipName, relPath)
            
            ZipInputStream(archiveFile.inputStream()).use { zis ->
                var entry: ZipEntry? = zis.nextEntry
                
                while (entry != null) {
                    memberCount++
                    if (memberCount > maxEntries) {
                        throw IllegalArgumentException("Archive contains too many files (>$maxEntries)")
                    }
                    
                    val safePath = safeMember(entry.name)
                    if (safePath != null) {
                        usableMembers.add(entry.name to safePath)
                    }
                    entry = zis.nextEntry
                }
            }
            
            if (usableMembers.isEmpty()) {
                throw IllegalArgumentException("Archive contained no usable files")
            }
            
            // Determine extraction structure
            val isSingle = usableMembers.size == 1
            val baseDir = if (isSingle) {
                destRoot
            } else {
                val roots = usableMembers.map { it.second.path.split(File.separator)[0] }.toSet()
                val folder = if (roots.size == 1) roots.first() else "Clipboard files"
                val base = uniquePath(destRoot, folder)
                base.mkdirs()
                topLevel.add(base)
                base
            }
            
            // Second pass: extract files with actual byte tracking
            ZipInputStream(archiveFile.inputStream()).use { zis ->
                val memberMap = usableMembers.associate { it.first to it.second }
                var entry: ZipEntry? = zis.nextEntry
                
                while (entry != null) {
                    val currentEntry = entry!!  // We know it's not null from while condition
                    val relPath = memberMap[currentEntry.name]
                    if (relPath != null) {
                        val target = File(baseDir, relPath.path)
                        
                        // Validate canonical path is within baseDir
                        val canonicalTarget = target.canonicalPath
                        val canonicalBase = baseDir.canonicalPath
                        if (!canonicalTarget.startsWith(canonicalBase + File.separator) && canonicalTarget != canonicalBase) {
                            entry = zis.nextEntry
                            continue
                        }
                        
                        // Avoid duplicate outputs
                        if (canonicalTarget !in written) {
                            target.parentFile?.mkdirs()
                            
                            try {
                                var memberDecompressed = 0L
                                target.outputStream().use { fos ->
                                    val buffer = ByteArray(8192)
                                    var bytesRead: Int
                                    while (zis.read(buffer).also { bytesRead = it } > 0) {
                                        memberDecompressed += bytesRead
                                        totalDecompressed += bytesRead
                                        
                                        // Check per-member limit
                                        if (memberDecompressed > maxMemberBytes) {
                                            throw IllegalArgumentException("Member ${currentEntry.name} exceeds max size of ${maxMemberBytes / 1024 / 1024} MB")
                                        }
                                        
                                        // Check total limit
                                        if (totalDecompressed > maxTotalBytes) {
                                            throw IllegalArgumentException("Total decompressed size exceeds limit of ${maxTotalBytes / 1024 / 1024} MB")
                                        }
                                        
                                        fos.write(buffer, 0, bytesRead)
                                    }
                                }
                                written.add(canonicalTarget)
                                if (isSingle) {
                                    topLevel.add(target)
                                }
                            } catch (e: Exception) {
                                // Try to clean up partial file
                                if (target.exists()) {
                                    target.delete()
                                }
                                throw e
                            }
                        }
                    }
                    entry = zis.nextEntry
                }
            }
        } catch (e: Exception) {
            // Clean up on failure
            for (path in written) {
                try {
                    File(path).delete()
                } catch (_: Exception) {}
            }
            throw e
        }
        
        if (written.isEmpty()) {
            throw IllegalArgumentException("No files could be written")
        }
        
        return topLevel.ifEmpty { written.map { File(it) } }
    }
    
    /**
     * Safely extract a ZIP archive with bounded extraction.
     * Returns list of extracted top-level paths.
     * Enforces: max member count, per-member and total actual decompressed bytes,
     * canonical path containment, and duplicate output avoidance.
     *
     * @param archive ZIP bytes to extract
     * @param destRoot destination directory
     * @param maxEntries maximum number of entries (default: 10000)
     * @param maxMemberBytes maximum decompressed bytes per member (default: 100 MB)
     * @param maxTotalBytes maximum total decompressed bytes (default: 2 GB)
     */
    fun unpack(
        archive: ByteArray,
        destRoot: File,
        maxEntries: Int = 10000,
        maxMemberBytes: Long = MAX_ZIP_MEMBER_SIZE,
        maxTotalBytes: Long = MAX_ZIP_TOTAL_SIZE
    ): List<File> {
        if (!destRoot.exists()) {
            destRoot.mkdirs()
        }
        
        val written = mutableSetOf<String>()  // Track written paths to avoid duplicates
        val topLevel = mutableListOf<File>()
        var totalDecompressed = 0L
        var memberCount = 0
        
        try {
            // Build list of usable members in first pass
            val usableMembers = mutableListOf<Pair<String, File>>()  // (zipName, relPath)
            
            ZipInputStream(archive.inputStream()).use { zis ->
                var entry: ZipEntry? = zis.nextEntry
                
                while (entry != null) {
                    memberCount++
                    if (memberCount > maxEntries) {
                        throw IllegalArgumentException("Archive contains too many files (>$maxEntries)")
                    }
                    
                    val safePath = safeMember(entry.name)
                    if (safePath != null) {
                        usableMembers.add(entry.name to safePath)
                    }
                    entry = zis.nextEntry
                }
            }
            
            if (usableMembers.isEmpty()) {
                throw IllegalArgumentException("Archive contained no usable files")
            }
            
            // Determine extraction structure
            val isSingle = usableMembers.size == 1
            val baseDir = if (isSingle) {
                destRoot
            } else {
                val roots = usableMembers.map { it.second.path.split(File.separator)[0] }.toSet()
                val folder = if (roots.size == 1) roots.first() else "Clipboard files"
                val base = uniquePath(destRoot, folder)
                base.mkdirs()
                topLevel.add(base)
                base
            }
            
            // Second pass: extract files with actual byte tracking
            ZipInputStream(archive.inputStream()).use { zis ->
                val memberMap = usableMembers.associate { it.first to it.second }
                var entry: ZipEntry? = zis.nextEntry
                
                while (entry != null) {
                    val currentEntry = entry!!  // We know it's not null from while condition
                    val relPath = memberMap[currentEntry.name]
                    if (relPath != null) {
                        val target = File(baseDir, relPath.path)
                        
                        // Validate canonical path is within baseDir
                        val canonicalTarget = target.canonicalPath
                        val canonicalBase = baseDir.canonicalPath
                        if (!canonicalTarget.startsWith(canonicalBase + File.separator) && canonicalTarget != canonicalBase) {
                            entry = zis.nextEntry
                            continue
                        }
                        
                        // Avoid duplicate outputs
                        if (canonicalTarget !in written) {
                            target.parentFile?.mkdirs()
                            
                            try {
                                var memberDecompressed = 0L
                                target.outputStream().use { fos ->
                                    val buffer = ByteArray(8192)
                                    var bytesRead: Int
                                    while (zis.read(buffer).also { bytesRead = it } > 0) {
                                        memberDecompressed += bytesRead
                                        totalDecompressed += bytesRead
                                        
                                        // Check per-member limit
                                        if (memberDecompressed > maxMemberBytes) {
                                            throw IllegalArgumentException("Member ${currentEntry.name} exceeds max size of ${maxMemberBytes / 1024 / 1024} MB")
                                        }
                                        
                                        // Check total limit
                                        if (totalDecompressed > maxTotalBytes) {
                                            throw IllegalArgumentException("Total decompressed size exceeds limit of ${maxTotalBytes / 1024 / 1024} MB")
                                        }
                                        
                                        fos.write(buffer, 0, bytesRead)
                                    }
                                }
                                written.add(canonicalTarget)
                                if (isSingle) {
                                    topLevel.add(target)
                                }
                            } catch (e: Exception) {
                                // Preserve the original safety exception; Android logging is unavailable in JVM tests.
                                // Try to clean up partial file
                                if (target.exists()) {
                                    target.delete()
                                }
                                throw e
                            }
                        }
                    }
                    entry = zis.nextEntry
                }
            }
        } catch (e: Exception) {
            // Clean up on failure
            for (path in written) {
                try {
                    File(path).delete()
                } catch (_: Exception) {}
            }
            throw e
        }
        
        if (written.isEmpty()) {
            throw IllegalArgumentException("No files could be written")
        }
        
        return topLevel.ifEmpty { written.map { File(it) } }
    }
    
    /**
     * Safely convert ZIP member name to relative path, preventing traversal attacks.
     * Returns null to skip directory entries or suspicious names.
     */
    private fun safeMember(name: String): File? {
        val normalized = name.replace("\\\\", "/")
        if (normalized.endsWith("/")) {
            return null  // Directory entry; skip
        }
        
        var parts = normalized.split("/")
            .filter { it.isNotEmpty() && it != "." }
        
        if (parts.any { it == ".." }) {
            return null  // Traversal attempt
        }
        
        if (parts.isEmpty()) {
            return null
        }
        
        // Clean each component
        parts = parts.map { sanitizeFilename(it) }
        
        return File(parts.joinToString(File.separator))
    }
    
    private fun sanitizeFilename(name: String): String {
        var sanitized = name
        val badChars = setOf('<', '>', ':', '"', '|', '?', '*', '\u0000')
        sanitized = sanitized.map { c -> if (c in badChars || c.code < 32) '_' else c }.joinToString("")
        sanitized = sanitized.trim().trimEnd('.')
        return sanitized.ifEmpty { "unnamed" }
    }
    
    private fun uniquePath(dir: File, name: String): File {
        val candidate = File(dir, name)
        if (!candidate.exists()) {
            return candidate
        }
        
        val dotIndex = name.lastIndexOf('.')
        val (stem, suffix) = if (dotIndex > 0) {
            name.substring(0, dotIndex) to name.substring(dotIndex)
        } else {
            name to ""
        }
        
        for (i in 2..9999) {
            val newName = "$stem ($i)$suffix"
            val candidate2 = File(dir, newName)
            if (!candidate2.exists()) {
                return candidate2
            }
        }
        
        throw IllegalStateException("Could not find a free filename")
    }
}
