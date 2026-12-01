package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.text.InputFilter
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.MediaController
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import android.widget.VideoView
import org.json.JSONObject

/**
 * 回归执行页（契约 docs/bug-regression-design.md §2.4）。
 *
 * - 展示原缺陷内容（描述 / 概率 / 环境 / 来源执行），不修改缺陷本身；
 * - 可选取「新建回归执行记录」复用走查、录像与性能采集（是否建 run 由服务端契约决定，
 *   建失败不拦结论提交）；
 * - 结论只有「回归通过 / 回归不通过」；不通过必须填原因，表单内红字提示、按钮不置灰；
 * - 提交走 POST /api/test/bugs/<id>/regression/result；离线进独立队列，联网补传不丢。
 */
class RegressionActivity : Activity() {
    private companion object {
        const val MAX_COMMENT = 500
        const val REQ_RUN = 1001
    }

    private lateinit var body: LinearLayout
    private lateinit var detailHost: LinearLayout
    private lateinit var collectionHost: LinearLayout
    private lateinit var resultHost: LinearLayout
    private lateinit var reasonInput: EditText
    private lateinit var errorText: TextView
    private lateinit var passButton: Button
    private lateinit var failButton: Button

    private var bugId = 0
    private var assignmentId = 0
    private var bug = JSONObject()
    private var caseJson = JSONObject()
    private var detail: JSONObject? = null
    private var runId = ""
    private var runStartedAt = 0.0
    private var runCase = JSONObject()
    private var submitting = false
    private var startingRun = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        bugId = intent.getIntExtra("bug_id", 0)
        assignmentId = intent.getIntExtra("assignment_id", 0)
        runCatching { JSONObject(intent.getStringExtra("bug") ?: "{}") }.getOrNull()?.let { bug = it }
        runCatching { JSONObject(intent.getStringExtra("case") ?: "{}") }.getOrNull()?.let { caseJson = it }

        val root = Ui.screen(this)
        root.addView(
            Ui.header(this, "回归验证", "回归单独统计，不计入执行数与通过率；结论只改缺陷状态")
        )
        body = Ui.body(this)
        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        setContentView(root)

        detailHost = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        collectionHost = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        resultHost = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        body.addView(detailHost)
        body.addView(Ui.spacer(this, 10))
        body.addView(collectionHost)
        body.addView(Ui.spacer(this, 10))
        body.addView(resultHost)

