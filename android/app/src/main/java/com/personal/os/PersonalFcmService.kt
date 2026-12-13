package com.personal.os

import android.util.Log
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import java.time.OffsetDateTime

class PersonalFcmService : FirebaseMessagingService() {

    override fun onNewToken(token: String) {
        super.onNewToken(token)
        Config.setFcmToken(applicationContext, token)
        ReminderWorkers.enqueueTokenRegistration(applicationContext)
    }

    override fun onMessageReceived(message: RemoteMessage) {
        super.onMessageReceived(message)
        val data = message.data
        Log.d("PersonalOS", "FCM data received: $data")
        if (data["action"] == "sync_reminders") {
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
    }
}
