package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Transparency page for queue.json: what is pending, why, and what still needs
 * a human fix (旧格式 fail 缺缺陷 / blocked 缺类型，或服务端明确要求补录).
 */
class QueueActivity : Activity(), SyncEngine.Listener {
    private val main = Handler(Looper.getMainLooper())
    private lateinit var content: LinearLayout
    private lateinit var status: TextView
    private lateinit var retry: android.widget.Button
    private lateinit var loginHint: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = Ui.screen(this)
        root.addView(
            Ui.header(this, "待同步 / 待补录", "断网时提交的结果存在本地，联网后自动补传")
        )

        val body = Ui.body(this)
        status = Ui.text(this, "", 13f, Ui.MUTED)
        body.addView(status)
        body.addView(Ui.spacer(this, 10))
        retry = Ui.button(this, "立即重试")
        body.addView(retry)
        loginHint = Ui.text(this, "登录已过期，重新登录后会自动继续补传", 12f, Ui.WARN).apply {
            setPadding(0, Ui.dp(this@QueueActivity, 10), 0, 0)
            visibility = TextView.GONE
            setOnClickListener { goLogin() }
        }
        body.addView(loginHint)
        body.addView(Ui.spacer(this, 16))
        content = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        body.addView(content)
        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        setContentView(root)
        retry.setOnClickListener {
            status.text = "正在重试…"
            SyncEngine.flush(this)
        }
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
            val fix = ResultQueue.fixCount(this)
            status.text = when {
                remaining == 0 -> "已全部同步"
                fix > 0 -> "本地 $remaining 条 · 其中 $fix 条约需补录"
                lastError.isNotEmpty() -> "待同步 $remaining 条 · 最近错误：$lastError"
                else -> "待同步 $remaining 条"
            }
            status.setTextColor(if (remaining == 0) Ui.OK else Ui.WARN)
            loginHint.visibility = if (ResultQueue.all(this).any { it.needsLogin }) TextView.VISIBLE else TextView.GONE
            render()
        }
    }

    override fun onAuthRequired() {
        main.post { loginHint.visibility = TextView.VISIBLE }
    }

    private fun render() {
        val items = ResultQueue.all(this)
        val regressions = RegressionQueue.all(this)
        content.removeAllViews()
        val needsLogin = items.any { it.needsLogin } || regressions.any { it.needsLogin }
        loginHint.visibility = if (needsLogin) TextView.VISIBLE else TextView.GONE
        if (items.isEmpty() && regressions.isEmpty()) {
            content.addView(Ui.text(this, "没有待同步的结果。", 14f, Ui.MUTED))
            return
        }
        for (item in regressions) {
            content.addView(regressionCard(item))
            content.addView(Ui.spacer(this, 10))
        }
        for (item in items) {
            content.addView(itemCard(item))
            content.addView(Ui.spacer(this, 10))
        }
    }

    /** 待补传的回归结论：结论已定，等联网补传，不丢。 */
    private fun regressionCard(item: PendingRegression): LinearLayout {
        val card = Ui.card(this)
        card.addView(
            Ui.text(
                this,
                (if (item.bugNo.isNotEmpty()) "${item.bugNo} " else "") +
                    item.bugTitle.ifEmpty { "（缺陷已删除）" },
                15f, Ui.TEXT, true
            )
        )
        card.addView(Ui.spacer(this, 6))
        card.addView(
            Ui.text(
                this,
                "回归结论：${if (item.result == "pass") "回归通过" else "回归不通过"} · 排队于 ${time(item.queuedAt)}",
                12f, if (item.result == "pass") Ui.OK else Ui.FAIL
            )
        )
        if (item.comment.isNotEmpty()) {
            card.addView(Ui.text(this, "原因：${item.comment}", 12f, Ui.MUTED))
        }
        if (item.needsLogin) {
            card.addView(Ui.spacer(this, 6))
            card.addView(Ui.text(this, "登录已过期，重新登录后自动补传", 12f, Ui.WARN))
        } else if (item.attempts > 0) {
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
        val actions = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, Ui.dp(this@QueueActivity, 10), 0, 0)
        }
        if (item.needsLogin) {
            actions.addView(
                Ui.button(this, "去登录", 0xFFECEFF3.toInt(), Ui.ACCENT).apply {
                    setOnClickListener { goLogin() }
                },
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                    .apply { rightMargin = Ui.dp(this@QueueActivity, 8) }
            )
        }
        actions.addView(
            Ui.text(this, "放弃这条", 12f, Ui.MUTED).apply {
                setPadding(Ui.dp(this@QueueActivity, 4), Ui.dp(this@QueueActivity, 10), 0, 0)
                setOnClickListener {
                    AlertDialog.Builder(this@QueueActivity)
                        .setTitle("放弃这条本地回归结论？")
                        .setMessage("删除后服务端不会收到这次回归结论，且无法恢复。")
                        .setNegativeButton("保留", null)
                        .setPositiveButton("放弃") { _, _ ->
                            RegressionQueue.remove(this@QueueActivity, item.key)
                            render()
                        }
                        .show()
                }
            }
        )
        card.addView(actions)
        return card
    }

    private fun itemCard(item: PendingResult): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, item.caseTitle.ifEmpty { "（用例已删除）" }, 15f, Ui.TEXT, true))
        card.addView(Ui.spacer(this, 6))

        val meta = ArrayList<String>()
        meta.add(Runs.statusLabel(item.status))
        meta.add("排队于 ${time(item.queuedAt)}")
        if (item.blockType.isNotEmpty()) meta.add(Deficiencies.blockTypeLabel(item.blockType))
        if (item.bugs.isNotEmpty()) meta.add("${item.bugs.size} 条缺陷")
        card.addView(Ui.text(this, meta.joinToString(" · "), 12f, Ui.MUTED))
        card.addView(Ui.text(this, "run ${item.runId}", 11f, Ui.MUTED))

        val fixHint = when {
            item.fixReason == PendingResult.CODE_BUG_REQUIRED ||
                item.fixReason == PendingResult.CODE_BUG_INVALID ->
                "这条记录缺少缺陷，补齐后才能补传"
            item.fixReason.contains("probability", ignoreCase = true) ->
                "服务端判定出现概率不合法，改一下这条缺陷再补传"
            item.fixReason.contains("environment", ignoreCase = true) ->
                "服务端判定测试环境不合法，改一下这条缺陷再补传"
            item.fixReason == PendingResult.CODE_BLOCK_TYPE_INVALID -> "这条记录缺少阻塞类型，补选后才能补传"
            item.fixReason == PendingResult.CODE_BLOCK_NOTE_REQUIRED ||
                item.fixReason == PendingResult.CODE_BLOCK_NOTE_INVALID ->
                "这条记录缺少阻塞描述或描述不合法，补写后才能补传"
            else -> ""
        }
        if (item.needsLogin) {
            card.addView(Ui.spacer(this, 6))
            card.addView(Ui.text(this, "登录已过期，重新登录后自动补传", 12f, Ui.WARN))
        }
        if (fixHint.isNotEmpty()) {
            card.addView(Ui.spacer(this, 6))
            card.addView(Ui.text(this, fixHint, 12f, Ui.WARN))
        } else if (!item.needsFix && item.attempts > 0) {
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

        val actions = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, Ui.dp(this@QueueActivity, 10), 0, 0)
        }
        fun addAction(label: String, color: Int, action: () -> Unit) {
            actions.addView(
                Ui.button(this@QueueActivity, label, 0xFFECEFF3.toInt(), color).apply {
                    setOnClickListener { action() }
                },
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                    .apply { rightMargin = Ui.dp(this@QueueActivity, 8) }
            )
        }
        when {
            item.fixReason == PendingResult.CODE_BUG_REQUIRED ||
                item.fixReason == PendingResult.CODE_BUG_INVALID ||
                item.fixReason.contains("probability", ignoreCase = true) ||
                item.fixReason.contains("environment", ignoreCase = true) ->
                addAction("补录缺陷", Ui.FAIL) { fixBug(item) }
            item.fixReason == PendingResult.CODE_BLOCK_TYPE_INVALID ||
                item.fixReason == PendingResult.CODE_BLOCK_NOTE_REQUIRED ||
                item.fixReason == PendingResult.CODE_BLOCK_NOTE_INVALID ->
                addAction("补选阻塞类型", Ui.WARN) { fixBlock(item) }
            else -> if (item.needsLogin) addAction("去登录", Ui.ACCENT) { goLogin() }
        }
        if (item.fixReason.isNotEmpty() || item.needsLogin || item.attempts > 0) {
            actions.addView(
                Ui.text(this, "放弃这条", 12f, Ui.MUTED).apply {
                    setPadding(Ui.dp(this@QueueActivity, 4), Ui.dp(this@QueueActivity, 10), 0, 0)
                    setOnClickListener { confirmDiscard(item) }
                }
            )
        }
        if (actions.childCount > 0) card.addView(actions)
        return card
    }

    private fun fixBug(item: PendingResult) {
        Deficiencies.showBugEditor(
            this,
            item.bugs.firstOrNull(),
            defaultTitle = item.caseTitle + " 失败"
        ) { bug ->
            val list = if (item.bugs.isEmpty()) listOf(bug) else listOf(bug) + item.bugs.drop(1)
            ResultQueue.update(
                this,
                item.copy(bugs = list, fixReason = "", lastError = "")
            )
            render()
            SyncEngine.flush(this)
        }
    }

    private fun fixBlock(item: PendingResult) {
        Deficiencies.showBlockPicker(this, item.blockType, item.note) { type, note ->
            ResultQueue.update(
                this,
                item.copy(blockType = type, note = note, fixReason = "", lastError = "")
            )
            render()
            SyncEngine.flush(this)
        }
    }

    private fun confirmDiscard(item: PendingResult) {
        AlertDialog.Builder(this)
            .setTitle("放弃这条本地结果？")
            .setMessage("删除后服务端不会收到这次「${Runs.statusLabel(item.status)}」，且无法恢复。")
            .setNegativeButton("保留", null)
            .setPositiveButton("放弃") { _, _ ->
                ResultQueue.remove(this, item.runId)
                render()
            }
            .show()
    }

    private fun goLogin() {
        Config.clearSession(this)
        startActivity(
            Intent(this, LoginActivity::class.java)
                .putExtra(LoginActivity.EXTRA_MESSAGE, Api.sessionExpiredMessage())
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK)
        )
        finish()
    }

    private fun time(epochMs: Long): String =
        SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date(epochMs))
}
