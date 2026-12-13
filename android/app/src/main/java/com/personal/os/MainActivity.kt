package com.personal.os
import android.app.Activity
import android.content.ComponentName
import android.content.Intent
import android.os.Bundle
import android.provider.Settings
import android.text.TextUtils
import android.view.ViewGroup
import android.widget.*
import okhttp3.*
import java.io.IOException
import java.util.concurrent.TimeUnit

class MainActivity : Activity() {
    private val client = OkHttpClient.Builder().callTimeout(10, TimeUnit.SECONDS).build()

    private fun isNotificationAccessEnabled(): Boolean {
        val flat = Settings.Secure.getString(contentResolver, "enabled_notification_listeners") ?: return false
        val me = ComponentName(this, NotificationCaptureService::class.java).flattenToString()
        return flat.split(":").any { TextUtils.equals(it, me) }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(36, 48, 36, 24) }
        root.addView(TextView(this).apply { text = "PersonalOS"; textSize = 28f })
        root.addView(TextView(this).apply { text = "Private expense and reminder companion" })

        val statusView = TextView(this).apply {
            setPadding(0, 16, 0, 16)
            text = if (isNotificationAccessEnabled()) "Notification access: ENABLED" else "Notification access: NOT ENABLED"
        }
        root.addView(statusView)

        val url = EditText(this).apply { hint = "HTTPS API URL (e.g. https://your-host.com)"; setText(Config.url(this@MainActivity)) }
        val token = EditText(this).apply { hint = "Device bearer token"; setText(Config.token(this@MainActivity)); inputType = 129 }
        root.addView(url, ViewGroup.LayoutParams(-1, -2))
        root.addView(token, ViewGroup.LayoutParams(-1, -2))

        root.addView(Button(this).apply {
            text = "Save connection"
            setOnClickListener {
                Config.save(this@MainActivity, url.text.toString(), token.text.toString())
                Toast.makeText(this@MainActivity, "Saved", Toast.LENGTH_SHORT).show()
            }
        })

        root.addView(Button(this).apply {
            text = "Test server health"
            setOnClickListener {
                val base = url.text.toString().trim().trimEnd('/')
                if (!base.startsWith("https://")) {
                    Toast.makeText(this@MainActivity, "Use an https:// URL", Toast.LENGTH_SHORT).show()
                    return@setOnClickListener
                }
                val req = Request.Builder().url("$base/health").get().build()
                client.newCall(req).enqueue(object : Callback {
                    override fun onFailure(call: Call, e: IOException) {
                        runOnUiThread { Toast.makeText(this@MainActivity, "Failed: ${e.message}", Toast.LENGTH_LONG).show() }
                    }
                    override fun onResponse(call: Call, response: Response) {
                        val code = response.code
                        response.close()
                        runOnUiThread { Toast.makeText(this@MainActivity, "Server responded HTTP $code", Toast.LENGTH_SHORT).show() }
                    }
                })
            }
        })

        root.addView(Button(this).apply {
            text = "Grant notification access"
            setOnClickListener { startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)) }
        })

        root.addView(TextView(this).apply {
            setPadding(0, 16, 0, 0)
            text = "Allowed new notifications are uploaded to your server. OTP-like content is filtered. Only enable access if you accept this data flow."
            textSize = 13f
        })
        setContentView(root)
    }
}
