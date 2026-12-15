package com.personal.os

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.media.RingtoneManager
import android.net.Uri
import android.util.Log
import androidx.core.app.NotificationCompat
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import java.time.OffsetDateTime

class PersonalFcmService : FirebaseMessagingService() {

    private val continuityChannelId = "personalos_continuity_v1"

    override fun onNewToken(token: String) {
        super.onNewToken(token)
        Config.setFcmToken(applicationContext, token)
        ReminderWorkers.enqueueTokenRegistration(applicationContext)
    }

    private fun ensureContinuityChannel(): NotificationManager {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (nm.getNotificationChannel(continuityChannelId) == null) {
            val ch = NotificationChannel(
                continuityChannelId,
                "ShikharOS Continuity",
                NotificationManager.IMPORTANCE_HIGH
            ).apply {
                description = "Handoff links, Universal Clipboard updates, and Find My pings"
                enableVibration(true)
                enableLights(true)
                lightColor = Color.parseColor("#FF5900")
            }
            nm.createNotificationChannel(ch)
        }
        return nm
    }

    private fun showContinuityNotification(id: Int, title: String, body: String, tapIntent: Intent, ringAlarm: Boolean = false) {
        val nm = ensureContinuityChannel()
        val pi = PendingIntent.getActivity(
            applicationContext,
            id,
            tapIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val soundUri = RingtoneManager.getDefaultUri(
            if (ringAlarm) RingtoneManager.TYPE_ALARM else RingtoneManager.TYPE_NOTIFICATION
        )
        val notif = NotificationCompat.Builder(applicationContext, continuityChannelId)
            .setSmallIcon(R.drawable.ic_stat_personalos)
            .setColor(Color.parseColor("#FF5900"))
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setSound(soundUri)
            .setAutoCancel(true)
            .setContentIntent(pi)
            .build()
        nm.notify(id, notif)
    }

    override fun onMessageReceived(message: RemoteMessage) {
        super.onMessageReceived(message)
        val data = message.data
        Log.d("PersonalOS", "FCM data received: $data")
        when (data["action"]) {
            "sync_reminders" -> {
                val id = data["reminder_id"]?.toIntOrNull() ?: 0
                val title = data["title"].orEmpty()
                val dueAt = data["due_at"].orEmpty()
                val notes = data["notes"].orEmpty()
                if (id > 0 && title.isNotBlank() && dueAt.isNotBlank()) {
                    runCatching {
                        val millis = OffsetDateTime.parse(dueAt).toInstant().toEpochMilli()
                        ReminderScheduler.scheduleAlarm(applicationContext, id, title, notes, dueAt, millis)
                    }
                }
                ReminderWorkers.enqueueImmediateSync(applicationContext)
            }
            "handoff" -> {
                val hid = data["handoff_id"]?.toIntOrNull() ?: (System.currentTimeMillis() % 10000).toInt()
                val title = data["title"].orEmpty().ifBlank { "Handoff Received" }
                val url = data["url"].orEmpty()
                val text = data["text"].orEmpty()
                val src = data["source_device_name"].orEmpty().ifBlank { "Mac/Web" }
                val tapIntent = if (url.startsWith("http")) {
                    Intent(Intent.ACTION_VIEW, Uri.parse(url)).apply { flags = Intent.FLAG_ACTIVITY_NEW_TASK }
                } else {
                    Intent(applicationContext, MainActivity::class.java).apply {
                        putExtra("open_tab", "continuity")
                        flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
                    }
                }
                showContinuityNotification(
                    70000 + hid,
                    "↗ Handoff from $src",
                    if (url.isNotBlank()) "$title\n$url" else "$title\n$text",
                    tapIntent
                )
            }
            "clipboard" -> {
                val cid = data["clipboard_id"]?.toIntOrNull() ?: 1
                val content = data["content"].orEmpty()
                val src = data["source_device_name"].orEmpty().ifBlank { "Device" }
                val tapIntent = Intent(applicationContext, MainActivity::class.java).apply {
                    putExtra("open_tab", "continuity")
                    putExtra("copy_clip_text", content)
                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
                }
                showContinuityNotification(
                    75000 + (cid % 500),
                    "📋 Clipboard from $src",
                    content.take(200),
                    tapIntent
                )
            }
            "ping_device" -> {
                val msg = data["message"].orEmpty().ifBlank { "Find My Device ping" }
                val src = data["source_device_name"].orEmpty().ifBlank { "ShikharOS" }
                val tapIntent = Intent(applicationContext, MainActivity::class.java).apply {
                    putExtra("open_tab", "continuity")
                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
                }
                showContinuityNotification(79999, "🔔 Ping from $src", msg, tapIntent, ringAlarm = true)
            }
            "drop" -> {
                val did = data["drop_id"]?.toIntOrNull() ?: 1
                val fn = data["filename"].orEmpty().ifBlank { "Shared file" }
                val src = data["source_device_name"].orEmpty().ifBlank { "Mac/Web" }
                val tapIntent = Intent(applicationContext, MainActivity::class.java).apply {
                    putExtra("open_tab", "continuity")
                    flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
                }
                showContinuityNotification(76000 + (did % 500), "📦 AirDrop from $src", fn, tapIntent)
            }
        }
    }
}
