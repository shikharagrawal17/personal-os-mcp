package com.personal.os

import android.app.Activity
import android.content.ComponentName
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.text.TextUtils
import android.view.ViewGroup
import android.widget.*
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.time.Instant
import java.util.concurrent.TimeUnit

class MainActivity : Activity() {
    private val client = OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .callTimeout(70, TimeUnit.SECONDS)
        .build()

    private lateinit var statusView: TextView
    private lateinit var lastSyncView: TextView

    private fun isNotificationAccessEnabled(): Boolean {
        val flat = Settings.Secure.getString(contentResolver, "enabled_notification_listeners") ?: return false
        val me = ComponentName(this, NotificationCaptureService::class.java).flattenToString()
        return flat.split(":").any { TextUtils.equals(it, me) }
    }

    private fun isIgnoringBatteryOptimizations(): Boolean {
        val pm = getSystemService(POWER_SERVICE) as PowerManager
        return pm.isIgnoringBatteryOptimizations(packageName)
    }

    private fun refreshStatusLabels() {
        val notifOk = if (isNotificationAccessEnabled()) "ENABLED" else "NOT ENABLED"
        val battOk = if (isIgnoringBatteryOptimizations()) "UNRESTRICTED" else "OPTIMIZED (tap below)"
        statusView.text = "Notification Access: $notifOk\nBattery Mode: $battOk"
        lastSyncView.text = "Last Sync: ${Config.lastStatus(this)}"
    }

    override fun onResume() {
        super.onResume()
        if (::statusView.isInitialized) refreshStatusLabels()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val scroll = ScrollView(this)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(40, 48, 40, 40)
        }
        scroll.addView(root)

        root.addView(TextView(this).apply {
            text = "PersonalOS"
            textSize = 28f
        })
        root.addView(TextView(this).apply {
            text = "Real-time notification expense companion"
            setPadding(0, 0, 0, 16)
        })

        statusView = TextView(this).apply { setPadding(0, 8, 0, 8) }
        lastSyncView = TextView(this).apply {
            setPadding(0, 4, 0, 16)
            textSize = 13f
        }
        root.addView(statusView)
        root.addView(lastSyncView)

        val urlInput = EditText(this).apply {
            hint = "HTTPS API URL"
            setText(Config.url(this@MainActivity))
        }
        val tokenInput = EditText(this).apply {
            hint = "DEVICE_BEARER_TOKEN (from Render Env)"
            setText(Config.token(this@MainActivity))
            inputType = 129
        }
        root.addView(urlInput, ViewGroup.LayoutParams(-1, -2))
        root.addView(tokenInput, ViewGroup.LayoutParams(-1, -2))

        root.addView(Button(this).apply {
            text = "Save connection"
            setOnClickListener {
                Config.save(this@MainActivity, urlInput.text.toString(), tokenInput.text.toString())
                Toast.makeText(this@MainActivity, "Connection saved", Toast.LENGTH_SHORT).show()
            }
        })

        root.addView(Button(this).apply {
            text = "Test server & token"
            setOnClickListener {
                val base = urlInput.text.toString().trim().trimEnd('/')
                val tok = tokenInput.text.toString().trim()
                if (!base.startsWith("https://") || tok.isBlank()) {
                    Toast.makeText(this@MainActivity, "Enter https:// URL and DEVICE_BEARER_TOKEN", Toast.LENGTH_SHORT).show()
                    return@setOnClickListener
                }
                Config.save(this@MainActivity, base, tok)
                Toast.makeText(this@MainActivity, "Testing (may take ~30s if Render wakes)...", Toast.LENGTH_SHORT).show()
                val payload = JSONObject().apply {
                    put("package_name", "com.google.android.apps.messaging")
                    put("title", "PersonalOS Check")
                    put("text", "Connection verification ping")
                    put("posted_at", Instant.now().toString())
                    put("event_id", "ping-${System.currentTimeMillis()}")
                }
                val req = Request.Builder()
                    .url("$base/v1/ingest/notification")
                    .header("Authorization", "Bearer $tok")
                    .post(payload.toString().toRequestBody("application/json; charset=utf-8".toMediaType()))
                    .build()
                client.newCall(req).enqueue(object : Callback {
                    override fun onFailure(call: Call, e: IOException) {
                        runOnUiThread {
                            Config.setLastStatus(this@MainActivity, "Test failed: ${e.message}")
                            refreshStatusLabels()
                            Toast.makeText(this@MainActivity, "Failed: ${e.message}", Toast.LENGTH_LONG).show()
                        }
                    }
                    override fun onResponse(call: Call, response: Response) {
                        val code = response.code
                        val body = response.body?.string().orEmpty().take(120)
                        response.close()
                        runOnUiThread {
                            Config.setLastStatus(this@MainActivity, "Test HTTP $code • $body")
                            refreshStatusLabels()
                            val msg = if (code == 200) "Token verified! (HTTP 200)" else "HTTP $code: $body"
                            Toast.makeText(this@MainActivity, msg, Toast.LENGTH_LONG).show()
                        }
                    }
                })
            }
        })

        root.addView(Button(this).apply {
            text = "1. Grant notification access"
            setOnClickListener { startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)) }
        })

        root.addView(Button(this).apply {
            text = "2. Allow unrestricted battery (Samsung)"
            setOnClickListener {
                val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                    data = Uri.parse("package:$packageName")
                }
                startActivity(intent)
            }
        })

        root.addView(TextView(this).apply {
            text = "\nAllowed Apps (explicit opt-in):"
            textSize = 15f
            setPadding(0, 12, 0, 8)
        })

        val enabled = Config.enabledPackages(this)
        for ((pkg, label) in Config.KNOWN_PACKAGES) {
            val cb = CheckBox(this).apply {
                text = label
                isChecked = pkg in enabled
                setOnCheckedChangeListener { _, isChecked ->
                    Config.setPackageEnabled(this@MainActivity, pkg, isChecked)
                }
            }
            root.addView(cb)
        }

        root.addView(TextView(this).apply {
            setPadding(0, 16, 0, 0)
            text = "Only selected apps are monitored. OTP messages are filtered on-device and server-side. On Android 13+, if Notification Access is greyed out, open App Info -> ⋮ -> Allow restricted settings."
            textSize = 12.5f
        })

        setContentView(scroll)
        refreshStatusLabels()
    }
}
