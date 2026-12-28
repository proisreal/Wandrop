package com.facedrop

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.OpenableColumns
import android.widget.Toast
import java.io.File

/**
 * Share target (ACTION_SEND / ACTION_SEND_MULTIPLE).
 * Appears in the system Share sheet as "FaceDrop": copies the shared
 * content URIs to temp files, uploads them to the paired room, and closes.
 * Works without opening the main app first (uses saved pairing prefs).
 */
class ShareActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = Prefs(this)
        if (!prefs.paired) {
            Toast.makeText(this, "FaceDrop: pair first (open FaceDrop once)", Toast.LENGTH_LONG).show()
            finish()
            return
        }

        val uris = collectUris(intent)
        if (uris.isEmpty()) {
            finish()
            return
        }

        // Upload off the UI thread, then close.
        Thread {
            try {
                val client = ApiClient(prefs.relayUrl)
                for (uri in uris) {
                    val tmp = copyToTemp(uri)
                    val name = queryName(uri) ?: "shared_file"
                    client.sendFile(prefs.code, prefs.deviceId, prefs.target, tmp, name)
                    tmp.delete()
                }
                runOnUiThread {
                    Toast.makeText(this, "FaceDrop: sent ✓", Toast.LENGTH_SHORT).show()
                    finish()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    Toast.makeText(this, "FaceDrop: send failed (${e.message})", Toast.LENGTH_LONG).show()
                    finish()
                }
            }
        }.start()
    }

    private fun collectUris(intent: Intent?): List<Uri> {
        val out = mutableListOf<Uri>()
        if (intent == null) return out
        when (intent.action) {
            Intent.ACTION_SEND -> intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)?.let { out.add(it) }
            Intent.ACTION_SEND_MULTIPLE ->
                intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)?.let { out.addAll(it) }
        }
        return out
    }

    private fun copyToTemp(uri: Uri): File {
        val tmp = File.createTempFile("facedrop_share_", ".bin", cacheDir)
        contentResolver.openInputStream(uri)?.use { input ->
            tmp.outputStream().use { out -> input.copyTo(out) }
        }
        return tmp
    }

    private fun queryName(uri: Uri): String? {
        return try {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)
                ?.use { c ->
                    if (c.moveToFirst()) c.getString(0) else null
                }
        } catch (_: Exception) {
            null
        }
    }
}
