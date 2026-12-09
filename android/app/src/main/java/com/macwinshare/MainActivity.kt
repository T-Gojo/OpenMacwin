package com.macwinshare

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.net.Uri
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import com.google.android.material.button.MaterialButton
import com.journeyapps.barcodescanner.ScanContract
import com.macwinshare.engine.EngineState
import com.macwinshare.engine.ShareEngine
import com.macwinshare.service.ACTION_STOP
import com.macwinshare.service.RemoteControlService
import com.macwinshare.service.SharingPrefs
import com.macwinshare.service.SyncService
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch

class MainActivity : AppCompatActivity() {

    private lateinit var engine: ShareEngine

    private lateinit var statusDot: View
    private lateinit var statusTitle: TextView
    private lateinit var statusDetail: TextView
    private lateinit var chipRow: LinearLayout
    private lateinit var chipDevices: TextView
    private lateinit var chipTrusted: TextView
    private lateinit var startStopButton: MaterialButton
    private lateinit var devicesSubtitle: TextView
    private lateinit var remoteSubtitle: TextView
    private lateinit var deviceFooter: TextView

    private val scanQr = registerForActivityResult(ScanContract()) { result ->
        result.contents?.let { PairingSetup.apply(this, it) }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        engine = ShareEngine.getInstance(this)
        bindViews()
        observeEngine()
        renderFooter()
    }

    private fun scanPairingCode() = scanQr.launch(pairingScanOptions(this))

    override fun onResume() {
        super.onResume()
        render()
        // Opening the app is enough: sharing comes on by itself unless the user
        // switched it off, instead of waiting for a Start tap every time. Done
        // on every resume, not once: returning from the overlay or battery
        // screens must re-arm the clipboard watcher with the new grants, and
        // Android 13+ only offers log access while we are on screen.
        if (SharingPrefs.isEnabled(this)) startEngine()
    }

    private fun bindViews() {
        statusDot = findViewById(R.id.status_dot)
        statusTitle = findViewById(R.id.status_title)
        statusDetail = findViewById(R.id.status_detail)
        chipRow = findViewById(R.id.chip_row)
        chipDevices = findViewById(R.id.chip_devices)
        chipTrusted = findViewById(R.id.chip_trusted)
        startStopButton = findViewById(R.id.start_stop_button)
        devicesSubtitle = findViewById(R.id.nav_devices_subtitle)
        remoteSubtitle = findViewById(R.id.nav_remote_subtitle)
        deviceFooter = findViewById(R.id.device_footer)

        startStopButton.setOnClickListener {
            if (engine.engineState.value == EngineState.RUNNING) stopEngine() else startEngine()
        }

        findViewById<View>(R.id.nav_scan_qr).setOnClickListener { scanPairingCode() }
        findViewById<View>(R.id.nav_pairing).setOnClickListener { open(PairingActivity::class.java) }
        findViewById<View>(R.id.nav_devices).setOnClickListener { open(PeerApprovalActivity::class.java) }
        findViewById<View>(R.id.nav_remote_control).setOnClickListener {
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
        }
        findViewById<View>(R.id.nav_terminal).setOnClickListener { open(TerminalActivity::class.java) }
        findViewById<View>(R.id.nav_send).setOnClickListener { open(ShareReceiverActivity::class.java) }
        findViewById<View>(R.id.nav_settings).setOnClickListener { open(SettingsActivity::class.java) }

        findViewById<MaterialButton>(R.id.tile_help_button).setOnClickListener { showTileHelp() }
    }

    private fun open(target: Class<*>) = startActivity(Intent(this, target))

