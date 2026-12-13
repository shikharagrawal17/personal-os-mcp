package com.personal.os

import android.content.Context

object Config {
    private const val PREFS = "personalos"
    const val DEFAULT_URL = "https://personal-os-mcp-u6lw.onrender.com"

    val KNOWN_PACKAGES: LinkedHashMap<String, String> = linkedMapOf(
        "com.google.android.apps.messaging" to "Google Messages (SMS)",
        "com.samsung.android.messaging" to "Samsung Messages (SMS)",
        "com.google.android.apps.nbu.paisa.user" to "Google Pay (UPI)",
        "com.phonepe.app" to "PhonePe (UPI)",
        "net.one97.paytm" to "Paytm (UPI)"
    )

    private val DEFAULT_ENABLED = setOf(
        "com.google.android.apps.messaging",
        "com.samsung.android.messaging"
    )

    fun save(c: Context, url: String, token: String) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString("url", url.trim().trimEnd('/'))
            .putString("token", token.trim())
            .apply()
    }

    fun url(c: Context): String {
        val v = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("url", "") ?: ""
        return v.ifBlank { DEFAULT_URL }
    }

    fun token(c: Context): String =
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("token", "") ?: ""

    fun enabledPackages(c: Context): Set<String> {
        val prefs = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        if (!prefs.contains("allowed_packages")) return DEFAULT_ENABLED
        return prefs.getStringSet("allowed_packages", DEFAULT_ENABLED) ?: DEFAULT_ENABLED
    }

    fun setPackageEnabled(c: Context, pkg: String, enabled: Boolean) {
        val next = enabledPackages(c).toMutableSet()
        if (enabled) next.add(pkg) else next.remove(pkg)
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putStringSet("allowed_packages", next)
            .apply()
    }

    fun setLastStatus(c: Context, status: String) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString("last_status", status)
            .apply()
    }

    fun lastStatus(c: Context): String =
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("last_status", "No events synced yet.") ?: "No events synced yet."
}
