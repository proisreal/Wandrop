package com.facedrop

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.ContentValues
import android.content.Intent
import android.os.Build
import android.os.IBinder
import android.provider.MediaStore
import android.util.Log
import org.json.JSONArray
import java.io.File
import java.io.FileOutputStream

/**
 * Foreground service that polls the relay inbox and auto-saves incoming
 * files to Downloads/FaceDrop. Keeps running while the app is closed.
 * Restarted after reboot by BootReceiver (if paired).
 */
class ReceiverService : Service() {
    private var running = false
    private val prefs by lazy { Prefs(this) }

    override fun onCreate() {
        super.onCreate()
        startForeground(NOTIF_ID, buildNotification())
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!running) {
            running = true
            Thread { pollLoop() }.start()
        }
        return START_STICKY
    }

    override fun onDestroy() {
        running = false
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun pollLoop() {
        while (running) {
            try {
                if (prefs.paired) {
                    val client = ApiClient(prefs.relayUrl)
                    val items: JSONArray = client.inbox(prefs.code, prefs.deviceId)
                    for (i in 0 until items.length()) {
                        val t = items.getJSONObject(i)
                        receiveOne(client, t.getString("id"), t.getString("filename"),
                                   t.optString("sha256", ""))
                    }
                }
            } catch (e: Exception) {
                Log.w("FaceDrop", "poll failed: ${e.message}")
            }
            try { Thread.sleep(3000) } catch (_: InterruptedException) { break }
        }
    }

    private fun receiveOne(client: ApiClient, id: String, filename: String, expectedSha: String) {
        val tmp = File(cacheDir, "incoming_$id")
        client.download(id, prefs.code, prefs.deviceId, tmp)
        val ok = expectedSha.isEmpty() || ApiClient.sha256Of(tmp) == expectedSha
        saveToDownloads(tmp, filename)
        tmp.delete()
        prefs.addRecentFile(filename)
        client.ack(id, prefs.code, prefs.deviceId)
        notifyReceived(filename, ok)
    }

    /** Save into Downloads/FaceDrop (MediaStore on Android 10+, file on older). */
    private fun saveToDownloads(src: File, filename: String) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val resolver = contentResolver
            val dir = ContentValues().apply {
                put(MediaStore.Downloads.DISPLAY_NAME, filename)
                put(MediaStore.Downloads.RELATIVE_PATH, "Download/FaceDrop")
            }
            val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, dir) ?: return
            resolver.openOutputStream(uri)?.use { out ->
                src.inputStream().use { it.copyTo(out) }
            }
        } else {
            @Suppress("DEPRECATION")
            val dir = File(
                android.os.Environment.getExternalStoragePublicDirectory(
                    android.os.Environment.DIRECTORY_DOWNLOADS), "FaceDrop")
            dir.mkdirs()
            val dest = File(dir, filename)
            FileOutputStream(dest).use { out -> src.inputStream().use { it.copyTo(out) } }
        }
    }

    private fun buildNotification(): Notification {
        val channelId = "facedrop_receiver"
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(channelId, "FaceDrop receiving",
                NotificationManager.IMPORTANCE_LOW)
            (getSystemService(NOTIFICATION_SERVICE) as NotificationManager)
                .createNotificationChannel(ch)
        }
        val b = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, channelId)
        } else {
            @Suppress("DEPRECATION") Notification.Builder(this)
        }
        return b.setContentTitle("FaceDrop")
            .setContentText("Receiving files in the background")
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .build()
    }

    private fun notifyReceived(filename: String, ok: Boolean) {
        val nm = getSystemService(NOTIFICATION_SERVICE) as NotificationManager
        val b = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, "facedrop_receiver")
        } else {
            @Suppress("DEPRECATION") Notification.Builder(this)
        }
        nm.notify(NOTIF_ID + 1, b.setContentTitle("FaceDrop")
            .setContentText((if (ok) "Received " else "Received (checksum mismatch) ") + filename)
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .build())
    }

    companion object {
        private const val NOTIF_ID = 1001
    }
}
