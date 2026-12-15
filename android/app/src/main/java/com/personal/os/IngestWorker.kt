package com.personal.os

import android.content.Context
import androidx.work.Worker
import androidx.work.WorkerParameters
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

class IngestWorker(
    appContext: Context,
    params: WorkerParameters
) : Worker(appContext, params) {

    override fun doWork(): Result {
        val base = Config.url(applicationContext)
        val token = Config.token(applicationContext)
        if (!base.startsWith("https://") || token.isBlank()) {
            Config.setLastStatus(applicationContext, "Skipped: configure HTTPS URL and device token")
            return Result.failure()
        }

        val pkg = inputData.getString("package_name") ?: return Result.failure()
        val title = inputData.getString("title").orEmpty()
        val text = inputData.getString("text").orEmpty()
        val convTitle = inputData.getString("conversation_title").orEmpty()
        val postedAt = inputData.getString("posted_at") ?: return Result.failure()
        val eventId = inputData.getString("event_id") ?: return Result.failure()

        val payload = JSONObject().apply {
            put("package_name", pkg)
            put("title", title.take(200))
            put("text", text.take(2000))
            put("conversation_title", convTitle.take(180))
            put("posted_at", postedAt)
            put("event_id", eventId)
        }

        val req = Request.Builder()
            .url("$base/v1/ingest/notification")
            .header("Authorization", "Bearer $token")
            .post(payload.toString().toRequestBody(JSON_MEDIA_TYPE))
            .build()

        return try {
            client.newCall(req).execute().use { resp ->
                val bodyStr = resp.body?.string().orEmpty().take(180)
                when {
                    resp.isSuccessful -> {
                        Config.setLastStatus(applicationContext, "$pkg • HTTP ${resp.code} • $bodyStr")
                        Result.success()
                    }
                    resp.code in listOf(401, 403, 400, 422) -> {
                        Config.setLastStatus(applicationContext, "Auth/Config error HTTP ${resp.code}: $bodyStr")
                        Result.failure()
                    }
                    else -> {
                        Config.setLastStatus(applicationContext, "Server waking/retry HTTP ${resp.code}")
                        Result.retry()
                    }
                }
            }
        } catch (e: IOException) {
            Config.setLastStatus(applicationContext, "Network retry: ${e.message}")
            Result.retry()
        }
    }

    companion object {
        private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()
        private val client = OkHttpClient.Builder()
            .connectTimeout(30, TimeUnit.SECONDS)
            .readTimeout(60, TimeUnit.SECONDS)
            .writeTimeout(30, TimeUnit.SECONDS)
            .callTimeout(75, TimeUnit.SECONDS)
            .build()
    }
}
