package com.personal.os

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

object ReminderWorkers {
    val client: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .callTimeout(75, TimeUnit.SECONDS)
        .build()

    fun enqueueImmediateSync(ctx: Context) {
        val req = OneTimeWorkRequestBuilder<ReminderSyncWorker>()
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 20, TimeUnit.SECONDS)
            .build()
        WorkManager.getInstance(ctx.applicationContext)
            .enqueueUniqueWork("sync-reminders-now", ExistingWorkPolicy.REPLACE, req)
    }

    fun ensurePeriodicSync(ctx: Context) {
        val req = PeriodicWorkRequestBuilder<ReminderSyncWorker>(30, TimeUnit.MINUTES)
            .setConstraints(
                Constraints.Builder()
                    .setRequiredNetworkType(NetworkType.CONNECTED)
                    .setRequiresBatteryNotLow(true)
                    .build()
            )
            .build()
        WorkManager.getInstance(ctx.applicationContext)
            .enqueueUniquePeriodicWork("personalos-reminder-periodic", ExistingPeriodicWorkPolicy.UPDATE, req)
    }

    fun enqueueTokenRegistration(ctx: Context) {
        val req = OneTimeWorkRequestBuilder<PushTokenRegisterWorker>()
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 20, TimeUnit.SECONDS)
            .build()
        WorkManager.getInstance(ctx.applicationContext)
            .enqueueUniqueWork("register-fcm-token", ExistingWorkPolicy.REPLACE, req)
    }
}

class ReminderSyncWorker(appContext: Context, params: WorkerParameters) : Worker(appContext, params) {
    override fun doWork(): Result {
        val base = Config.url(applicationContext)
        val token = Config.token(applicationContext)
        if (!base.startsWith("https://") || token.isBlank()) return Result.success()

        val req = Request.Builder()
            .url("$base/v1/device/reminders")
            .header("Authorization", "Bearer $token")
            .get()
            .build()

        return try {
            ReminderWorkers.client.newCall(req).execute().use { resp ->
                val body = resp.body?.string().orEmpty()
                if (resp.isSuccessful) {
                    ReminderScheduler.applyRemindersJson(applicationContext, body)
                    Result.success()
                } else if (resp.code in listOf(401, 403)) {
                    Config.setReminderSummary(applicationContext, "Reminder sync auth error HTTP ${resp.code}")
                    Result.failure()
                } else {
                    Result.retry()
                }
            }
        } catch (e: IOException) {
            Result.retry()
        }
    }
}

class PushTokenRegisterWorker(appContext: Context, params: WorkerParameters) : Worker(appContext, params) {
    override fun doWork(): Result {
        val base = Config.url(applicationContext)
        val token = Config.token(applicationContext)
        val fcm = Config.fcmToken(applicationContext)
        if (!base.startsWith("https://") || token.isBlank() || fcm.isBlank()) return Result.success()

        val payload = JSONObject().apply {
            put("device_id", Config.deviceId(applicationContext))
            put("fcm_token", fcm)
            put("platform", "android")
        }
        val req = Request.Builder()
            .url("$base/v1/device/push-token")
            .header("Authorization", "Bearer $token")
            .post(payload.toString().toRequestBody("application/json; charset=utf-8".toMediaType()))
            .build()

        return try {
            ReminderWorkers.client.newCall(req).execute().use { resp ->
                if (resp.isSuccessful) Result.success()
                else if (resp.code in listOf(401, 403)) Result.failure()
                else Result.retry()
            }
        } catch (e: IOException) {
            Result.retry()
        }
    }
}

class ReminderCompleteWorker(appContext: Context, params: WorkerParameters) : Worker(appContext, params) {
    override fun doWork(): Result {
        val reminderId = inputData.getInt("reminder_id", 0)
        val base = Config.url(applicationContext)
        val token = Config.token(applicationContext)
        if (reminderId <= 0 || !base.startsWith("https://") || token.isBlank()) return Result.failure()

        val req = Request.Builder()
            .url("$base/v1/device/reminders/$reminderId/complete")
            .header("Authorization", "Bearer $token")
            .patch("{}".toRequestBody("application/json; charset=utf-8".toMediaType()))
            .build()

        return try {
            ReminderWorkers.client.newCall(req).execute().use { resp ->
                if (resp.isSuccessful) {
                    ReminderWorkers.enqueueImmediateSync(applicationContext)
                    Result.success()
                } else if (resp.code in listOf(401, 403, 404)) {
                    Result.failure()
                } else {
                    Result.retry()
                }
            }
        } catch (e: IOException) {
            Result.retry()
        }
    }
}
