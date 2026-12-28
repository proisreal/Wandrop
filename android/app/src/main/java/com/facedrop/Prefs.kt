package com.facedrop

import android.content.Context
import android.content.SharedPreferences

/** Persists pairing state (relay URL, code, device id/token). */
class Prefs(context: Context) {
    private val sp: SharedPreferences =
        context.getSharedPreferences("facedrop", Context.MODE_PRIVATE)

    var relayUrl: String
        get() = sp.getString("relay_url", "") ?: ""
        set(v) = sp.edit().putString("relay_url", v).apply()

    var code: String
        get() = sp.getString("code", "") ?: ""
        set(v) = sp.edit().putString("code", v).apply()

    var deviceName: String
        get() = sp.getString("device_name", "") ?: ""
        set(v) = sp.edit().putString("device_name", v).apply()

    var deviceId: String
        get() = sp.getString("device_id", "") ?: ""
        set(v) = sp.edit().putString("device_id", v).apply()

    var token: String
        get() = sp.getString("token", "") ?: ""
        set(v) = sp.edit().putString("token", v).apply()

    var target: String
        get() = sp.getString("target", "all") ?: "all"
        set(v) = sp.edit().putString("target", v).apply()

    /** Recent received files, newest first, stored as newline-separated entries. */
    fun addRecentFile(name: String) {
        val current = getRecentFiles().toMutableList()
        current.remove(name)
        current.add(0, name)
        val trimmed = current.take(30)
        sp.edit().putString("recent_files", trimmed.joinToString("\n")).apply()
    }

    fun getRecentFiles(): List<String> {
        val raw = sp.getString("recent_files", "") ?: ""
        return if (raw.isEmpty()) emptyList() else raw.split("\n").filter { it.isNotBlank() }
    }

    val paired: Boolean get() = relayUrl.isNotEmpty() && code.isNotEmpty() && deviceId.isNotEmpty()

    fun clearPairing() {
        sp.edit().remove("device_id").remove("token").apply()
    }
}
