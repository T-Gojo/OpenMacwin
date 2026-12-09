package com.macwinshare.receiver

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import com.macwinshare.service.SharingPrefs
import com.macwinshare.service.SyncService

/**
 * Brings sharing back after a reboot or an app update, unless the user turned
 * it off. Both broadcasts are on Android's list of contexts allowed to start a
 * foreground service from the background, and the connectedDevice type is not
 * among those Android 15 bars from BOOT_COMPLETED.
 */
class BootReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_BOOT_COMPLETED,
            Intent.ACTION_MY_PACKAGE_REPLACED -> {
                if (!SharingPrefs.isEnabled(context)) return
                try {
                    SyncService.start(context)
                } catch (e: Exception) {
                    // Some OEM builds still refuse; the next app open starts it.
                    Log.w("BootReceiver", "Could not start sharing: ${e.message}")
                }
            }
        }
    }
}
