package com.personal.os

import android.Manifest
import android.app.Activity
import android.content.ComponentName
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.text.InputType
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsetsController
import android.widget.*
import com.google.firebase.messaging.FirebaseMessaging
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.time.Instant
import java.util.concurrent.TimeUnit

class MainActivity : Activity() {

    private val cCanvas = Color.parseColor("#F8F6F3")
    private val cStone = Color.parseColor("#EBE9E4")
    private val cCharcoal = Color.parseColor("#2A3132")
    private val cDarkCard = Color.parseColor("#252A2C")
    private val cNavy = Color.parseColor("#001666")
    private val cMuted = Color.parseColor("#5F6566")
    private val cOrange = Color.parseColor("#FF5900")
    private val cIce = Color.parseColor("#CADCFC")
    private val cPeriwinkle = Color.parseColor("#D5E3FC")
    private val cGood = Color.parseColor("#0F766E")

    private val client = OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .callTimeout(70, TimeUnit.SECONDS)
        .build()

    private lateinit var notifPill: TextView
    private lateinit var battPill: TextView
    private lateinit var fcmPill: TextView
    private lateinit var lastSyncView: TextView
    private lateinit var reminderSummaryView: TextView

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun roundedBox(fillColor: Int, radiusDp: Int, strokeColor: Int? = null, strokeDp: Int = 1): GradientDrawable {
        return GradientDrawable().apply {
            setColor(fillColor)
            cornerRadius = dp(radiusDp).toFloat()
            if (strokeColor != null) setStroke(dp(strokeDp), strokeColor)
        }
    }

    private fun statusPill(): TextView {
        return TextView(this).apply {
            typeface = Typeface.MONOSPACE
            textSize = 10.5f
            maxLines = 1
            isSingleLine = true
            ellipsize = TextUtils.TruncateAt.END
            setPadding(dp(10), dp(6), dp(10), dp(6))
        }
    }

