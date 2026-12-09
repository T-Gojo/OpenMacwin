package com.macwinshare

import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import kotlin.math.min

/**
 * Cryptographic operations for MWSD/MWS1 protocol.
 * Uses HKDF-SHA256 for key derivation and AES-256-GCM for authenticated encryption.
 * No third-party crypto libraries; relies on javax.crypto (built-in).
 */
object Crypto {
    private const val SALT = "macwinshare/v1/salt"
    private const val INFO_AEAD = "macwinshare/v1/aead-key"
    private const val INFO_FINGERPRINT = "macwinshare/v1/fingerprint"
    
    const val NONCE_LEN = 12
    const val TAG_LEN = 16
    const val KEY_LEN = 32  // AES-256
    
    /**
     * HKDF-SHA256 key derivation function.
     * Implements RFC 5869 using only hashlib (HMAC-SHA256).
     */
    fun hkdf(secret: ByteArray, info: ByteArray, length: Int = 32): ByteArray {
        val hmac = javax.crypto.Mac.getInstance("HmacSHA256")
        
        // PRK = HMAC-Hash(salt, IKM)
        val saltBytes = SALT.toByteArray(Charsets.UTF_8)
        hmac.init(SecretKeySpec(saltBytes, 0, saltBytes.size, "HmacSHA256"))
        val prk = hmac.doFinal(secret)
        
        // Expand
        val out = ByteArray(length)
        var block = ByteArray(0)
        var offset = 0
        var counter = 1
        
        while (offset < length) {
            hmac.init(SecretKeySpec(prk, 0, prk.size, "HmacSHA256"))
            hmac.update(block)
            hmac.update(info)
            hmac.update(counter.toByte())
            block = hmac.doFinal()
            
            val copyLen = min(block.size, length - offset)
            System.arraycopy(block, 0, out, offset, copyLen)
            offset += copyLen
            counter++
        }
        
        return out
    }
    
    /**
     * Derive the AES-256-GCM encryption key from a pairing secret.
     */
    fun deriveKey(secret: String): ByteArray {
        return hkdf(secret.trim().toByteArray(Charsets.UTF_8), INFO_AEAD.toByteArray(Charsets.UTF_8), 32)
    }
    
    /**
     * Generate a short, non-reversible fingerprint for the pairing secret.
     * Useful for manual verification without exposing the full secret.
     */
    fun fingerprint(secret: String): String {
        val digest = hkdf(secret.trim().toByteArray(Charsets.UTF_8), INFO_FINGERPRINT.toByteArray(Charsets.UTF_8), 8)
        val hexed = digest.joinToString("") { "%02X".format(it) }
        return listOf(
            hexed.substring(0, 4),
            hexed.substring(4, 8),
            hexed.substring(8, 12),
            hexed.substring(12, 16)
        ).joinToString("-")
    }
    
    /**
     * AES-256-GCM encryption: returns nonce || ciphertext || tag.
     */
    fun seal(key: ByteArray, plaintext: ByteArray, aad: ByteArray = ByteArray(0)): ByteArray {
        require(key.size == KEY_LEN) { "Key must be 32 bytes" }
        
        val nonce = ByteArray(NONCE_LEN)
        SecureRandom().nextBytes(nonce)
        
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        val keySpec = SecretKeySpec(key, 0, key.size, "AES")
        val gcmSpec = GCMParameterSpec(TAG_LEN * 8, nonce)
        
        cipher.init(Cipher.ENCRYPT_MODE, keySpec, gcmSpec)
        cipher.updateAAD(aad)
        val ciphertext = cipher.doFinal(plaintext)
        
        return nonce + ciphertext
    }
    
    /**
     * AES-256-GCM decryption: expects nonce || ciphertext || tag.
     * Throws DecryptError on authentication failure.
     */
    fun openSealed(key: ByteArray, blob: ByteArray, aad: ByteArray = ByteArray(0)): ByteArray {
        try {
            require(key.size == KEY_LEN) { "Key must be 32 bytes" }
            require(blob.size >= NONCE_LEN + TAG_LEN) { "Frame too short" }
        } catch (e: IllegalArgumentException) {
            throw DecryptError(e.message ?: "Invalid frame", e)
        }
        
        val nonce = blob.sliceArray(0 until NONCE_LEN)
        val body = blob.sliceArray(NONCE_LEN until blob.size)
        
        return try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            val keySpec = SecretKeySpec(key, 0, key.size, "AES")
            val gcmSpec = GCMParameterSpec(TAG_LEN * 8, nonce)
            
            cipher.init(Cipher.DECRYPT_MODE, keySpec, gcmSpec)
            cipher.updateAAD(aad)
            cipher.doFinal(body)
        } catch (e: Exception) {
            throw DecryptError("Authentication failed (wrong pairing secret?)", e)
        }
    }
}

class DecryptError(message: String, cause: Exception? = null) : Exception(message, cause)
