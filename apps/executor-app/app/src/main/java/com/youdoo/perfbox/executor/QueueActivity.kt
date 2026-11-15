package com.youdoo.perfbox.executor

import android.app.Activity
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** Transparency page for queue.json: what is pending and why. */
class QueueActivity : Activity(), SyncEngine.Listener {
    private val main = Handler(Looper.getMainLooper())
    private lateinit var content: LinearLayout
    private lateinit var status: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = Ui.screen(this)
        root.addView(
            Ui.header(this, "待同步结果", "断网时提交的结果存在本地，联网后自动补传")
        )

        val body = Ui.body(this)
        status = Ui.text(this, "", 13f, Ui.MUTED)
        body.addView(status)
        body.addView(Ui.spacer(this, 10))
        body.addView(
            Ui.button(this, "立即重试").apply {
                setOnClickListener {
                    status.text = "正在重试…"
                    SyncEngine.flush(this@QueueActivity)
                }
            }
        )
        body.addView(Ui.spacer(this, 16))
        content = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        body.addView(content)
        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        setContentView(root)
        render()
    }

    override fun onResume() {
        super.onResume()
        SyncEngine.listener = this
        render()
        SyncEngine.flush(this)
    }

    override fun onPause() {
        if (SyncEngine.listener === this) SyncEngine.listener = null
        super.onPause()
    }

    override fun onQueueChanged(remaining: Int, delivered: Int, lastError: String) {
        main.post {
            status.text = when {
                remaining == 0 -> "已全部同步"
                lastError.isNotEmpty() -> "待同步 $remaining 条 · 最近错误：$lastError"
                else -> "待同步 $remaining 条"
            }
            status.setTextColor(if (remaining == 0) Ui.OK else Ui.WARN)
            render()
        }
    }

    private fun render() {
        val items = ResultQueue.all(this)
        content.removeAllViews()
        if (items.isEmpty()) {
            content.addView(Ui.text(this, "没有待同步的结果。", 14f, Ui.MUTED))
            return
        }
        for (item in items) {
            val card = Ui.card(this)
            card.addView(Ui.text(this, item.caseTitle.ifEmpty { "（用例已删除）" }, 15f, Ui.TEXT, true))
            card.addView(Ui.spacer(this, 6))
            card.addView(
                Ui.text(
                    this,
                    "${item.status} · 排队于 ${time(item.queuedAt)}",
                    12f, Ui.MUTED
                )
            )
            card.addView(Ui.text(this, "run ${item.runId}", 11f, Ui.MUTED))
            if (item.attempts > 0) {
                card.addView(Ui.spacer(this, 4))
                card.addView(
                    Ui.text(
                        this,
                        "已重试 ${item.attempts} 次" +
                            if (item.lastError.isNotEmpty()) "：${item.lastError}" else "",
                        12f, Ui.FAIL
                    )
                )
            }
            content.addView(card)
            content.addView(Ui.spacer(this, 10))
        }
    }

    private fun time(epochMs: Long): String =
        SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date(epochMs))
}