    private fun pillButton(label: String, bgColor: Int, textColor: Int = cCanvas, onClick: () -> Unit): Button {
        return Button(this).apply {
            text = label
            isAllCaps = false
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 14.5f
            setTextColor(textColor)
            background = roundedBox(bgColor, 99)
            stateListAnimator = null
            setPadding(dp(20), dp(12), dp(20), dp(12))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                dp(46)
            ).apply { topMargin = dp(10) }
            setOnClickListener { onClick() }
        }
    }

    private fun cardContainer(bgColor: Int = cStone, radiusDp: Int = 18): LinearLayout {
        return LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = roundedBox(bgColor, radiusDp)
            setPadding(dp(18), dp(18), dp(18), dp(18))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(14) }
        }
    }

    private fun microLabel(textStr: String): TextView {
        return TextView(this).apply {
            text = textStr
            typeface = Typeface.MONOSPACE
            textSize = 10f
            setTextColor(cMuted)
            letterSpacing = 0.14f
            setPadding(dp(2), dp(8), 0, dp(4))
        }
    }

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
        val notifOk = isNotificationAccessEnabled()
        val battOk = isIgnoringBatteryOptimizations()

        notifPill.text = if (notifOk) "● Listener: ON" else "● Listener: OFF"
        notifPill.setTextColor(if (notifOk) cGood else cOrange)
        notifPill.background = roundedBox(cPeriwinkle, 99)

        battPill.text = if (battOk) "● Battery: UNRESTRICTED" else "● Battery: OPTIMIZED"
        battPill.setTextColor(if (battOk) cNavy else cOrange)
        battPill.background = roundedBox(cPeriwinkle, 99)

        val fcmReady = Config.fcmToken(this).isNotBlank()
        val alertsOk = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
        } else true
        fcmPill.text = if (fcmReady && alertsOk) "● Push + Alerts: READY" else if (!alertsOk) "● Alerts: ALLOW" else "● Push: SYNCING"
        fcmPill.setTextColor(if (fcmReady && alertsOk) cGood else cOrange)
        fcmPill.background = roundedBox(cPeriwinkle, 99)

        lastSyncView.text = Config.lastStatus(this)
        reminderSummaryView.text = Config.reminderSummary(this)
    }

    private fun bootstrapPushAndReminders() {
        ReminderScheduler.ensureChannel(this)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1001)
        }
        ReminderWorkers.ensurePeriodicSync(this)
        ReminderWorkers.enqueueImmediateSync(this)
        FirebaseMessaging.getInstance().token.addOnSuccessListener { fcm ->
            if (!fcm.isNullOrBlank()) {
                Config.setFcmToken(this, fcm)
                ReminderWorkers.enqueueTokenRegistration(this)
                runOnUiThread { if (::fcmPill.isInitialized) refreshStatusLabels() }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        if (::notifPill.isInitialized) refreshStatusLabels()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val scroll = ScrollView(this).apply {
            setBackgroundColor(cCanvas)
            isFillViewport = true
        }

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(cCanvas)
            setPadding(dp(20), dp(22), dp(20), dp(36))
        }
        scroll.addView(root)

        // Editorial Brand Header with Custom PersonalOS Logo
        val topBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            )
        }

        val logoView = ImageView(this).apply {
            setImageResource(R.mipmap.ic_launcher)
            scaleType = ImageView.ScaleType.CENTER_CROP
            clipToOutline = true
            outlineProvider = object : android.view.ViewOutlineProvider() {
                override fun getOutline(view: View, outline: android.graphics.Outline) {
                    outline.setRoundRect(0, 0, view.width, view.height, dp(11).toFloat())
                }
            }
            layoutParams = LinearLayout.LayoutParams(dp(42), dp(42)).apply {
                rightMargin = dp(12)
            }
        }
        topBar.addView(logoView)

        val wordmarkBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        wordmarkBox.addView(TextView(this).apply {
            text = "Personal"
            typeface = Typeface.SERIF
            textSize = 20f
            setTextColor(cOrange)
        })
        wordmarkBox.addView(TextView(this).apply {
            text = "   OS"
            typeface = Typeface.create(Typeface.SERIF, Typeface.ITALIC)
            textSize = 20f
            setTextColor(cOrange)
            setPadding(0, -dp(6), 0, 0)
        })
        topBar.addView(wordmarkBox)

        topBar.addView(TextView(this).apply {
            text = "COMPANION"
            typeface = Typeface.MONOSPACE
            textSize = 10f
            setTextColor(cMuted)
            background = roundedBox(cStone, 99)
            setPadding(dp(11), dp(6), dp(11), dp(6))
        })
        root.addView(topBar)

        // Hero Editorial Headline
        root.addView(TextView(this).apply {
            text = "Money, memory, and daily momentum."
            typeface = Typeface.create(Typeface.SERIF, Typeface.ITALIC)
            textSize = 27f
            setTextColor(cNavy)
            setPadding(0, dp(16), 0, dp(6))
        })
        root.addView(TextView(this).apply {
            text = "Real-time UPI & SMS capture plus instant Gemini reminder alarms."
            typeface = Typeface.SANS_SERIF
            textSize = 14f
            setTextColor(cMuted)
            setPadding(0, 0, 0, dp(12))
        })

        // Clean single-line Status Pills
        val pillsRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            )
        }
        notifPill = statusPill().apply {
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { rightMargin = dp(8) }
        }
        battPill = statusPill()
        pillsRow.addView(notifPill)
        pillsRow.addView(battPill)
        root.addView(pillsRow)

        val pillsRow2 = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(8) }
        }
        fcmPill = statusPill()
        pillsRow2.addView(fcmPill)
        root.addView(pillsRow2)

        // Dark Anchor Telemetry Card
        val telemetryCard = cardContainer(cDarkCard, 20)
        telemetryCard.addView(TextView(this).apply {
            text = "LIVE SYNC TELEMETRY"
            typeface = Typeface.MONOSPACE
            textSize = 10.5f
            setTextColor(cIce)
            letterSpacing = 0.14f
        })
        lastSyncView = TextView(this).apply {
            typeface = Typeface.MONOSPACE
            textSize = 12f
            setTextColor(cStone)
            setPadding(0, dp(8), 0, 0)
        }
        telemetryCard.addView(lastSyncView)
        root.addView(telemetryCard)

        // Stone Card 1: Gateway Connection
        val connCard = cardContainer(cStone, 18)
        connCard.addView(TextView(this).apply {
            text = "Gateway Connection"
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 19f
            setTextColor(cCharcoal)
        })
        connCard.addView(TextView(this).apply {
            text = "HTTPS Render endpoint & device authentication"
            textSize = 13f
            setTextColor(cMuted)
            setPadding(0, dp(2), 0, dp(4))
        })

        connCard.addView(microLabel("HTTPS GATEWAY URL"))
        val urlInput = EditText(this).apply {
            hint = "https://personal-os-mcp-u6lw.onrender.com"
            setText(Config.url(this@MainActivity))
            isSingleLine = true
            maxLines = 1
            ellipsize = TextUtils.TruncateAt.END
            typeface = Typeface.MONOSPACE
            textSize = 12.5f
            setTextColor(cCharcoal)
            setHintTextColor(cMuted)
            background = roundedBox(cCanvas, 12)
            setPadding(dp(14), dp(12), dp(14), dp(12))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            )
        }
        connCard.addView(urlInput)

        connCard.addView(microLabel("DEVICE_BEARER_TOKEN"))
        val tokenRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = roundedBox(cCanvas, 12)
            setPadding(dp(14), dp(4), dp(10), dp(4))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            )
        }
        var tokenVisible = false
        val tokenInput = EditText(this).apply {
            hint = "Paste DEVICE_BEARER_TOKEN"
            setText(Config.token(this@MainActivity))
            isSingleLine = true
            maxLines = 1
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            typeface = Typeface.MONOSPACE
            textSize = 12.5f
            setTextColor(cCharcoal)
            setHintTextColor(cMuted)
            background = null
            setPadding(0, dp(8), dp(8), dp(8))
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        val toggleBtn = TextView(this).apply {
            text = "SHOW"
            typeface = Typeface.MONOSPACE
            textSize = 10.5f
            setTextColor(cNavy)
            background = roundedBox(cPeriwinkle, 8)
            setPadding(dp(10), dp(6), dp(10), dp(6))
            setOnClickListener {
                tokenVisible = !tokenVisible
                tokenInput.inputType = if (tokenVisible) {
                    InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
                } else {
                    InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                }
                tokenInput.typeface = Typeface.MONOSPACE
                tokenInput.setSelection(tokenInput.text?.length ?: 0)
                text = if (tokenVisible) "HIDE" else "SHOW"
            }
        }
        tokenRow.addView(tokenInput)
        tokenRow.addView(toggleBtn)
        connCard.addView(tokenRow)

        connCard.addView(pillButton("Save Connection ↗", cOrange) {
            Config.save(this@MainActivity, urlInput.text.toString(), tokenInput.text.toString())
            ReminderWorkers.enqueueTokenRegistration(this@MainActivity)
            Toast.makeText(this@MainActivity, "Connection saved", Toast.LENGTH_SHORT).show()
        })

        connCard.addView(pillButton("Test Server & Token ↗", cCharcoal) {
            val base = urlInput.text.toString().trim().trimEnd('/')
            val tok = tokenInput.text.toString().trim()
            if (!base.startsWith("https://") || tok.isBlank()) {
                Toast.makeText(this@MainActivity, "Enter https:// URL and DEVICE_BEARER_TOKEN", Toast.LENGTH_SHORT).show()
                return@pillButton
            }
            Config.save(this@MainActivity, base, tok)
            lastSyncView.text = "Testing connection (may take ~30s if Render wakes)..."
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
        })
        root.addView(connCard)

        // Stone Card 2: Scheduled Reminders & Alarms
        val remCard = cardContainer(cStone, 18)
        remCard.addView(TextView(this).apply {
            text = "Scheduled Reminders"
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 19f
            setTextColor(cCharcoal)
        })
        remCard.addView(TextView(this).apply {
            text = "FCM instant sync · Exact Samsung alarm with sound & vibration"
            textSize = 13f
            setTextColor(cMuted)
            setPadding(0, dp(2), 0, dp(10))
        })
        reminderSummaryView = TextView(this).apply {
            typeface = Typeface.MONOSPACE
            textSize = 12f
            setTextColor(cCharcoal)
            background = roundedBox(cCanvas, 12)
            setPadding(dp(14), dp(12), dp(14), dp(12))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            )
        }
        remCard.addView(reminderSummaryView)
        remCard.addView(pillButton("Sync Reminders Now ↗", cNavy) {
            val base = Config.url(this@MainActivity)
            val tok = Config.token(this@MainActivity)
            if (!base.startsWith("https://") || tok.isBlank()) {
                Toast.makeText(this@MainActivity, "Save URL and DEVICE_BEARER_TOKEN first", Toast.LENGTH_SHORT).show()
                return@pillButton
            }
            ReminderWorkers.enqueueTokenRegistration(this@MainActivity)
            val req = Request.Builder()
                .url("$base/v1/device/reminders")
                .header("Authorization", "Bearer $tok")
                .get()
                .build()
            reminderSummaryView.text = "Syncing active reminders..."
            client.newCall(req).enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) {
                    runOnUiThread { reminderSummaryView.text = "Sync failed: ${e.message}" }
                }
                override fun onResponse(call: Call, response: Response) {
                    val code = response.code
                    val body = response.body?.string().orEmpty()
                    response.close()
                    runOnUiThread {
                        if (code in 200..299) {
                            ReminderScheduler.applyRemindersJson(this@MainActivity, body)
                            refreshStatusLabels()
                            Toast.makeText(this@MainActivity, "Reminders synced", Toast.LENGTH_SHORT).show()
                        } else {
                            reminderSummaryView.text = "Sync HTTP $code: $body"
                        }
                    }
                }
            })
        })
        remCard.addView(pillButton("Test Alert (5s Sound + Vibe) ↗", cOrange) {
            val triggerAt = System.currentTimeMillis() + 5000L
            val dueIso = Instant.ofEpochMilli(triggerAt).toString()
            ReminderScheduler.scheduleAlarm(
                this@MainActivity,
                99001,
                "Book bus ticket",
                "Scheduled via PersonalOS MCP · Tap Mark Done or Snooze",
                dueIso,
                triggerAt
            )
            Toast.makeText(this@MainActivity, "Alarm scheduled for 5 seconds from now", Toast.LENGTH_SHORT).show()
        })
        root.addView(remCard)

        // Stone Card 3: System Permissions
        val permCard = cardContainer(cStone, 18)
        permCard.addView(TextView(this).apply {
            text = "Device Permissions"
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 19f
            setTextColor(cCharcoal)
        })
        permCard.addView(TextView(this).apply {
            text = "Required for background real-time SMS capture on Samsung One UI"
            textSize = 13f
            setTextColor(cMuted)
            setPadding(0, dp(2), 0, dp(6))
        })
        permCard.addView(pillButton("1. Grant Notification Access →", cNavy) {
            startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
        })
        permCard.addView(pillButton("2. Unrestricted Battery (Samsung) →", cCharcoal) {
            val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                data = Uri.parse("package:$packageName")
            }
            startActivity(intent)
        })
        root.addView(permCard)

        // Stone Card 4: Explicit Opt-in App Sources
        val appsCard = cardContainer(cStone, 18)
        appsCard.addView(TextView(this).apply {
            text = "Allowed Apps"
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 19f
            setTextColor(cCharcoal)
        })
        appsCard.addView(TextView(this).apply {
            text = "Explicit opt-in sources · OTPs are filtered on-device & server-side"
            textSize = 13f
            setTextColor(cMuted)
            setPadding(0, dp(2), 0, dp(10))
        })

        val enabled = Config.enabledPackages(this)
        val thumbTint = ColorStateList(
            arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf()),
            intArrayOf(cOrange, cMuted)
        )
        val trackTint = ColorStateList(
            arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf()),
            intArrayOf(cPeriwinkle, cStone)
        )

        for ((pkg, label) in Config.KNOWN_PACKAGES) {
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                background = roundedBox(cCanvas, 12)
                setPadding(dp(14), dp(12), dp(14), dp(12))
                layoutParams = LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT
                ).apply { topMargin = dp(8) }
            }
            val textCol = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            }
            textCol.addView(TextView(this).apply {
                text = label
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14f
                setTextColor(cCharcoal)
            })
            textCol.addView(TextView(this).apply {
                text = pkg
                typeface = Typeface.MONOSPACE
                textSize = 10.5f
                setTextColor(cMuted)
            })
            val sw = Switch(this).apply {
                isChecked = pkg in enabled
                thumbTintList = thumbTint
                trackTintList = trackTint
                setOnCheckedChangeListener { _, isChecked ->
                    Config.setPackageEnabled(this@MainActivity, pkg, isChecked)
                }
            }
            row.addView(textCol)
            row.addView(sw)
            appsCard.addView(row)
        }
        root.addView(appsCard)

        // Minimal Footer
        root.addView(TextView(this).apply {
            text = "PersonalOS · Private StreamableHTTP MCP Connector"
            typeface = Typeface.MONOSPACE
            textSize = 11f
            setTextColor(cMuted)
            gravity = Gravity.CENTER
            setPadding(0, dp(24), 0, 0)
        })

        setContentView(scroll)

        scroll.setOnApplyWindowInsetsListener { _, insets ->
            @Suppress("DEPRECATION")
            val top = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                insets.getInsets(android.view.WindowInsets.Type.systemBars()).top
            } else {
                insets.systemWindowInsetTop
            }
            @Suppress("DEPRECATION")
            val bottom = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                insets.getInsets(android.view.WindowInsets.Type.systemBars()).bottom
            } else {
                insets.systemWindowInsetBottom
            }
            root.setPadding(dp(20), top + dp(16), dp(20), bottom + dp(28))
            insets
        }

        @Suppress("DEPRECATION")
        run {
            window.statusBarColor = cCanvas
            window.navigationBarColor = cCanvas
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                window.insetsController?.setSystemBarsAppearance(
                    WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS,
                    WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                )
            } else {
                window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
            }
        }

        refreshStatusLabels()
        bootstrapPushAndReminders()
    }
}
