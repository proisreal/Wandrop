package com.facedrop

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.MotionEvent
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast

/**
 * Pairing screen for FaceDrop:
 *   - Status pill (tvStatus) is only shown during active connect/transfer/receive.
 *   - Right-edge handle aligned at the Volume Up key position pulls out a
 *     slidebar drawer showing recently received files.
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

        val edgeHandle = findViewById<View>(R.id.edgeHandle)
        val drawerBackdrop = findViewById<View>(R.id.drawerBackdrop)
        val sideDrawer = findViewById<LinearLayout>(R.id.sideDrawer)
        val recentList = findViewById<LinearLayout>(R.id.recentList)
        val btnCloseDrawer = findViewById<Button>(R.id.btnCloseDrawer)

        fun showPill(text: String) {
            tvStatus.text = text
            tvStatus.visibility = View.VISIBLE
        }

        fun hidePill() {
            tvStatus.visibility = View.GONE
        }

        fun openDrawer() {
            recentList.removeAllViews()
            val files = prefs.getRecentFiles()
            if (files.isEmpty()) {
                val empty = TextView(this).apply {
                    text = "No files received yet."
                    setTextColor(getColor(R.color.muted))
                    textSize = 13f
                }
                recentList.addView(empty)
            } else {
                for (name in files) {
                    val item = TextView(this).apply {
                        text = name
                        setTextColor(getColor(R.color.text))
                        textSize = 13f
                        background = getDrawable(R.drawable.bg_input)
                        setPadding(32, 26, 32, 26)
                        val lp = LinearLayout.LayoutParams(
                            LinearLayout.LayoutParams.MATCH_PARENT,
                            LinearLayout.LayoutParams.WRAP_CONTENT
                        )
                        lp.bottomMargin = 16
                        layoutParams = lp
                    }
                    recentList.addView(item)
                }
            }
            drawerBackdrop.visibility = View.VISIBLE
            sideDrawer.visibility = View.VISIBLE
        }

        fun closeDrawer() {
            drawerBackdrop.visibility = View.GONE
            sideDrawer.visibility = View.GONE
        }

        // Pull left from the Volume Up edge handle (or tap it) to open the slidebar
        var startX = 0f
        edgeHandle.setOnTouchListener { _, ev ->
            when (ev.action) {
                MotionEvent.ACTION_DOWN -> {
                    startX = ev.rawX
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    if (startX - ev.rawX > 36f) {
                        openDrawer()
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (kotlin.math.abs(startX - ev.rawX) < 16f) {
                        openDrawer()
                    }
                    true
                }
                else -> false
            }
        }
        drawerBackdrop.setOnClickListener { closeDrawer() }
        btnCloseDrawer.setOnClickListener { closeDrawer() }

        etRelay.setText(prefs.relayUrl)
        etCode.setText(prefs.code)
        etName.setText(prefs.deviceName.ifEmpty { Build.MODEL ?: "Android" })

        // Pill stays hidden when idle; start background receiver if already paired
        hidePill()
        if (prefs.paired) {
            startReceiver()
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
            showPill("Connecting…")
            Thread {
                try {
                    val res = ApiClient(relay).register(code, name, "android")
                    prefs.relayUrl = relay
                    prefs.code = code
                    prefs.deviceName = name
                    prefs.deviceId = res.getString("device_id")
                    prefs.token = res.optString("token", "")
                    runOnUiThread {
                        hidePill()
                        startReceiver()
                        Toast.makeText(this, "Connected ($code)!", Toast.LENGTH_SHORT).show()
                    }
                } catch (e: Exception) {
                    runOnUiThread {
                        hidePill()
                        Toast.makeText(this, "Could not reach relay: ${e.message}", Toast.LENGTH_LONG).show()
                    }
                }
            }.start()
        }

        btnUnpair.setOnClickListener {
            prefs.clearPairing()
            stopService(Intent(this, ReceiverService::class.java))
            hidePill()
            Toast.makeText(this, "Unpaired", Toast.LENGTH_SHORT).show()
        }

        btnBattery.setOnClickListener {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                val pm = getSystemService(POWER_SERVICE) as PowerManager
                if (pm.isIgnoringBatteryOptimizations(packageName)) {
                    Toast.makeText(this, "Battery optimization already disabled", Toast.LENGTH_SHORT).show()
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
