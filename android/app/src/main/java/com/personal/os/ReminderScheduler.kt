package com.personal.os

import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.RingtoneManager
import android.os.Build
import androidx.core.app.NotificationCompat
import org.json.JSONArray
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

object ReminderScheduler {
    const val CHANNEL_ID = "personalos_reminders_v1"
    const val ACTION_TRIGGER = "com.personal.os.ACTION_TRIGGER_REMINDER"
    const val ACTION_COMPLETE = "com.personal.os.ACTION_COMPLETE_REMINDER"

    private val VIBRATION_PATTERN = longArrayOf(0, 350, 180, 350, 180, 450)
    private val DISPLAY_FMT = DateTimeFormatter.ofPattern("dd MMM, hh:mm a")

    fun ensureChannel(ctx: Context) {
        val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (nm.getNotificationChannel(CHANNEL_ID) != null) return

        val soundUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
        val audioAttrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build()

        val channel = NotificationChannel(
            CHANNEL_ID,
            "PersonalOS Reminders",
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = "Scheduled PersonalOS reminders with sound and vibration"
            enableVibration(true)
            vibrationPattern = VIBRATION_PATTERN
            setSound(soundUri, audioAttrs)
            enableLights(true)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
        }
        nm.createNotificationChannel(channel)
    }

    private fun triggerIntent(ctx: Context, id: Int, title: String, notes: String, dueAt: String): PendingIntent {
        val intent = Intent(ctx, ReminderAlarmReceiver::class.java).apply {
            action = ACTION_TRIGGER
            putExtra("reminder_id", id)
            putExtra("title", title)
            putExtra("notes", notes)
            putExtra("due_at", dueAt)
        }
        return PendingIntent.getBroadcast(
            ctx,
            id,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
    }

    fun scheduleAlarm(ctx: Context, id: Int, title: String, notes: String, dueAtIso: String, triggerAtMillis: Long) {
        ensureChannel(ctx)
        val now = System.currentTimeMillis()
        val key = "$id:$dueAtIso"

        if (triggerAtMillis <= now) {
            // Fire right away if recently due (within 2 hours) and not fired yet
            if (now - triggerAtMillis <= 2 * 60 * 60 * 1000L && key !in Config.firedReminderKeys(ctx)) {
                Config.markReminderFired(ctx, key)
                showReminderNotification(ctx, id, title, notes)
            }
            return
        }

        val am = ctx.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        val pi = triggerIntent(ctx, id, title, notes, dueAtIso)

        val showIntent = PendingIntent.getActivity(
            ctx,
            id + 100000,
            Intent(ctx, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && !am.canScheduleExactAlarms()) {
            am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAtMillis, pi)
        } else {
            // setAlarmClock wakes Samsung Doze reliably at exact second
            val info = AlarmManager.AlarmClockInfo(triggerAtMillis, showIntent)
            am.setAlarmClock(info, pi)
        }
    }

    fun cancelAlarm(ctx: Context, id: Int) {
        val am = ctx.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        val pi = triggerIntent(ctx, id, "", "", "")
        am.cancel(pi)
    }

    fun applyRemindersJson(ctx: Context, jsonArrayStr: String) {
        val arr = JSONArray(jsonArrayStr)
        val activeIds = mutableSetOf<String>()
        val summaryLines = mutableListOf<String>()

        for (i in 0 until arr.length()) {
            val obj = arr.getJSONObject(i)
            val id = obj.getInt("id")
            val title = obj.getString("title")
            val dueAt = obj.getString("due_at")
            val notes = obj.optString("notes", "")

            val instant = OffsetDateTime.parse(dueAt).toInstant()
            val millis = instant.toEpochMilli()
            activeIds.add(id.toString())
            scheduleAlarm(ctx, id, title, notes, dueAt, millis)

            if (summaryLines.size < 5) {
                val localStr = instant.atZone(ZoneId.systemDefault()).format(DISPLAY_FMT)
                summaryLines.add("• $title ($localStr)")
            }
        }

        // Cancel alarms for reminders that were completed/removed
        val prevIds = Config.scheduledReminderIds(ctx)
        for (oldId in prevIds) {
            if (oldId !in activeIds) {
                oldId.toIntOrNull()?.let { cancelAlarm(ctx, it) }
            }
        }
        Config.setScheduledReminderIds(ctx, activeIds)
        val summary = if (summaryLines.isEmpty()) {
            "0 active reminders"
        } else {
            "${arr.length()} scheduled:\n" + summaryLines.joinToString("\n")
        }
        Config.setReminderSummary(ctx, summary)
    }

    fun showReminderNotification(ctx: Context, reminderId: Int, title: String, notes: String) {
        ensureChannel(ctx)
        val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

        val openPi = PendingIntent.getActivity(
            ctx,
            reminderId + 200000,
            Intent(ctx, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val builder = NotificationCompat.Builder(ctx, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_lock_idle_alarm)
            .setContentTitle(title.ifBlank { "PersonalOS Reminder" })
            .setContentText(notes.ifBlank { "Scheduled reminder from PersonalOS" })
            .setStyle(NotificationCompat.BigTextStyle().bigText(notes.ifBlank { "Scheduled reminder from PersonalOS" }))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setDefaults(NotificationCompat.DEFAULT_ALL)
            .setVibrate(VIBRATION_PATTERN)
            .setAutoCancel(true)
            .setContentIntent(openPi)

        if (reminderId > 0) {
            val doneIntent = Intent(ctx, ReminderAlarmReceiver::class.java).apply {
                action = ACTION_COMPLETE
                putExtra("reminder_id", reminderId)
            }
            val donePi = PendingIntent.getBroadcast(
                ctx,
                reminderId + 300000,
                doneIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
            builder.addAction(android.R.drawable.ic_menu_send, "Mark Done", donePi)
        }

        nm.notify(reminderId.coerceAtLeast(9001), builder.build())
    }
}
