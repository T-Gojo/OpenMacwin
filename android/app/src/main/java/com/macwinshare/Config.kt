package com.macwinshare

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Log
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import com.google.gson.Gson
import com.google.gson.GsonBuilder
import java.security.SecureRandom
import java.util.UUID

/**
 * Configuration persistence with Android Keystore-backed encryption.
 * Stores pairing secrets, device info, and peer list securely.
 */
object ConfigManager {
    private const val TAG = "ConfigManager"
    private const val PREFS_FILE = "macwinshare_config"
    private const val KEY_DEVICE_ID = "device_id"
    private const val KEY_DEVICE_NAME = "device_name"
    private const val KEY_SECRET = "secret"
    private const val KEY_TCP_PORT = "tcp_port"
    private const val KEY_UDP_PORT = "udp_port"
    private const val KEY_SYNC_TEXT = "sync_text"
    private const val KEY_SYNC_FILES = "sync_files"
    private const val KEY_SYNC_IMAGES = "sync_images"
    private const val KEY_SEND_ENABLED = "send_enabled"
    private const val KEY_RECEIVE_ENABLED = "receive_enabled"
    private const val KEY_MAX_PAYLOAD_MB = "max_payload_mb"
    private const val KEY_PEERS = "peers"
    private const val KEY_ALLOWED_NETWORKS = "allowed_networks"
    private const val KEY_TRUSTED_PEER_IDS = "trusted_peer_ids"
    private const val KEY_STATIC_PEERS = "static_peers"
    
    private const val TCP_PORT = 45789
    private const val UDP_PORT = 45788
    private const val DEFAULT_MAX_PAYLOAD_MB = 128
    
    private val gson = GsonBuilder().create()
    
    /**
     * Load configuration from encrypted shared preferences.
     * Generates new device_id, device_name, and secret if not present.
     */
    fun loadConfig(context: Context): Config {
        val prefs = getEncryptedPrefs(context)
        
        // Load or generate device_id
        val deviceId = if (prefs.contains(KEY_DEVICE_ID)) {
            prefs.getString(KEY_DEVICE_ID, "")!!
        } else {
            UUID.randomUUID().toString().substring(0, 16)
        }
        
        // Load or generate device_name
        val deviceName = if (prefs.contains(KEY_DEVICE_NAME)) {
            prefs.getString(KEY_DEVICE_NAME, "")!!
        } else {
            generateDeviceName(context)
        }
        
        // Load or generate secret
        val secret = if (prefs.contains(KEY_SECRET)) {
            prefs.getString(KEY_SECRET, "")!!
        } else {
            generateSecret()
        }
        
        val config = Config(
            deviceId = deviceId,
            deviceName = deviceName,
            secret = secret,
            tcpPort = prefs.getInt(KEY_TCP_PORT, TCP_PORT),
            udpPort = prefs.getInt(KEY_UDP_PORT, UDP_PORT),
            syncText = prefs.getBoolean(KEY_SYNC_TEXT, true),
            syncImages = prefs.getBoolean(KEY_SYNC_IMAGES, true),
            syncFiles = prefs.getBoolean(KEY_SYNC_FILES, true),
            sendEnabled = prefs.getBoolean(KEY_SEND_ENABLED, true),
            receiveEnabled = prefs.getBoolean(KEY_RECEIVE_ENABLED, true),
            maxPayloadMb = prefs.getInt(KEY_MAX_PAYLOAD_MB, DEFAULT_MAX_PAYLOAD_MB),
            peers = parsePeersList(prefs.getString(KEY_PEERS, "[]") ?: "[]"),
            allowedNetworks = parseNetworkList(prefs.getString(KEY_ALLOWED_NETWORKS, "[]") ?: "[]"),
            trustedPeerIds = parsePeersList(prefs.getString(KEY_TRUSTED_PEER_IDS, "[]") ?: "[]"),
            staticPeers = parseStaticPeers(prefs.getString(KEY_STATIC_PEERS, "{}") ?: "{}")
        )
        
        // Save if we generated anything new
        if (!prefs.contains(KEY_DEVICE_ID) || !prefs.contains(KEY_SECRET)) {
            saveConfig(context, config)
        }
        
        return config
    }
    
    /**
     * Save configuration to encrypted shared preferences.
     */
    fun saveConfig(context: Context, config: Config) {
        val prefs = getEncryptedPrefs(context)
        prefs.edit().apply {
            putString(KEY_DEVICE_ID, config.deviceId)
            putString(KEY_DEVICE_NAME, config.deviceName)
            putString(KEY_SECRET, config.secret)
            putInt(KEY_TCP_PORT, config.tcpPort)
            putInt(KEY_UDP_PORT, config.udpPort)
            putBoolean(KEY_SYNC_TEXT, config.syncText)
            putBoolean(KEY_SYNC_IMAGES, config.syncImages)
            putBoolean(KEY_SYNC_FILES, config.syncFiles)
            putBoolean(KEY_SEND_ENABLED, config.sendEnabled)
            putBoolean(KEY_RECEIVE_ENABLED, config.receiveEnabled)
            putInt(KEY_MAX_PAYLOAD_MB, config.maxPayloadMb)
            putString(KEY_PEERS, gson.toJson(config.peers))
            putString(KEY_ALLOWED_NETWORKS, gson.toJson(config.allowedNetworks))
            putString(KEY_TRUSTED_PEER_IDS, gson.toJson(config.trustedPeerIds))
            putString(KEY_STATIC_PEERS, gson.toJson(config.staticPeers))
            apply()
        }
        Log.d(TAG, "Config saved: device=${ config.deviceName}, secret_fingerprint=${Crypto.fingerprint(config.secret)}")
    }
    
