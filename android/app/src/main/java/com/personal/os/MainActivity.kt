package com.personal.os

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ComponentName
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.graphics.Typeface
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
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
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
            btn.background = UiTheme.roundedBox(this, if (selected) UiTheme.cCharcoal else UiTheme.cStone, 8)
            btn.setTextColor(if (selected) UiTheme.cCanvas else UiTheme.cCharcoal)
        }
        renderDashboardCards()
    }

    private fun refreshSettingsLabels() {
        val notifOk = isNotificationAccessEnabled()
        val battOk = isIgnoringBatteryOptimizations()

        notifPill.text = if (notifOk) "● Listener: ON" else "● Listener: OFF"
        notifPill.setTextColor(if (notifOk) UiTheme.cGood else UiTheme.cOrange)
        notifPill.background = UiTheme.roundedBox(this, UiTheme.cPeriwinkle, 99)

        battPill.text = if (battOk) "● Battery: UNRESTRICTED" else "● Battery: OPTIMIZED"
        battPill.setTextColor(if (battOk) UiTheme.cNavy else UiTheme.cOrange)
        battPill.background = UiTheme.roundedBox(this, UiTheme.cPeriwinkle, 99)

        val fcmReady = Config.fcmToken(this).isNotBlank()
        val alertsOk = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
        } else true
        fcmPill.text = if (fcmReady && alertsOk) "● Push + Alerts: READY" else if (!alertsOk) "● Alerts: ALLOW" else "● Push: SYNCING"
        fcmPill.setTextColor(if (fcmReady && alertsOk) UiTheme.cGood else UiTheme.cOrange)
        fcmPill.background = UiTheme.roundedBox(this, UiTheme.cPeriwinkle, 99)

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
                        val budgets = json.getJSONObject("budget_status").getJSONArray("budgets")
                        val txs = json.getJSONArray("transactions")
                        val rems = json.getJSONArray("reminders")
                        val notes = json.getJSONArray("notes")
                        val habits = json.getJSONArray("habits")

                        syncBanner.text = "Synced · ${budgets.length()} budget(s), ${txs.length()} tx, ${rems.length()} reminder(s), ${notes.length()} note(s), ${habits.length()} habit(s)"
                        syncBanner.background = UiTheme.roundedBox(this@MainActivity, UiTheme.cPeriwinkle, 12)
                        syncBanner.setTextColor(UiTheme.cNavy)
                        renderStatPills(budgets.length(), txs.length(), rems.length(), notes.length(), habits.length())
                        renderDashboardCards()
                    } else {
                        syncBanner.text = "Sync failed (HTTP $code). Check Settings → Token."
                        syncBanner.setTextColor(UiTheme.cOrange)
                    }
                }
            }
        })
    }

    private fun renderStatPills(b: Int, t: Int, r: Int, n: Int, h: Int) {
        statStrip.removeAllViews()
        val items = listOf(
            "Budgets: $b" to "expenses",
            "Tx: $t" to "expenses",
            "Reminders: $r" to "reminders",
            "Notes: $n" to "notes",
            "Habits: $h" to "habits"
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

        val budgets = data.getJSONObject("budget_status").getJSONArray("budgets")
        val txs = data.getJSONArray("transactions")
        val rems = data.getJSONArray("reminders")
        val notes = data.getJSONArray("notes")
        val habits = data.getJSONArray("habits")

        if (activeTab == "overview" || activeTab == "expenses") {
            dashboardCardsBox.addView(buildBudgetsCard(budgets, full = activeTab == "expenses"))
            dashboardCardsBox.addView(buildTransactionsCard(txs, limit = if (activeTab == "overview") 5 else 25))
        }
        if (activeTab == "overview" || activeTab == "reminders") {
            dashboardCardsBox.addView(buildRemindersCard(rems))
        }
        if (activeTab == "overview" || activeTab == "notes") {
            dashboardCardsBox.addView(buildNotesCard(notes, limit = if (activeTab == "overview") 4 else 25))
        }
        if (activeTab == "overview" || activeTab == "habits") {
            dashboardCardsBox.addView(buildHabitsCard(habits))
        }
        if (activeTab == "overview") {
            val dark = UiTheme.cardContainer(this, UiTheme.cDarkCard, 20)
            dark.addView(TextView(this).apply {
                text = "Connected to Gemini"
                typeface = Typeface.create(Typeface.SERIF, Typeface.ITALIC)
                textSize = 24f
                setTextColor(UiTheme.cIce)
            })
            dark.addView(TextView(this).apply {
                text = "SMS notifications, scheduled reminders, and MCP tools stay in sync with your PostgreSQL gateway."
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

    private fun buildSectionHeader(card: LinearLayout, title: String, subtitle: String, actionLabel: String, onAction: () -> Unit) {
        val top = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val left = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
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
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        wordmarkBox.addView(TextView(this).apply {
            text = "Personal"
            typeface = Typeface.SERIF
            textSize = 18f
            setTextColor(UiTheme.cOrange)
        })
        wordmarkBox.addView(TextView(this).apply {
            text = "   OS"
            typeface = Typeface.create(Typeface.SERIF, Typeface.ITALIC)
            textSize = 18f
            setTextColor(UiTheme.cOrange)
            setPadding(0, -UiTheme.dp(this@MainActivity, 5), 0, 0)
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
            text = "Money, memory, and daily momentum."
            typeface = Typeface.create(Typeface.SERIF, Typeface.ITALIC)
            textSize = 26f
            setTextColor(UiTheme.cNavy)
            setPadding(0, UiTheme.dp(this@MainActivity, 14), 0, UiTheme.dp(this@MainActivity, 8))
        })

        // Horizontal Section Tabs (mirrors Web UI)
        val tabScroll = HorizontalScrollView(this).apply { isHorizontalScrollBarEnabled = false }
        val tabRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        val tabs = listOf(
            "overview" to "Overview",
            "expenses" to "Expenses & Budgets",
            "reminders" to "Reminders",
            "notes" to "Second Brain",
            "habits" to "Habits"
        )
        for ((key, label) in tabs) {
            val isSel = key == "overview"
            val btn = TextView(this).apply {
                text = label
                typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
                textSize = 13f
                setTextColor(if (isSel) UiTheme.cCanvas else UiTheme.cCharcoal)
                background = UiTheme.roundedBox(this@MainActivity, if (isSel) UiTheme.cCharcoal else UiTheme.cStone, 8)
                setPadding(UiTheme.dp(this@MainActivity, 12), UiTheme.dp(this@MainActivity, 8), UiTheme.dp(this@MainActivity, 12), UiTheme.dp(this@MainActivity, 8))
                layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                    rightMargin = UiTheme.dp(this@MainActivity, 8)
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
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                rightMargin = UiTheme.dp(this@MainActivity, 8)
            }
        }
        battPill = UiTheme.statusPill(this)
        pillsRow.addView(notifPill)
        pillsRow.addView(battPill)
        settingsView.addView(pillsRow)

        val pillsRow2 = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
                topMargin = UiTheme.dp(this@MainActivity, 8)
            }
        }
        fcmPill = UiTheme.statusPill(this)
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
            Config.save(this@MainActivity, urlInput.text.toString(), tokenInput.text.toString())
            ReminderWorkers.enqueueTokenRegistration(this@MainActivity)
            Toast.makeText(this@MainActivity, "Connection saved", Toast.LENGTH_SHORT).show()
        })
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
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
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
    }
}
