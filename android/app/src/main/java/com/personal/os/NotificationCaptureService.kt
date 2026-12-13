package com.personal.os
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.time.Instant
import java.util.concurrent.TimeUnit

class NotificationCaptureService : NotificationListenerService() {
    private val client = OkHttpClient.Builder().callTimeout(15, TimeUnit.SECONDS).build()
    private val jsonType = "application/json; charset=utf-8".toMediaType()
    // Narrow default. Add exact bank/UPI package IDs only after explicit review.
    private val allowedPackages = setOf("com.google.android.apps.messaging")
    private val otpPattern = Regex("(?i)\\b(otp|one.?time password|verification code|authentication code)\\b")

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        if (sbn.packageName !in allowedPackages) return
        val extras = sbn.notification.extras ?: return
        val title = extras.getCharSequence("android.title")?.toString().orEmpty()
        val body = extras.getCharSequence("android.text")?.toString().orEmpty()
        if (title.isBlank() && body.isBlank() || otpPattern.containsMatchIn("$title $body")) return
        val base = Config.url(this)
        val token = Config.token(this)
        if (!base.startsWith("https://") || token.isBlank()) {
            Log.w("PersonalOS", "Configure HTTPS URL and device token first"); return
        }
        val payload = JSONObject().apply {
            put("package_name", sbn.packageName); put("title", title.take(200)); put("text", body.take(2000))
            put("posted_at", Instant.ofEpochMilli(sbn.postTime).toString()); put("event_id", "${sbn.key}:${sbn.postTime}")
        }
        val request = Request.Builder().url("$base/v1/ingest/notification")
            .header("Authorization", "Bearer $token")
            .post(payload.toString().toRequestBody(jsonType)).build()
        client.newCall(request).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) { Log.e("PersonalOS", "Upload failed", e) }
            override fun onResponse(call: Call, response: Response) {
                Log.d("PersonalOS", "Ingestion status=${response.code}"); response.close()
            }
        })
    }
}
