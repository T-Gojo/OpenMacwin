package com.macwinshare

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.os.Bundle
import android.util.Log
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import com.google.android.material.appbar.MaterialToolbar
import com.google.android.material.button.MaterialButton
import com.google.android.material.textfield.TextInputEditText
import com.google.android.material.textfield.TextInputLayout
import com.journeyapps.barcodescanner.ScanContract
import com.macwinshare.engine.ShareEngine
import com.macwinshare.service.ACTION_RELOAD
import com.macwinshare.service.SharingPrefs
import com.macwinshare.service.SyncService
import kotlinx.coroutines.launch
import java.security.SecureRandom

class PairingActivity : AppCompatActivity() {

    private lateinit var secretView: TextView
    private lateinit var fingerprintView: TextView

    private val scanQr = registerForActivityResult(ScanContract()) { result ->
        val text = result.contents ?: return@registerForActivityResult
        if (PairingSetup.apply(this, text)) showSecret(ConfigManager.loadConfig(this).secret)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_pairing)

        findViewById<MaterialToolbar>(R.id.toolbar).setNavigationOnClickListener { finish() }

        secretView = findViewById(R.id.secret_text)
        fingerprintView = findViewById(R.id.fingerprint_text)
        showSecret(ConfigManager.loadConfig(this).secret)

        findViewById<MaterialButton>(R.id.copy_secret_button).setOnClickListener {
            val clipboard = getSystemService(ClipboardManager::class.java)
            clipboard.setPrimaryClip(
                ClipData.newPlainText("MacWinShare Secret", secretView.text.toString())
            )
            Toast.makeText(this, R.string.pairing_secret_copied, Toast.LENGTH_SHORT).show()
        }

        // Regenerating silently orphans the Mac and PC, so make the cost explicit
        // before doing it rather than after.
        findViewById<MaterialButton>(R.id.new_secret_button).setOnClickListener {
            AlertDialog.Builder(this)
                .setTitle(R.string.pairing_regen_title)
                .setMessage(R.string.pairing_regen_message)
                .setNegativeButton(R.string.cancel, null)
                .setPositiveButton(R.string.pairing_regen_confirm) { _, _ ->
                    val fresh = generateNewSecret()
                    ConfigManager.updateSecret(this, fresh)
                    showSecret(fresh)
                    Toast.makeText(this, R.string.pairing_updated, Toast.LENGTH_SHORT).show()
                    restartSyncService()
                }
                .show()
        }

        // Joining an existing Mac/Windows group means adopting its code, not
        // minting a new one - regenerating here would orphan the other devices.
        val secretField = findViewById<TextInputLayout>(R.id.secret_field)
        val secretInput = findViewById<TextInputEditText>(R.id.secret_input)
        findViewById<MaterialButton>(R.id.scan_qr_button).setOnClickListener {
            scanQr.launch(pairingScanOptions(this))
        }

        findViewById<MaterialButton>(R.id.save_secret_button).setOnClickListener {
            val typed = secretInput.text?.toString() ?: ""
            // The text under the computer's QR code can be pasted here too.
            if (PairingLink.looksLikeLink(typed)) {
                if (PairingSetup.apply(this, typed)) {
                    secretField.error = null
                    secretInput.text?.clear()
                    showSecret(ConfigManager.loadConfig(this).secret)
                } else {
                    secretField.error = getString(R.string.pair_link_invalid)
                }
                return@setOnClickListener
            }
            val entered = normalizeSecret(typed)
            if (entered.isEmpty()) {
                secretField.error = getString(R.string.pairing_empty_error)
                return@setOnClickListener
            }
            secretField.error = null

            ConfigManager.updateSecret(this, entered)
            showSecret(entered)
            secretInput.text?.clear()
            Toast.makeText(this, R.string.pairing_saved, Toast.LENGTH_LONG).show()
            restartSyncService()
        }
    }

    private fun showSecret(secret: String) {
        secretView.text = secret
        fingerprintView.text = Crypto.fingerprint(secret)
    }

    /**
     * The desktop derives its key from the code with surrounding whitespace
     * stripped, so anything beyond a trim would produce a silently different
     * key and an undecryptable-noise pairing. Uppercasing is safe because the
     * generated alphabet has no lowercase members.
     */
    private fun normalizeSecret(raw: String): String = raw.trim().uppercase()

    private fun generateNewSecret(): String {
        val alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  // no look-alikes
        val secureRandom = SecureRandom()
        val raw = (0..19).map { alphabet[secureRandom.nextInt(alphabet.length)] }.joinToString("")
        return (0..3).map { i -> raw.substring(i * 5, (i + 1) * 5) }.joinToString("-")
    }

    private fun restartSyncService() {
        // Restart under the new secret straight away. Stopping and waiting for
        // the user to press Start again was one of the reasons sharing needed
        // turning on repeatedly after pairing.
        if (SharingPrefs.isEnabled(this)) {
            SyncService.start(this, ACTION_RELOAD)
        } else {
            val engine = ShareEngine.getInstance(this)
            lifecycleScope.launch {
                try {
                    engine.reloadConfig(restart = false)
                } catch (e: Exception) {
                    Log.e("PairingActivity", "Failed to reload config: ${e.message}")
                }
            }
        }
    }
}
