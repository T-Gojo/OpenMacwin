package com.macwinshare

import com.google.gson.Gson
import com.google.gson.JsonObject
import java.io.InputStream
import java.io.OutputStream
import java.nio.ByteBuffer

const val PROTOCOL_VERSION = 1
const val MAGIC = "MWS1"

// Message types
const val MSG_HELLO = "hello"
const val MSG_CLIP = "clip"
const val MSG_PING = "ping"
const val MSG_PONG = "pong"
const val MSG_BYE = "bye"
const val MSG_INPUT = "input"
const val MSG_XFER_START = "xfer_start"
const val MSG_XFER_CHUNK = "xfer_chunk"
const val MSG_XFER_FINISH = "xfer_finish"
const val MSG_XFER_CANCEL = "xfer_cancel"

// Clipboard payload kinds
const val KIND_TEXT = "text"
const val KIND_IMAGE = "image"
const val KIND_FILES = "files"

/**
 * Represents a MWSD/MWS1 protocol message with type, header fields, and body.
 */
data class Message(
    val type: String,
    val header: MutableMap<String, Any> = mutableMapOf(),
    val body: ByteArray = ByteArray(0)
) {
    fun get(key: String, default: Any? = null): Any? = header.getOrDefault(key, default)
    fun getString(key: String, default: String = ""): String = (header[key] as? String) ?: default
    fun getInt(key: String, default: Int = 0): Int = when (val v = header[key]) {
        is Number -> v.toInt()
        else -> default
    }
    fun getLong(key: String, default: Long = 0L): Long = when (val v = header[key]) {
        is Number -> v.toLong()
        else -> default
    }
    
    override fun equals(other: Any?): Boolean {
        if (this === other) return true
        if (other !is Message) return false
        if (type != other.type) return false
        if (header != other.header) return false
        if (!body.contentEquals(other.body)) return false
        return true
    }

    override fun hashCode(): Int {
        var result = type.hashCode()
        result = 31 * result + header.hashCode()
        result = 31 * result + body.contentHashCode()
        return result
    }
}

open class ProtocolError(message: String, cause: Exception? = null) : Exception(message, cause)
class PayloadTooLarge(message: String) : ProtocolError(message)

/**
 * Protocol codec for MWSD/MWS1.
 * Frame format: MAGIC (4) | sealed_len (4) | sealed (variable)
 * sealed = nonce (12) | ciphertext | tag (16)
 * plaintext = header_len (4) | header (JSON) | body (raw bytes)
 */
object Protocol {
    private val gson = Gson()
    
    /**
     * Encode a message into a frame: MAGIC | sealed_len | sealed
     */
    fun encode(msg: Message, key: ByteArray): ByteArray {
        val header = msg.header.toMutableMap()
        header["type"] = msg.type
        header["v"] = PROTOCOL_VERSION
        
        val headerJson = gson.toJson(header)
        val headerBytes = headerJson.toByteArray(Charsets.UTF_8)
        
        // Plaintext = header_len (4) | header_bytes | body
        val headerLenBytes = ByteBuffer.allocate(4).putInt(headerBytes.size).array()
        val plaintext = headerLenBytes + headerBytes + msg.body
        
        // Seal with AAD = MAGIC
        val sealed = Crypto.seal(key, plaintext, MAGIC.toByteArray(Charsets.UTF_8))
        
        // Frame = MAGIC (4) | sealed_len (4) | sealed
        val magicBytes = MAGIC.toByteArray(Charsets.UTF_8)
        val sealedLenBytes = ByteBuffer.allocate(4).putInt(sealed.size).array()
        
        return magicBytes + sealedLenBytes + sealed
    }
    
    /**
     * Decode a frame from the input stream.
     * max_bytes controls the maximum payload size to prevent DoS.
     */
    fun readMessage(input: InputStream, key: ByteArray, maxBytes: Int): Message {
        // Read header: MAGIC (4) | sealed_len (4)
        // readExactly, not a single read(): a TCP read may return fewer bytes
        // than asked when the 8-byte header straddles two segments, and that
        // short read used to be reported as a broken frame and drop the link.
        val headerBuf = try {
            readExactly(input, 8)
        } catch (e: ProtocolError) {
            throw ProtocolError("Could not read frame header", e)
        }
        
        val magicStr = String(headerBuf.sliceArray(0..3), Charsets.UTF_8)
        if (magicStr != MAGIC) {
            throw ProtocolError("Bad magic: $magicStr - not a MacWinShare peer")
        }
        
        val sealedLen = ByteBuffer.wrap(headerBuf.sliceArray(4..7)).int
        if (sealedLen < 0 || sealedLen > maxBytes + 65536) {
            throw PayloadTooLarge("Peer announced $sealedLen bytes")
        }
        
        // Read sealed data
        val sealed = readExactly(input, sealedLen)
        
        // Decrypt
        val plaintext = try {
            Crypto.openSealed(key, sealed, MAGIC.toByteArray(Charsets.UTF_8))
        } catch (e: DecryptError) {
            throw ProtocolError("Decryption failed", e)
        }
        
        // Parse plaintext: header_len (4) | header | body
        val headerLenBytes = plaintext.sliceArray(0..3)
        val headerLen = ByteBuffer.wrap(headerLenBytes).int
        
        val headerBytes = plaintext.sliceArray(4 until (4 + headerLen))
        val headerJson = String(headerBytes, Charsets.UTF_8)
        
        val body = if (4 + headerLen < plaintext.size) {
            plaintext.sliceArray((4 + headerLen) until plaintext.size)
        } else {
            ByteArray(0)
        }
        
        val headerObj = gson.fromJson(headerJson, JsonObject::class.java)
        val headerMap = mutableMapOf<String, Any>()
        for ((key, value) in headerObj.entrySet()) {
            headerMap[key] = when {
                value.isJsonPrimitive -> {
                    val prim = value.asJsonPrimitive
                    when {
                        prim.isBoolean -> prim.asBoolean
                        prim.isNumber -> prim.asNumber
                        else -> prim.asString
                    }
                }
                value.isJsonArray -> value.asJsonArray
                value.isJsonObject -> value.asJsonObject
                else -> value
            }
        }
        
        val msgType = (headerMap.remove("type") as? String)
            ?: throw ProtocolError("Message header has no type")
        
        return Message(msgType, headerMap, body)
    }
    
    /**
     * Decode one complete frame held in memory.
     * one MWS1 frame, byte for byte as on a TCP stream). Trailing bytes are an
     * error: they would mean the sender framed something we did not read.
     */
    fun decodeFrame(frame: ByteArray, key: ByteArray, maxBytes: Int): Message {
        val input = java.io.ByteArrayInputStream(frame)
        val msg = readMessage(input, key, maxBytes)
        if (input.available() != 0) throw ProtocolError("Trailing bytes after frame")
        return msg
    }

    /**
     * Write a message to the output stream.
     */
    fun writeMessage(output: OutputStream, msg: Message, key: ByteArray) {
        val frame = encode(msg, key)
        output.write(frame)
        output.flush()
    }
    
    /**
     * Read exactly n bytes from input, throwing if EOF is reached.
     */
    private fun readExactly(input: InputStream, n: Int): ByteArray {
        val buf = ByteArray(n)
        var offset = 0
        while (offset < n) {
            val read = input.read(buf, offset, n - offset)
            if (read <= 0) {
                throw ProtocolError("Peer closed connection")
            }
            offset += read
        }
        return buf
    }
}
