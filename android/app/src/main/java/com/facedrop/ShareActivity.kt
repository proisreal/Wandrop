package com.facedrop

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.OpenableColumns
import android.widget.Toast
import java.io.File

/**
 * Share target (ACTION_SEND / ACTION_SEND_MULTIPLE).
 * - If 0 or 1 other device is in the room: uploads automatically and closes.
 * - If multiple devices are available: shows a dialog asking which device to send to.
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

        Thread {
            try {
                val client = ApiClient(prefs.relayUrl)
                val devsJson = client.devices(prefs.code, prefs.deviceId)
                val others = mutableListOf<Pair<String, String>>() // (device_id, label)
                for (i in 0 until devsJson.length()) {
                    val d = devsJson.getJSONObject(i)
                    val id = d.getString("device_id")
                    if (id == prefs.deviceId) continue
                    val dot = if (d.optBoolean("online", false)) "● " else "○ "
                    others.add(id to "$dot${d.getString("name")} (${d.optString("platform", "device")})")
                }

                when (others.size) {
                    0 -> uploadAndFinish(client, prefs, uris, "all")
                    1 -> uploadAndFinish(client, prefs, uris, others[0].first)
                    else -> {
                        val labels = (listOf("Everyone in the room (broadcast)") + others.map { it.second }).toTypedArray()
                        val ids = listOf("all") + others.map { it.first }
                        runOnUiThread {
                            AlertDialog.Builder(this)
                                .setTitle("Send to…")
                                .setItems(labels) { _, which ->
                                    Thread {
                                        uploadAndFinish(client, prefs, uris, ids[which])
                                    }.start()
                                }
                                .setOnCancelListener { finish() }
                                .show()
                        }
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    Toast.makeText(this, "FaceDrop: send failed (${e.message})", Toast.LENGTH_LONG).show()
                    finish()
                }
            }
        }.start()
    }

    private fun uploadAndFinish(client: ApiClient, prefs: Prefs, uris: List<Uri>, target: String) {
        try {
            for (uri in uris) {
                val tmp = copyToTemp(uri)
                val name = queryName(uri) ?: "shared_file"
                client.sendFile(prefs.code, prefs.deviceId, target, tmp, name)
                tmp.delete()
            }
            runOnUiThread {
                Toast.makeText(this, "FaceDrop: sent", Toast.LENGTH_SHORT).show()
                finish()
            }
        } catch (e: Exception) {
            runOnUiThread {
                Toast.makeText(this, "FaceDrop: send failed (${e.message})", Toast.LENGTH_LONG).show()
                finish()
            }
        }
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