        renderAll()
        loadDetail()
    }

    private fun loadDetail() {
        if (bugId <= 0) return
        Thread {
            val result = runCatching { Api.bugDetail(this, bugId) }
            runOnUiThread {
                detail = result.getOrNull()
                result.getOrNull()?.optJSONObject("bug")?.let { bug = it }
                // 只重画缺陷与采集区：结论区的输入框与已填原因不能被后台刷新清空。
                renderDetail()
                renderCollection()
            }
        }.start()
    }

    // ---- 渲染 -------------------------------------------------------------
    private fun renderAll() {
        renderDetail()
        renderCollection()
        renderResult()
    }

    private fun renderDetail() {
        detailHost.removeAllViews()
        val card = Ui.card(this)
        val head = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        head.addView(Ui.tag(this, "回归", Ui.FAIL))
        val state = Regression.bugState(bug)
        if (state.isNotEmpty()) {
            head.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 6), 1))
            head.addView(Ui.tag(this, Regression.bugStateLabel(state), Regression.bugStateColor(state)))
        }
        card.addView(head)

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
        val probabilityDetail = bug.optString("probability_detail")
        card.addView(
            Ui.text(
                this,
                listOf(
                    if (severity.isEmpty()) "" else "严重度 ${Deficiencies.severityLabel(severity)}",
                    if (probability.isEmpty()) "" else "出现概率 ${Deficiencies.probabilityLabel(probability)}",
                    if (probabilityDetail.isNotEmpty()) "具体次数 $probabilityDetail" else ""
                ).filter { it.isNotEmpty() }.joinToString(" · ").ifEmpty { "严重度 / 概率未标注" },
                12f, Ui.MUTED
            )
        )

        card.addView(Ui.spacer(this, 10))
        card.addView(Ui.text(this, "问题描述", 13f, Ui.MUTED, true))
        val description = bug.optString("description")
        card.addView(
            Ui.text(
                this,
                description.ifEmpty { "（原缺陷没有填写问题描述）" },
                14f, if (description.isEmpty()) Ui.MUTED else Ui.TEXT
            )
        )

        card.addView(Ui.spacer(this, 10))
        card.addView(Ui.text(this, "测试环境", 13f, Ui.MUTED, true))
        val environment = bug.optString("environment")
        card.addView(
            Ui.text(
                this,
                environment.ifEmpty { "（原缺陷没有填写测试环境）" },
                13f, if (environment.isEmpty()) Ui.MUTED else Ui.TEXT
            )
        )

        val caseNo = bug.optString("case_no_snapshot").ifEmpty { caseJson.optString("case_no") }
        val caseTitle = bug.optString("case_title_snapshot").ifEmpty { caseJson.optString("title") }
        val version = bug.optString("version_name")
        val caseText = listOf(caseNo, caseTitle).filter { it.isNotEmpty() }.joinToString(" ")
        val source = when {
            caseText.isNotEmpty() && version.isNotEmpty() -> "来源用例：$caseText（$version）"
            caseText.isNotEmpty() -> "来源用例：$caseText"
            version.isNotEmpty() -> "来源用例：版本 $version"
            else -> ""
        }
        if (source.isNotEmpty()) {
            card.addView(Ui.spacer(this, 6))
            card.addView(Ui.text(this, source, 12f, Ui.MUTED))
        }

        val run = detail?.optJSONObject("run")
        if (run != null) {
            card.addView(Ui.spacer(this, 10))
            card.addView(Ui.text(this, "来源执行", 13f, Ui.MUTED, true))
            val status = run.optString("status")
            val ended = run.optDouble("ended_at", 0.0)
            card.addView(
                Ui.text(
                    this,
                    listOf(
                        Runs.statusLabel(status),
                        run.optString("person_name"),
                        if (ended > 0) Runs.dateTime(ended) else ""
                    ).filter { it.isNotEmpty() }.joinToString(" · "),
                    12f, Runs.statusColor(status)
                )
            )
            val note = run.optString("note")
            if (note.isNotEmpty()) card.addView(Ui.text(this, "备注：$note", 12f, Ui.MUTED))
            val video = run.optString("video")
            if (video.isNotEmpty()) {
                card.addView(Ui.text(this, "回看当时录像", 12f, Ui.ACCENT, true).apply {
                    setPadding(0, Ui.dp(this@RegressionActivity, 6), 0, 0)
                    setOnClickListener { play(video) }
                })
            }
        } else if (bug.length() == 0) {
            detailHost.addView(
                Ui.text(this, "正在加载原缺陷内容…", 12f, Ui.MUTED).apply {
                    setPadding(0, Ui.dp(this@RegressionActivity, 6), 0, 0)
                }
            )
        }
        detailHost.addView(card)
    }

    /**
     * 采集是可选项：走 POST /assignments/<id>/rerun（契约说继承 kind），
     * 建不出来只提示、不拦结论；不建 run 也能提交纯验证结论。
     */
    private fun renderCollection() {
        collectionHost.removeAllViews()
        val card = Ui.card(this)
        card.addView(Ui.text(this, "回归执行（可选）", 13f, Ui.MUTED, true))
        if (runId.isNotEmpty()) {
            card.addView(Ui.text(this, "已创建回归执行记录：run $runId", 12f, Ui.OK, true))
            card.addView(
                Ui.text(
                    this,
                    "已打开执行页，可走查 / 录像 / 采集性能；提交结论时会带上这条 run。",
                    11f, Ui.MUTED
                )
            )
            card.addView(Ui.spacer(this, 8))
            card.addView(
                Ui.button(this, "重新打开执行页", 0xFFECEFF3.toInt(), Ui.TEXT).apply {
                    setOnClickListener { openRunPage() }
                }
            )
            return
        }
        card.addView(
            Ui.text(
                this,
                "需要走查 / 录像 / 性能采集时，可以新建一条回归执行记录；纯验证可以不建，直接提交结论。",
                12f, Ui.MUTED
            )
        )
        card.addView(Ui.spacer(this, 8))
        val start = Ui.button(
            this,
            if (startingRun) "正在创建…" else "新建回归执行记录（录像 / 性能采集）",
            0xFFECEFF3.toInt(), Ui.TEXT
        )
        start.setOnClickListener { startRegressionRun() }
        card.addView(start)
        card.addView(
            Ui.text(
                this,
                "录制手机沿用「我的」里的选择；创建失败不影响提交结论。",
                11f, Ui.MUTED
            ).apply { setPadding(0, Ui.dp(this@RegressionActivity, 8), 0, 0) }
        )
        collectionHost.addView(card)
    }

    private fun startRegressionRun() {
        if (startingRun) return
        if (assignmentId <= 0) {
            Toast.makeText(this, "缺少回归任务编号，无法新建执行记录", Toast.LENGTH_SHORT).show()
            return
        }
        startingRun = true
        renderCollection()
        Thread {
            try {
                val resp = Api.rerun(this, assignmentId, Config.recorderChoice(this))
                runOnUiThread {
                    startingRun = false
                    runId = resp.optString("run_id")
                    runStartedAt = resp.optDouble("started_at", 0.0)
                    resp.optJSONObject("case")?.let { runCase = it }
                    renderCollection()
                    if (runId.isEmpty()) {
                        Toast.makeText(this, "服务端没有返回 run，直接提交结论即可", Toast.LENGTH_SHORT).show()
                    } else {
                        openRunPage()
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    startingRun = false
                    renderCollection()
                    AlertDialog.Builder(this)
                        .setTitle("没有创建回归执行记录")
                        .setMessage(Api.rerunMessage(e) + "\n\n可以继续直接提交回归结论。")
                        .setPositiveButton("知道了", null)
                        .show()
                }
            }
        }.start()
    }

    private fun openRunPage() {
        if (runId.isEmpty()) return
        startActivityForResult(
            Intent(this, CaseActivity::class.java).apply {
                putExtra("case", runCase.toString())
                putExtra("run_id", runId)
                putExtra("started_at", runStartedAt)
                putExtra("case_id", Runs.caseId(runCase))
                putExtra("assignment_id", assignmentId)
            },
            REQ_RUN
        )
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQ_RUN) renderCollection()
    }

    private fun renderResult() {
        resultHost.removeAllViews()
        val card = Ui.card(this)
        card.addView(Ui.text(this, "回归结论", 13f, Ui.MUTED, true))
        card.addView(
            Ui.text(
                this,
                "通过 → 缺陷关闭；不通过 → 缺陷回到「修复中」，原因会写进回归备注。",
                12f, Ui.MUTED
            )
        )

        card.addView(Ui.spacer(this, 10))
        card.addView(Ui.text(this, "回归备注（通过时选填，不通过时必填*）", 12f, Ui.MUTED, true))
        reasonInput = Ui.editText(this, "例如：复测 10 次仍出现 / 已修复，验证通过")
        reasonInput.setSingleLine(false)
        reasonInput.minLines = 3
        reasonInput.filters = arrayOf(InputFilter.LengthFilter(MAX_COMMENT))
        card.addView(reasonInput)
        reasonInput.addTextChangedListener(object : android.text.TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {}
            override fun afterTextChanged(s: android.text.Editable?) {
                if (errorText.text.isNotEmpty()) {
                    errorText.text = ""
                    errorText.visibility = View.GONE
                }
            }
        })

        errorText = Ui.text(this, "", 12f, Ui.FAIL).apply {
            setPadding(0, Ui.dp(this@RegressionActivity, 8), 0, 0)
            visibility = View.GONE
        }
        card.addView(errorText)
        card.addView(Ui.spacer(this, 10))

        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        passButton = Ui.button(this, "回归通过", Ui.OK)
        failButton = Ui.button(this, "回归不通过", Ui.FAIL)
        row.addView(
            passButton,
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                .apply { rightMargin = Ui.dp(this@RegressionActivity, 8) }
        )
        row.addView(failButton, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        card.addView(row)

        // 按钮始终可点：缺原因时表单内红字提示，不静默置灰。
        passButton.setOnClickListener { submit("pass") }
        failButton.setOnClickListener { submit("fail") }

        resultHost.addView(card)
    }

    private fun showError(message: String) {
        errorText.text = message
        errorText.visibility = View.VISIBLE
    }

    // ---- 提交 -------------------------------------------------------------
    private fun submit(result: String) {
        if (submitting) return
        if (bugId <= 0) {
            showError("缺少缺陷编号，无法提交回归结论")
            return
        }
        if (assignmentId <= 0) {
            showError("缺少回归任务编号，请回任务页重新进入这条回归")
            return
        }
        val comment = reasonInput.text.toString().trim()
        if (result == "fail" && comment.isEmpty()) {
            showError("请填写回归不通过的原因")
            reasonInput.requestFocus()
            return
        }
        if (errorText.text.isNotEmpty()) {
            errorText.text = ""
            errorText.visibility = View.GONE
        }
        val title = if (result == "pass") "确认回归通过？" else "确认回归不通过？"
        val message = if (result == "pass") {
            "提交后这个缺陷会关闭。"
        } else {
            "提交后这个缺陷会回到「修复中」，原因会写进回归备注。"
        }
        AlertDialog.Builder(this)
            .setTitle(title)
            .setMessage(message)
            .setNegativeButton("取消", null)
            .setPositiveButton("确认提交") { _, _ -> doSubmit(result, comment) }
            .show()
    }

    private fun doSubmit(result: String, comment: String) {
        if (submitting) return
        submitting = true
        passButton.isEnabled = false
        failButton.isEnabled = false
        Thread {
            try {
                Api.submitRegressionResult(this, bugId, assignmentId, runId, result, comment)
                runOnUiThread {
                    submitting = false
                    Toast.makeText(
                        this,
                        if (result == "pass") "已提交：回归通过" else "已提交：回归不通过",
                        Toast.LENGTH_SHORT
                    ).show()
                    finish()
                }
            } catch (e: ApiException) {
                when {
                    e.httpStatus == 401 -> enqueue(result, comment, "登录已过期，回归结论已加入待同步队列")
                    e.httpStatus == 0 || e.httpStatus == 408 || e.httpStatus == 429 ||
                        e.httpStatus >= 500 ->
                        enqueue(result, comment, "网络异常，回归结论已加入待同步队列")
                    else -> runOnUiThread {
                        submitting = false
                        passButton.isEnabled = true
                        failButton.isEnabled = true
                        showError(Api.regressionMessage(e))
                    }
                }
            } catch (e: Exception) {
                enqueue(result, comment, "网络异常，回归结论已加入待同步队列")
            }
        }.start()
    }

    private fun enqueue(result: String, comment: String, message: String) {
        RegressionQueue.enqueue(
            this,
            PendingRegression(
                bugId = bugId,
                bugNo = Regression.bugNo(bug),
                bugTitle = Regression.bugTitle(bug),
                assignmentId = assignmentId,
                runId = runId,
                result = result,
                comment = comment,
                queuedAt = System.currentTimeMillis(),
                attempts = 0,
                lastError = message
            )
        )
        val total = RegressionQueue.count(this)
        runOnUiThread {
            submitting = false
            Toast.makeText(this, "$message（共 $total 条）", Toast.LENGTH_SHORT).show()
            SyncEngine.flush(this)
            finish()
        }
    }

    // ---- 视频 -------------------------------------------------------------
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
