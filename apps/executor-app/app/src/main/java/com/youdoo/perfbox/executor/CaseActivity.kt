package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.Editable
import android.text.TextWatcher
import android.view.Gravity
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** Case detail, start (POST /runs) and mark result (POST /runs/<id>/result). */
class CaseActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private lateinit var body: LinearLayout
    private lateinit var statusHost: LinearLayout
    private lateinit var statusPanel: LinkStatus.Panel
    private var snapshot: LinkSnapshot? = null
    private var statusLoading = false
    private var lastStatusAt = 0L
    private var timerText: TextView? = null
    private var noteInput: EditText? = null
    private var startButton: Button? = null
    private var resultButtons: List<Button> = emptyList()
    private var failButton: Button? = null
    private var blockButton: Button? = null

    private lateinit var caseJson: JSONObject
    private var caseId = 0
    private var assignmentId = 0
    private var runId = ""
    private var startedAt = 0.0
    private var perfMessage = ""
    private var submitting = false

    private val timer = object : Runnable {
        override fun run() {
            if (runId.isEmpty()) return
            updateTimer()
            main.postDelayed(this, 1_000L)
        }
    }

    /** 状态条每 15 s 自查一次；页面不在前台就停。 */
    private val statusPoll = object : Runnable {
        override fun run() {
            refreshStatus()
            main.postDelayed(this, 15_000L)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        caseJson = runCatching { JSONObject(intent.getStringExtra("case") ?: "{}") }
            .getOrElse { JSONObject() }
        caseId = intent.getIntExtra("case_id", caseJson.optInt("id"))
        assignmentId = intent.getIntExtra("assignment_id", 0)
        runId = intent.getStringExtra("run_id") ?: ""
        startedAt = intent.getDoubleExtra("started_at", 0.0)

        val root = Ui.screen(this)
        val title = if (runId.isEmpty()) "用例详情" else "执行中"
        root.addView(Ui.header(this, title, caseJson.optString("suite")))
        statusHost = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(Ui.dp(this@CaseActivity, 14), 0, Ui.dp(this@CaseActivity, 14),
                Ui.dp(this@CaseActivity, 8))
        }
        statusPanel = LinkStatus.Panel(this) { refreshStatus() }
        statusHost.addView(statusPanel.view)
        root.addView(statusHost)
        body = Ui.body(this)
        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        setContentView(root)

        renderStatus()
        render()
    }

    override fun onPause() {
        main.removeCallbacks(timer)
        main.removeCallbacks(statusPoll)
        super.onPause()
    }

    override fun onResume() {
        super.onResume()
        refreshStatus()
        main.removeCallbacks(statusPoll)
        main.postDelayed(statusPoll, 15_000L)
        if (runId.isNotEmpty()) main.post(timer)
    }

    // ---- connection status ----------------------------------------------
    private fun refreshStatus() {
        if (statusLoading) return
        statusLoading = true
        lastStatusAt = System.currentTimeMillis()
        renderStatus()
        LinkStatus.load(this) { snap ->
            statusLoading = false
            snapshot = snap
            renderStatus()
        }
    }

    private fun renderStatus() {
        statusPanel.update(snapshot, statusLoading)
    }

    // ---- rendering -------------------------------------------------------
    private fun render() {
        body.removeAllViews()
        if (runId.isNotEmpty() && perfMessage.isNotEmpty()) {
            body.addView(
                Ui.text(this, perfMessage, 12f, Ui.WARN).apply {
                    background = Ui.rounded(0xFFFFF4E0.toInt(), Ui.dp(this@CaseActivity, 8))
                    setPadding(Ui.dp(this@CaseActivity, 12), Ui.dp(this@CaseActivity, 10),
                        Ui.dp(this@CaseActivity, 12), Ui.dp(this@CaseActivity, 10))
                }
            )
            body.addView(Ui.spacer(this, 10))
        }
        body.addView(caseCard())
        body.addView(Ui.spacer(this, 12))
        if (runId.isEmpty()) {
            val start = Ui.button(this, "开始执行")
            start.setOnClickListener { startRun() }
            startButton = start
            body.addView(start)
            body.addView(Ui.spacer(this, 8))
            body.addView(
                Ui.text(
                    this,
                    "点击后服务端会创建本次执行记录，并按你选的录制手机（未选则按服务端默认）开始录制。",
                    12f, Ui.MUTED
                )
            )
        } else {
            body.addView(runCard())
        }
    }

    private fun caseCard(): LinearLayout {
        val card = Ui.card(this)
        val tagRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val suite = caseJson.optString("suite")
        if (suite.isNotEmpty()) {
            tagRow.addView(Ui.tag(this, suite, Ui.MUTED))
            tagRow.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 6), 1))
        }
        val priority = caseJson.optInt("priority", 2)
        tagRow.addView(
            Ui.tag(
                this,
                when (priority) {
                    1 -> "高优先级"
                    3 -> "低优先级"
                    else -> "中优先级"
                },
                when (priority) {
                    1 -> Ui.FAIL
                    3 -> Ui.MUTED
                    else -> Ui.WARN
                }
            )
        )
        card.addView(tagRow)
        card.addView(Ui.spacer(this, 10))
        card.addView(Ui.text(this, caseJson.optString("title"), 19f, Ui.TEXT, true))

        val precondition = caseJson.optString("precondition")
        if (precondition.isNotEmpty()) {
            card.addView(Ui.spacer(this, 12))
            card.addView(Ui.text(this, "前置条件", 13f, Ui.MUTED, true))
            card.addView(Ui.text(this, precondition, 14f, Ui.TEXT))
        }

        card.addView(Ui.spacer(this, 12))
        card.addView(Ui.text(this, "步骤", 13f, Ui.MUTED, true))
        val steps = caseJson.optJSONArray("steps") ?: JSONArray()
        if (steps.length() == 0) {
            card.addView(Ui.text(this, "（无步骤）", 14f, Ui.MUTED))
        }
        for (i in 0 until steps.length()) {
            val box = android.widget.CheckBox(this)
            box.text = "${i + 1}. ${steps.optString(i)}"
            box.textSize = 14f
            box.setTextColor(Ui.TEXT)
            box.setPadding(0, Ui.dp(this, 6), 0, Ui.dp(this, 6))
            card.addView(box)
        }

        val expected = caseJson.optString("expected")
        if (expected.isNotEmpty()) {
            card.addView(Ui.spacer(this, 12))
            card.addView(Ui.text(this, "预期结果", 13f, Ui.MUTED, true))
            card.addView(Ui.text(this, expected, 14f, Ui.TEXT))
        }
        return card
    }

    private fun runCard(): LinearLayout {
        val card = Ui.card(this)
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        row.addView(Ui.tag(this, "执行中", Ui.ACCENT))
        row.addView(
            LinearLayout(this),
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        )
        timerText = Ui.text(this, "00:00", 18f, Ui.TEXT, true)
        timerText?.let { row.addView(it) }
        card.addView(row)

        card.addView(Ui.spacer(this, 4))
        card.addView(Ui.text(this, "run ${runId}", 11f, Ui.MUTED))
        card.addView(Ui.spacer(this, 12))
        card.addView(Ui.text(this, "备注（fail / Block 必填，pass / 跳过可留空）", 13f, Ui.MUTED))
        val note = Ui.editText(this, "")
        note.setSingleLine(false)
        note.minLines = 2
        noteInput = note
        card.addView(note)
        card.addView(Ui.spacer(this, 14))

        val row1 = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        val pass = Ui.button(this, "pass 通过", Ui.OK)
        val fail = Ui.button(this, "fail 失败", Ui.FAIL)
        row1.addView(
            pass,
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                .apply { rightMargin = Ui.dp(this@CaseActivity, 8) }
        )
        row1.addView(fail, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        card.addView(row1)
        card.addView(Ui.spacer(this, 8))
        val row2 = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        val skip = Ui.button(this, "skip 跳过", Ui.SKIP)
        val block = Ui.button(this, "Block 阻塞", Ui.WARN)
        row2.addView(
            skip,
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                .apply { rightMargin = Ui.dp(this@CaseActivity, 8) }
        )
        row2.addView(block, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        card.addView(row2)

        pass.setOnClickListener { confirmSubmit("pass") }
        fail.setOnClickListener { confirmSubmit("fail") }
        skip.setOnClickListener { confirmSubmit("skip") }
        block.setOnClickListener { confirmSubmit("blocked") }
        resultButtons = listOf(pass, fail, skip, block)
        failButton = fail
        blockButton = block
        note.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {}
            override fun afterTextChanged(s: Editable?) = updateResultButtons()
        })
        updateResultButtons()

        card.addView(Ui.spacer(this, 10))
        card.addView(
            Ui.text(
                this,
                "提交后服务端会结束本次录制与性能采集；提交失败会自动排队，联网后补传。",
                12f, Ui.MUTED
            )
        )
        updateTimer()
        return card
    }

    // ---- actions ---------------------------------------------------------
    private fun startRun() {
        if (caseId <= 0) {
            toast("用例信息缺失，无法开始")
            return
        }
        // 强制更新只拦“开始干活”：服务端明确要求时必须先更新；断网/异常不会有 blocking。
        val block = Update.blocking
        if (block != null) {
            AlertDialog.Builder(this)
                .setTitle("版本已停止使用")
                .setMessage(
                    "当前版本 v${Update.currentName()} 已不受支持，请更新到 v${block.latestName} 后再开始执行。"
                )
                .setPositiveButton("立即更新") { _, _ -> Update.promptInstall(this, block) }
                .setNegativeButton("暂不开始", null)
                .show()
            return
        }
        val snap = snapshot
        if (snap != null && System.currentTimeMillis() - snap.checkedAt < 60_000L) {
            if (snap.anyDown) confirmStart(snap) else startRunNow()
            return
        }
        // 状态太旧（或还没查过）：先查一次再决定是否提示，避免拿过期状态吓人。
        startButton?.isEnabled = false
        startButton?.text = "检查连接…"
        LinkStatus.load(this) { fresh ->
            snapshot = fresh
            lastStatusAt = System.currentTimeMillis()
            renderStatus()
            startButton?.isEnabled = true
            startButton?.text = "开始执行"
            if (fresh.anyDown) confirmStart(fresh) else startRunNow()
        }
    }

    /** 关键方离线只提示后果，不拦截；确认后照常开跑。 */
    private fun confirmStart(snap: LinkSnapshot) {
        val problem = LinkStatus.beforeStartMessage(snap)
        val recorder = Config.recorderChoice(this)
        val recLine = "本次录制：${RecorderChoice.summary(this)}"
        // 没异常且录制走服务端默认时不打扰用户。
        if (problem == null && recorder == null) {
            startRunNow()
            return
        }
        val message = listOfNotNull(problem, recLine).joinToString("\n\n")
        AlertDialog.Builder(this)
            .setTitle(if (problem != null) "开跑前提醒" else "开跑确认")
            .setMessage(message)
            .setNegativeButton("先不开始", null)
            .setNeutralButton("改录制") { _, _ ->
                RecorderChoice.pick(this) { confirmStart(snap) }
            }
            .setPositiveButton("仍然开始") { _, _ -> startRunNow() }
            .show()
    }

    private fun startRunNow() {
        startButton?.isEnabled = false
        startButton?.text = "开始中…"
        val payload = JSONObject()
            .put("case_id", caseId)
            .put("person_id", Config.personId(this))
            .put("station_id", Config.stationId(this))
            .put("executor_version", Update.currentName())
            .put("executor_code", Update.currentCode())
        if (assignmentId > 0) payload.put("assignment_id", assignmentId)
        // null = 不传走服务端默认；"" = 这次不录；其他 = 指定录制手机。
        Config.recorderChoice(this)?.let { payload.put("recorder_id", it) }

        Thread {
            try {
                val resp = Api.postJson(this, "/api/test/runs", payload, retries = 0)
                runOnUiThread {
                    runId = resp.optString("run_id")
                    startedAt = resp.optDouble("started_at", 0.0)
                    resp.optJSONObject("case")?.let { caseJson = it }
                    val perf = resp.optBoolean("perf", false)
                    if (!perf) {
                        val reason = resp.optString("perf_reason")
                        perfMessage = "性能采集未启动" +
                            if (reason.isEmpty()) "" else "（$reason）"
                    }
                    render()
                    main.removeCallbacks(timer)
                    main.post(timer)
                    val recReason = resp.optString("rec_reason")
                    val recName = resp.optJSONObject("recorder")?.optString("name").orEmpty()
                    val recNote = when {
                        recReason.isNotEmpty() -> "；录制：${Runs.recReasonText(recReason)}"
                        recName.isNotEmpty() -> "；录制：$recName"
                        else -> ""
                    }
                    toast((if (perf) "已开始执行" else "已开始执行（$perfMessage）") + recNote)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    startButton?.isEnabled = true
                    startButton?.text = "开始执行"
                    if (e is ApiException && e.code == "station_busy") {
                        AlertDialog.Builder(this)
                            .setTitle("工位被占用")
                            .setMessage("该工位已有进行中的执行：\n${e.message}\n\n请回任务页先结束那一条。")
                            .setPositiveButton("知道了", null)
                            .show()
                    } else {
                        toast(e.message ?: "开始失败")
                    }
                }
            }
        }.start()
    }

    /** fail / Block 必须先写备注，没写时按钮置灰，避免误提交。 */
    private fun updateResultButtons() {
        val hasNote = noteInput?.text?.toString()?.trim()?.isNotEmpty() == true
        failButton?.isEnabled = !submitting && hasNote
        blockButton?.isEnabled = !submitting && hasNote
    }

    private fun confirmSubmit(status: String) {
        if (status == "fail" || status == "blocked") {
            val note = noteInput?.text?.toString()?.trim().orEmpty()
            if (note.isEmpty()) {
                toast(if (status == "fail") "fail 需要先填写备注" else "Block 需要先填写备注")
                return
            }
        }
        AlertDialog.Builder(this)
            .setTitle("标记为 ${label(status)}")
            .setMessage("提交后将停止本工位的录制并结束性能采集。\n\n确认提交「${label(status)}」？")
            .setNegativeButton("取消", null)
            .setPositiveButton("确认提交") { _, _ -> doSubmit(status) }
            .show()
    }

    private fun doSubmit(status: String) {
        if (submitting || runId.isEmpty()) return
        submitting = true
        resultButtons.forEach { it.isEnabled = false }
        val note = noteInput?.text?.toString()?.trim() ?: ""
        val title = caseJson.optString("title")
        val payload = JSONObject().put("status", status).put("note", note)

        Thread {
            try {
                val resp = Api.postJson(this, "/api/test/runs/$runId/result", payload, retries = 2)
                runOnUiThread {
                    submitting = false
                    toast(if (resp.optBoolean("duplicate")) "结果已提交（重复提交已忽略）" else "结果已提交")
                    finish()
                }
            } catch (e: ApiException) {
                if (e.code == "run_finished" || e.code == "run_not_found" || e.code == "status_invalid") {
                    runOnUiThread {
                        submitting = false
                        toast("未提交：${e.message}")
                        finish()
                    }
                } else {
                    enqueue(title, status, note)
                }
            } catch (e: Exception) {
                enqueue(title, status, note)
            }
        }.start()
    }

    private fun enqueue(title: String, status: String, note: String) {
        ResultQueue.enqueue(
            this,
            PendingResult(runId, title, status, note, System.currentTimeMillis(), 0, "")
        )
        val pending = ResultQueue.count(this)
        runOnUiThread {
            submitting = false
            toast("网络异常，已加入待同步队列（共 $pending 条）")
            SyncEngine.flush(this)
            finish()
        }
    }

    // ---- helpers ---------------------------------------------------------
    private fun updateTimer() {
        val tv = timerText ?: return
        if (runId.isEmpty()) return
        val startMs = if (startedAt > 0) (startedAt * 1000).toLong() else System.currentTimeMillis()
        val elapsed = ((System.currentTimeMillis() - startMs) / 1000).coerceAtLeast(0)
        tv.text = String.format(
            Locale.getDefault(), "%02d:%02d", elapsed / 60, elapsed % 60
        )
    }

    private fun label(status: String) = when (status) {
        "pass" -> "pass 通过"
        "fail" -> "fail 失败"
        "blocked" -> "Block 阻塞"
        else -> "skip 跳过"
    }

    private fun toast(message: String) {
        Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
    }
}
