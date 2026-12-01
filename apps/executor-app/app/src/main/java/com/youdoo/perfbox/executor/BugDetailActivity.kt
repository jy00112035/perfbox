package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.MediaController
import android.widget.ScrollView
import android.widget.Toast
import android.widget.VideoView
import org.json.JSONArray
import org.json.JSONObject

/**
 * 我提的 bug 详情：缺陷正文 + 来源执行 + 当前回归状态。
 * 回归是待办，不在这里提交；分配给我且待做/进行中时给「去回归」入口。
 */
class BugDetailActivity : Activity() {
    private lateinit var body: LinearLayout
    private var bugId = 0
    private var row = JSONObject()
    private var detail: JSONObject? = null
    private var regression: JSONObject? = null
    private var regressionError = ""
    private var assignmentId = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        bugId = intent.getIntExtra("bug_id", 0)
        runCatching { JSONObject(intent.getStringExtra("bug") ?: "{}") }.getOrNull()?.let { row = it }

        val root = Ui.screen(this)
        root.addView(Ui.header(this, "缺陷详情", "回归结论由分配到的回归人在「任务」里提交"))
        body = Ui.body(this)
        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        setContentView(root)
        render()
        loadAll()
    }

    override fun onResume() {
        super.onResume()
        // 从回归页回来时回归状态可能已变，重新拉一次。
        if (detail != null) loadRegression()
    }

    private fun loadAll() {
        if (bugId <= 0) return
        Thread {
            val detailResult = runCatching { Api.bugDetail(this, bugId) }
            val regressionResult = runCatching { Api.bugRegression(this, bugId) }
            runOnUiThread {
                detail = detailResult.getOrNull()
                regression = regressionResult.getOrNull()
                if (regression == null) {
                    regressionError = Api.friendly(regressionResult.exceptionOrNull() as? Exception ?: Exception())
                }
                render()
            }
        }.start()
    }

    private fun loadRegression() {
        Thread {
            runCatching { Api.bugRegression(this, bugId) }.onSuccess {
                runOnUiThread {
                    regression = it
                    regressionError = ""
                    render()
                }
            }
        }.start()
    }

    private fun bug(): JSONObject = detail?.optJSONObject("bug") ?: row

    private fun render() {
        body.removeAllViews()
        val bug = bug()
        body.addView(summaryCard(bug))
        body.addView(Ui.spacer(this, 10))
        body.addView(contentCard(bug))
        body.addView(Ui.spacer(this, 10))
        body.addView(regressionCard())
        val events = detail?.optJSONArray("events") ?: JSONArray()
        if (events.length() > 0) {
            body.addView(Ui.spacer(this, 10))
            body.addView(eventsCard(events))
        }
        body.addView(Ui.spacer(this, 12))
    }

    private fun summaryCard(bug: JSONObject): LinearLayout {
        val card = Ui.card(this)
        val state = Regression.bugState(bug)
        val top = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        top.addView(Ui.tag(this, Regression.bugStateLabel(state), Regression.bugStateColor(state)))
        val regState = regressionState()
        top.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 6), 1))
        top.addView(Ui.tag(this, Regression.stateLabel(regState), Regression.stateColor(regState)))
        card.addView(top)

        card.addView(Ui.spacer(this, 8))
        card.addView(
            Ui.text(
                this,
                listOf(Regression.bugNo(bug), Regression.bugTitle(bug))
                    .filter { it.isNotEmpty() }.joinToString(" ").ifEmpty { "（缺陷信息缺失）" },
                17f, Ui.TEXT, true
            )
        )
        val severity = bug.optString("severity")
        val probability = bug.optString("probability")
        val meta = listOf(
            if (severity.isEmpty()) "" else "严重度 ${Deficiencies.severityLabel(severity)}",
            if (probability.isEmpty()) "" else "出现概率 ${Deficiencies.probabilityLabel(probability)}"
        ).filter { it.isNotEmpty() }
        if (meta.isNotEmpty()) card.addView(Ui.text(this, meta.joinToString(" · "), 12f, Ui.MUTED))

        val detailOfProbability = bug.optString("probability_detail")
        if (detailOfProbability.isNotEmpty()) {
            card.addView(Ui.text(this, "具体次数：$detailOfProbability", 12f, Ui.MUTED))
        }
        val environment = bug.optString("environment")
        if (environment.isNotEmpty()) {
            card.addView(Ui.text(this, "测试环境：$environment", 12f, Ui.MUTED))
        }
        val caseNo = bug.optString("case_no_snapshot")
        val caseTitle = bug.optString("case_title_snapshot")
        val version = bug.optString("version_name")
        val caseText = listOf(caseNo, caseTitle).filter { it.isNotEmpty() }.joinToString(" ")
        val sourceText = when {
            caseText.isNotEmpty() && version.isNotEmpty() -> "来源用例：$caseText（$version）"
            caseText.isNotEmpty() -> "来源用例：$caseText"
            version.isNotEmpty() -> "来源用例：版本 $version"
            else -> ""
        }
        if (sourceText.isNotEmpty()) card.addView(Ui.text(this, sourceText, 12f, Ui.MUTED))
        val created = bug.optDouble("created_at", 0.0)
        if (created > 0) card.addView(Ui.text(this, "提交于 ${Runs.dateTime(created)}", 12f, Ui.MUTED))
        val reporter = bug.optString("reporter_name")
        if (reporter.isNotEmpty()) card.addView(Ui.text(this, "提交人：$reporter", 12f, Ui.MUTED))
        return card
    }

    private fun contentCard(bug: JSONObject): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "问题描述", 13f, Ui.MUTED, true))
        val description = bug.optString("description")
        card.addView(
            Ui.text(
                this,
                description.ifEmpty { "（未填写）" },
                14f, if (description.isEmpty()) Ui.MUTED else Ui.TEXT
            )
        )
        val detailJson = detail
        if (detailJson == null) {
            card.addView(Ui.spacer(this, 8))
            card.addView(Ui.text(this, "详细信息加载中…", 11f, Ui.MUTED))
        }
        val run = detailJson?.optJSONObject("run")
        if (run != null) {
            card.addView(Ui.spacer(this, 10))
            card.addView(Ui.text(this, "来源执行", 13f, Ui.MUTED, true))
            val status = run.optString("status")
            val lines = ArrayList<String>()
            lines.add(
                Runs.statusLabel(status) +
                    " · " + run.optString("person_name") +
                    " · " + Runs.dateTime(run.optDouble("ended_at", 0.0))
            )
            val runVersion = run.optString("version_name")
            if (runVersion.isNotEmpty()) lines.add("版本：$runVersion")
            val note = run.optString("note")
            if (note.isNotEmpty()) lines.add("备注：$note")
            for (line in lines) card.addView(Ui.text(this, line, 12f, Ui.MUTED))
            val video = run.optString("video")
            if (video.isNotEmpty()) {
                card.addView(Ui.text(this, "播放当时的录像", 12f, Ui.ACCENT, true).apply {
                    setPadding(0, Ui.dp(this@BugDetailActivity, 6), 0, 0)
                    setOnClickListener { play(video) }
                })
            }
        }
        return card
    }

    private fun regressionState(): String {
        val current = Regression.currentOf(regression ?: JSONObject())
        current ?: return row.optJSONObject("regression")?.optString("state").orEmpty().ifEmpty { "none" }
        return Regression.stateOf(current, "todo")
    }

    private fun regressionCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "回归", 13f, Ui.MUTED, true))
        val current = regression?.let { Regression.currentOf(it) }
        if (current == null && regression != null) {
            card.addView(Ui.text(this, "这个缺陷还没有分配回归任务。", 13f, Ui.MUTED))
            if (regressionError.isNotEmpty()) {
                card.addView(Ui.text(this, "回归状态加载失败：$regressionError", 11f, Ui.WARN))
            }
            return card
        }
        if (current == null) {
            card.addView(
                Ui.text(
                    this,
                    if (regressionError.isNotEmpty()) "回归状态加载失败：$regressionError" else "正在加载回归状态…",
                    13f, if (regressionError.isNotEmpty()) Ui.WARN else Ui.MUTED
                )
            )
            return card
        }
        val state = Regression.stateOf(current, "todo")
        val person = current.optString("person_name")
        val due = current.optDouble("due_at", 0.0)
        card.addView(
            Ui.text(
                this,
                listOf(
                    Regression.stateLabel(state),
                    if (person.isNotEmpty()) "回归人：$person" else "",
                    if (due > 0) "截止 ${Runs.dateTime(due)}" else ""
                ).filter { it.isNotEmpty() }.joinToString(" · "),
                13f, Regression.stateColor(state), true
            )
        )
        assignmentId = Regression.assignmentIdOf(current)
        val mine = Regression.assignedToMe(current, Config.personId(this))
        if (mine && (state == "todo" || state == "doing") && assignmentId > 0) {
            card.addView(Ui.spacer(this, 8))
            card.addView(Ui.button(this, "去回归", Ui.FAIL).apply {
                setOnClickListener {
                    startActivity(
                        Intent(this@BugDetailActivity, RegressionActivity::class.java)
                            .putExtra("bug_id", bugId)
                            .putExtra("assignment_id", assignmentId)
                            .putExtra("bug", bug().toString())
                    )
                }
            })
        }
        val history = regression?.let { Regression.historyOf(it) } ?: JSONArray()
        if (history.length() > 0) {
            card.addView(Ui.spacer(this, 10))
            card.addView(Ui.text(this, "回归历史", 12f, Ui.MUTED, true))
            for (i in 0 until history.length()) {
                val item = history.optJSONObject(i) ?: continue
                // 回归历史是 bug_events：结论看 to_state（closed=通过，fixing=不通过）。
                // 兼容可能出现的 result 字段，取不到时如实显示状态迁移。
                val toState = item.optString("to_state")
                val result = when {
                    item.optString("result").isNotEmpty() -> item.optString("result")
                    toState == "closed" -> "pass"
                    toState == "fixing" -> "fail"
                    else -> ""
                }
                val ended = item.optDouble("ended_at", item.optDouble("created_at", 0.0))
                val time = if (ended > 0) Runs.dateTime(ended) else ""
                val actor = item.optString("actor_name").ifEmpty { item.optString("person_name") }
                val conclusion = when {
                    result == "pass" -> "通过"
                    result == "fail" -> "不通过"
                    toState.isNotEmpty() -> "${Regression.bugStateLabel(item.optString("from_state"))} → " +
                        Regression.bugStateLabel(toState)
                    else -> "待回归"
                }
                val text = listOf(conclusion, time, actor)
                    .filter { it.isNotEmpty() }.joinToString(" · ")
                card.addView(
                    Ui.text(
                        this, text, 12f,
                        when (result) {
                            "fail" -> Ui.FAIL
                            "pass" -> Ui.OK
                            else -> Ui.MUTED
                        }
                    )
                )
                val comment = item.optString("comment")
                if (comment.isNotEmpty()) {
                    card.addView(Ui.text(this, "原因：$comment", 11f, Ui.MUTED))
                }
            }
        }
        return card
    }

    private fun eventsCard(events: JSONArray): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "状态时间线", 13f, Ui.MUTED, true))
        for (i in 0 until events.length()) {
            val e = events.optJSONObject(i) ?: continue
            val from = e.optString("from_state")
            val to = e.optString("to_state")
            val time = e.optDouble("created_at", 0.0)
            val line = listOf(
                Runs.dateTime(time),
                if (from.isEmpty()) Regression.bugStateLabel(to)
                else "${Regression.bugStateLabel(from)} → ${Regression.bugStateLabel(to)}"
            ).joinToString(" · ")
            card.addView(Ui.text(this, line, 12f, Ui.TEXT))
            val comment = e.optString("comment")
            if (comment.isNotEmpty()) card.addView(Ui.text(this, comment, 11f, Ui.MUTED))
        }
        return card
    }

    private fun play(path: String) {
        val url = Api.videoUrl(this, path)
        val vv = VideoView(this)
        val dialog = AlertDialog.Builder(this)
            .setTitle("视频回放")
            .setView(vv)
            .setPositiveButton("关闭", null)
            .create()
        dialog.setOnDismissListener { vv.stopPlayback() }
        vv.setOnErrorListener { _, _, _ ->
            Toast.makeText(this, "视频打不开：可能还在上传，稍后再试", Toast.LENGTH_SHORT).show()
            dialog.dismiss()
            true
        }
        dialog.show()
        vv.setMediaController(MediaController(this).apply { setAnchorView(vv) })
        vv.setVideoURI(Uri.parse(url))
        vv.start()
    }
}
