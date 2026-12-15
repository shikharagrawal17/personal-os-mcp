package com.personal.os

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ComponentName
import android.content.ContentValues
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Typeface
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.PowerManager
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.provider.Settings
import android.text.InputType
import android.text.TextUtils
import android.util.Base64
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsetsController
import android.widget.*
import com.google.firebase.messaging.FirebaseMessaging
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.URLEncoder
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.concurrent.TimeUnit

class MainActivity : Activity() {

    private val client = OkHttpClient.Builder()
        .connectTimeout(30, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .callTimeout(70, TimeUnit.SECONDS)
        .build()

    private val jsonMedia = "application/json; charset=utf-8".toMediaType()
    private val displayFmt = DateTimeFormatter.ofPattern("dd MMM, hh:mm a")

    private var activePage = "home"      // "home" | "settings"
    private var activeTab = "overview"   // "overview" | "expenses" | "reminders" | "notes" | "habits"

    private lateinit var navHomeBtn: TextView
    private lateinit var navSettingsBtn: TextView
    private lateinit var homeView: LinearLayout
    private lateinit var settingsView: LinearLayout

    // Home view widgets
    private lateinit var syncBanner: TextView
    private lateinit var statStrip: LinearLayout
    private lateinit var dashboardCardsBox: LinearLayout
    private val tabButtons = linkedMapOf<String, TextView>()
    private var lastDashboardJson: JSONObject? = null

    // Settings view widgets
    private lateinit var notifPill: TextView
    private lateinit var battPill: TextView
    private lateinit var fcmPill: TextView
    private lateinit var lastSyncView: TextView
    private lateinit var reminderSummaryView: TextView

    private fun isNotificationAccessEnabled(): Boolean {
        val flat = Settings.Secure.getString(contentResolver, "enabled_notification_listeners") ?: return false
        val me = ComponentName(this, NotificationCaptureService::class.java).flattenToString()
        return flat.split(":").any { TextUtils.equals(it, me) }
    }

    private fun isIgnoringBatteryOptimizations(): Boolean {
        val pm = getSystemService(POWER_SERVICE) as PowerManager
        return pm.isIgnoringBatteryOptimizations(packageName)
    }

    private fun switchMainPage(page: String) {
        activePage = page
        homeView.visibility = if (page == "home") View.VISIBLE else View.GONE
        settingsView.visibility = if (page == "settings") View.VISIBLE else View.GONE

        navHomeBtn.background = UiTheme.roundedBox(this, if (page == "home") UiTheme.cCharcoal else UiTheme.cStone, 99)
        navHomeBtn.setTextColor(if (page == "home") UiTheme.cCanvas else UiTheme.cCharcoal)
        navSettingsBtn.background = UiTheme.roundedBox(this, if (page == "settings") UiTheme.cCharcoal else UiTheme.cStone, 99)
        navSettingsBtn.setTextColor(if (page == "settings") UiTheme.cCanvas else UiTheme.cCharcoal)

        if (page == "settings") refreshSettingsLabels() else loadDashboard()
    }

    private fun selectHomeTab(tab: String) {
        activeTab = tab
        for ((key, btn) in tabButtons) {
            val selected = key == tab
            btn.background = UiTheme.roundedBox(this, if (selected) UiTheme.cCharcoal else android.graphics.Color.TRANSPARENT, 9)
            btn.setTextColor(if (selected) UiTheme.cCanvas else UiTheme.cMuted)
        }
        renderDashboardCards()
    }

    private fun refreshSettingsLabels() {
        val notifOk = isNotificationAccessEnabled()
        val battOk = isIgnoringBatteryOptimizations()

        notifPill.text = if (notifOk) "● Listener: ON" else "● Listener: OFF"
        notifPill.setTextColor(if (notifOk) UiTheme.cGood else UiTheme.cOrange)
        notifPill.background = UiTheme.roundedBox(this, UiTheme.cPeriwinkle, 12, strokeColor = UiTheme.cBorder)

        battPill.text = if (battOk) "● Battery: UNRESTRICTED" else "● Battery: OPTIMIZED"
        battPill.setTextColor(if (battOk) UiTheme.cNavy else UiTheme.cOrange)
        battPill.background = UiTheme.roundedBox(this, UiTheme.cPeriwinkle, 12, strokeColor = UiTheme.cBorder)

        val fcmReady = Config.fcmToken(this).isNotBlank()
        val alertsOk = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
        } else true
        fcmPill.text = if (fcmReady && alertsOk) "● Push + Alerts: READY" else if (!alertsOk) "● Alerts: ALLOW" else "● Push: SYNCING"
        fcmPill.setTextColor(if (fcmReady && alertsOk) UiTheme.cGood else UiTheme.cOrange)
        fcmPill.background = UiTheme.roundedBox(this, UiTheme.cPeriwinkle, 12, strokeColor = UiTheme.cBorder)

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
                runOnUiThread { if (::fcmPill.isInitialized) refreshSettingsLabels() }
            }
        }
    }

    private fun loadDashboard() {
        val base = Config.url(this)
        val tok = Config.token(this)
        if (!base.startsWith("https://") || tok.isBlank()) {
            syncBanner.text = "Open Settings to configure DEVICE_BEARER_TOKEN."
            syncBanner.background = UiTheme.roundedBox(this, UiTheme.cStone, 12)
            syncBanner.setTextColor(UiTheme.cMuted)
            renderDashboardCards()
            return
        }

        sendDeviceHeartbeat()
        syncBanner.text = "Syncing live data from PersonalOS..."
        syncBanner.background = UiTheme.roundedBox(this, UiTheme.cStone, 12)
        syncBanner.setTextColor(UiTheme.cMuted)

        val req = Request.Builder()
            .url("$base/v1/device/dashboard?limit=25")
            .header("Authorization", "Bearer $tok")
            .get()
            .build()

        client.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                runOnUiThread {
                    syncBanner.text = "Network error: ${e.message}"
                    syncBanner.setTextColor(UiTheme.cOrange)
                }
            }

            override fun onResponse(call: Call, response: Response) {
                val code = response.code
                val body = response.body?.string().orEmpty()
                response.close()
                runOnUiThread {
                    if (code in 200..299) {
                        val json = JSONObject(body)
                        lastDashboardJson = json
                        val budgets = json.optJSONObject("budget_status")?.optJSONArray("budgets") ?: JSONArray()
                        val txs = json.optJSONArray("transactions") ?: JSONArray()
                        val rems = json.optJSONArray("reminders") ?: JSONArray()
                        val notes = json.optJSONArray("notes") ?: JSONArray()
                        val habits = json.optJSONArray("habits") ?: JSONArray()
                        val tasks = json.optJSONArray("tasks") ?: JSONArray()
                        val splits = json.optJSONArray("splits") ?: JSONArray()
                        val bookmarks = json.optJSONArray("bookmarks") ?: JSONArray()
                        val wa = json.optJSONArray("whatsapp") ?: JSONArray()
                        val cont = json.optJSONObject("continuity")
                        val devCount = cont?.optJSONArray("devices")?.length() ?: 0

                        syncBanner.text = "Synced · ${tasks.length()} task(s), ${rems.length()} reminder(s), ${txs.length()} tx, $devCount device(s)"
                        syncBanner.background = UiTheme.roundedBox(this@MainActivity, UiTheme.cPeriwinkle, 12)
                        syncBanner.setTextColor(UiTheme.cNavy)
                        renderStatPills(tasks.length(), rems.length(), txs.length(), splits.length(), notes.length() + bookmarks.length(), wa.length(), habits.length(), devCount)
                        renderDashboardCards()
                    } else {
                        syncBanner.text = "Sync failed (HTTP $code). Check Settings → Token."
                        syncBanner.setTextColor(UiTheme.cOrange)
                    }
                }
            }
        })
    }

    private fun renderStatPills(
        tasks: Int, rems: Int, txs: Int, splits: Int, brain: Int, wa: Int, habits: Int, devices: Int
    ) {
        statStrip.removeAllViews()
        val items = listOf(
            "Continuity: $devices" to "continuity",
            "Tasks: $tasks" to "tasks",
            "Reminders: $rems" to "tasks",
            "Tx: $txs · Splits: $splits" to "money",
            "Brain: $brain" to "brain",
            "WhatsApp: $wa" to "career",
            "Habits: $habits" to "health"
        )
        for ((lbl, target) in items) {
            val p = UiTheme.tagChip(this, lbl, UiTheme.cPeriwinkle, UiTheme.cNavy)
            p.setOnClickListener { selectHomeTab(target) }
            statStrip.addView(p)
        }
    }

    private fun postDeviceJson(path: String, payload: JSONObject, method: String = "POST", onSuccess: () -> Unit) {
        val base = Config.url(this)
        val tok = Config.token(this)
        val body = payload.toString().toRequestBody(jsonMedia)
        val builder = Request.Builder()
            .url("$base$path")
            .header("Authorization", "Bearer $tok")
        val req = if (method == "PATCH") builder.patch(body).build() else builder.post(body).build()

        client.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                runOnUiThread { Toast.makeText(this@MainActivity, "Failed: ${e.message}", Toast.LENGTH_SHORT).show() }
            }

            override fun onResponse(call: Call, response: Response) {
                val ok = response.isSuccessful
                val err = response.body?.string().orEmpty().take(120)
                response.close()
                runOnUiThread {
                    if (ok) {
                        onSuccess()
                        loadDashboard()
                    } else {
                        Toast.makeText(this@MainActivity, "Error: $err", Toast.LENGTH_SHORT).show()
                    }
                }
            }
        })
    }

    private fun renderDashboardCards() {
        dashboardCardsBox.removeAllViews()
        val data = lastDashboardJson ?: run {
            val emptyCard = UiTheme.cardContainer(this)
            emptyCard.addView(TextView(this).apply {
                text = "Connect your device in Settings to view live budgets, transactions, reminders, notes, and habits."
                textSize = 14f
                setTextColor(UiTheme.cMuted)
            })
            emptyCard.addView(UiTheme.pillButton(this, "Open Settings ↗", UiTheme.cOrange) {
                switchMainPage("settings")
            })
            dashboardCardsBox.addView(emptyCard)
            return
        }

        val budgets = data.optJSONObject("budget_status")?.optJSONArray("budgets") ?: JSONArray()
        val txs = data.optJSONArray("transactions") ?: JSONArray()
        val rems = data.optJSONArray("reminders") ?: JSONArray()
        val notes = data.optJSONArray("notes") ?: JSONArray()
        val habits = data.optJSONArray("habits") ?: JSONArray()
        val tasks = data.optJSONArray("tasks") ?: JSONArray()
        val subs = data.optJSONArray("subscriptions") ?: JSONArray()
        val splitSummary = data.optJSONObject("split_summary") ?: JSONObject()
        val splits = data.optJSONArray("splits") ?: JSONArray()
        val bookmarks = data.optJSONArray("bookmarks") ?: JSONArray()
        val waMsgs = data.optJSONArray("whatsapp") ?: JSONArray()
        val briefing = data.optJSONObject("briefing")
        val continuity = data.optJSONObject("continuity") ?: JSONObject()

        if (activeTab == "overview" && briefing != null) {
            dashboardCardsBox.addView(buildBriefingCard(briefing))
            dashboardCardsBox.addView(buildQuickCaptureCard())
            dashboardCardsBox.addView(buildContinuityCard(continuity, compact = true))
        }
        if (activeTab == "continuity") {
            dashboardCardsBox.addView(buildContinuityCard(continuity, compact = false))
            dashboardCardsBox.addView(buildDropsCard(continuity))
            dashboardCardsBox.addView(buildHandoffCard(continuity))
            dashboardCardsBox.addView(buildMirroredNotifCard(continuity))
            dashboardCardsBox.addView(buildDevicesCard(continuity))
        }
        if (activeTab == "overview" || activeTab == "tasks") {
            dashboardCardsBox.addView(buildTasksCard(tasks, limit = if (activeTab == "overview") 4 else 30))
            dashboardCardsBox.addView(buildRemindersCard(rems))
        }
        if (activeTab == "overview" || activeTab == "money") {
            dashboardCardsBox.addView(buildSplitsCard(splitSummary, splits, limit = if (activeTab == "overview") 3 else 25))
            if (activeTab == "money") {
                dashboardCardsBox.addView(buildSubscriptionsCard(subs, limit = 25))
            }
            dashboardCardsBox.addView(buildBudgetsCard(budgets, full = activeTab == "money"))
            if (activeTab == "money") {
                dashboardCardsBox.addView(buildTransactionsCard(txs, limit = 25))
            }
        }
        if (activeTab == "brain") {
            dashboardCardsBox.addView(buildBookmarksCard(bookmarks, limit = 25))
            dashboardCardsBox.addView(buildNotesCard(notes, limit = 25))
        }
        if (activeTab == "health") {
            dashboardCardsBox.addView(buildHabitsCard(habits))
        }
        if (activeTab == "overview" || activeTab == "career") {
            dashboardCardsBox.addView(buildWhatsAppCard(waMsgs, limit = if (activeTab == "overview") 3 else 25))
        }
        if (activeTab == "overview") {
            dashboardCardsBox.addView(buildHabitsCard(habits))
            val dark = UiTheme.cardContainer(this, UiTheme.cDarkCard, 20)
            dark.addView(ImageView(this).apply {
                setImageResource(R.drawable.ic_launcher_foreground)
                scaleType = ImageView.ScaleType.FIT_CENTER
                layoutParams = LinearLayout.LayoutParams(UiTheme.dp(this@MainActivity, 52), UiTheme.dp(this@MainActivity, 52)).apply {
                    bottomMargin = UiTheme.dp(this@MainActivity, 6)
                }
            })
            dark.addView(TextView(this).apply {
                text = "Connected to Gemini · 42 Tools"
                typeface = Typeface.create(Typeface.SERIF, Typeface.ITALIC)
                textSize = 22f
                setTextColor(UiTheme.cIce)
            })
            dark.addView(TextView(this).apply {
                text = "SMS expenses, WhatsApp chats, FCM alarms, Share Sheet links, tasks, splits & habits synced live."
                textSize = 13.5f
                setTextColor(UiTheme.cStone)
                setPadding(0, UiTheme.dp(this@MainActivity, 6), 0, UiTheme.dp(this@MainActivity, 6))
            })
            dark.addView(UiTheme.pillButton(this, "Device & Sync Settings ↗", UiTheme.cOrange) {
                switchMainPage("settings")
            })
            dashboardCardsBox.addView(dark)
        }
    }

    private fun buildQuickCaptureCard(): LinearLayout {
        val card = UiTheme.cardContainer(this)
        card.addView(TextView(this).apply {
            text = "QUICK CAPTURE"
            typeface = Typeface.MONOSPACE
            textSize = 10.5f
            setTextColor(UiTheme.cMuted)
            letterSpacing = 0.14f
        })
        val row1 = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = UiTheme.dp(this@MainActivity, 10)
            }
        }
        val row2 = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = UiTheme.dp(this@MainActivity, 8)
            }
        }
        fun actionTile(label: String, bg: Int, fg: Int, rightGap: Boolean, onClick: () -> Unit): TextView {
            return TextView(this).apply {
                text = label
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 13f
                gravity = Gravity.CENTER
                isSingleLine = true
                setTextColor(fg)
                background = UiTheme.roundedBox(this@MainActivity, bg, 12, strokeColor = UiTheme.cBorder)
                setPadding(UiTheme.dp(this@MainActivity, 10), UiTheme.dp(this@MainActivity, 12), UiTheme.dp(this@MainActivity, 10), UiTheme.dp(this@MainActivity, 12))
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                    if (rightGap) rightMargin = UiTheme.dp(this@MainActivity, 8)
                }
                setOnClickListener { onClick() }
            }
        }
        row1.addView(actionTile("+ Expense", UiTheme.cOrange, UiTheme.cCanvas, true) { showExpenseDialog() })
        row1.addView(actionTile("+ Task", UiTheme.cCharcoal, UiTheme.cCanvas, false) { showTaskDialog() })
        row2.addView(actionTile("+ Reminder", UiTheme.cNavy, UiTheme.cCanvas, true) { showReminderDialog() })
        row2.addView(actionTile("+ Note", UiTheme.cCanvas, UiTheme.cCharcoal, false) { showNoteDialog() })
        card.addView(row1)
        card.addView(row2)
        return card
    }

    private fun buildSectionHeader(card: LinearLayout, title: String, subtitle: String, actionLabel: String, onAction: () -> Unit) {
        val top = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val left = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                rightMargin = UiTheme.dp(this@MainActivity, 10)
            }
        }
        left.addView(TextView(this).apply {
            text = title
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 19f
            setTextColor(UiTheme.cCharcoal)
        })
        left.addView(TextView(this).apply {
            text = subtitle
            textSize = 12.5f
            setTextColor(UiTheme.cMuted)
        })
        top.addView(left)
        top.addView(UiTheme.compactPill(this, actionLabel, UiTheme.cCharcoal, UiTheme.cCanvas, onAction))
        card.addView(top)
    }

    private fun buildBudgetsCard(budgets: JSONArray, full: Boolean): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Budgets", "Monthly spending limits", "+ Budget") { showBudgetDialog() }

        if (budgets.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No budgets configured yet."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }

        for (i in 0 until budgets.length()) {
            val b = budgets.getJSONObject(i)
            val row = UiTheme.itemRow(this)
            val top = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            top.addView(TextView(this).apply {
                text = b.getString("category")
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14.5f
                setTextColor(UiTheme.cCharcoal)
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            })
            top.addView(TextView(this).apply {
                text = "${b.getString("currency")} ${b.getString("spent")} / ${b.getString("limit")}"
                typeface = Typeface.MONOSPACE
                textSize = 12.5f
                setTextColor(UiTheme.cNavy)
            })
            row.addView(top)
            val pct = b.optDouble("percent_used", 0.0).toFloat()
            val over = b.optBoolean("over_budget", false)
            val fill = if (over) UiTheme.cOrange else if (pct >= 80f) UiTheme.cWarn else UiTheme.cNavy
            row.addView(UiTheme.progressBar(this, pct, fill))
            row.addView(TextView(this).apply {
                text = "${b.get("percent_used")}% used · Remaining: ${b.getString("currency")} ${b.getString("remaining")}"
                textSize = 11.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 5), 0, 0)
            })
            card.addView(row)
        }
        return card
    }

    private fun buildTransactionsCard(txs: JSONArray, limit: Int): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Transactions", "UPI, SMS & manual entries", "+ Expense") { showExpenseDialog() }

        if (txs.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No transactions recorded yet."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }

        val count = minOf(txs.length(), limit)
        for (i in 0 until count) {
            val t = txs.getJSONObject(i)
            val row = UiTheme.itemRow(this)
            val top = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            }
            left.addView(TextView(this).apply {
                text = t.getString("merchant")
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14.5f
                setTextColor(UiTheme.cCharcoal)
            })
            val timePretty = runCatching {
                OffsetDateTime.parse(t.getString("occurred_at")).atZoneSameInstant(ZoneId.systemDefault()).format(displayFmt)
            }.getOrDefault("")
            left.addView(TextView(this).apply {
                text = timePretty
                textSize = 11.5f
                setTextColor(UiTheme.cMuted)
            })
            val dir = t.getString("direction")
            val sign = if (dir == "credit") "+" else "-"
            val amtColor = if (dir == "credit") UiTheme.cGood else UiTheme.cOrange
            top.addView(left)
            top.addView(TextView(this).apply {
                text = "$sign${t.getString("currency")} ${t.getString("amount")}"
                typeface = Typeface.MONOSPACE
                textSize = 13.5f
                setTextColor(amtColor)
            })
            row.addView(top)
            row.addView(UiTheme.tagChip(this, t.getString("category")))
            card.addView(row)
        }
        return card
    }

    private fun buildRemindersCard(rems: JSONArray): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Reminders", "Active alarms & due dates", "+ Reminder") { showReminderDialog() }

        if (rems.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No active reminders."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }

        for (i in 0 until rems.length()) {
            val r = rems.getJSONObject(i)
            val id = r.getInt("id")
            val row = UiTheme.itemRow(this)
            val line = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            }
            left.addView(TextView(this).apply {
                text = r.getString("title")
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14.5f
                setTextColor(UiTheme.cCharcoal)
            })
            val duePretty = runCatching {
                OffsetDateTime.parse(r.getString("due_at")).atZoneSameInstant(ZoneId.systemDefault()).format(displayFmt)
            }.getOrDefault(r.getString("due_at"))
            val rec = r.optString("recurrence", "")
            left.addView(TextView(this).apply {
                text = if (rec.isNotBlank() && rec != "null") "$duePretty · $rec" else duePretty
                textSize = 12f
                setTextColor(UiTheme.cMuted)
            })
            line.addView(left)
            line.addView(UiTheme.compactPill(this, "Done", UiTheme.cNavy, UiTheme.cCanvas) {
                postDeviceJson("/v1/device/reminders/$id/complete", JSONObject(), method = "PATCH") {
                    ReminderScheduler.cancelAlarm(this, id)
                    Toast.makeText(this, "Completed", Toast.LENGTH_SHORT).show()
                }
            })
            row.addView(line)
            card.addView(row)
        }
        return card
    }

    private fun buildNotesCard(notes: JSONArray, limit: Int): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Second Brain", "Saved notes & snippets", "+ Note") { showNoteDialog() }

        if (notes.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No notes saved yet."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }

        for (i in 0 until minOf(notes.length(), limit)) {
            val n = notes.getJSONObject(i)
            val row = UiTheme.itemRow(this)
            row.addView(TextView(this).apply {
                text = n.getString("title")
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14.5f
                setTextColor(UiTheme.cCharcoal)
            })
            row.addView(TextView(this).apply {
                text = n.getString("content")
                textSize = 13f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 3), 0, 0)
            })
            val tags = n.optString("tags", "")
            if (tags.isNotBlank()) {
                val tagRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
                tags.split(",").take(4).forEach { t ->
                    if (t.trim().isNotEmpty()) tagRow.addView(UiTheme.tagChip(this, t.trim()))
                }
                row.addView(tagRow)
            }
            card.addView(row)
        }
        return card
    }

    private fun buildHabitsCard(habits: JSONArray): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Daily Habits", "Targets & consistency", "+ Habit") { showHabitDialog() }

        if (habits.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No habits tracked yet."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }

        for (i in 0 until habits.length()) {
            val h = habits.getJSONObject(i)
            val name = h.getString("name")
            val row = UiTheme.itemRow(this)
            val line = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            }
            left.addView(TextView(this).apply {
                text = name
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14.5f
                setTextColor(UiTheme.cCharcoal)
            })
            left.addView(TextView(this).apply {
                text = "Today: ${h.getInt("today_count")} / ${h.getInt("target_per_day")} ${h.getString("unit")}"
                textSize = 12f
                setTextColor(UiTheme.cMuted)
            })
            line.addView(left)
            line.addView(UiTheme.compactPill(this, "+1", UiTheme.cOrange, UiTheme.cCanvas) {
                val body = JSONObject().put("name", name).put("count", 1)
                postDeviceJson("/v1/device/habits/log", body) {}
            })
            row.addView(line)
            card.addView(row)
        }
        return card
    }

    private fun showStyledDialog(title: String, box: LinearLayout, onSave: () -> Unit) {
        box.setPadding(UiTheme.dp(this, 20), UiTheme.dp(this, 10), UiTheme.dp(this, 20), UiTheme.dp(this, 4))
        AlertDialog.Builder(this)
            .setTitle(title)
            .setView(box)
            .setPositiveButton("Save") { _, _ -> onSave() }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun showExpenseDialog() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val amt = UiTheme.inputField(this, "Amount (e.g. 250)").apply {
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
        }
        val merch = UiTheme.inputField(this, "Merchant (e.g. Swiggy)")
        val cat = UiTheme.inputField(this, "Category (blank = auto-detect)")
        box.addView(amt); box.addView(merch); box.addView(cat)
        showStyledDialog("Add Expense", box) {
            val v = amt.text.toString().toDoubleOrNull() ?: return@showStyledDialog
            val body = JSONObject()
                .put("amount", v)
                .put("merchant", merch.text.toString().ifBlank { "Manual" })
                .put("category", cat.text.toString())
                .put("direction", "debit")
            postDeviceJson("/v1/device/transactions", body) {
                Toast.makeText(this, "Expense saved", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun showBudgetDialog() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val cat = UiTheme.inputField(this, "Category (e.g. Food & Dining)")
        val lim = UiTheme.inputField(this, "Monthly limit (e.g. 6000)").apply {
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
        }
        box.addView(cat); box.addView(lim)
        showStyledDialog("Set Monthly Budget", box) {
            val v = lim.text.toString().toDoubleOrNull() ?: return@showStyledDialog
            val body = JSONObject().put("category", cat.text.toString()).put("monthly_limit", v)
            postDeviceJson("/v1/device/budgets", body) {
                Toast.makeText(this, "Budget saved", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun showReminderDialog() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val titleIn = UiTheme.inputField(this, "Reminder title (e.g. Book bus ticket)")
        val minsIn = UiTheme.inputField(this, "Minutes from now (e.g. 15)", "15").apply {
            inputType = InputType.TYPE_CLASS_NUMBER
        }
        val notesIn = UiTheme.inputField(this, "Notes (optional)")
        box.addView(titleIn); box.addView(minsIn); box.addView(notesIn)
        showStyledDialog("New Reminder", box) {
            val mins = minsIn.text.toString().toLongOrNull()?.coerceAtLeast(1) ?: 15
            val due = Instant.now().plusSeconds(mins * 60).toString()
            val body = JSONObject()
                .put("title", titleIn.text.toString().ifBlank { "Reminder" })
                .put("due_at", due)
                .put("notes", notesIn.text.toString())
            postDeviceJson("/v1/device/reminders", body) {
                ReminderWorkers.enqueueImmediateSync(this)
                Toast.makeText(this, "Reminder scheduled", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun showNoteDialog() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val tIn = UiTheme.inputField(this, "Title")
        val cIn = UiTheme.inputField(this, "Note content")
        val tagsIn = UiTheme.inputField(this, "Tags (comma-separated)")
        box.addView(tIn); box.addView(cIn); box.addView(tagsIn)
        showStyledDialog("Save Note", box) {
            val body = JSONObject()
                .put("title", tIn.text.toString().ifBlank { "Note" })
                .put("content", cIn.text.toString())
                .put("tags", tagsIn.text.toString())
            postDeviceJson("/v1/device/notes", body) {
                Toast.makeText(this, "Note saved", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun showHabitDialog() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val nIn = UiTheme.inputField(this, "Habit name (e.g. Water)")
        val tIn = UiTheme.inputField(this, "Daily target (e.g. 8)", "1").apply {
            inputType = InputType.TYPE_CLASS_NUMBER
        }
        val uIn = UiTheme.inputField(this, "Unit (e.g. glasses)", "times")
        box.addView(nIn); box.addView(tIn); box.addView(uIn)
        showStyledDialog("Log Habit", box) {
            val target = tIn.text.toString().toIntOrNull()?.coerceAtLeast(1) ?: 1
            val body = JSONObject()
                .put("name", nIn.text.toString().ifBlank { "Habit" })
                .put("count", 1)
                .put("target_per_day", target)
                .put("unit", uIn.text.toString().ifBlank { "times" })
            postDeviceJson("/v1/device/habits/log", body) {
                Toast.makeText(this, "Habit logged", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun sendDeviceHeartbeat(force: Boolean = false) {
        val base = Config.url(this)
        val tok = Config.token(this)
        if (!base.startsWith("https://") || tok.isBlank()) return
        val now = System.currentTimeMillis()
        val minGap = if (Config.batterySaverSync(this)) 180_000L else 90_000L
        if (!force && (now - Config.lastHeartbeatAt(this)) < minGap) return
        val pm = getSystemService(POWER_SERVICE) as PowerManager
        if (!force && Config.batterySaverSync(this) && pm.isPowerSaveMode) return
        Config.setLastHeartbeatAt(this, now)

        val battIntent = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val level = battIntent?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = battIntent?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
        val pct = if (level >= 0 && scale > 0) (level * 100) / scale else null
        val status = battIntent?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
        val charging = status == BatteryManager.BATTERY_STATUS_CHARGING || status == BatteryManager.BATTERY_STATUS_FULL

        val payload = JSONObject().apply {
            put("device_id", Config.deviceId(this@MainActivity))
            put("name", Config.deviceName(this@MainActivity))
            put("platform", "android")
            if (pct != null) put("battery_level", pct)
            put("is_charging", charging)
            put("active_app", "PersonalOS")
            put("capabilities", "clipboard,handoff,drops,notifications,alarms")
        }
        val req = Request.Builder()
            .url("$base/v1/device/continuity/heartbeat")
            .header("Authorization", "Bearer $tok")
            .post(payload.toString().toRequestBody(jsonMedia))
            .build()
        client.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {}
            override fun onResponse(call: Call, response: Response) { response.close() }
        })
    }

    private fun uploadDropUri(uri: Uri) {
        val maxBytes = 5 * 1024 * 1024
        val resolver = contentResolver
        var fileName = "shared-file"
        resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (idx >= 0 && !c.isNull(idx)) fileName = c.getString(idx)
            }
        }
        val mime = resolver.getType(uri) ?: "application/octet-stream"
        val raw = resolver.openInputStream(uri)?.use { it.readBytes() } ?: run {
            Toast.makeText(this, "Could not read file", Toast.LENGTH_SHORT).show()
            return
        }
        if (raw.isEmpty() || raw.size > maxBytes) {
            Toast.makeText(this, "AirDrop supports files up to 5 MB", Toast.LENGTH_SHORT).show()
            return
        }
        val b64 = Base64.encodeToString(raw, Base64.NO_WRAP)
        val payload = JSONObject()
            .put("filename", fileName)
            .put("mime_type", mime)
            .put("data_b64", b64)
            .put("source_device_id", Config.deviceId(this))
            .put("source_device_name", Config.deviceName(this))
        Toast.makeText(this, "Dropping $fileName...", Toast.LENGTH_SHORT).show()
        postDeviceJson("/v1/device/continuity/drops", payload) {
            Toast.makeText(this, "AirDropped $fileName ↗", Toast.LENGTH_SHORT).show()
        }
    }

    private fun downloadDropToDevice(dropId: Int, filename: String, mimeType: String) {
        val base = Config.url(this)
        val tok = Config.token(this)
        val req = Request.Builder()
            .url("$base/v1/device/continuity/drops/$dropId/download")
            .header("Authorization", "Bearer $tok")
            .get().build()
        Toast.makeText(this, "Downloading $filename...", Toast.LENGTH_SHORT).show()
        client.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                runOnUiThread { Toast.makeText(this@MainActivity, "Download error: ${e.message}", Toast.LENGTH_SHORT).show() }
            }
            override fun onResponse(call: Call, response: Response) {
                val bytes = response.body?.bytes()
                val ok = response.isSuccessful
                response.close()
                if (!ok || bytes == null) {
                    runOnUiThread { Toast.makeText(this@MainActivity, "Download failed", Toast.LENGTH_SHORT).show() }
                    return
                }
                val saved = runCatching {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        val values = ContentValues().apply {
                            put(MediaStore.Downloads.DISPLAY_NAME, filename)
                            put(MediaStore.Downloads.MIME_TYPE, mimeType.ifBlank { "application/octet-stream" })
                            put(MediaStore.Downloads.RELATIVE_PATH, "${Environment.DIRECTORY_DOWNLOADS}/ShikharOS")
                        }
                        val uri = contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                        if (uri != null) {
                            contentResolver.openOutputStream(uri)?.use { it.write(bytes) }
                            true
                        } else false
                    } else {
                        val dir = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS) ?: filesDir
                        java.io.File(dir, filename).writeBytes(bytes)
                        true
                    }
                }.getOrDefault(false)
                runOnUiThread {
                    Toast.makeText(
                        this@MainActivity,
                        if (saved) "Saved $filename to Downloads/ShikharOS" else "Could not save file",
                        Toast.LENGTH_LONG
                    ).show()
                }
            }
        })
    }

    private fun buildDropsCard(continuity: JSONObject): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "AirDrop Files & Photos", "Quick share up to 5 MB across devices", "+ Drop File") {
            val pick = Intent(Intent.ACTION_GET_CONTENT).apply {
                type = "*/*"
                addCategory(Intent.CATEGORY_OPENABLE)
            }
            startActivityForResult(Intent.createChooser(pick, "AirDrop File to Mac & Web"), 2001)
        }
        val drops = continuity.optJSONArray("drops") ?: JSONArray()
        if (drops.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No dropped files yet. Share any image/PDF or tap + Drop File."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }
        for (i in 0 until minOf(drops.length(), 8)) {
            val d = drops.getJSONObject(i)
            val id = d.getInt("id")
            val fname = d.optString("filename", "file")
            val mime = d.optString("mime_type", "application/octet-stream")
            val kb = maxOf(1, d.optInt("size_bytes", 0) / 1024)
            val src = d.optString("source_device_name", "Device")
            val row = UiTheme.itemRow(this)
            val line = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                    rightMargin = UiTheme.dp(this@MainActivity, 8)
                }
            }
            left.addView(TextView(this).apply {
                text = fname
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14f
                setTextColor(UiTheme.cCharcoal)
            })
            left.addView(TextView(this).apply {
                text = "$kb KB · from $src"
                textSize = 11.5f
                setTextColor(UiTheme.cMuted)
            })
            line.addView(left)
            line.addView(UiTheme.compactPill(this, "Save ↓", UiTheme.cNavy, UiTheme.cCanvas) {
                downloadDropToDevice(id, fname, mime)
            })
            row.addView(line)
            card.addView(row)
        }
        return card
    }

    private fun buildMirroredNotifCard(continuity: JSONObject): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Mirrored Alerts", "Phone alerts streamed to Mac & Web", "Clear All") {
            postDeviceJson("/v1/device/continuity/notifications/dismiss?notif_id=0", JSONObject(), method = "PATCH") {
                Toast.makeText(this, "Cleared mirrored alerts", Toast.LENGTH_SHORT).show()
            }
        }
        val items = continuity.optJSONArray("mirrored_notifications") ?: JSONArray()
        if (items.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No mirrored notifications queued."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }
        for (i in 0 until minOf(items.length(), 8)) {
            val n = items.getJSONObject(i)
            val label = n.optString("app_label", "Phone")
            val nTitle = n.optString("title", "")
            val nBody = n.optString("body", "")
            val row = UiTheme.itemRow(this)
            row.addView(TextView(this).apply {
                text = "[$label] $nTitle"
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 13.5f
                setTextColor(UiTheme.cCharcoal)
            })
            row.addView(TextView(this).apply {
                text = nBody.take(140)
                textSize = 12f
                setTextColor(UiTheme.cMuted)
            })
            card.addView(row)
        }
        return card
    }

    private fun copyToPhoneClipboard(text: String) {
        if (text.isBlank()) return
        val cm = getSystemService(CLIPBOARD_SERVICE) as ClipboardManager
        cm.setPrimaryClip(ClipData.newPlainText("ShikharOS", text))
        Config.setLastClipHash(this, Config.sha256(text.trim()))
        Toast.makeText(this, "Copied to phone clipboard", Toast.LENGTH_SHORT).show()
    }

    private fun pushPhoneClipboard() {
        val cm = getSystemService(CLIPBOARD_SERVICE) as ClipboardManager
        val txt = cm.primaryClip?.getItemAt(0)?.coerceToText(this)?.toString()?.trim().orEmpty()
        if (txt.isBlank()) {
            Toast.makeText(this, "Phone clipboard is empty", Toast.LENGTH_SHORT).show()
            return
        }
        Config.setLastClipHash(this, Config.sha256(txt))
        val payload = JSONObject()
            .put("content", txt)
            .put("source_device_id", Config.deviceId(this))
            .put("source_device_name", Config.deviceName(this))
            .put("source_platform", "android")
        postDeviceJson("/v1/device/continuity/clipboard", payload) {
            Toast.makeText(this, "Clipboard sent to Mac & Web ↗", Toast.LENGTH_SHORT).show()
        }
    }

    private fun showHandoffDialog() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val tIn = UiTheme.inputField(this, "Title (optional)")
        val uIn = UiTheme.inputField(this, "URL https://... (optional)")
        val bIn = UiTheme.inputField(this, "Text or snippet (optional)")
        box.addView(tIn); box.addView(uIn); box.addView(bIn)
        showStyledDialog("Send Handoff", box) {
            val payload = JSONObject()
                .put("title", tIn.text.toString().trim())
                .put("url", uIn.text.toString().trim())
                .put("text", bIn.text.toString().trim())
                .put("source_device_id", Config.deviceId(this))
                .put("source_device_name", Config.deviceName(this))
            postDeviceJson("/v1/device/continuity/handoffs", payload) {
                Toast.makeText(this, "Handoff sent ↗", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun buildContinuityCard(continuity: JSONObject, compact: Boolean): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Universal Clipboard", "Synced across Mac, Android & Web", "Send Phone ↗") {
            pushPhoneClipboard()
        }
        val latest = continuity.optJSONObject("latest_clipboard")
        val history = continuity.optJSONArray("clipboard_history") ?: JSONArray()
        if (latest == null && history.length() == 0) {
            card.addView(TextView(this).apply {
                text = "Nothing in Universal Clipboard yet. Copy on Mac or tap Send Phone ↗."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }
        val count = if (compact) 1 else minOf(history.length(), 10)
        for (i in 0 until count) {
            val item = if (history.length() > i) history.getJSONObject(i) else latest ?: continue
            val content = item.optString("content", "")
            val src = item.optString("source_device_name", item.optString("source_platform", "Device"))
            val kind = item.optString("kind", "text")
            val row = UiTheme.itemRow(this)
            val line = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                    rightMargin = UiTheme.dp(this@MainActivity, 8)
                }
            }
            left.addView(TextView(this).apply {
                text = content.take(160)
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 13.5f
                setTextColor(UiTheme.cCharcoal)
            })
            left.addView(TextView(this).apply {
                text = "$kind · from $src"
                textSize = 11.5f
                setTextColor(UiTheme.cMuted)
            })
            line.addView(left)
            line.addView(UiTheme.compactPill(this, "Copy", UiTheme.cNavy, UiTheme.cCanvas) {
                copyToPhoneClipboard(content)
            })
            row.addView(line)
            card.addView(row)
        }
        if (compact) {
            card.addView(UiTheme.pillButton(this, "Open Continuity Hub →", UiTheme.cCharcoal) {
                selectHomeTab("continuity")
            })
        }
        return card
    }

    private fun buildHandoffCard(continuity: JSONObject): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Handoff Queue", "Continue tabs, links & notes across devices", "+ Handoff") {
            showHandoffDialog()
        }
        val handoffs = continuity.optJSONArray("handoffs") ?: JSONArray()
        if (handoffs.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No pending handoffs. Share any link to PersonalOS → Send via Handoff."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }
        for (i in 0 until minOf(handoffs.length(), 10)) {
            val h = handoffs.getJSONObject(i)
            val id = h.getInt("id")
            val title = h.optString("title", "Handoff")
            val url = h.optString("url", "")
            val hoText = h.optString("text", "")
            val src = h.optString("source_device_name", "Device")
            val row = UiTheme.itemRow(this)
            val line = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                    rightMargin = UiTheme.dp(this@MainActivity, 8)
                }
            }
            left.addView(TextView(this).apply {
                text = title
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14f
                setTextColor(UiTheme.cCharcoal)
            })
            left.addView(TextView(this).apply {
                text = "From $src" + if (url.isNotBlank()) " · $url" else if (hoText.isNotBlank()) " · ${hoText.take(60)}" else ""
                textSize = 11.5f
                setTextColor(UiTheme.cMuted)
            })
            line.addView(left)
            line.addView(UiTheme.compactPill(this, if (url.startsWith("http")) "Open ↗" else "Copy", UiTheme.cOrange, UiTheme.cCanvas) {
                if (url.startsWith("http")) {
                    startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
                } else if (hoText.isNotBlank()) {
                    copyToPhoneClipboard(hoText)
                }
                postDeviceJson("/v1/device/continuity/handoffs/$id", JSONObject().put("status", "opened"), method = "PATCH") {}
            })
            row.addView(line)
            card.addView(row)
        }
        return card
    }

    private fun buildDevicesCard(continuity: JSONObject): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Connected Devices", "Mac, Android & Web ecosystem hub", "Refresh") {
            loadDashboard()
        }
        val devices = continuity.optJSONArray("devices") ?: JSONArray()
        if (devices.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No connected devices yet."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }
        for (i in 0 until devices.length()) {
            val d = devices.getJSONObject(i)
            val did = d.getString("device_id")
            val name = d.optString("name", did)
            val plat = d.optString("platform", "")
            val status = d.optString("status", "offline")
            val batt = if (d.isNull("battery_level")) "" else " · 🔋 ${d.optInt("battery_level")}%"
            val appName = d.optString("active_app", "")
            val row = UiTheme.itemRow(this)
            val line = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                    rightMargin = UiTheme.dp(this@MainActivity, 8)
                }
            }
            left.addView(TextView(this).apply {
                text = "$name ($status)"
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14f
                setTextColor(if (status == "online") UiTheme.cGood else UiTheme.cCharcoal)
            })
            left.addView(TextView(this).apply {
                text = "$plat$batt" + if (appName.isNotBlank()) " · $appName" else ""
                textSize = 11.5f
                setTextColor(UiTheme.cMuted)
            })
            line.addView(left)
            line.addView(UiTheme.compactPill(this, "Ping", UiTheme.cNavy, UiTheme.cCanvas) {
                val body = JSONObject()
                    .put("target_device_id", did)
                    .put("message", "Ping from ${Config.deviceName(this)}")
                    .put("source_device_name", Config.deviceName(this))
                postDeviceJson("/v1/device/continuity/ping", body) {
                    Toast.makeText(this, "Ping sent to $name 🔔", Toast.LENGTH_SHORT).show()
                }
            })
            row.addView(line)
            card.addView(row)
        }
        return card
    }

    private fun buildBriefingCard(briefing: JSONObject): LinearLayout {
        val card = UiTheme.cardContainer(this, UiTheme.cPeriwinkle, 18)
        card.addView(TextView(this).apply {
            text = "DAILY BRIEFING"
            typeface = Typeface.MONOSPACE
            textSize = 10.5f
            setTextColor(UiTheme.cNavy)
            letterSpacing = 0.14f
        })
        val tasks = briefing.optJSONArray("open_tasks")?.length() ?: 0
        val waUnread = briefing.optJSONArray("unread_whatsapp")?.length() ?: 0
        val waAsks = briefing.optJSONArray("whatsapp_action_items")?.length() ?: 0
        val mtd = briefing.optString("month_to_date_spending", "0")
        val line = "MTD ₹$mtd · $tasks open task(s) · $waUnread unread WhatsApp · $waAsks ask(s)"
        card.addView(TextView(this).apply {
            text = line
            typeface = Typeface.create(Typeface.SERIF, Typeface.ITALIC)
            textSize = 18f
            setTextColor(UiTheme.cNavy)
            setPadding(0, UiTheme.dp(this@MainActivity, 4), 0, 0)
        })
        return card
    }

    private fun buildTasksCard(tasks: JSONArray, limit: Int): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Tasks & Projects", "P0–P3 action queue", "+ Task") { showTaskDialog() }
        if (tasks.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No open tasks yet."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }
        for (i in 0 until minOf(tasks.length(), limit)) {
            val t = tasks.getJSONObject(i)
            val id = t.getInt("id")
            val row = UiTheme.itemRow(this)
            val line = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            }
            left.addView(TextView(this).apply {
                text = "[${t.optString("priority", "P2")}] ${t.getString("title")}"
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14f
                setTextColor(UiTheme.cCharcoal)
            })
            left.addView(TextView(this).apply {
                text = "${t.optString("project", "General")} · ${t.optString("status", "todo")}"
                textSize = 12f
                setTextColor(UiTheme.cMuted)
            })
            line.addView(left)
            if (t.optString("status") != "done") {
                line.addView(UiTheme.compactPill(this, "Done", UiTheme.cGood, UiTheme.cCanvas) {
                    postDeviceJson("/v1/device/tasks/$id/status", JSONObject().put("status", "done"), method = "PATCH") {
                        Toast.makeText(this, "Task completed", Toast.LENGTH_SHORT).show()
                    }
                })
            }
            row.addView(line)
            card.addView(row)
        }
        return card
    }

    private fun buildSplitsCard(summary: JSONObject, splits: JSONArray, limit: Int): LinearLayout {
        val card = UiTheme.cardContainer(this)
        val owed = summary.optString("total_owed_to_me", "0")
        val iOwe = summary.optString("total_i_owe", "0")
        buildSectionHeader(card, "IOUs & Splits", "Owed ₹$owed · You owe ₹$iOwe", "+ Split") { showSplitDialog() }
        if (splits.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No open splits."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }
        for (i in 0 until minOf(splits.length(), limit)) {
            val s = splits.getJSONObject(i)
            val id = s.getInt("id")
            val row = UiTheme.itemRow(this)
            val line = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            }
            val dir = s.optString("direction", "owed_to_me")
            val label = if (dir == "owed_to_me") "${s.getString("person")} owes ₹${s.getString("amount")}" else "You owe ${s.getString("person")} ₹${s.getString("amount")}"
            left.addView(TextView(this).apply {
                text = label
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14f
                setTextColor(if (dir == "owed_to_me") UiTheme.cGood else UiTheme.cOrange)
            })
            left.addView(TextView(this).apply {
                text = s.optString("description", "").ifBlank { "Shared split" }
                textSize = 12f
                setTextColor(UiTheme.cMuted)
            })
            line.addView(left)
            if (!s.optBoolean("settled", false)) {
                line.addView(UiTheme.compactPill(this, "Settle", UiTheme.cNavy, UiTheme.cCanvas) {
                    postDeviceJson("/v1/device/splits/settle", JSONObject().put("split_id", id)) {
                        Toast.makeText(this, "Split settled", Toast.LENGTH_SHORT).show()
                    }
                })
            }
            row.addView(line)
            card.addView(row)
        }
        return card
    }

    private fun buildSubscriptionsCard(subs: JSONArray, limit: Int): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Subscriptions & Bills", "Recurring commitments", "+ Sub") { showSubscriptionDialog() }
        if (subs.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No subscriptions tracked yet."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }
        for (i in 0 until minOf(subs.length(), limit)) {
            val s = subs.getJSONObject(i)
            val row = UiTheme.itemRow(this)
            row.addView(TextView(this).apply {
                text = "${s.getString("name")} · ₹${s.getString("amount")} / ${s.optString("cadence", "monthly")}"
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14f
                setTextColor(UiTheme.cCharcoal)
            })
            row.addView(TextView(this).apply {
                text = "Next due: ${s.optString("next_due_date", "")}"
                textSize = 12f
                setTextColor(UiTheme.cMuted)
            })
            card.addView(row)
        }
        return card
    }

    private fun buildBookmarksCard(bookmarks: JSONArray, limit: Int): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "Reading List & Links", "Share any URL here", "+ Link") { showBookmarkDialog() }
        if (bookmarks.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No saved links yet. Use Android Share → PersonalOS."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }
        for (i in 0 until minOf(bookmarks.length(), limit)) {
            val b = bookmarks.getJSONObject(i)
            val id = b.getInt("id")
            val row = UiTheme.itemRow(this)
            val line = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            }
            left.addView(TextView(this).apply {
                text = b.getString("title")
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14f
                setTextColor(UiTheme.cCharcoal)
            })
            left.addView(TextView(this).apply {
                text = b.getString("url")
                textSize = 11.5f
                setTextColor(UiTheme.cMuted)
                maxLines = 1
                ellipsize = TextUtils.TruncateAt.END
            })
            line.addView(left)
            if (!b.optBoolean("read", false)) {
                line.addView(UiTheme.compactPill(this, "Read", UiTheme.cCharcoal, UiTheme.cCanvas) {
                    postDeviceJson("/v1/device/bookmarks/$id/read", JSONObject(), method = "PATCH") {
                        Toast.makeText(this, "Marked read", Toast.LENGTH_SHORT).show()
                    }
                })
            }
            row.addView(line)
            card.addView(row)
        }
        return card
    }

    private fun buildWhatsAppCard(waMsgs: JSONArray, limit: Int): LinearLayout {
        val card = UiTheme.cardContainer(this)
        buildSectionHeader(card, "WhatsApp", "Tap → Task to act on a message · long-press to mute a chat", "Mark All Read") {
            postDeviceJson("/v1/device/whatsapp/read", JSONObject(), method = "PATCH") {
                Toast.makeText(this, "WhatsApp marked read", Toast.LENGTH_SHORT).show()
            }
        }
        if (waMsgs.length() == 0) {
            card.addView(TextView(this).apply {
                text = "No WhatsApp messages synced yet. Enable WhatsApp in Settings → Notification Ingestion Apps."
                textSize = 13.5f
                setTextColor(UiTheme.cMuted)
                setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
            })
            return card
        }
        for (i in 0 until minOf(waMsgs.length(), limit)) {
            val m = waMsgs.getJSONObject(i)
            val id = m.getInt("id")
            val row = UiTheme.itemRow(this)
            val line = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL }
            val left = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            }
            val chat = m.optString("chat_name", "WhatsApp")
            val sender = m.optString("sender", "")
            val header = if (m.optBoolean("is_group", false) && sender.isNotBlank() && sender != chat) "$chat · $sender" else chat
            left.addView(TextView(this).apply {
                text = header
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14f
                setTextColor(UiTheme.cCharcoal)
            })
            left.addView(TextView(this).apply {
                text = m.optString("body", "")
                textSize = 12.5f
                setTextColor(UiTheme.cMuted)
                maxLines = 2
                ellipsize = TextUtils.TruncateAt.END
            })
            line.addView(left)
            line.addView(UiTheme.compactPill(this, "→ Task", UiTheme.cPeriwinkle, UiTheme.cNavy) {
                postDeviceJson("/v1/device/whatsapp/$id/to-task", JSONObject()) {
                    Toast.makeText(this, "Task created", Toast.LENGTH_SHORT).show()
                }
            })
            row.setOnLongClickListener {
                postDeviceJson("/v1/device/whatsapp/mute", JSONObject().put("chat", chat)) {
                    Toast.makeText(this, "Muted $chat", Toast.LENGTH_SHORT).show()
                }
                true
            }
            if (!m.optBoolean("read", false)) {
                line.addView(UiTheme.compactPill(this, "Read", UiTheme.cNavy, UiTheme.cCanvas) {
                    postDeviceJson("/v1/device/whatsapp/read", JSONObject().put("message_id", id), method = "PATCH") {
                        Toast.makeText(this, "Marked read", Toast.LENGTH_SHORT).show()
                    }
                })
            }
            row.addView(line)
            card.addView(row)
        }
        return card
    }

    private fun showTaskDialog() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val tIn = UiTheme.inputField(this, "Task title")
        val pIn = UiTheme.inputField(this, "Project (e.g. Career)", "General")
        val priIn = UiTheme.inputField(this, "Priority P0..P3", "P2")
        box.addView(tIn); box.addView(pIn); box.addView(priIn)
        showStyledDialog("New Task", box) {
            val body = JSONObject()
                .put("title", tIn.text.toString().ifBlank { "Task" })
                .put("project", pIn.text.toString().ifBlank { "General" })
                .put("priority", priIn.text.toString().ifBlank { "P2" })
            postDeviceJson("/v1/device/tasks", body) {
                Toast.makeText(this, "Task added", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun showSplitDialog() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val who = UiTheme.inputField(this, "Person name")
        val amt = UiTheme.inputField(this, "Amount (e.g. 500)").apply {
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
        }
        val dir = UiTheme.inputField(this, "Direction (owed_to_me or i_owe)", "owed_to_me")
        val desc = UiTheme.inputField(this, "Reason (e.g. Dinner)")
        box.addView(who); box.addView(amt); box.addView(dir); box.addView(desc)
        showStyledDialog("Add Split / IOU", box) {
            val v = amt.text.toString().toDoubleOrNull() ?: return@showStyledDialog
            val body = JSONObject()
                .put("person", who.text.toString().ifBlank { "Friend" })
                .put("amount", v)
                .put("direction", dir.text.toString().ifBlank { "owed_to_me" })
                .put("description", desc.text.toString())
            postDeviceJson("/v1/device/splits", body) {
                Toast.makeText(this, "Split saved", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun showSubscriptionDialog() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val name = UiTheme.inputField(this, "Service name (e.g. Netflix)")
        val amt = UiTheme.inputField(this, "Amount (e.g. 649)").apply {
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
        }
        val cadence = UiTheme.inputField(this, "Cadence (monthly/yearly)", "monthly")
        val due = UiTheme.inputField(this, "Next due YYYY-MM-DD", java.time.LocalDate.now().plusMonths(1).toString())
        box.addView(name); box.addView(amt); box.addView(cadence); box.addView(due)
        showStyledDialog("Add Subscription", box) {
            val v = amt.text.toString().toDoubleOrNull() ?: return@showStyledDialog
            val body = JSONObject()
                .put("name", name.text.toString().ifBlank { "Subscription" })
                .put("amount", v)
                .put("cadence", cadence.text.toString().ifBlank { "monthly" })
                .put("next_due_date", due.text.toString())
            postDeviceJson("/v1/device/subscriptions", body) {
                Toast.makeText(this, "Subscription saved", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun showBookmarkDialog(prefillUrl: String = "", prefillTitle: String = "") {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val tIn = UiTheme.inputField(this, "Title", prefillTitle)
        val uIn = UiTheme.inputField(this, "URL (https://...)", prefillUrl)
        val tagsIn = UiTheme.inputField(this, "Tags (comma-separated)")
        box.addView(tIn); box.addView(uIn); box.addView(tagsIn)
        showStyledDialog("Save Bookmark", box) {
            val body = JSONObject()
                .put("title", tIn.text.toString().ifBlank { uIn.text.toString().take(80).ifBlank { "Saved Link" } })
                .put("url", uIn.text.toString())
                .put("tags", tagsIn.text.toString())
            postDeviceJson("/v1/device/bookmarks", body) {
                Toast.makeText(this, "Bookmark saved", Toast.LENGTH_SHORT).show()
            }
        }
    }

    private fun showSearchDialog() {
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val qIn = UiTheme.inputField(this, "Search transactions, tasks, notes, WhatsApp...")
        val out = TextView(this).apply {
            textSize = 12.5f
            setTextColor(UiTheme.cCharcoal)
            setPadding(0, UiTheme.dp(this@MainActivity, 10), 0, 0)
        }
        box.addView(qIn)
        box.addView(out)
        val dlg = AlertDialog.Builder(this)
            .setTitle("Search Everything")
            .setView(box)
            .setPositiveButton("Search", null)
            .setNegativeButton("Close", null)
            .create()
        dlg.setOnShowListener {
            dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val q = qIn.text.toString().trim()
                if (q.isBlank()) return@setOnClickListener
                val base = Config.url(this)
                val tok = Config.token(this)
                if (!base.startsWith("https://") || tok.isBlank()) {
                    out.text = "Configure URL and token in Settings first."
                    return@setOnClickListener
                }
                out.text = "Searching..."
                val req = Request.Builder()
                    .url("$base/v1/device/search?q=${URLEncoder.encode(q, "UTF-8")}")
                    .header("Authorization", "Bearer $tok")
                    .get().build()
                client.newCall(req).enqueue(object : Callback {
                    override fun onFailure(call: Call, e: IOException) {
                        runOnUiThread { out.text = "Error: ${e.message}" }
                    }
                    override fun onResponse(call: Call, response: Response) {
                        val b = response.body?.string().orEmpty()
                        val ok = response.isSuccessful
                        response.close()
                        runOnUiThread {
                            if (!ok) {
                                out.text = "HTTP ${response.code}"
                            } else {
                                val j = JSONObject(b)
                                val resObj = j.optJSONObject("results") ?: j
                                val summary = listOf("transactions", "tasks", "reminders", "notes", "bookmarks", "subscriptions", "splits", "whatsapp")
                                    .mapNotNull { k ->
                                        val arr = resObj.optJSONArray(k)
                                        if (arr != null && arr.length() > 0) "$k: ${arr.length()}" else null
                                    }
                                out.text = if (summary.isEmpty()) "No matches found." else summary.joinToString(" · ")
                            }
                        }
                    }
                })
            }
        }
        dlg.show()
    }

    private fun handleShareIntent(intent: Intent?) {
        val openTab = intent?.getStringExtra("open_tab")
        if (!openTab.isNullOrBlank()) {
            intent.removeExtra("open_tab")
            selectHomeTab(openTab)
        }
        val copyClip = intent?.getStringExtra("copy_clip_text")
        if (!copyClip.isNullOrBlank()) {
            intent.removeExtra("copy_clip_text")
            copyToPhoneClipboard(copyClip)
        }
        if (intent?.action == Intent.ACTION_SEND && intent.type?.startsWith("text/plain") != true) {
            @Suppress("DEPRECATION")
            val streamUri = intent.getParcelableExtra(Intent.EXTRA_STREAM) as? Uri
            intent.action = null
            if (streamUri != null) {
                uploadDropUri(streamUri)
            }
            return
        }
        if (intent?.action != Intent.ACTION_SEND || intent.type?.startsWith("text/plain") != true) return
        val sharedText = intent.getStringExtra(Intent.EXTRA_TEXT)?.trim().orEmpty()
        val sharedTitle = intent.getStringExtra(Intent.EXTRA_SUBJECT)?.trim().orEmpty()
        if (sharedText.isBlank()) return
        intent.action = null
        val urlRegex = Regex("https?://\\S+")
        val foundUrl = urlRegex.find(sharedText)?.value
        val kindChoices = arrayOf(
            "Send via Handoff (Mac / Web)",
            "Copy to Universal Clipboard",
            if (foundUrl != null) "Save as Bookmark" else "Save as Note",
            "Save as Task (P2)",
            "Save as Note"
        ).distinct().toTypedArray()
        AlertDialog.Builder(this)
            .setTitle("Quick Capture: ${sharedText.take(48)}")
            .setItems(kindChoices) { _, idx ->
                val choice = kindChoices[idx]
                when {
                    choice.contains("Handoff") -> {
                        val payload = JSONObject()
                            .put("title", sharedTitle.ifBlank { sharedText.take(120) })
                            .put("url", foundUrl.orEmpty())
                            .put("text", if (foundUrl == null) sharedText else "")
                            .put("source_device_id", Config.deviceId(this))
                            .put("source_device_name", Config.deviceName(this))
                        postDeviceJson("/v1/device/continuity/handoffs", payload) {
                            Toast.makeText(this, "Sent via Handoff ↗", Toast.LENGTH_SHORT).show()
                        }
                    }
                    choice.contains("Clipboard") -> {
                        val payload = JSONObject()
                            .put("content", sharedText)
                            .put("source_device_id", Config.deviceId(this))
                            .put("source_device_name", Config.deviceName(this))
                            .put("source_platform", "android")
                        postDeviceJson("/v1/device/continuity/clipboard", payload) {
                            Toast.makeText(this, "Copied to Universal Clipboard", Toast.LENGTH_SHORT).show()
                        }
                    }
                    choice.contains("Bookmark") && foundUrl != null -> {
                        val title = sharedTitle.ifBlank { sharedText.replace(foundUrl, "").trim().ifBlank { foundUrl.take(80) } }
                        postDeviceJson("/v1/device/bookmarks", JSONObject().put("title", title).put("url", foundUrl).put("tags", "shared")) {
                            Toast.makeText(this, "Bookmark captured", Toast.LENGTH_SHORT).show()
                        }
                    }
                    choice.contains("Task") -> {
                        postDeviceJson("/v1/device/tasks", JSONObject().put("title", sharedTitle.ifBlank { sharedText.take(180) }).put("project", "Inbox").put("priority", "P2")) {
                            Toast.makeText(this, "Task captured", Toast.LENGTH_SHORT).show()
                        }
                    }
                    else -> {
                        postDeviceJson("/v1/device/notes", JSONObject().put("title", sharedTitle.ifBlank { "Shared Snippet" }).put("content", sharedText).put("tags", "shared")) {
                            Toast.makeText(this, "Note captured", Toast.LENGTH_SHORT).show()
                        }
                    }
                }
            }
            .setNegativeButton("Dismiss", null)
            .show()
    }

    @Suppress("DEPRECATION")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == 2001 && resultCode == RESULT_OK) {
            data?.data?.let { uploadDropUri(it) }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleShareIntent(intent)
    }

    override fun onResume() {
        super.onResume()
        if (::notifPill.isInitialized) refreshSettingsLabels()
        if (activePage == "home") loadDashboard()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val scroll = ScrollView(this).apply {
            setBackgroundColor(UiTheme.cCanvas)
            isFillViewport = true
        }

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(UiTheme.cCanvas)
            setPadding(UiTheme.dp(this@MainActivity, 18), UiTheme.dp(this@MainActivity, 20), UiTheme.dp(this@MainActivity, 18), UiTheme.dp(this@MainActivity, 32))
        }
        scroll.addView(root)

        // Persistent Top Editorial Header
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
                    outline.setRoundRect(0, 0, view.width, view.height, UiTheme.dp(this@MainActivity, 10).toFloat())
                }
            }
            layoutParams = LinearLayout.LayoutParams(UiTheme.dp(this@MainActivity, 38), UiTheme.dp(this@MainActivity, 38)).apply {
                rightMargin = UiTheme.dp(this@MainActivity, 10)
            }
        }
        topBar.addView(logoView)

        val wordmarkBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                rightMargin = UiTheme.dp(this@MainActivity, 8)
            }
        }
        wordmarkBox.addView(TextView(this).apply {
            text = "ShikharOS"
            typeface = Typeface.create(Typeface.SERIF, Typeface.BOLD)
            textSize = 17.5f
            isSingleLine = true
            setTextColor(UiTheme.cOrange)
        })
        wordmarkBox.addView(TextView(this).apply {
            text = "Personal MCP · 39 Tools"
            typeface = Typeface.MONOSPACE
            textSize = 10f
            isSingleLine = true
            setTextColor(UiTheme.cMuted)
        })
        topBar.addView(wordmarkBox)

        navHomeBtn = UiTheme.compactPill(this, "Home", UiTheme.cCharcoal, UiTheme.cCanvas) {
            switchMainPage("home")
        }.apply {
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                rightMargin = UiTheme.dp(this@MainActivity, 6)
            }
        }
        navSettingsBtn = UiTheme.compactPill(this, "Settings", UiTheme.cStone, UiTheme.cCharcoal) {
            switchMainPage("settings")
        }.apply {
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                rightMargin = UiTheme.dp(this@MainActivity, 6)
            }
        }
        val refreshBtn = UiTheme.compactPill(this, "↻", UiTheme.cPeriwinkle, UiTheme.cNavy) {
            if (activePage == "home") loadDashboard() else refreshSettingsLabels()
        }
        topBar.addView(navHomeBtn)
        topBar.addView(navSettingsBtn)
        topBar.addView(refreshBtn)
        root.addView(topBar)

        // ==================== HOME VIEW (DEFAULT) ====================
        homeView = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        homeView.addView(TextView(this).apply {
            text = "Money, tasks, second brain, habits & WhatsApp."
            typeface = Typeface.create(Typeface.SERIF, Typeface.ITALIC)
            textSize = 22f
            setTextColor(UiTheme.cNavy)
            setPadding(0, UiTheme.dp(this@MainActivity, 14), 0, UiTheme.dp(this@MainActivity, 10))
        })

        // Full-width Search Trigger Bar
        val searchLaunchBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = UiTheme.roundedBox(this@MainActivity, UiTheme.cStone, 14, strokeColor = UiTheme.cBorder)
            setPadding(UiTheme.dp(this@MainActivity, 14), UiTheme.dp(this@MainActivity, 10), UiTheme.dp(this@MainActivity, 10), UiTheme.dp(this@MainActivity, 10))
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                bottomMargin = UiTheme.dp(this@MainActivity, 10)
            }
            setOnClickListener { showSearchDialog() }
        }
        searchLaunchBar.addView(TextView(this).apply {
            text = "Search everything (tx, tasks, WA, notes...)"
            textSize = 13f
            isSingleLine = true
            ellipsize = TextUtils.TruncateAt.END
            setTextColor(UiTheme.cMuted)
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                rightMargin = UiTheme.dp(this@MainActivity, 8)
            }
        })
        searchLaunchBar.addView(UiTheme.compactPill(this, "Search", UiTheme.cCharcoal, UiTheme.cCanvas) {
            showSearchDialog()
        })
        homeView.addView(searchLaunchBar)

        // Horizontal Section Tabs inside segmented rail
        val tabScroll = HorizontalScrollView(this).apply {
            isHorizontalScrollBarEnabled = false
            background = UiTheme.roundedBox(this@MainActivity, UiTheme.cStone, 12, strokeColor = UiTheme.cBorder)
            setPadding(UiTheme.dp(this@MainActivity, 4), UiTheme.dp(this@MainActivity, 4), UiTheme.dp(this@MainActivity, 4), UiTheme.dp(this@MainActivity, 4))
        }
        val tabRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        val tabs = listOf(
            "overview" to "Overview",
            "continuity" to "Continuity",
            "tasks" to "Tasks",
            "money" to "Money & Splits",
            "brain" to "Notes & Links",
            "health" to "Habits",
            "career" to "WhatsApp"
        )
        for ((key, label) in tabs) {
            val isSel = key == "overview"
            val btn = TextView(this).apply {
                text = label
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 12.5f
                isSingleLine = true
                gravity = Gravity.CENTER
                setTextColor(if (isSel) UiTheme.cCanvas else UiTheme.cMuted)
                background = UiTheme.roundedBox(this@MainActivity, if (isSel) UiTheme.cCharcoal else android.graphics.Color.TRANSPARENT, 9)
                setPadding(UiTheme.dp(this@MainActivity, 12), UiTheme.dp(this@MainActivity, 8), UiTheme.dp(this@MainActivity, 12), UiTheme.dp(this@MainActivity, 8))
                layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    rightMargin = UiTheme.dp(this@MainActivity, 4)
                }
                setOnClickListener { selectHomeTab(key) }
            }
            tabButtons[key] = btn
            tabRow.addView(btn)
        }
        tabScroll.addView(tabRow)
        homeView.addView(tabScroll)

        syncBanner = TextView(this).apply {
            typeface = Typeface.MONOSPACE
            textSize = 11.5f
            background = UiTheme.roundedBox(this@MainActivity, UiTheme.cStone, 12)
            setPadding(UiTheme.dp(this@MainActivity, 12), UiTheme.dp(this@MainActivity, 9), UiTheme.dp(this@MainActivity, 12), UiTheme.dp(this@MainActivity, 9))
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = UiTheme.dp(this@MainActivity, 12)
            }
        }
        homeView.addView(syncBanner)

        val statScroll = HorizontalScrollView(this).apply {
            isHorizontalScrollBarEnabled = false
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = UiTheme.dp(this@MainActivity, 8)
            }
        }
        statStrip = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        statScroll.addView(statStrip)
        homeView.addView(statScroll)

        dashboardCardsBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        homeView.addView(dashboardCardsBox)
        root.addView(homeView)

        // ==================== SETTINGS VIEW ====================
        settingsView = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
        }
        settingsView.addView(TextView(this).apply {
            text = "Device & Sync Settings"
            typeface = Typeface.create(Typeface.SERIF, Typeface.ITALIC)
            textSize = 25f
            setTextColor(UiTheme.cNavy)
            setPadding(0, UiTheme.dp(this@MainActivity, 14), 0, UiTheme.dp(this@MainActivity, 8))
        })

        val pillsRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        notifPill = UiTheme.statusPill(this).apply {
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                rightMargin = UiTheme.dp(this@MainActivity, 8)
            }
        }
        battPill = UiTheme.statusPill(this).apply {
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        pillsRow.addView(notifPill)
        pillsRow.addView(battPill)
        settingsView.addView(pillsRow)

        val pillsRow2 = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = UiTheme.dp(this@MainActivity, 8)
            }
        }
        fcmPill = UiTheme.statusPill(this).apply {
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        }
        pillsRow2.addView(fcmPill)
        settingsView.addView(pillsRow2)

        val telemetryCard = UiTheme.cardContainer(this, UiTheme.cDarkCard, 20)
        telemetryCard.addView(TextView(this).apply {
            text = "LIVE SYNC TELEMETRY"
            typeface = Typeface.MONOSPACE
            textSize = 10.5f
            setTextColor(UiTheme.cIce)
            letterSpacing = 0.14f
        })
        lastSyncView = TextView(this).apply {
            typeface = Typeface.MONOSPACE
            textSize = 12f
            setTextColor(UiTheme.cStone)
            setPadding(0, UiTheme.dp(this@MainActivity, 8), 0, 0)
        }
        telemetryCard.addView(lastSyncView)
        settingsView.addView(telemetryCard)

        val connCard = UiTheme.cardContainer(this)
        connCard.addView(TextView(this).apply {
            text = "Gateway Connection"
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 19f
            setTextColor(UiTheme.cCharcoal)
        })
        connCard.addView(UiTheme.microLabel(this, "DEVICE NAME (FOR CONTINUITY)"))
        val deviceNameInput = UiTheme.inputField(this, "Galaxy Phone", Config.deviceName(this))
        connCard.addView(deviceNameInput)

        connCard.addView(UiTheme.microLabel(this, "HTTPS GATEWAY URL"))
        val urlInput = UiTheme.inputField(this, "https://personal-os-mcp-u6lw.onrender.com", Config.url(this)).apply {
            typeface = Typeface.MONOSPACE
            textSize = 12.5f
            ellipsize = TextUtils.TruncateAt.END
        }
        connCard.addView(urlInput)

        connCard.addView(UiTheme.microLabel(this, "DEVICE_BEARER_TOKEN"))
        val tokenRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = UiTheme.roundedBox(this@MainActivity, UiTheme.cCanvas, 10)
            setPadding(UiTheme.dp(this@MainActivity, 12), UiTheme.dp(this@MainActivity, 4), UiTheme.dp(this@MainActivity, 10), UiTheme.dp(this@MainActivity, 4))
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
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
            setTextColor(UiTheme.cCharcoal)
            setHintTextColor(UiTheme.cMuted)
            background = null
            setPadding(0, UiTheme.dp(this@MainActivity, 8), UiTheme.dp(this@MainActivity, 8), UiTheme.dp(this@MainActivity, 8))
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        val toggleBtn = TextView(this).apply {
            text = "SHOW"
            typeface = Typeface.MONOSPACE
            textSize = 10.5f
            setTextColor(UiTheme.cNavy)
            background = UiTheme.roundedBox(this@MainActivity, UiTheme.cPeriwinkle, 8)
            setPadding(UiTheme.dp(this@MainActivity, 10), UiTheme.dp(this@MainActivity, 6), UiTheme.dp(this@MainActivity, 10), UiTheme.dp(this@MainActivity, 6))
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

        connCard.addView(UiTheme.pillButton(this, "Save Connection ↗", UiTheme.cOrange) {
            Config.setDeviceName(this@MainActivity, deviceNameInput.text.toString())
            Config.save(this@MainActivity, urlInput.text.toString(), tokenInput.text.toString())
            ReminderWorkers.enqueueTokenRegistration(this@MainActivity)
            sendDeviceHeartbeat(force = true)
            Toast.makeText(this@MainActivity, "Connection saved", Toast.LENGTH_SHORT).show()
        })

        val battOptRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = UiTheme.roundedBox(this@MainActivity, UiTheme.cCanvas, 12)
            setPadding(UiTheme.dp(this@MainActivity, 14), UiTheme.dp(this@MainActivity, 10), UiTheme.dp(this@MainActivity, 14), UiTheme.dp(this@MainActivity, 10))
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = UiTheme.dp(this@MainActivity, 10)
            }
        }
        val battCol = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                rightMargin = UiTheme.dp(this@MainActivity, 10)
            }
        }
        battCol.addView(TextView(this).apply {
            text = "Battery-Optimized Sync"
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 14f
            setTextColor(UiTheme.cCharcoal)
        })
        battCol.addView(TextView(this).apply {
            text = "Zero background polling (FCM push + 3m debounced heartbeats)"
            textSize = 11.5f
            setTextColor(UiTheme.cMuted)
        })
        val battSw = Switch(this).apply {
            isChecked = Config.batterySaverSync(this@MainActivity)
            setOnCheckedChangeListener { _, isChecked -> Config.setBatterySaverSync(this@MainActivity, isChecked) }
        }
        battOptRow.addView(battCol)
        battOptRow.addView(battSw)
        connCard.addView(battOptRow)
        connCard.addView(UiTheme.pillButton(this, "Test Server & Token ↗", UiTheme.cCharcoal) {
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
                .post(payload.toString().toRequestBody(jsonMedia))
                .build()
            client.newCall(req).enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) {
                    runOnUiThread {
                        Config.setLastStatus(this@MainActivity, "Test failed: ${e.message}")
                        refreshSettingsLabels()
                    }
                }
                override fun onResponse(call: Call, response: Response) {
                    val code = response.code
                    val body = response.body?.string().orEmpty().take(120)
                    response.close()
                    runOnUiThread {
                        Config.setLastStatus(this@MainActivity, "Test HTTP $code • $body")
                        refreshSettingsLabels()
                        Toast.makeText(this@MainActivity, if (code == 200) "Token verified! (HTTP 200)" else "HTTP $code", Toast.LENGTH_SHORT).show()
                    }
                }
            })
        })
        settingsView.addView(connCard)

        val remSetCard = UiTheme.cardContainer(this)
        remSetCard.addView(TextView(this).apply {
            text = "Reminder Alarm Diagnostics"
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 18f
            setTextColor(UiTheme.cCharcoal)
        })
        reminderSummaryView = TextView(this).apply {
            typeface = Typeface.MONOSPACE
            textSize = 12f
            setTextColor(UiTheme.cCharcoal)
            background = UiTheme.roundedBox(this@MainActivity, UiTheme.cCanvas, 12)
            setPadding(UiTheme.dp(this@MainActivity, 14), UiTheme.dp(this@MainActivity, 12), UiTheme.dp(this@MainActivity, 14), UiTheme.dp(this@MainActivity, 12))
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = UiTheme.dp(this@MainActivity, 8)
            }
        }
        remSetCard.addView(reminderSummaryView)
        remSetCard.addView(UiTheme.pillButton(this, "Sync Reminders Now ↗", UiTheme.cNavy) {
            ReminderWorkers.enqueueTokenRegistration(this)
            ReminderWorkers.enqueueImmediateSync(this)
            Toast.makeText(this, "Sync queued", Toast.LENGTH_SHORT).show()
        })
        remSetCard.addView(UiTheme.pillButton(this, "Test Alert (5s Sound + Vibe) ↗", UiTheme.cOrange) {
            val triggerAt = System.currentTimeMillis() + 5000L
            ReminderScheduler.scheduleAlarm(
                this,
                99001,
                "Book bus ticket",
                "Scheduled via PersonalOS MCP · Tap Mark Done or Snooze",
                Instant.ofEpochMilli(triggerAt).toString(),
                triggerAt
            )
            Toast.makeText(this, "Alarm scheduled for 5 seconds from now", Toast.LENGTH_SHORT).show()
        })
        settingsView.addView(remSetCard)

        val permCard = UiTheme.cardContainer(this)
        permCard.addView(TextView(this).apply {
            text = "Device Permissions"
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 18f
            setTextColor(UiTheme.cCharcoal)
        })
        permCard.addView(UiTheme.pillButton(this, "1. Grant Notification Access →", UiTheme.cNavy) {
            startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
        })
        permCard.addView(UiTheme.pillButton(this, "2. Unrestricted Battery (Samsung) →", UiTheme.cCharcoal) {
            startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                data = Uri.parse("package:$packageName")
            })
        })
        settingsView.addView(permCard)

        val appsCard = UiTheme.cardContainer(this)
        appsCard.addView(TextView(this).apply {
            text = "Allowed Apps"
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 18f
            setTextColor(UiTheme.cCharcoal)
        })
        val enabled = Config.enabledPackages(this)
        val thumbTint = ColorStateList(arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf()), intArrayOf(UiTheme.cOrange, UiTheme.cMuted))
        val trackTint = ColorStateList(arrayOf(intArrayOf(android.R.attr.state_checked), intArrayOf()), intArrayOf(UiTheme.cPeriwinkle, UiTheme.cStone))
        for ((pkg, label) in Config.KNOWN_PACKAGES) {
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                background = UiTheme.roundedBox(this@MainActivity, UiTheme.cCanvas, 12)
                setPadding(UiTheme.dp(this@MainActivity, 14), UiTheme.dp(this@MainActivity, 12), UiTheme.dp(this@MainActivity, 14), UiTheme.dp(this@MainActivity, 12))
                layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    topMargin = UiTheme.dp(this@MainActivity, 8)
                }
            }
            val textCol = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                    rightMargin = UiTheme.dp(this@MainActivity, 12)
                }
            }
            textCol.addView(TextView(this).apply {
                text = label
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 14f
                setTextColor(UiTheme.cCharcoal)
            })
            textCol.addView(TextView(this).apply {
                text = pkg
                typeface = Typeface.MONOSPACE
                textSize = 10.5f
                setTextColor(UiTheme.cMuted)
            })
            val sw = Switch(this).apply {
                isChecked = pkg in enabled
                thumbTintList = thumbTint
                trackTintList = trackTint
                setOnCheckedChangeListener { _, isChecked -> Config.setPackageEnabled(this@MainActivity, pkg, isChecked) }
            }
            row.addView(textCol)
            row.addView(sw)
            appsCard.addView(row)
        }
        settingsView.addView(appsCard)
        root.addView(settingsView)

        root.addView(TextView(this).apply {
            text = "PersonalOS · Private StreamableHTTP MCP Connector"
            typeface = Typeface.MONOSPACE
            textSize = 11f
            setTextColor(UiTheme.cMuted)
            gravity = Gravity.CENTER
            setPadding(0, UiTheme.dp(this@MainActivity, 24), 0, 0)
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
            root.setPadding(
                UiTheme.dp(this@MainActivity, 18),
                top + UiTheme.dp(this@MainActivity, 14),
                UiTheme.dp(this@MainActivity, 18),
                bottom + UiTheme.dp(this@MainActivity, 28)
            )
            insets
        }

        @Suppress("DEPRECATION")
        run {
            window.statusBarColor = UiTheme.cCanvas
            window.navigationBarColor = UiTheme.cCanvas
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                window.insetsController?.setSystemBarsAppearance(
                    WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS,
                    WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                )
            } else {
                window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
            }
        }

        refreshSettingsLabels()
        bootstrapPushAndReminders()
        loadDashboard()
        handleShareIntent(intent)
    }
}
