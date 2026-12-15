package com.personal.os

import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView

object UiTheme {
    val cCanvas = Color.parseColor("#F8F6F3")
    val cStone = Color.parseColor("#EBE9E4")
    val cCharcoal = Color.parseColor("#2A3132")
    val cDarkCard = Color.parseColor("#252A2C")
    val cNavy = Color.parseColor("#001666")
    val cMuted = Color.parseColor("#5F6566")
    val cOrange = Color.parseColor("#FF5900")
    val cIce = Color.parseColor("#CADCFC")
    val cPeriwinkle = Color.parseColor("#D5E3FC")
    val cBorder = Color.parseColor("#DCD9D2")
    val cGood = Color.parseColor("#0F766E")
    val cWarn = Color.parseColor("#D97706")

    fun dp(ctx: Context, v: Int): Int = (v * ctx.resources.displayMetrics.density).toInt()

    fun roundedBox(ctx: Context, fillColor: Int, radiusDp: Int, strokeColor: Int? = null, strokeDp: Int = 1): GradientDrawable {
        return GradientDrawable().apply {
            setColor(fillColor)
            cornerRadius = dp(ctx, radiusDp).toFloat()
            if (strokeColor != null) setStroke(dp(ctx, strokeDp), strokeColor)
        }
    }

    fun statusPill(ctx: Context): TextView {
        return TextView(ctx).apply {
            typeface = Typeface.MONOSPACE
            textSize = 10.5f
            maxLines = 1
            isSingleLine = true
            gravity = Gravity.CENTER
            ellipsize = TextUtils.TruncateAt.END
            setPadding(dp(ctx, 10), dp(ctx, 8), dp(ctx, 10), dp(ctx, 8))
        }
    }

    fun pillButton(
        ctx: Context,
        label: String,
        bgColor: Int,
        textColor: Int = cCanvas,
        heightDp: Int = 44,
        onClick: () -> Unit
    ): Button {
        return Button(ctx).apply {
            text = label
            isAllCaps = false
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 14f
            setTextColor(textColor)
            background = roundedBox(ctx, bgColor, 99)
            stateListAnimator = null
            setPadding(dp(ctx, 16), dp(ctx, 8), dp(ctx, 16), dp(ctx, 8))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                dp(ctx, heightDp)
            ).apply { topMargin = dp(ctx, 10) }
            setOnClickListener { onClick() }
        }
    }

    fun compactPill(ctx: Context, label: String, bgColor: Int, textColor: Int, onClick: () -> Unit): TextView {
        return TextView(ctx).apply {
            text = label
            typeface = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD)
            textSize = 12f
            isSingleLine = true
            maxLines = 1
            gravity = Gravity.CENTER
            setTextColor(textColor)
            background = roundedBox(ctx, bgColor, 99)
            setPadding(dp(ctx, 13), dp(ctx, 7), dp(ctx, 13), dp(ctx, 7))
            setOnClickListener { onClick() }
        }
    }

    fun cardContainer(ctx: Context, bgColor: Int = cStone, radiusDp: Int = 18): LinearLayout {
        return LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            val stroke = if (bgColor == cDarkCard) null else cBorder
            background = roundedBox(ctx, bgColor, radiusDp, strokeColor = stroke)
            setPadding(dp(ctx, 16), dp(ctx, 16), dp(ctx, 16), dp(ctx, 16))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(ctx, 12) }
        }
    }

    fun itemRow(ctx: Context): LinearLayout {
        return LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            background = roundedBox(ctx, cCanvas, 12, strokeColor = cBorder)
            setPadding(dp(ctx, 13), dp(ctx, 11), dp(ctx, 13), dp(ctx, 11))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(ctx, 8) }
        }
    }

    fun microLabel(ctx: Context, textStr: String): TextView {
        return TextView(ctx).apply {
            text = textStr
            typeface = Typeface.MONOSPACE
            textSize = 10f
            setTextColor(cMuted)
            letterSpacing = 0.14f
            setPadding(dp(ctx, 2), dp(ctx, 8), 0, dp(ctx, 4))
        }
    }

    fun inputField(ctx: Context, hintText: String, defaultVal: String = ""): EditText {
        return EditText(ctx).apply {
            hint = hintText
            if (defaultVal.isNotEmpty()) setText(defaultVal)
            isSingleLine = true
            maxLines = 1
            typeface = Typeface.SANS_SERIF
            textSize = 14f
            setTextColor(cCharcoal)
            setHintTextColor(cMuted)
            background = roundedBox(ctx, cCanvas, 10, strokeColor = cBorder)
            setPadding(dp(ctx, 12), dp(ctx, 10), dp(ctx, 12), dp(ctx, 10))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { topMargin = dp(ctx, 8) }
        }
    }

    fun tagChip(ctx: Context, label: String, bgColor: Int = cCharcoal, fgColor: Int = cCanvas): TextView {
        return TextView(ctx).apply {
            text = label
            typeface = Typeface.MONOSPACE
            textSize = 10.5f
            setTextColor(fgColor)
            background = roundedBox(ctx, bgColor, 99)
            setPadding(dp(ctx, 10), dp(ctx, 4), dp(ctx, 10), dp(ctx, 4))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { rightMargin = dp(ctx, 6); topMargin = dp(ctx, 4) }
        }
    }

    fun progressBar(ctx: Context, percent: Float, fillColor: Int): View {
        val track = LinearLayout(ctx).apply {
            orientation = LinearLayout.HORIZONTAL
            background = roundedBox(ctx, cStone, 99)
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                dp(ctx, 7)
            ).apply { topMargin = dp(ctx, 8) }
        }
        val clamped = percent.coerceIn(0f, 100f)
        if (clamped > 0f) {
            track.addView(View(ctx).apply {
                background = roundedBox(ctx, fillColor, 99)
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, clamped)
            })
        }
        if (clamped < 100f) {
            track.addView(View(ctx).apply {
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.MATCH_PARENT, 100f - clamped)
            })
        }
        return track
    }
}
