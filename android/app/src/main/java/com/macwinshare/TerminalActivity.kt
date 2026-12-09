package com.macwinshare

import android.content.ClipData
import android.content.ClipboardManager
import android.os.Build
import android.os.Bundle
import android.view.KeyEvent
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import com.google.android.material.appbar.MaterialToolbar
import com.google.android.material.button.MaterialButton
import com.macwinshare.service.RemoteControlService
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.net.Inet4Address
import java.net.NetworkInterface

/**
 * Built-in local Android shell & SSH setup helper inside MacWin Share.
 * Runs non-root `/system/bin/sh` commands on-device and gives a 1-tap Termux
 * OpenSSH setup command for full Linux SSH (`port 8022`) from your Mac.
 */
class TerminalActivity : AppCompatActivity() {

    private lateinit var outputView: TextView
    private lateinit var scrollView: ScrollView
    private lateinit var inputView: EditText
    private lateinit var infoView: TextView
    private var cwd: File = File("/")

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_terminal)

        cwd = filesDir
        findViewById<MaterialToolbar>(R.id.terminal_toolbar).setNavigationOnClickListener { finish() }
        outputView = findViewById(R.id.terminal_output)
        scrollView = findViewById(R.id.terminal_scroll)
        inputView = findViewById(R.id.terminal_input)
        infoView = findViewById(R.id.terminal_info)

        val ip = localLanIp() ?: "no-wifi"
        val (sw, sh) = RemoteControlService.screenSize(this)
        infoView.text = "${Build.MODEL} · Android ${Build.VERSION.RELEASE} · $ip · ${sw}x${sh}"

        findViewById<MaterialButton>(R.id.btn_termux_ssh).setOnClickListener {
            val cmd = "pkg update -y && pkg install -y openssh && sshd && echo \"Termux SSH ready on port 8022 ($(whoami)@$ip)\""
            val cm = getSystemService(CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("Termux SSH Setup", cmd))
            appendLine("# Copied Termux SSH command to clipboard:\n$cmd\n")
            Toast.makeText(this, "Copied Termux SSH setup command", Toast.LENGTH_SHORT).show()
        }

        val quickRow = findViewById<LinearLayout>(R.id.terminal_quick_row)
        val presets = listOf(
            "uname" to "uname -a",
            "ip" to "ip -4 addr show wlan0 2>/dev/null || ip addr",
            "storage" to "df -h /data /sdcard 2>/dev/null",
            "memory" to "cat /proc/meminfo | head -n 5",
            "props" to "getprop ro.product.model && getprop ro.build.version.release",
            "clear" to "__clear__",
        )
        for ((label, cmd) in presets) {
            val btn = MaterialButton(this, null, com.google.android.material.R.attr.materialButtonOutlinedStyle).apply {
                text = label
                textSize = 11f
                minHeight = 0
                minimumHeight = 0
                setPadding(24, 8, 24, 8)
                val lp = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply { marginEnd = 12 }
                layoutParams = lp
                setOnClickListener {
                    if (cmd == "__clear__") {
                        outputView.text = ""
                    } else {
                        runCommand(cmd)
                    }
                }
            }
            quickRow.addView(btn)
        }

        val runBtn = findViewById<MaterialButton>(R.id.terminal_run)
        runBtn.setOnClickListener { submitInput() }
        inputView.setOnEditorActionListener { _, actionId, event ->
            if (actionId == EditorInfo.IME_ACTION_SEND ||
                (event != null && event.keyCode == KeyEvent.KEYCODE_ENTER && event.action == KeyEvent.ACTION_DOWN)
            ) {
                submitInput()
                true
            } else {
                false
            }
        }

        appendLine("MacWin Share Android Shell (${Build.MODEL}, Android ${Build.VERSION.RELEASE})")
        appendLine("Wi-Fi IP: $ip  |  Mac Fleet ADB/SSH ready\n")
    }

    private fun submitInput() {
        val cmd = inputView.text.toString().trim()
        if (cmd.isEmpty()) return
        inputView.setText("")
        if (cmd == "clear") {
            outputView.text = ""
            return
        }
        runCommand(cmd)
    }

    private fun runCommand(cmd: String) {
        appendLine("$ $cmd")
        if (cmd == "cd" || cmd.startsWith("cd ")) {
            val target = cmd.removePrefix("cd").trim().ifEmpty { filesDir.absolutePath }
            val next = if (target.startsWith("/")) File(target) else File(cwd, target)
            if (next.isDirectory && next.canRead()) {
                cwd = next.canonicalFile
                appendLine(cwd.absolutePath + "\n")
            } else {
                appendLine("cd: cannot access '$target'\n")
            }
            return
        }

        lifecycleScope.launch {
            val out = withContext(Dispatchers.IO) {
                try {
                    val pb = ProcessBuilder("/system/bin/sh", "-c", cmd)
                        .directory(cwd)
                        .redirectErrorStream(true)
                    val proc = pb.start()
                    val text = proc.inputStream.bufferedReader().use { it.readText() }
                    val rc = proc.waitFor()
                    val trimmed = text.take(16_000).trimEnd()
                    if (rc == 0) {
                        if (trimmed.isEmpty()) "(ok)" else trimmed
                    } else {
                        (if (trimmed.isEmpty()) "" else "$trimmed\n") + "[exit $rc]"
                    }
                } catch (e: Exception) {
                    "error: ${e.message}"
                }
            }
            appendLine("$out\n")
        }
    }

    private fun appendLine(text: String) {
        outputView.append("$text\n")
        scrollView.post { scrollView.fullScroll(ScrollView.FOCUS_DOWN) }
    }

    private fun localLanIp(): String? {
        return try {
            NetworkInterface.getNetworkInterfaces()?.toList()
                ?.filter { it.isUp && !it.isLoopback }
                ?.flatMap { it.inetAddresses.toList() }
                ?.firstOrNull { it is Inet4Address && !it.isLoopbackAddress }
                ?.hostAddress
        } catch (_: Exception) {
            null
        }
    }
}
