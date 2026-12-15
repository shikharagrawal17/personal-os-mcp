package com.personal.os

import android.content.Context
import android.os.Build
import java.security.MessageDigest
import java.util.UUID

object Config {
    private const val PREFS = "personalos"
    const val DEFAULT_URL = "https://personal-os-mcp-u6lw.onrender.com"

    val KNOWN_PACKAGES: LinkedHashMap<String, String> = linkedMapOf(
        "com.google.android.apps.messaging" to "Google Messages (SMS)",
        "com.samsung.android.messaging" to "Samsung Messages (SMS)",
        "com.whatsapp" to "WhatsApp (Personal Sync)",
        "com.whatsapp.w4b" to "WhatsApp Business",
        "com.google.android.apps.nbu.paisa.user" to "Google Pay (UPI)",
        "com.phonepe.app" to "PhonePe (UPI)",
        "net.one97.paytm" to "Paytm (UPI)"
    )

    private val DEFAULT_ENABLED = setOf(
        "com.google.android.apps.messaging",
        "com.samsung.android.messaging",
        "com.whatsapp"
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

    fun deviceId(c: Context): String {
        val prefs = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val existing = prefs.getString("device_id", null)
        if (!existing.isNullOrBlank()) return existing
        val generated = "android-${UUID.randomUUID()}"
        prefs.edit().putString("device_id", generated).apply()
        return generated
    }

    fun fcmToken(c: Context): String =
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("fcm_token", "") ?: ""

    fun setFcmToken(c: Context, fcm: String) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString("fcm_token", fcm.trim())
            .apply()
    }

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

    fun setReminderSummary(c: Context, summary: String) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString("reminder_summary", summary)
            .apply()
    }

    fun reminderSummary(c: Context): String =
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("reminder_summary", "No active reminders synced yet.") ?: "No active reminders synced yet."

    fun scheduledReminderIds(c: Context): Set<String> =
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getStringSet("scheduled_reminder_ids", emptySet()) ?: emptySet()

    fun setScheduledReminderIds(c: Context, ids: Set<String>) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putStringSet("scheduled_reminder_ids", ids)
            .apply()
    }

    fun firedReminderKeys(c: Context): Set<String> =
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getStringSet("fired_reminder_keys", emptySet()) ?: emptySet()

    fun markReminderFired(c: Context, key: String) {
        val next = firedReminderKeys(c).toMutableSet()
        next.add(key)
        if (next.size > 200) next.clear()
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putStringSet("fired_reminder_keys", next)
            .apply()
    }

    @Synchronized
    fun checkAndMarkIngestSeen(c: Context, key: String): Boolean {
        val prefs = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val raw = prefs.getString("seen_ingest_keys_v1", "") ?: ""
        val list = if (raw.isEmpty()) ArrayList() else raw.split("|").filterTo(ArrayList()) { it.isNotEmpty() }
        if (key in list) return true
        list.add(key)
        if (list.size > 400) {
            list.subList(0, list.size - 350).clear()
        }
        prefs.edit().putString("seen_ingest_keys_v1", list.joinToString("|")).apply()
        return false
    }

    fun deviceName(c: Context): String {
        val saved = c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("device_name", "") ?: ""
        return saved.ifBlank { "${Build.MANUFACTURER} ${Build.MODEL}".trim() }
    }

    fun setDeviceName(c: Context, name: String) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString("device_name", name.trim())
            .apply()
    }

    fun lastClipHash(c: Context): String =
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("last_clip_hash", "") ?: ""

    fun setLastClipHash(c: Context, hash: String) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString("last_clip_hash", hash)
            .apply()
    }

    fun sha256(text: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(text.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }
    }

    fun lastHeartbeatAt(c: Context): Long =
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getLong("last_heartbeat_ms", 0L)

    fun setLastHeartbeatAt(c: Context, ts: Long) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putLong("last_heartbeat_ms", ts)
            .apply()
    }

    fun batterySaverSync(c: Context): Boolean =
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean("battery_saver_sync", true)

    fun setBatterySaverSync(c: Context, enabled: Boolean) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putBoolean("battery_saver_sync", enabled)
            .apply()
    }
}
