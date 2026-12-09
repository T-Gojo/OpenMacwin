package com.macwinshare

import android.content.Context
import android.widget.Toast
import com.journeyapps.barcodescanner.ScanOptions
import com.macwinshare.service.ACTION_RELOAD
import com.macwinshare.service.SyncService

/**
 * Applies a scanned or pasted pairing link (docs/PAIRING.md): saves the code
 * pairing code, approves the computer, and restarts sharing under the new
 * key. Shared by the Home screen and the Pairing screen.
 */
object PairingSetup {

    /** Returns false (after telling the user) when [text] is not a pairing link. */
    fun apply(context: Context, text: String): Boolean {
        val link = PairingLink.parse(text)
        if (link == null) {
            Toast.makeText(context, R.string.pair_link_invalid, Toast.LENGTH_LONG).show()
            return false
        }
        ConfigManager.applyPairing(context, link.code, link.deviceId)
        // ACTION_RELOAD stops the engine, re-reads the config (new key,
        // approved devices) and starts it again; it also turns sharing on.
        SyncService.start(context, ACTION_RELOAD)
        Toast.makeText(context, context.getString(R.string.pair_done, link.name), Toast.LENGTH_LONG).show()
        return true
    }
}

/** Camera scan for the pairing QR code: QR only, any orientation, no beep. */
fun pairingScanOptions(context: Context): ScanOptions = ScanOptions()
    .setDesiredBarcodeFormats(ScanOptions.QR_CODE)
    .setPrompt(context.getString(R.string.scan_prompt))
    .setBeepEnabled(false)
    .setOrientationLocked(false)