    fun updateSecret(context: Context, newSecret: String) {
        val config = loadConfig(context)
        config.secret = newSecret
        saveConfig(context, config)
    }
    
    /**
     * Apply a scanned pairing link (docs/PAIRING.md) in one write:
     * the shared pairing code and approval of the computer that showed the code.
     */
    fun applyPairing(context: Context, code: String, approveId: String) {
        val config = loadConfig(context)
        config.secret = code
        if (approveId.isNotBlank() && approveId !in config.peers) config.peers.add(approveId)
        saveConfig(context, config)
    }

    fun updatePeers(context: Context, peers: List<String>) {
        val config = loadConfig(context)
        config.peers = peers.toMutableList()
        saveConfig(context, config)
    }
    
    fun updateAllowedNetworks(context: Context, networks: List<String>) {
        val config = loadConfig(context)
        config.allowedNetworks = networks.toMutableList()
        saveConfig(context, config)
    }
    
    fun updateTrustedPeerIds(context: Context, peerIds: List<String>) {
        val config = loadConfig(context)
        config.trustedPeerIds = peerIds.toMutableList()
        saveConfig(context, config)
    }
    
    fun updateStaticPeers(context: Context, staticPeers: Map<String, Pair<String, Int>>) {
        val config = loadConfig(context)
        config.staticPeers = staticPeers.toMutableMap()
        saveConfig(context, config)
    }
    
    private fun getEncryptedPrefs(context: Context): android.content.SharedPreferences {
        return try {
            val masterKey = MasterKey.Builder(context)
                .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
                .build()
            
            EncryptedSharedPreferences.create(
                context,
                PREFS_FILE,
                masterKey,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
            )
        } catch (e: Exception) {
            Log.e(TAG, "FATAL: Failed to create EncryptedSharedPreferences. Cannot store secret in plaintext.", e)
            throw IllegalStateException("Encrypted preferences unavailable; cannot safely store configuration", e)
        }
    }
    
    private fun generateSecret(): String {
        val alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  // no look-alikes
        val secureRandom = SecureRandom()
        val raw = (0..19).map { alphabet[secureRandom.nextInt(alphabet.length)] }.joinToString("")
        return (0..3).map { i -> raw.substring(i * 5, (i + 1) * 5) }.joinToString("-")
    }
    
    private fun generateDeviceName(context: Context): String {
        val manufacturer = android.os.Build.MANUFACTURER.replaceFirstChar { it.uppercase() }
        val model = android.os.Build.MODEL
        return "$model ($manufacturer)"
    }
    
    private fun parsePeersList(json: String): MutableList<String> {
        return try {
            gson.fromJson(json, Array<String>::class.java).toMutableList()
        } catch (e: Exception) {
            mutableListOf()
        }
    }
    
    private fun parseNetworkList(json: String): MutableList<String> {
        return try {
            gson.fromJson(json, Array<String>::class.java).toMutableList()
        } catch (e: Exception) {
            mutableListOf()
        }
    }
    
    private fun parseStaticPeers(json: String): MutableMap<String, Pair<String, Int>> {
        return try {
            val mapType = object : com.google.gson.reflect.TypeToken<Map<String, List<Any>>>() {}.type
            val data = gson.fromJson<Map<String, List<Any>>>(json, mapType) ?: return mutableMapOf()
            val result = mutableMapOf<String, Pair<String, Int>>()
            for ((deviceId, values) in data) {
                if (values.size >= 2) {
                    val host = values[0].toString()
                    val port = (values[1] as? Number)?.toInt() ?: continue
                    result[deviceId] = host to port
                }
            }
            result
        } catch (e: Exception) {
            mutableMapOf()
        }
    }
}

/**
 * Runtime configuration data class.
 */
data class Config(
    var deviceId: String = "",
    var deviceName: String = "",
    var secret: String = "",
    var tcpPort: Int = 45789,
    var udpPort: Int = 45788,
    var syncText: Boolean = true,
    var syncImages: Boolean = true,
    var syncFiles: Boolean = true,
    var sendEnabled: Boolean = true,
    var receiveEnabled: Boolean = true,
    var maxPayloadMb: Int = 128,
    var peers: MutableList<String> = mutableListOf(),
    var allowedNetworks: MutableList<String> = mutableListOf(),
    var trustedPeerIds: MutableList<String> = mutableListOf(),
    var staticPeers: MutableMap<String, Pair<String, Int>> = mutableMapOf()
) {
    val maxPayloadBytes: Long
        get() = maxOf(1, maxPayloadMb).toLong() * 1024 * 1024
}
