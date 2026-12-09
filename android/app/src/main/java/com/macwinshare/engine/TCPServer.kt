package com.macwinshare.engine

import android.util.Log
import com.macwinshare.*
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.DataInputStream
import java.io.DataOutputStream
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketTimeoutException
import java.util.concurrent.ConcurrentHashMap

/**
 * TCP server for receiving connections from peers.
 * Accepts HELLO first, then processes messages only from trusted peers.
 */
class TCPServer(
    private val config: Config,
    private val scope: CoroutineScope,
    private val onMessageReceived: suspend (Message, String, String, Int) -> Unit
) {
    @Volatile private var serverSocket: ServerSocket? = null
    @Volatile private var running = false
    private val activeClientConnections = ConcurrentHashMap<String, ClientConnection>()
    
    /**
     * Start the TCP server on the configured port.
     *
     * Binding happens inside the accept loop with a retry, not once up front:
     * straight after a stop the old socket can hold the port for a moment, and
     * a single failed bind used to leave the engine "running" with no server,
     * so the computer could never reach the phone until sharing was toggled.
     */
    suspend fun start() = withContext(Dispatchers.IO) {
        running = true
        scope.launch(Dispatchers.IO) {
            while (running && isActive) {
                val server = try {
                    ServerSocket().apply {
                        reuseAddress = true
                        soTimeout = 60000
                        bind(InetSocketAddress(config.tcpPort))
                    }
                } catch (e: Exception) {
                    Log.w(ENGINE_TAG, "TCP bind on ${config.tcpPort} failed, retrying: ${e.message}")
                    delay(2000)
                    continue
                }
                serverSocket = server
                Log.d(ENGINE_TAG, "TCP Server started on port ${config.tcpPort}")
                acceptLoop(server)
            }
        }
    }

    /**
     * Stop the TCP server and close all client connections.
     */
    suspend fun stop() = withContext(Dispatchers.IO) {
        running = false
        
        // Close all client connections
        for ((_, clientConn) in activeClientConnections) {
            clientConn.close()
        }
        activeClientConnections.clear()
        
        try {
            serverSocket?.close()
        } catch (e: Exception) {
            Log.w(ENGINE_TAG, "Error closing server socket: ${e.message}")
        }
        serverSocket = null
        Log.d(ENGINE_TAG, "TCP Server stopped")
    }
    
    /**
     * Accept incoming connections in a loop.
     */
    private fun acceptLoop(server: ServerSocket) {
        while (running && !server.isClosed) {
            try {
                val socket = server.accept()
                Log.d(ENGINE_TAG, "Accepted connection from ${socket.inetAddress.hostAddress}")
                
                scope.launch(Dispatchers.IO) {
                    handleClient(socket)
                }
            } catch (e: SocketTimeoutException) {
                // Normal timeout, continue
            } catch (e: Exception) {
                if (running) {
                    Log.w(ENGINE_TAG, "Accept loop error: ${e.message}")
                }
            }
        }
        try { server.close() } catch (_: Exception) {}
    }
    
    /**
     * Handle a single client connection.
     */
    private suspend fun handleClient(socket: Socket) {
        val remoteAddr = socket.inetAddress.hostAddress ?: "unknown"
        val remotePort = socket.port
        val clientKey = "$remoteAddr:$remotePort"
        
        var peerId = ""
        var clientConn: ClientConnection? = null
        
        try {
            // The desktop pings every 10 s, so a minute of silence means the
            // link is gone (Wi-Fi switched, laptop asleep), not merely idle.
            socket.soTimeout = 60000
            socket.keepAlive = true
            
            val input = DataInputStream(socket.getInputStream())
            val output = DataOutputStream(socket.getOutputStream())
            val key = Crypto.deriveKey(config.secret)
            
            // Read HELLO first with configured payload bounds
            val helloMsg = try {
                Protocol.readMessage(input, key, config.maxPayloadBytes.coerceAtMost(Int.MAX_VALUE.toLong()).toInt())
            } catch (e: Exception) {
                Log.w(ENGINE_TAG, "Failed to read HELLO from $remoteAddr: ${e.message}")
                return
            }
            
            // Enforce HELLO as first message
            if (helloMsg.type != MSG_HELLO) {
                Log.w(ENGINE_TAG, "Expected HELLO first, got ${helloMsg.type} from $remoteAddr")
                return
            }
            
            peerId = helloMsg.getString("id", "unknown")
            Log.d(ENGINE_TAG, "Received HELLO from $peerId at $remoteAddr")
            // The engine records capabilities from HELLO, so pass it on too.
            onMessageReceived(helloMsg, peerId, remoteAddr, remotePort)
            
            // Store client connection
            clientConn = ClientConnection(socket, peerId, remoteAddr, remotePort, input, output, key, scope) { msg, pId, rAddr, rPort ->
                scope.launch {
                    onMessageReceived(msg, pId, rAddr, rPort)
                }
            }
            
            activeClientConnections[clientKey] = clientConn
            
            // Process messages from this client
            clientConn.readLoop()
        } catch (e: Exception) {
            Log.w(ENGINE_TAG, "Client handler error: ${e.message}")
        } finally {
            activeClientConnections.remove(clientKey)
            clientConn?.close()
            try {
                socket.close()
            } catch (e: Exception) {
                // Ignore
            }
        }
    }
}

/**
 * Represents a single client connection to the server.
 */
class ClientConnection(
    private val socket: Socket,
    val peerId: String,
    val remoteAddr: String,
    val remotePort: Int,
    private val input: DataInputStream,
    private val output: DataOutputStream,
    private val key: ByteArray,
    private val scope: CoroutineScope,
    private val onMessageReceived: suspend (Message, String, String, Int) -> Unit
) {
    private var running = true
    
    /**
     * Read messages from the client in a loop.
     */
    suspend fun readLoop() = withContext(Dispatchers.IO) {
        try {
            while (running) {
                try {
                    val msg = Protocol.readMessage(input, key, 256 * 1024 * 1024)  // 256 MB max for server

                    if (msg.type == MSG_INPUT) {
                        // Dispatch input frames in strict wire order (posting to main looper is O(1)).
                        try {
                            onMessageReceived(msg, peerId, remoteAddr, remotePort)
                        } catch (e: Exception) {
                            Log.w(ENGINE_TAG, "Error processing input message: ${e.message}")
                        }
                    } else {
                        scope.launch {
                            try {
                                onMessageReceived(msg, peerId, remoteAddr, remotePort)
                            } catch (e: Exception) {
                                Log.w(ENGINE_TAG, "Error processing message: ${e.message}")
                            }
                        }
                    }
                } catch (e: SocketTimeoutException) {
                    // Six missed keepalives: drop it rather than wait forever on
                    // a half-open socket. Continuing could also resume mid-frame.
                    Log.d(ENGINE_TAG, "No traffic from $peerId for 60 s; closing")
                    break
                } catch (e: Exception) {
                    if (running) {
                        Log.w(ENGINE_TAG, "Read error from $peerId: ${e.message}")
                    }
                    break
                }
            }
        } finally {
            close()
        }
    }
    
    /**
     * Send a message to the client.
     */
    fun sendMessage(msg: Message) {
        try {
            Protocol.writeMessage(output, msg, key)
        } catch (e: Exception) {
            Log.w(ENGINE_TAG, "Failed to send to $peerId: ${e.message}")
            close()
        }
    }
    
    /**
     * Close the connection.
     */
    fun close() {
        running = false
        try {
            socket.close()
        } catch (e: Exception) {
            // Ignore
        }
    }
}
