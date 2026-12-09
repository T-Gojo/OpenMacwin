package com.macwinshare

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.view.View
import android.os.Bundle
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import com.google.android.material.appbar.MaterialToolbar
import com.google.android.material.button.MaterialButton
import com.google.android.material.materialswitch.MaterialSwitch
import com.google.android.material.textfield.TextInputEditText
import com.google.android.material.textfield.TextInputLayout
import com.macwinshare.service.ACTION_RELOAD
import com.macwinshare.service.ClipboardWatcher
import com.macwinshare.service.CopyDetectorService
import com.macwinshare.service.SharingPrefs
import com.macwinshare.service.SyncService

/**
 * Sync preferences and payload limits.
 *
 * Every gate the engine actually consults is exposed here: text, images and
 * files each have their own switch, and so do the two directions - a config
 * flag with no control is a setting the user cannot reach.
 */
class SettingsActivity : AppCompatActivity() {

    private lateinit var switchText: MaterialSwitch
    private lateinit var switchImages: MaterialSwitch
    private lateinit var switchFiles: MaterialSwitch
    private lateinit var switchReceive: MaterialSwitch
    private lateinit var switchSend: MaterialSwitch
    private lateinit var payloadField: TextInputLayout
    private lateinit var payloadInput: TextInputEditText

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_settings)

        findViewById<MaterialToolbar>(R.id.toolbar).setNavigationOnClickListener { finish() }

        switchText = findViewById(R.id.switch_text)
        switchImages = findViewById(R.id.switch_images)
        switchFiles = findViewById(R.id.switch_files)
        switchReceive = findViewById(R.id.switch_receive)
        switchSend = findViewById(R.id.switch_send)
        payloadField = findViewById(R.id.payload_field)
        payloadInput = findViewById(R.id.payload_input)

        val config = ConfigManager.loadConfig(this)
        switchText.isChecked = config.syncText
        switchImages.isChecked = config.syncImages
        switchFiles.isChecked = config.syncFiles
        switchReceive.isChecked = config.receiveEnabled
        switchSend.isChecked = config.sendEnabled
        payloadInput.setText(config.maxPayloadMb.toString())

        findViewById<TextView>(R.id.device_info).text = deviceInfo(config)

        findViewById<MaterialButton>(R.id.save_button).setOnClickListener { saveSettings() }

        findViewById<MaterialButton>(R.id.auto_overlay_button).setOnClickListener {
            startActivity(
                Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")),
            )
        }
        findViewById<MaterialButton>(R.id.auto_adb_button).setOnClickListener {
            getSystemService(ClipboardManager::class.java)?.setPrimaryClip(
                ClipData.newPlainText("adb", adbCommand()),
            )
            Toast.makeText(this, R.string.settings_auto_copied, Toast.LENGTH_SHORT).show()
        }
    }

    // Grants change in other screens (Settings, adb), so re-check on return.
    override fun onResume() {
        super.onResume()
        renderAutoSend()
    }

    private fun adbCommand() = "adb shell pm grant $packageName android.permission.READ_LOGS"

    private fun renderAutoSend() {
        val status = findViewById<TextView>(R.id.auto_status)
        val overlayButton = findViewById<MaterialButton>(R.id.auto_overlay_button)
        val adbButton = findViewById<MaterialButton>(R.id.auto_adb_button)

        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
            status.setText(R.string.settings_auto_legacy)
            overlayButton.visibility = View.GONE
            adbButton.visibility = View.GONE
            return
        }
        val overlay = ClipboardWatcher.hasOverlay(this)
        val logs = ClipboardWatcher.hasLogAccess(this)
        // Log access and the overlay are enough on every version (Android 17
        // included, see CopyBurst); the accessibility detector is optional.
        if (CopyDetectorService.isEnabled(this) || (overlay && logs)) {
            status.setText(R.string.settings_auto_on)
        } else {
            fun mark(done: Boolean) = if (done) "✓" else "•"
            status.text = getString(R.string.settings_auto_needs, mark(overlay), mark(logs), packageName) +
                "\n\n" + getString(R.string.settings_auto_detector)
        }
        overlayButton.visibility = if (overlay) View.GONE else View.VISIBLE
        adbButton.visibility = if (logs) View.GONE else View.VISIBLE
    }

    /**
     * Label/value lines for the monospace info card. The padding is applied here
     * rather than in the string resource, because XML collapses the runs of
     * spaces that would have done the aligning.
     */
    private fun deviceInfo(config: Config): String {
        val rows = listOf(
            getString(R.string.settings_device_label_name) to config.deviceName,
            getString(R.string.settings_device_label_id) to config.deviceId,
            getString(R.string.settings_device_label_fingerprint) to Crypto.fingerprint(config.secret),
            getString(R.string.settings_device_label_port) to config.tcpPort.toString(),
        )
        val width = rows.maxOf { it.first.length } + 2
        return rows.joinToString("\n") { (label, value) -> label.padEnd(width) + value }
    }

    private fun saveSettings() {
        // Keep framed payload sizes safely representable by Android's stream APIs.
        val payload = payloadInput.text?.toString()?.trim()?.toIntOrNull()
        if (payload == null || payload < 1 || payload > 1024) {
            payloadField.error = getString(R.string.settings_payload_error)
            return
        }
        payloadField.error = null

        val config = ConfigManager.loadConfig(this)
        config.syncText = switchText.isChecked
        config.syncImages = switchImages.isChecked
        config.syncFiles = switchFiles.isChecked
        config.receiveEnabled = switchReceive.isChecked
        config.sendEnabled = switchSend.isChecked
        config.maxPayloadMb = payload

        try {
            ConfigManager.saveConfig(this, config)
        } catch (e: Exception) {
            Toast.makeText(this, e.message ?: "", Toast.LENGTH_SHORT).show()
            return
        }

        Toast.makeText(this, R.string.settings_saved, Toast.LENGTH_SHORT).show()

        // Reload in place. This used to send ACTION_STOP and never start again,
        // so saving any setting quietly switched sharing off.
        if (SharingPrefs.isEnabled(this)) SyncService.start(this, ACTION_RELOAD)
        finish()
    }
}
