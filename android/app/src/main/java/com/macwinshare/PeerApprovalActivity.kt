package com.macwinshare

import android.os.Bundle
import android.view.LayoutInflater
import android.view.View
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import com.google.android.material.appbar.MaterialToolbar
import com.google.android.material.button.MaterialButton
import com.google.android.material.textfield.TextInputEditText
import com.google.android.material.textfield.TextInputLayout
import com.macwinshare.engine.ShareEngine
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch

class PeerApprovalActivity : AppCompatActivity() {

    private lateinit var engine: ShareEngine
    private lateinit var peersContainer: LinearLayout
    private lateinit var emptyState: View

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_peer_approval)

        findViewById<MaterialToolbar>(R.id.toolbar).setNavigationOnClickListener { finish() }

        engine = ShareEngine.getInstance(this)
        peersContainer = findViewById(R.id.peers_container)
        emptyState = findViewById(R.id.empty_state)

        // Discovery is passive, so "refresh" means dial the peers again rather
        // than re-subscribe to a flow that was already live.
        findViewById<MaterialButton>(R.id.refresh_button).setOnClickListener {
            engine.requestReconnect()
            render()
        }

        val hostField = findViewById<TextInputLayout>(R.id.host_field)
        val portField = findViewById<TextInputLayout>(R.id.port_field)
        val hostInput = findViewById<TextInputEditText>(R.id.static_peer_input_host)
        val portInput = findViewById<TextInputEditText>(R.id.static_peer_input_port)

        findViewById<MaterialButton>(R.id.add_static_peer_button).setOnClickListener {
            val host = hostInput.text?.toString()?.trim().orEmpty()
            val portText = portInput.text?.toString()?.trim().orEmpty()
            hostField.error = null
            portField.error = null

            if (host.isEmpty()) {
                hostField.error = getString(R.string.devices_host_error)
                return@setOnClickListener
            }
            val port = portText.toIntOrNull()
            if (port == null || port < 1 || port > 65535) {
                portField.error = getString(R.string.devices_port_error)
                return@setOnClickListener
            }

            try {
                engine.addStaticPeer("static_${host}_$port", host, port)
                hostInput.text?.clear()
                portInput.text?.clear()
                Toast.makeText(this, R.string.devices_added, Toast.LENGTH_SHORT).show()
            } catch (e: Exception) {
                Toast.makeText(this, e.message ?: "", Toast.LENGTH_SHORT).show()
            }
        }

        observePeers()
    }

    private fun observePeers() {
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                combine(engine.discoveredPeersFlow, engine.trustedPeersFlow) { _, _ -> Unit }
                    .collect { render() }
            }
        }
    }

    private fun render() {
        val discovered = engine.discoveredPeersFlow.value
        val trusted = engine.trustedPeersFlow.value.toSet()

        emptyState.visibility = if (discovered.isEmpty()) View.VISIBLE else View.GONE
        peersContainer.removeAllViews()

        val inflater = LayoutInflater.from(this)
        discovered.forEachIndexed { index, peer ->
            if (index > 0) peersContainer.addView(divider())

            val row = inflater.inflate(R.layout.item_peer, peersContainer, false)
            val isTrusted = peer.deviceId in trusted

            row.findViewById<TextView>(R.id.peer_name).text = peer.deviceName
            row.findViewById<TextView>(R.id.peer_address).text =
                if (isTrusted) {
                    getString(R.string.devices_trusted_at, peer.hostAddr, peer.port)
                } else {
                    "${peer.hostAddr}:${peer.port}"
                }

            // A paired computer reads as "done" at a glance; an unpaired one is
            // the thing that still needs the user.
            row.findViewById<ImageView>(R.id.peer_icon).backgroundTintList =
                ContextCompat.getColorStateList(
                    this,
                    if (isTrusted) R.color.status_live_container else R.color.surface_variant,
                )

            row.findViewById<MaterialButton>(R.id.peer_action).apply {
                setText(if (isTrusted) R.string.devices_revoke else R.string.devices_approve)
                setOnClickListener {
                    if (isTrusted) engine.revokePeer(peer.deviceId) else engine.approvePeer(peer.deviceId)
                    render()
                }
            }

            peersContainer.addView(row)
        }
    }

    private fun divider(): View = View(this).apply {
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            resources.getDimensionPixelSize(R.dimen.hairline),
        ).apply { marginStart = dp(70) }
        setBackgroundColor(ContextCompat.getColor(context, R.color.outline_variant))
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()
}
