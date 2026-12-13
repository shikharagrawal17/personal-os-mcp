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
import java.util.concurrent.TimeUnit

class ReminderAlarmReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val reminderId = intent.getIntExtra("reminder_id", 0)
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
                if (reminderId <= 0) return
                val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                nm.cancel(reminderId)
                val req = OneTimeWorkRequestBuilder<ReminderCompleteWorker>()
                    .setInputData(workDataOf("reminder_id" to reminderId))
                    .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                    .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 15, TimeUnit.SECONDS)
                    .build()
                WorkManager.getInstance(context.applicationContext)
                    .enqueueUniqueWork("complete-$reminderId", ExistingWorkPolicy.REPLACE, req)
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