    /**
     * One render for the whole hero: state, colour, counts and the button all
     * come from the same snapshot, so they can never disagree on screen.
     */
    private fun render() {
        val state = engine.engineState.value
        val discovered = engine.discoveredPeerCount.value
        val trusted = engine.trustedPeerCount.value
        val connected = engine.linkedComputerCount.value

        val (title, detail, tint) = when {
            state == EngineState.STARTING ->
                Triple(getString(R.string.status_starting), getString(R.string.status_waiting_detail), R.color.status_waiting)
            state == EngineState.STOPPING ->
                Triple(getString(R.string.status_stopping), "", R.color.status_off)
            state == EngineState.RUNNING && connected > 0 ->
                Triple(getString(R.string.status_live), connectedDetail(connected), R.color.status_live)
            state == EngineState.RUNNING ->
                Triple(getString(R.string.status_waiting), getString(R.string.status_waiting_detail), R.color.status_waiting)
            else ->
                Triple(getString(R.string.status_off), getString(R.string.status_off_detail), R.color.on_hero_muted)
        }

        statusTitle.text = title
        statusDetail.text = detail
        statusDetail.visibility = if (detail.isEmpty()) View.GONE else View.VISIBLE
        statusDot.background?.setTint(ContextCompat.getColor(this, tint))

        val running = state == EngineState.RUNNING || state == EngineState.STARTING
        chipRow.visibility = if (running) View.VISIBLE else View.GONE
        chipDevices.text = if (discovered == 1) {
            getString(R.string.chip_devices_one)
        } else {
            getString(R.string.chip_devices_other, discovered)
        }
        chipTrusted.text = getString(R.string.chip_trusted, trusted)

        val isRunning = state == EngineState.RUNNING
        startStopButton.setText(if (isRunning) R.string.stop_sharing else R.string.start_sharing)
        startStopButton.setIconResource(if (isRunning) R.drawable.ic_power else R.drawable.ic_bolt)
        startStopButton.isEnabled = state != EngineState.STOPPING && state != EngineState.STARTING

        devicesSubtitle.text = if (running) {
            getString(R.string.nav_devices_found, discovered, trusted)
        } else {
            getString(R.string.nav_devices_subtitle)
        }

        val remoteOn = RemoteControlService.isActive() || RemoteControlService.isEnabled(this)
        remoteSubtitle.text = if (remoteOn) {
            val (w, h) = RemoteControlService.screenSize(this)
            getString(R.string.nav_remote_on, w, h)
        } else {
            getString(R.string.nav_remote_off)
        }
    }

    private fun connectedDetail(connected: Int): String = resources.getQuantityString(
        R.plurals.status_live_detail, connected, connected
    )

    private fun renderFooter() {
        val version = try {
            packageManager.getPackageInfo(packageName, 0).versionName ?: ""
        } catch (e: PackageManager.NameNotFoundException) {
            ""
        }
        val name = engine.config.deviceName
        deviceFooter.text = if (version.isEmpty()) name else "$name  ·  v$version"
    }

    /**
     * The tile is the whole point of the one-tap flow, but only the system UI
     * can add it, so spell out the gesture rather than offering a dead button.
     */
    private fun showTileHelp() {
        AlertDialog.Builder(this)
            .setTitle(R.string.tile_help_title)
            .setMessage(R.string.tile_help_body)
            .setPositiveButton(android.R.string.ok, null)
            .show()
    }

    private fun startEngine() {
        // Ask only when it is actually missing; re-asking every start burns the
        // one "don't ask again" the user gets on Android 13+.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
            != PackageManager.PERMISSION_GRANTED
        ) {
            ActivityCompat.requestPermissions(
                this, arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQUEST_NOTIFICATIONS
            )
        }

        SyncService.start(this)
        maybeAskBatteryExemption()
    }

    /**
     * Battery optimisation is what kills sharing on most phones: Doze and OEM
     * "app sleeping" lists freeze the sockets even under a foreground service.
     * Ask once, with the reason, rather than on every start.
     */
    private fun maybeAskBatteryExemption() {
        val power = getSystemService(PowerManager::class.java) ?: return
        if (power.isIgnoringBatteryOptimizations(packageName)) return
        if (SharingPrefs.batteryPromptShown(this)) return
        SharingPrefs.markBatteryPromptShown(this)

        AlertDialog.Builder(this)
            .setTitle(R.string.battery_title)
            .setMessage(R.string.battery_body)
            .setPositiveButton(R.string.battery_allow) { _, _ ->
                try {
                    startActivity(
                        Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS)
                            .setData(Uri.parse("package:$packageName")),
                    )
                } catch (e: Exception) {
                    startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                }
            }
            .setNegativeButton(R.string.battery_later, null)
            .show()
    }

    private fun stopEngine() {
        startService(Intent(this, SyncService::class.java).apply { action = ACTION_STOP })
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQUEST_NOTIFICATIONS &&
            grantResults.firstOrNull() != PackageManager.PERMISSION_GRANTED
        ) {
            // Sync still works; only the arrival receipts go missing.
            Toast.makeText(this, R.string.notifications_denied, Toast.LENGTH_LONG).show()
        }
    }

    private fun observeEngine() {
        // Collapsed into one collector: four separate ones re-rendered the hero
        // four times per change and could paint a half-updated state.
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                combine(
                    engine.engineState,
                    engine.discoveredPeerCount,
                    engine.trustedPeerCount,
                    engine.linkedComputerCount,
                ) { _, _, _, _ -> Unit }.collect {
                    render()
                }
            }
        }
    }

    private companion object {
        const val REQUEST_NOTIFICATIONS = 1001
    }
}
