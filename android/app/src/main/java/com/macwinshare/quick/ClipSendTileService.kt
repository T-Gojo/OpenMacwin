package com.macwinshare.quick

import android.app.PendingIntent
import android.content.Intent
import android.os.Build
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import android.util.Log
import com.macwinshare.engine.EngineState
import com.macwinshare.engine.ShareEngine

private const val TILE_TAG = "ClipSendTile"

/**
 * Quick Settings tile that sends the clipboard with one tap.
 *
 * This is the closest Android allows to hands-off sending: the tile itself
 * cannot read the clipboard (a TileService never holds window focus), so it
 * launches [QuickSendActivity], which becomes momentarily focused, reads the
 * clip, sends it and closes. Swipe down, tap, done - the app never appears.
 */
class ClipSendTileService : TileService() {

    override fun onStartListening() {
        super.onStartListening()
        refreshTile()
    }

    override fun onClick() {
        super.onClick()

        val launch = QuickSendActivity.intent(this).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        }

        // API 34 removed the Intent overload in favour of a PendingIntent; calling
        // the old one there throws, so branch rather than suppress the deprecation.
        if (Build.VERSION.SDK_INT >= 34) {
            val pending = PendingIntent.getActivity(
                this,
                0,
                launch,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            startActivityAndCollapse(pending)
        } else {
            @Suppress("DEPRECATION")
            startActivityAndCollapse(launch)
        }
    }

    /** Show whether sending can actually work, so a dead tap is obvious up front. */
    private fun refreshTile() {
        val tile = qsTile ?: return
        try {
            val engine = ShareEngine.getInstance(this)
            val running = engine.engineState.value == EngineState.RUNNING
            val peers = engine.linkedComputerCount.value

            // Inactive still taps through: the send starts sharing if needed and
            // waits for the link, so the tile is never a dead button.
            tile.state = if (running && peers > 0) Tile.STATE_ACTIVE else Tile.STATE_INACTIVE
            tile.label = "Send clipboard"
            tile.contentDescription = when {
                !running -> "MacWinShare is not running"
                peers == 0 -> "No paired computer connected"
                else -> "Send the clipboard to $peers connected device(s)"
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                tile.subtitle = when {
                    !running -> "Not running"
                    peers == 0 -> "No peers"
                    else -> "$peers connected"
                }
            }
            tile.updateTile()
        } catch (e: Exception) {
            Log.w(TILE_TAG, "could not refresh tile: ${e.message}")
        }
    }
}
