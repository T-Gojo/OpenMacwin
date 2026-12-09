package com.macwinshare

import java.io.ByteArrayOutputStream

/**
 * What a desktop's pairing QR code holds (docs/PAIRING.md):
 *
 *     mwspair://pair?c=<pairing code>&i=<computer device id>&n=<computer name>
 */
data class PairingLink(
    val code: String,
    val deviceId: String,
    val name: String,
) {
    companion object {
        private const val PREFIX = "mwspair://pair"

        fun looksLikeLink(text: String): Boolean = text.trim().startsWith("mwspair:", ignoreCase = true)

        /** Parse a scanned or pasted link; null if it is not a usable one. */
        fun parse(text: String): PairingLink? {
            val raw = text.trim()
            if (!raw.startsWith(PREFIX, ignoreCase = true)) return null
            val rest = raw.substring(PREFIX.length).removePrefix("/")
            if (!rest.startsWith("?")) return null
            val params = HashMap<String, String>()
            for (part in rest.substring(1).substringBefore('#').split('&')) {
                if (part.isEmpty()) continue
                val key = part.substringBefore('=')
                val value = if ('=' in part) part.substringAfter('=') else ""
                // The first occurrence counts, like URLSearchParams.get.
                if (key !in params) params[key] = percentDecode(value) ?: return null
            }
            // The code is used exactly as the computer holds it (trimmed only):
            // the key is derived from it, so any other change breaks pairing.
            val code = params["c"]?.trim().orEmpty()
            val id = params["i"]?.trim().orEmpty()
            if (code.isEmpty() || id.isEmpty()) return null
            val name = params["n"]?.trim().orEmpty().ifEmpty { id }
            return PairingLink(code, id, name)
        }

        /** RFC 3986 percent-decoding as UTF-8; `+` stays a plus. Null if malformed. */
        fun percentDecode(s: String): String? {
            if ('%' !in s) return s
            val out = ByteArrayOutputStream()
            var i = 0
            while (i < s.length) {
                val ch = s[i]
                if (ch == '%') {
                    if (i + 3 > s.length) return null
                    val hex = s.substring(i + 1, i + 3).toIntOrNull(16) ?: return null
                    out.write(hex)
                    i += 3
                } else {
                    out.write(ch.toString().toByteArray(Charsets.UTF_8))
                    i++
                }
            }
            return out.toString(Charsets.UTF_8.name())
        }
    }
}
