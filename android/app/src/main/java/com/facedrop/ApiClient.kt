package com.facedrop

import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.MessageDigest

/**
 * FaceDrop relay client — HttpURLConnection only, no third-party deps.
 * Mirrors relay/server.py endpoints.
 */
class ApiClient(baseUrl: String) {
    private val base = baseUrl.trimEnd('/')

    private fun postJson(path: String, body: JSONObject): JSONObject {
        val conn = URL(base + path).openConnection() as HttpURLConnection
        conn.requestMethod = "POST"
        conn.doOutput = true
        conn.setRequestProperty("Content-Type", "application/json")
        conn.connectTimeout = 30000
        conn.readTimeout = 30000
        conn.outputStream.use { it.write(body.toString().toByteArray()) }
        val text = conn.inputStream.bufferedReader().readText()
        conn.disconnect()
        return JSONObject(text)
    }

    private fun getText(path: String): String {
        val conn = URL(base + path).openConnection() as HttpURLConnection
        conn.connectTimeout = 30000
        conn.readTimeout = 30000
        val text = conn.inputStream.bufferedReader().readText()
        conn.disconnect()
        return text
    }

    fun register(code: String, name: String, platform: String = "android", lanUrl: String = ""): JSONObject =
        postJson("/register", JSONObject()
            .put("code", code).put("name", name).put("platform", platform).put("lan_url", lanUrl))

    /** Try direct same-Wi-Fi upload to peer's lan_url. Returns true if sent directly. */
    fun tryDirectUpload(lanUrl: String, file: File, displayName: String): Boolean {
        if (lanUrl.isEmpty()) return false
        val base = lanUrl.trimEnd('/')
        return try {
            val health = URL("$base/health").openConnection() as HttpURLConnection
            health.connectTimeout = 1500
            health.readTimeout = 1500
            val ok = health.responseCode == 200
            health.disconnect()
            if (!ok) return false

            val conn = URL("$base/direct_upload").openConnection() as HttpURLConnection
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/octet-stream")
            conn.setRequestProperty("Content-Length", file.length().toString())
            conn.setRequestProperty("X-Filename", displayName)
            conn.connectTimeout = 2000
            conn.readTimeout = 600000
            file.inputStream().use { input ->
                conn.outputStream.use { out ->
                    val buf = ByteArray(65536)
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n)
                    }
                }
            }
            val sent = conn.responseCode in 200..299
            conn.disconnect()
            sent
        } catch (_: Exception) {
            false
        }
    }

    fun devices(code: String, deviceId: String): JSONArray =
        JSONArray(getText("/devices?code=${enc(code)}&device_id=${enc(deviceId)}"))

    fun inbox(code: String, deviceId: String): JSONArray =
        JSONArray(getText("/inbox?code=${enc(code)}&device_id=${enc(deviceId)}"))

    fun createTransfer(code: String, fromDevice: String, toDevice: String,
                       filename: String, size: Long, sha256: String): JSONObject =
        postJson("/transfers", JSONObject()
            .put("code", code).put("from_device", fromDevice).put("to_device", toDevice)
            .put("filename", filename).put("size", size).put("sha256", sha256))

    fun upload(transferId: String, file: File) {
        val conn = URL("$base/transfers/$transferId/upload").openConnection() as HttpURLConnection
        conn.requestMethod = "POST"
        conn.doOutput = true
        conn.setRequestProperty("Content-Type", "application/octet-stream")
        conn.setRequestProperty("Content-Length", file.length().toString())
        conn.connectTimeout = 30000
        conn.readTimeout = 600000
        file.inputStream().use { input ->
            conn.outputStream.use { out ->
                val buf = ByteArray(65536)
                while (true) {
                    val n = input.read(buf)
                    if (n < 0) break
                    out.write(buf, 0, n)
                }
            }
        }
        conn.inputStream.bufferedReader().readText() // drain
        conn.disconnect()
    }

    fun download(transferId: String, code: String, deviceId: String, dest: File) {
        val conn = URL("$base/transfers/$transferId/download?code=${enc(code)}&device_id=${enc(deviceId)}")
            .openConnection() as HttpURLConnection
        conn.connectTimeout = 30000
        conn.readTimeout = 600000
        conn.inputStream.use { input ->
            FileOutputStream(dest).use { out ->
                val buf = ByteArray(65536)
                while (true) {
                    val n = input.read(buf)
                    if (n < 0) break
                    out.write(buf, 0, n)
                }
            }
        }
        conn.disconnect()
    }

    fun ack(transferId: String, code: String, deviceId: String) {
        postJson("/transfers/$transferId/ack",
            JSONObject().put("code", code).put("device_id", deviceId))
    }

    /** Full send: hash -> create transfer -> upload raw bytes. */
    fun sendFile(code: String, fromDevice: String, toDevice: String, file: File, displayName: String) {
        val sha = sha256Of(file)
        val t = createTransfer(code, fromDevice, toDevice, displayName, file.length(), sha)
        upload(t.getString("id"), file)
    }

    companion object {
        fun enc(s: String): String = URLEncoder.encode(s, "UTF-8")

        fun sha256Of(file: File): String {
            val md = MessageDigest.getInstance("SHA-256")
            file.inputStream().use { input ->
                val buf = ByteArray(65536)
                while (true) {
                    val n = input.read(buf)
                    if (n < 0) break
                    md.update(buf, 0, n)
                }
            }
            return md.digest().joinToString("") { "%02x".format(it) }
        }
    }
}
