package com.personal.os

import android.app.Notification
import android.app.Person
import android.os.Build
import android.os.Bundle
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
import java.security.MessageDigest
import java.time.Instant
import java.util.concurrent.TimeUnit

class NotificationCaptureService : NotificationListenerService() {

    private val otpPattern = Regex("(?i)\\b(otp|one.?time password|verification code|authentication code|do not share)\\b")
    private val waNoisePattern = Regex(
        "(?i)^(checking for new messages|whatsapp web is currently active|waiting for this message.*|this message was deleted|deleted this message|\\d+\\s+new messages?|\\d+\\s+messages?(?:\\s+from \\d+ chats?)?|incoming (?:voice|video) call|ongoing (?:voice|video) call|missed (?:voice|video) call|ringing\\.*|backup in progress.*|restoring media.*|tap for more info)$"
    )

    private fun sha256(input: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(input.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }.take(32)
    }

    private fun normalize(text: String): String = text.trim().replace(Regex("\\s+"), " ")

    private fun extractSender(msgBundle: Bundle, fallbackTitle: String): String {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            @Suppress("DEPRECATION")
            val person = msgBundle.getParcelable("sender_person") as? Person
            val name = person?.name?.toString()?.trim()
            if (!name.isNullOrBlank()) return name
        }
        val legacySender = msgBundle.getCharSequence("sender")?.toString()?.trim()
        if (!legacySender.isNullOrBlank()) return legacySender
        return fallbackTitle
    }

    private fun enqueueIngest(
        pkg: String,
        title: String,
        body: String,
        convTitle: String,
        postedAtMs: Long,
        eventId: String
    ) {
        if ((title.isBlank() && body.isBlank()) || otpPattern.containsMatchIn("$title $body")) return
        val isWhatsapp = pkg == "com.whatsapp" || pkg == "com.whatsapp.w4b"
        if (isWhatsapp && waNoisePattern.matches(body.trim())) return
        if (Config.checkAndMarkIngestSeen(this, eventId)) return

        val input = workDataOf(
            "package_name" to pkg,
            "title" to title.take(200),
            "text" to body.take(2000),
            "conversation_title" to convTitle.take(180),
            "posted_at" to Instant.ofEpochMilli(postedAtMs).toString(),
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

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        if (sbn.packageName !in Config.enabledPackages(this)) return

        val flags = sbn.notification.flags
        if ((flags and Notification.FLAG_GROUP_SUMMARY) != 0) return
        if ((flags and Notification.FLAG_ONGOING_EVENT) != 0) return

        val base = Config.url(this)
        val token = Config.token(this)
        if (!base.startsWith("https://") || token.isBlank()) {
            Log.w("PersonalOS", "Configure HTTPS URL and device token first")
            Config.setLastStatus(this, "Missing HTTPS URL or device token")
            return
        }

        val extras = sbn.notification.extras ?: return
        val title = extras.getCharSequence("android.title")?.toString().orEmpty()
        val convTitle = extras.getCharSequence("android.conversationTitle")?.toString().orEmpty()

        // Prefer individual MessagingStyle bundles so unread notification re-posts never squash or duplicate messages
        @Suppress("DEPRECATION")
        val rawMsgs = extras.getParcelableArray("android.messages")
        if (rawMsgs != null && rawMsgs.isNotEmpty()) {
            var dispatched = 0
            for (item in rawMsgs) {
                val msgBundle = item as? Bundle ?: continue
                val msgText = msgBundle.getCharSequence("text")?.toString().orEmpty()
                if (msgText.isBlank()) continue
                val msgTime = msgBundle.getLong("time", 0L).let {
                    if (it > 0L) it else if (sbn.notification.`when` > 0L) sbn.notification.`when` else sbn.postTime
                }
                val msgSender = extractSender(msgBundle, title)
                val stableKey = "msg:" + sha256("${sbn.packageName}|${sbn.key}|$convTitle|$msgSender|$msgTime|${normalize(msgText)}")
                enqueueIngest(
                    pkg = sbn.packageName,
                    title = msgSender.ifBlank { title },
                    body = msgText,
                    convTitle = convTitle,
                    postedAtMs = msgTime,
                    eventId = stableKey
                )
                dispatched++
            }
            if (dispatched > 0) return
        }

        // Fallback for non-MessagingStyle notifications (SMS/UPI/single-line alerts)
        val bigText = extras.getCharSequence("android.bigText")?.toString()
        val textLine = extras.getCharSequence("android.text")?.toString()
        val lines = extras.getCharSequenceArray("android.textLines")?.joinToString("\n") { it.toString() }
        val body = listOfNotNull(
            bigText?.takeIf { it.isNotBlank() },
            textLine?.takeIf { it.isNotBlank() },
            lines?.takeIf { it.isNotBlank() }
        ).firstOrNull().orEmpty()

        val stableWhen = if (sbn.notification.`when` > 0L) sbn.notification.`when` else sbn.postTime
        val stableKey = "notif:" + sha256("${sbn.packageName}|${sbn.key}|$title|${normalize(body)}|$stableWhen")
        enqueueIngest(
            pkg = sbn.packageName,
            title = title,
            body = body,
            convTitle = convTitle,
            postedAtMs = stableWhen,
            eventId = stableKey
        )
    }
}
