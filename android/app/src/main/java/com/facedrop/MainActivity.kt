package com.facedrop

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import android.widget.Toast

/**
 * Simple pairing screen for FaceDrop:
 *   Relay URL, Pairing code, Device name, Connect button,
 *   plus a battery-optimization exemption button so Android doesn't kill
 *   the background ReceiverService.
 */
class MainActivity : Activity() {
    private val prefs by lazy { Prefs(this) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        val etRelay = findViewById<EditText>(R.id.etRelay)
        val etCode = findViewById<EditText>(R.id.etCode)
        val etName = findViewById<EditText>(R.id.etName)
        val btnConnect = findViewById<Button>(R.id.btnConnect)
        val btnUnpair = findViewById<Button>(R.id.btnUnpair)
        val btnBattery = findViewById<Button>(R.id.btnBattery)
        val tvStatus = findViewById<TextView>(R.id.tvStatus)

        etRelay.setText(prefs.relayUrl)
        etCode.setText(prefs.code)
        etName.setText(prefs.deviceName.ifEmpty { Build.MODEL ?: "Android" })

        if (prefs.paired) {
            tvStatus.text = "Paired (${prefs.code}) — receiving in background"
            startReceiver()
        } else {
            tvStatus.text = "Not paired — enter relay URL + pairing code"
        }

        btnConnect.setOnClickListener {
            var relay = etRelay.text.toString().trim()
            val code = etCode.text.toString().trim().uppercase()
            val name = etName.text.toString().trim().ifEmpty { "Android" }
            if (relay.isEmpty() || code.isEmpty()) {
                Toast.makeText(this, "Enter relay URL and pairing code", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            if (!relay.startsWith("http")) relay = "http://$relay"
            tvStatus.text = "Connecting…"
            Thread {
                try {
                    val res = ApiClient(relay).register(code, name, "android")
                    prefs.relayUrl = relay
                    prefs.code = code
                    prefs.deviceName = name
                    prefs.deviceId = res.getString("device_id")
                    prefs.token = res.optString("token", "")
                    runOnUiThread {
                        tvStatus.text = "Paired ($code) — receiving in background"
                        startReceiver()
                        Toast.makeText(this, "Connected!", Toast.LENGTH_SHORT).show()
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        tvStatus.text = "Could not reach relay: ${e.message}"
                    }
                }
            }.start()
        }

        btnUnpair.setOnClickListener {
            prefs.clearPairing()
            stopService(Intent(this, ReceiverService::class.java))
            tvStatus.text = "Unpaired — background receiving stopped"
        }

        btnBattery.setOnClickListener {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                val pm = getSystemService(POWER_SERVICE) as PowerManager
                if (pm.isIgnoringBatteryOptimizations(packageName)) {
                    Toast.makeText(this, "Battery optimization already disabled ✓", Toast.LENGTH_SHORT).show()
                } else {
                    try {
                        startActivity(Intent(
                            Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                            Uri.parse("package:$packageName")
                        ))
                    } catch (_: Exception) {
                        startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                    }
                }
            }
        }
    }

    private fun startReceiver() {
        val svc = Intent(this, ReceiverService::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(svc)
        } else {
            startService(svc)
        }
    }
}
