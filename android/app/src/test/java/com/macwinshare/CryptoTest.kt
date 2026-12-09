package com.macwinshare

import org.junit.Test
import org.junit.Assert.*

class CryptoTest {
    
    @Test
    fun testHKDFDeterministic() {
        val secret = "test_secret_12345".toByteArray()
        val info = "test_info".toByteArray()
        val key1 = Crypto.hkdf(secret, info, 32)
        val key2 = Crypto.hkdf(secret, info, 32)
        
        assertArrayEquals(key1, key2)
    }
    
    @Test
    fun testDeriveKeyLength() {
        val secret = "test_secret_12345"
        val key = Crypto.deriveKey(secret)
        assertEquals(32, key.size)
    }
    
    @Test
    fun testFingerprintFormat() {
        val secret = "test_secret_12345"
        val fingerprint = Crypto.fingerprint(secret)
        
        val parts = fingerprint.split("-")
        assertEquals(4, parts.size)
        parts.forEach { part ->
            assertEquals(4, part.length)
            part.forEach { char ->
                assertTrue(char in '0'..'9' || char in 'A'..'F')
            }
        }
    }
    
    @Test
    fun testFingerprintDeterministic() {
        val secret = "test_secret_12345"
        val fp1 = Crypto.fingerprint(secret)
        val fp2 = Crypto.fingerprint(secret)
        assertEquals(fp1, fp2)
    }
    
    @Test
    fun testSealAndOpen() {
        val key = ByteArray(32) { it.toByte() }
        val plaintext = "Hello, World!".toByteArray()
        val aad = "additional".toByteArray()
        
        val sealed = Crypto.seal(key, plaintext, aad)
        
        // Check structure: nonce (12) + ciphertext + tag (16)
        assertTrue(sealed.size > plaintext.size)
        assertTrue(sealed.size >= Crypto.NONCE_LEN + Crypto.TAG_LEN)
        
        val decrypted = Crypto.openSealed(key, sealed, aad)
        assertArrayEquals(plaintext, decrypted)
    }
    
    @Test
    fun testSealNoAAD() {
        val key = ByteArray(32) { it.toByte() }
        val plaintext = "No AAD".toByteArray()
        
        val sealed = Crypto.seal(key, plaintext)
        val decrypted = Crypto.openSealed(key, sealed)
        assertArrayEquals(plaintext, decrypted)
    }
    
    @Test
    fun testOpenWithWrongKey() {
        val key1 = ByteArray(32) { it.toByte() }
        val key2 = ByteArray(32) { (it + 1).toByte() }
        val plaintext = "Secret message".toByteArray()
        
        val sealed = Crypto.seal(key1, plaintext)
        
        assertThrows(DecryptError::class.java) {
            Crypto.openSealed(key2, sealed)
        }
    }
    
    @Test
    fun testOpenTamperedData() {
        val key = ByteArray(32) { it.toByte() }
        val plaintext = "Secret message".toByteArray()
        
        val sealed = Crypto.seal(key, plaintext).toMutableList()
        // Tamper with the ciphertext
        sealed[20] = (sealed[20].toInt() xor 0xFF).toByte()
        
        assertThrows(DecryptError::class.java) {
            Crypto.openSealed(key, sealed.toByteArray())
        }
    }
    
    @Test
    fun testOpenFrameTooShort() {
        val key = ByteArray(32) { it.toByte() }
        val tooShort = ByteArray(10)
        
        assertThrows(DecryptError::class.java) {
            Crypto.openSealed(key, tooShort)
        }
    }
    
    @Test
    fun testLargePayload() {
        val key = ByteArray(32) { it.toByte() }
        val largePayload = ByteArray(1024 * 1024) { (it % 256).toByte() }
        
        val sealed = Crypto.seal(key, largePayload)
        val decrypted = Crypto.openSealed(key, sealed)
        assertArrayEquals(largePayload, decrypted)
    }
}
