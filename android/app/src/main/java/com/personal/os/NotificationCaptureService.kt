package com.personal.os

import android.app.Notification
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.workDataOf
import java.time.Instant
import java.util.concurrent.TimeUnit

class NotificationCaptureService : NotificationListenerService() {

    private val otpPattern = Regex("(?i)\\b(otp|one.?time password|verification code|authentication code|do not share)\\b")
    private val waNoisePattern = Regex("(?i)^(checking for new messages|whatsapp web is currently active|\\d+\\s+new messages?|\\d+\\s+messages? from \\d+ chats?|incoming (?:voice|video) call|ongoing (?:voice|video) call)$")

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        if (sbn.packageName !in Config.enabledPackages(this)) return

        val flags = sbn.notification.flags
        if ((flags and Notification.FLAG_GROUP_SUMMARY) != 0) return
        if ((flags and Notification.FLAG_ONGOING_EVENT) != 0) return

        val extras = sbn.notification.extras ?: return
        val title = extras.getCharSequence("android.title")?.toString().orEmpty()
        val convTitle = extras.getCharSequence("android.conversationTitle")?.toString().orEmpty()
        val bigText = extras.getCharSequence("android.bigText")?.toString()
        val textLine = extras.getCharSequence("android.text")?.toString()
        val lines = extras.getCharSequenceArray("android.textLines")?.joinToString(" ") { it.toString() }

        val isWhatsapp = sbn.packageName == "com.whatsapp" || sbn.packageName == "com.whatsapp.w4b"
        val body = listOfNotNull(
            bigText?.takeIf { it.isNotBlank() },
            textLine?.takeIf { it.isNotBlank() },
            lines?.takeIf { it.isNotBlank() }
        ).firstOrNull().orEmpty()

        if ((title.isBlank() && body.isBlank()) || otpPattern.containsMatchIn("$title $body")) return
        if (isWhatsapp && waNoisePattern.matches(body.trim())) return

        val base = Config.url(this)
        val token = Config.token(this)
        if (!base.startsWith("https://") || token.isBlank()) {
            Log.w("PersonalOS", "Configure HTTPS URL and device token first")
            Config.setLastStatus(this, "Missing HTTPS URL or device token")
            return
        }

        val eventId = "${sbn.key}:${sbn.postTime}"
        val input = workDataOf(
            "package_name" to sbn.packageName,
            "title" to title.take(200),
            "text" to body.take(2000),
            "conversation_title" to convTitle.take(180),
            "posted_at" to Instant.ofEpochMilli(sbn.postTime).toString(),
            "event_id" to eventId
        )

        val request = OneTimeWorkRequestBuilder<IngestWorker>()
            .setInputData(input)
            .setConstraints(
                Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.CONNECTED)
                    .build()
            )
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
            .build()

        WorkManager.getInstance(applicationContext)
            .enqueueUniqueWork(eventId, ExistingWorkPolicy.KEEP, request)
    }
}
