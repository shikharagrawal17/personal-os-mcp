package com.personal.os

import android.app.NotificationManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.workDataOf
import java.time.Instant
import java.util.concurrent.TimeUnit

class ReminderAlarmReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val reminderId = intent.getIntExtra("reminder_id", 0)
        val notifId = intent.getIntExtra("notif_id", reminderId.coerceAtLeast(9001))
        when (intent.action) {
            ReminderScheduler.ACTION_TRIGGER -> {
                val title = intent.getStringExtra("title").orEmpty()
                val notes = intent.getStringExtra("notes").orEmpty()
                val dueAt = intent.getStringExtra("due_at").orEmpty()
                if (reminderId > 0 && dueAt.isNotBlank()) {
                    Config.markReminderFired(context, "$reminderId:$dueAt")
                }
                ReminderScheduler.showReminderNotification(context, reminderId, title, notes)
            }
            ReminderScheduler.ACTION_COMPLETE -> {
                val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                nm.cancel(notifId)
                if (reminderId <= 0) return
                val req = OneTimeWorkRequestBuilder<ReminderCompleteWorker>()
                    .setInputData(workDataOf("reminder_id" to reminderId))
                    .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                    .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 15, TimeUnit.SECONDS)
                    .build()
                WorkManager.getInstance(context.applicationContext)
                    .enqueueUniqueWork("complete-$reminderId", ExistingWorkPolicy.REPLACE, req)
            }
            ReminderScheduler.ACTION_SNOOZE -> {
                val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                nm.cancel(notifId)
                val title = intent.getStringExtra("title").orEmpty()
                val notes = intent.getStringExtra("notes").orEmpty()
                val triggerAt = System.currentTimeMillis() + 10 * 60 * 1000L
                val dueIso = Instant.ofEpochMilli(triggerAt).toString()
                ReminderScheduler.scheduleAlarm(
                    context.applicationContext,
                    reminderId.coerceAtLeast(99002),
                    title,
                    notes,
                    dueIso,
                    triggerAt
                )
            }
        }
    }
}

class BootCompletedReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED) {
            ReminderWorkers.enqueueImmediateSync(context.applicationContext)
        }
    }
}
