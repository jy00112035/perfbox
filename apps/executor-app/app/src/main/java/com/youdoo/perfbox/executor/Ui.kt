package com.youdoo.perfbox.executor

import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView

/** Small programmatic-UI kit (no AndroidX, no XML layouts). */
object Ui {
    val BG = 0xFFF5F6F8.toInt()
    val CARD = Color.WHITE
    val TEXT = 0xFF202124.toInt()
    val MUTED = 0xFF6B7280.toInt()
    val LINE = 0xFFE3E6EA.toInt()
    val ACCENT = 0xFF2F6FED.toInt()
    val OK = 0xFF2E7D32.toInt()
    val FAIL = 0xFFC62828.toInt()
    val SKIP = 0xFF616161.toInt()
    val WARN = 0xFFB26A00.toInt()

    fun dp(ctx: Context, value: Int): Int =
        (value * ctx.resources.displayMetrics.density).toInt()

    fun rounded(color: Int, radius: Int, stroke: Int? = null): GradientDrawable {
        val d = GradientDrawable()
        d.shape = GradientDrawable.RECTANGLE
        d.setColor(color)
        d.cornerRadius = radius.toFloat()
        if (stroke != null) d.setStroke(1, stroke)
        return d
    }

    fun text(
        ctx: Context,
        value: String,
        size: Float = 14f,
        color: Int = TEXT,
        bold: Boolean = false
    ): TextView = TextView(ctx).apply {
        text = value
        textSize = size
        setTextColor(color)
        if (bold) setTypeface(typeface, Typeface.BOLD)
        setLineSpacing(dp(ctx, 2).toFloat(), 1f)
    }

    fun card(ctx: Context): LinearLayout = LinearLayout(ctx).apply {
        orientation = LinearLayout.VERTICAL
        background = rounded(CARD, dp(ctx, 10), LINE)
        setPadding(dp(ctx, 14), dp(ctx, 12), dp(ctx, 14), dp(ctx, 12))
    }

    fun button(ctx: Context, label: String, bg: Int = ACCENT, fg: Int = Color.WHITE): Button =
        Button(ctx).apply {
            text = label
            textSize = 15f
            isAllCaps = false
            setTextColor(fg)
            background = rounded(bg, dp(ctx, 8))
            minHeight = 0
            minimumHeight = 0
            setPadding(dp(ctx, 16), dp(ctx, 10), dp(ctx, 16), dp(ctx, 10))
        }

    fun editText(ctx: Context, hint: String, value: String = ""): EditText =
        EditText(ctx).apply {
            this.hint = hint
            setText(value)
            textSize = 15f
            setSingleLine(true)
            background = rounded(Color.WHITE, dp(ctx, 8), LINE)
            setPadding(dp(ctx, 12), dp(ctx, 10), dp(ctx, 12), dp(ctx, 10))
        }

    fun spacer(ctx: Context, height: Int = 12): View = View(ctx).apply {
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, dp(ctx, height)
        )
    }

    fun tag(ctx: Context, label: String, color: Int): TextView = TextView(ctx).apply {
        text = label
        textSize = 11f
        setTextColor(color)
        background = rounded(0x14 shl 24 or (color and 0x00FFFFFF), dp(ctx, 4))
        setPadding(dp(ctx, 6), dp(ctx, 2), dp(ctx, 6), dp(ctx, 2))
        gravity = Gravity.CENTER
    }

    /** Fixed header bar shared by every screen. */
    fun header(ctx: Context, title: String, subtitle: String = ""): LinearLayout =
        LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.WHITE)
            setPadding(dp(ctx, 18), dp(ctx, 14), dp(ctx, 18), dp(ctx, 12))
            addView(text(ctx, title, 19f, TEXT, true))
            if (subtitle.isNotEmpty()) {
                addView(text(ctx, subtitle, 12f, MUTED))
            }
            addView(View(ctx).apply {
                setBackgroundColor(LINE)
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, dp(ctx, 1)
                )
            })
        }

    fun screen(ctx: Context): LinearLayout = LinearLayout(ctx).apply {
        orientation = LinearLayout.VERTICAL
        setBackgroundColor(BG)
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.MATCH_PARENT
        )
    }

    fun body(ctx: Context): LinearLayout = LinearLayout(ctx).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(ctx, 14), dp(ctx, 14), dp(ctx, 14), dp(ctx, 24))
    }

    /** 首次引导的分步说明：第 N 步 / 共 M 步 + 一句话讲清这一步在干什么。 */
    fun stepBanner(ctx: Context, step: Int, total: Int, hint: String): LinearLayout =
        LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            background = rounded(0x142F6FED, dp(ctx, 8), 0x332F6FED)
            setPadding(dp(ctx, 12), dp(ctx, 8), dp(ctx, 12), dp(ctx, 8))
            addView(text(ctx, "第 $step 步 / 共 $total 步", 11f, ACCENT, true))
            addView(text(ctx, hint, 13f, TEXT))
        }

    /** 当场可见的连通状态：null = 检查中（灰），true = 已连接（绿），false = 连不上（红）。 */
    fun connRow(ctx: Context, ok: Boolean?, value: String): LinearLayout =
        LinearLayout(ctx).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(ctx, 6), 0, dp(ctx, 2))
            val color = when (ok) {
                true -> OK
                false -> FAIL
                else -> MUTED
            }
            addView(View(ctx).apply {
                background = rounded(color, dp(ctx, 4))
                layoutParams = LinearLayout.LayoutParams(dp(ctx, 8), dp(ctx, 8))
            })
            addView(text(ctx, value, 12f, color).apply {
                setPadding(dp(ctx, 6), 0, 0, 0)
            })
        }
}
