package com.macwinshare

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.OpenableColumns
import android.view.LayoutInflater
import android.view.View
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.google.android.material.appbar.MaterialToolbar
import com.google.android.material.button.MaterialButton
import com.google.android.material.textfield.TextInputEditText
import com.macwinshare.engine.EngineState
import com.macwinshare.engine.ShareEngine
import kotlinx.coroutines.launch

/**
 * Receives text and files from the Android share sheet.
 * Allows user to paste text or pick files to send to paired peers.
 */
class ShareReceiverActivity : AppCompatActivity() {

    private lateinit var textInput: TextInputEditText
    private lateinit var fileList: LinearLayout
    private lateinit var fileEmpty: TextView
    private var selectedFiles = mutableListOf<Uri>()
    private lateinit var engine: ShareEngine

    private val pickFilesLauncher = registerForActivityResult(
        ActivityResultContracts.OpenMultipleDocuments()
    ) { uris ->
        if (uris.isNotEmpty()) {
            // Only persist if >100 URIs check passes
            if (uris.size > 100) {
                Toast.makeText(this, R.string.share_too_many, Toast.LENGTH_SHORT).show()
                return@registerForActivityResult
            }

            // Validate and add files
            for (uri in uris) {
                if (validateUri(uri)) {
                    selectedFiles.add(uri)
                }
            }
            updateFileList()
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_share_receiver)

        engine = ShareEngine.getInstance(this)

        findViewById<MaterialToolbar>(R.id.toolbar).setNavigationOnClickListener { finish() }

        textInput = findViewById(R.id.text_input)
        fileList = findViewById(R.id.file_list)
        fileEmpty = findViewById(R.id.file_empty)

        findViewById<MaterialButton>(R.id.pick_file_button).setOnClickListener {
            pickFilesLauncher.launch(arrayOf("*/*"))
        }

        findViewById<MaterialButton>(R.id.send_button).setOnClickListener {
            sendContent()
        }

        findViewById<MaterialButton>(R.id.clear_button).setOnClickListener {
            textInput.text?.clear()
            selectedFiles.clear()
            updateFileList()
        }

        // Handle incoming share intent
        handleIncomingIntent(intent)
        updateFileList()
    }

    private fun handleIncomingIntent(intent: Intent?) {
        android.util.Log.d(
            "ShareReceiver",
            "incoming intent action=${intent?.action} type=${intent?.type} " +
                "extras=${intent?.extras?.keySet()?.joinToString(",")} " +
                "stream=${intent?.extras?.get(Intent.EXTRA_STREAM)?.let { "${it.javaClass.simpleName}:$it" }}",
        )
        when (intent?.action) {
            Intent.ACTION_SEND -> {
                val text = intent.getStringExtra(Intent.EXTRA_TEXT)
                if (text != null) {
                    // Bound external text by configured max
                    val maxTextBytes = engine.config.maxPayloadBytes
                    if (text.toByteArray(Charsets.UTF_8).size <= maxTextBytes) {
                        textInput.setText(text)
                    } else {
                        Toast.makeText(this, R.string.share_text_too_large, Toast.LENGTH_SHORT).show()
                    }
                }
                val uri = intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)
                if (uri != null && validateUri(uri)) {
                    persistUri(uri, intent)
                    selectedFiles.add(uri)
                }
            }
            Intent.ACTION_SEND_MULTIPLE -> {
                val uris = intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)
                if (uris != null) {
                    // Reject >100 URIs
                    if (uris.size > 100) {
                        Toast.makeText(this, R.string.share_too_many, Toast.LENGTH_SHORT).show()
                        return
                    }
                    for (uri in uris) {
                        if (validateUri(uri)) {
                            persistUri(uri, intent)
                            selectedFiles.add(uri)
                        }
                    }
                }
            }
        }
    }

    /**
     * Validate URI: must be content scheme and have readable descriptor.
     */
    private fun validateUri(uri: Uri): Boolean {
        // Only allow content scheme
        if (uri.scheme != "content") {
            Toast.makeText(this, R.string.share_content_only, Toast.LENGTH_SHORT).show()
            return false
        }

        // Check if URI has readable descriptor
        try {
            val cursor = contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
            val ok = cursor?.use { c -> c.count > 0 } ?: false
            if (!ok) android.util.Log.w("ShareReceiver", "no readable descriptor for $uri")
            return ok
        } catch (e: Exception) {
            android.util.Log.w("ShareReceiver", "cannot access $uri: ${e.message}")
            Toast.makeText(this, getString(R.string.share_cannot_access, e.message), Toast.LENGTH_SHORT).show()
            return false
        }
    }

    private fun isImage(uri: Uri): Boolean =
        contentResolver.getType(uri)?.startsWith("image/") == true

    /**
     * Decode a shared image and re-encode it as PNG, the wire format the
     * desktop expects for image clips in both directions.
     *
     * Returns null when the bytes are not a decodable bitmap, or when the
     * re-encoded image would exceed the configured payload cap - the caller
     * then sends it as a file instead.
     */
    private suspend fun readAsPng(uri: Uri): ByteArray? =
        kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
            com.macwinshare.engine.ClipImage.pngFitting(
                contentResolver, uri, contentResolver.getType(uri), engine.clipLimitBytes,
            )
        }

    private fun persistUri(uri: Uri, intent: Intent?) {
        // Only persist if FLAG_GRANT_PERSISTABLE_URI_PERMISSION was supplied
        if (intent == null) return

        val flags = intent.flags
        if ((flags and Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION) != 0) {
            try {
                contentResolver.takePersistableUriPermission(
                    uri,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION
                )
            } catch (e: Exception) {
                // Best-effort; continue even if persist fails
            }
        }
    }

    private fun updateFileList() {
        fileList.removeAllViews()
        fileEmpty.visibility = if (selectedFiles.isEmpty()) View.VISIBLE else View.GONE

        val inflater = LayoutInflater.from(this)
        for (uri in selectedFiles.toList()) {
            val row = inflater.inflate(R.layout.item_file, fileList, false)
            val (name, size) = describe(uri)

            row.findViewById<TextView>(R.id.file_name).text = name
            row.findViewById<TextView>(R.id.file_meta).text = size

            // Images travel as image clips, not as a zip, so label them that way.
            if (isImage(uri)) {
                row.findViewById<ImageView>(R.id.file_icon).apply {
                    setImageResource(R.drawable.ic_image)
                    imageTintList = ContextCompat.getColorStateList(context, R.color.secondary)
                    backgroundTintList =
                        ContextCompat.getColorStateList(context, R.color.secondary_container)
                }
            }

            row.findViewById<View>(R.id.file_remove).setOnClickListener {
                selectedFiles.remove(uri)
                updateFileList()
            }

            fileList.addView(row)
        }
    }

    /** Display name and human-readable size, falling back to the URI itself. */
    private fun describe(uri: Uri): Pair<String, String> {
        var name = uri.lastPathSegment ?: uri.toString()
        var bytes = -1L
        try {
            contentResolver.query(
                uri,
                arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE),
                null, null, null,
            )?.use { c ->
                if (c.moveToFirst()) {
                    val nameIdx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (nameIdx >= 0 && !c.isNull(nameIdx)) name = c.getString(nameIdx)
                    val sizeIdx = c.getColumnIndex(OpenableColumns.SIZE)
                    if (sizeIdx >= 0 && !c.isNull(sizeIdx)) bytes = c.getLong(sizeIdx)
                }
            }
        } catch (e: Exception) {
            android.util.Log.w("ShareReceiver", "cannot describe $uri: ${e.message}")
        }

        val type = contentResolver.getType(uri) ?: getString(R.string.share_unknown_type)
        val meta = if (bytes >= 0) "${formatSize(bytes)}  ·  $type" else type
        return name to meta
    }

    private fun formatSize(bytes: Long): String = when {
        bytes < 1024 -> "$bytes B"
        bytes < 1024 * 1024 -> "${bytes / 1024} KB"
        else -> String.format("%.1f MB", bytes / (1024.0 * 1024.0))
    }

    private fun sendContent() {
        // Check engine state and connections
        if (engine.engineState.value != EngineState.RUNNING) {
            Toast.makeText(this, R.string.share_not_running, Toast.LENGTH_SHORT).show()
            return
        }

        if (engine.linkedComputerCount.value == 0) {
            Toast.makeText(this, R.string.share_no_peers, Toast.LENGTH_SHORT).show()
            return
        }

        val text = textInput.text?.toString()?.trim().orEmpty()

        if (text.isEmpty() && selectedFiles.isEmpty()) {
            Toast.makeText(this, R.string.share_nothing, Toast.LENGTH_SHORT).show()
            return
        }

        lifecycleScope.launch {
            try {
                if (text.isNotEmpty()) {
                    engine.sendText(text)
                }

                if (selectedFiles.isNotEmpty()) {
                    // An image goes as an image clip, not as a file: that way it
                    // lands in the desktop clipboard ready to paste, instead of
                    // arriving as a zip the user has to open. Anything that will
                    // not decode falls back to the file path.
                    val asFiles = mutableListOf<Uri>()
                    for (uri in selectedFiles) {
                        val png = if (isImage(uri)) readAsPng(uri) else null
                        if (png != null) engine.sendImage(png) else asFiles.add(uri)
                    }
                    if (asFiles.isNotEmpty()) {
                        engine.sendUris(contentResolver, asFiles)
                    }
                }

                Toast.makeText(this@ShareReceiverActivity, R.string.share_sent, Toast.LENGTH_SHORT).show()
                finish()
            } catch (e: Exception) {
                Toast.makeText(this@ShareReceiverActivity, e.message ?: "", Toast.LENGTH_SHORT).show()
            }
        }
    }
}
