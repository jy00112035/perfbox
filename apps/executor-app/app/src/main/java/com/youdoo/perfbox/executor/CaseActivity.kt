package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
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
    private var duplicateButton: Button? = null
    private var bugHost: LinearLayout? = null
    private var bugCountLabel: TextView? = null

    /** 已选择的重复缺陷编号；提交 duplicate 时随请求发送。 */
    private var dupBugId = 0
    private var dupBugNo = ""
    private val bugs = ArrayList<PendingBug>()
    private var blockType = ""

    private lateinit var caseJson: JSONObject
    private var caseId = 0
    private var assignmentId = 0
    private var runId = ""
    private var startedAt = 0.0
    private var perfMessage = ""
    private var submitting = false

    /** Fail 点击后已成功下发停录（或录制端已停）；表单取消时要作废 run。 */
    private var recordingStopped = false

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
        updateResultButtons()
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
        card.addView(Ui.text(this, "备注（选填；提交阻塞时在弹窗里填写说明）", 13f, Ui.MUTED))
        val note = Ui.editText(this, "")
        note.setSingleLine(false)
        note.minLines = 2
        noteInput = note
        card.addView(note)

        card.addView(Ui.spacer(this, 14))
        bugCountLabel = Ui.text(this, "缺陷（fail 必填，可提交多条）", 13f, Ui.MUTED)
        bugCountLabel?.let { card.addView(it) }
        bugHost = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        bugHost?.let { card.addView(it) }
        val addBug = Ui.button(this, "添加一条缺陷", 0xFFECEFF3.toInt(), Ui.TEXT)
        addBug.setOnClickListener { editBug(-1) }
        card.addView(addBug)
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
        val skip = Ui.button(this, "skip 暂缓", Ui.SKIP)
        val block = Ui.button(this, "Block 阻塞", Ui.WARN)
        row2.addView(
            skip,
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                .apply { rightMargin = Ui.dp(this@CaseActivity, 8) }
        )
        row2.addView(block, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        card.addView(row2)

        card.addView(Ui.spacer(this, 8))
        val duplicate = Ui.button(this, "dup 重复", 0xFF6D28D9.toInt())
        card.addView(
            duplicate,
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT)
        )
        duplicate.setOnClickListener { openDuplicatePicker() }

        pass.setOnClickListener { confirmSubmit("pass") }
        // fail / block 始终可点：没缺陷时引导去填缺陷，没备注也不再置灰。
        fail.setOnClickListener { onFail() }
        skip.setOnClickListener { askSkip() }
        block.setOnClickListener { askBlock() }
        resultButtons = listOf(pass, fail, skip, block)
        failButton = fail
        blockButton = block
        duplicateButton = duplicate
        renderBugs()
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

    /** 缺陷列表：每条可编辑 / 删除；fail 提交前至少要有 1 条。 */
    private fun renderBugs() {
        val host = bugHost ?: return
        host.removeAllViews()
        bugCountLabel?.text = if (bugs.isEmpty()) {
            "缺陷（fail 必填，可提交多条）"
        } else {
            "本次执行已添加 ${bugs.size} 条缺陷"
        }
        if (bugs.isEmpty()) {
            host.addView(
                Ui.text(this, "还没有缺陷。提交 fail 前至少要添加 1 条。", 12f, Ui.MUTED).apply {
                    setPadding(0, Ui.dp(this@CaseActivity, 6), 0, Ui.dp(this@CaseActivity, 6))
                }
            )
            return
        }
        bugs.forEachIndexed { index, bug ->
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                background = Ui.rounded(0xFFF7F8FA.toInt(), Ui.dp(this@CaseActivity, 8), Ui.LINE)
                setPadding(
                    Ui.dp(this@CaseActivity, 10), Ui.dp(this@CaseActivity, 8),
                    Ui.dp(this@CaseActivity, 10), Ui.dp(this@CaseActivity, 8)
                )
            }
            val head = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            head.addView(
                Ui.tag(this, Deficiencies.severityLabel(bug.severity), Deficiencies.severityColor(bug.severity))
            )
            head.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 6), 1))
            head.addView(Ui.text(this, bug.title, 14f, Ui.TEXT, true))
            head.addView(LinearLayout(this), LinearLayout.LayoutParams(0, 1, 1f))
            head.addView(Ui.text(this, "编辑", 12f, Ui.ACCENT).apply {
                setOnClickListener { editBug(index) }
            })
            head.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 10), 1))
            head.addView(Ui.text(this, "删除", 12f, Ui.FAIL).apply {
                setOnClickListener { confirmDeleteBug(index) }
            })
            row.addView(head)
            val probability = Deficiencies.probabilityLabel(bug.probability) +
                if (bug.probabilityDetail.isNotEmpty()) "（${bug.probabilityDetail}）" else ""
            row.addView(Ui.text(this, "概率：$probability", 12f, Ui.MUTED))
            row.addView(Ui.text(this, Deficiencies.summary(bug), 12f, Ui.MUTED))
            host.addView(row)
            host.addView(Ui.spacer(this, 6))
        }
    }

    private fun editBug(index: Int, onCancel: (() -> Unit)? = null) {
        val existing = bugs.getOrNull(index)
        Deficiencies.showBugEditor(
            this,
            existing,
            defaultTitle = caseJson.optString("title") + " 失败",
            onCancel = onCancel
        ) { bug ->
            if (index in bugs.indices) bugs[index] = bug else bugs.add(bug)
            renderBugs()
            updateResultButtons()
        }
    }

    private fun confirmDeleteBug(index: Int) {
        if (index !in bugs.indices) return
        AlertDialog.Builder(this)
            .setTitle("删除这条缺陷？")
            .setMessage(bugs[index].title)
            .setNegativeButton("取消", null)
            .setPositiveButton("删除") { _, _ ->
                bugs.removeAt(index)
                renderBugs()
                updateResultButtons()
            }
            .show()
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
        recordingStopped = false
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

    /** 按钮只在提交过程中禁用，避免重复提交；不再因字段为空而置灰。 */
    private fun updateResultButtons() {
        resultButtons.forEach { it.isEnabled = !submitting }
        failButton?.isEnabled = !submitting
        blockButton?.isEnabled = !submitting
        // 断网时重复按钮不可用：关联缺陷必须实时查服务端，不能离线补传。
        duplicateButton?.isEnabled = !submitting && snapshot?.serverOk != false
    }

    /**
     * fail：没有缺陷就直接进「添加缺陷」表单（服务端硬拦，不能走到 400）；
     * 已有缺陷则直接确认结单，备注不再参与校验。
     */
    private fun onFail() {
        if (submitting) return
        if (bugs.isEmpty()) {
            confirmStopRecordingThenEditBug()
            return
        }
        confirmSubmit("fail")
    }

    /**
     * Fail 点击先停在点击时刻，再打开缺陷表单。确认后本次执行已按失败
     * 处理：填单取消只能作废本次执行，不能恢复录像。
     */
    private fun confirmStopRecordingThenEditBug() {
        AlertDialog.Builder(this)
            .setTitle("标记为 fail 失败")
            .setMessage(
                "确认后将立即停止本工位录像，填写缺陷的时间不会被录进去。\n\n" +
                    "停止后不能恢复录像；如果取消填单，本次执行会被作废。"
            )
            .setNegativeButton("取消", null)
            .setPositiveButton("停止录像并填写缺陷") { _, _ ->
                stopRecordingThenEditBug()
            }
            .show()
    }

    private fun stopRecordingThenEditBug() {
        if (submitting) return
        if (runId.isEmpty()) {
            openFailBugEditor()
            return
        }
        submitting = true
        updateResultButtons()
        Thread {
            val ok = try {
                Api.stopRecordingKeep(this@CaseActivity, runId)
                true
            } catch (e: Exception) {
                false
            }
            runOnUiThread {
                submitting = false
                updateResultButtons()
                recordingStopped = ok
                if (!ok) {
                    toast("停止录像指令发送失败，录像可能仍在继续；提交结果时会再停一次")
                }
                openFailBugEditor()
            }
        }.start()
    }

    private fun openFailBugEditor() {
        editBug(-1) {
            if (recordingStopped && bugs.isEmpty()) askCancelStoppedRun()
        }
    }

    private fun askCancelStoppedRun() {
        AlertDialog.Builder(this)
            .setTitle("录像已停止")
            .setMessage(
                "取消本次执行会把这条记录作废：录像和日志丢弃，用例回到待执行。\n\n" +
                    "继续则回到缺陷填写。"
            )
            .setNegativeButton("继续填写") { _, _ -> openFailBugEditor() }
            .setPositiveButton("取消本次执行") { _, _ -> cancelStoppedRun() }
            .setCancelable(false)
            .show()
    }

    private fun cancelStoppedRun() {
        if (submitting) return
        submitting = true
        updateResultButtons()
        Thread {
            try {
                Api.postJson(
                    this@CaseActivity,
                    "/api/test/runs/$runId/cancel",
                    JSONObject(),
                    retries = 1
                )
                runOnUiThread { finish() }
            } catch (e: Exception) {
                runOnUiThread {
                    submitting = false
                    updateResultButtons()
                    toast("取消执行失败：${e.message ?: "网络异常"}")
                }
            }
        }.start()
    }

    private fun confirmSubmit(status: String) {
        if (submitting) return
        if (status == "fail" && bugs.isEmpty()) {
            confirmStopRecordingThenEditBug()
            return
        }
        val message = if (status == "fail") {
            "提交后将停止本工位的录制并结束性能采集。\n\n本次共 ${bugs.size} 条缺陷，确认提交「fail 失败」？"
        } else {
            "提交后将停止本工位的录制并结束性能采集。\n\n确认提交「pass 通过」？"
        }
        AlertDialog.Builder(this)
            .setTitle("标记为 ${label(status)}")
            .setMessage(message)
            .setNegativeButton("取消", null)
            .setPositiveButton("确认提交") { _, _ -> doSubmit(status) }
            .show()
    }

    /** 暂缓：不算结单，可选填原因，提交后仍回本人待做列表。 */
    private fun askSkip() {
        val pad = Ui.dp(this, 16)
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, Ui.dp(this@CaseActivity, 4), pad, 0)
        }
        box.addView(Ui.text(this, "暂缓原因（选填）", 12f, Ui.MUTED))
        val reason = Ui.editText(this, "例如：等版本更新后再回归")
        reason.setSingleLine(false)
        reason.minLines = 2
        box.addView(reason)
        AlertDialog.Builder(this)
            .setTitle("标记为暂缓")
            .setMessage("暂缓后这条用例仍在你名下，会回到待做列表，不计入执行数。可以稍后再做。")
            .setView(box)
            .setNegativeButton("取消", null)
            .setPositiveButton("确认暂缓") { _, _ ->
                doSubmit("skip", reason.text.toString().trim())
            }
            .show()
    }

    /** 阻塞：必须选类型并写描述，两者齐全才能提交。 */
    private fun askBlock() {
        Deficiencies.showBlockPicker(
            this,
            blockType,
            noteInput?.text?.toString().orEmpty()
        ) { type, note ->
            blockType = type
            noteInput?.setText(note)
            doSubmit("blocked")
        }
    }

    /** 重复 bug：弹框列出本用例历史 + 同模块近期缺陷，也可以按编号/标题搜索。 */
    private fun openDuplicatePicker() {
        if (submitting) return
        if (runId.isEmpty()) {
            toast("请先开始执行")
            return
        }
        if (snapshot?.serverOk == false) {
            toast("服务器已断开，无法关联缺陷")
            return
        }
        dupBugId = 0
        dupBugNo = ""
        val pad = Ui.dp(this, 14)
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, Ui.dp(this@CaseActivity, 6), pad, 0)
        }
        val searchRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val input = Ui.editText(this, "输入缺陷编号或标题关键词")
        searchRow.addView(
            input,
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        )
        val searchBtn = Ui.button(this, "搜索", Ui.ACCENT)
        searchRow.addView(
            searchBtn,
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { leftMargin = Ui.dp(this@CaseActivity, 8) }
        )

        val host = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        box.addView(
            ScrollView(this).apply {
                addView(host)
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, Ui.dp(this@CaseActivity, 360)
                )
            }
        )
        box.addView(searchRow)
        val confirm = Ui.text(this, "请选择一条缺陷", 12f, Ui.MUTED).apply {
            setPadding(0, Ui.dp(this@CaseActivity, 8), 0, Ui.dp(this@CaseActivity, 4))
        }
        box.addView(confirm)

        val dialog = AlertDialog.Builder(this)
            .setTitle("标记为重复 bug")
            .setMessage(
                "只能关联当前项目已有的缺陷。提交后本工位立即停止录像，" +
                    "日志和录像按 pass 直接丢弃；不会新建或回写原缺陷。"
            )
            .setView(box)
            .setNegativeButton("取消", null)
            .setPositiveButton("确认提交", null)
            .create()
        dialog.setOnShowListener {
            val positive = dialog.getButton(AlertDialog.BUTTON_POSITIVE)
            positive.isEnabled = dupBugId > 0
            positive.setOnClickListener {
                if (dupBugId <= 0) {
                    toast("请先选择一条缺陷")
                    return@setOnClickListener
                }
                dialog.dismiss()
                doSubmit("duplicate")
            }
            searchBtn.setOnClickListener {
                loadDuplicateCandidates(input.text.toString().trim(), host, confirm, dialog)
            }
        }
        dialog.show()
        loadDuplicateCandidates("", host, confirm, dialog)
    }

    private fun loadDuplicateCandidates(
        q: String,
        host: LinearLayout,
        confirm: TextView,
        dialog: AlertDialog
    ) {
        host.removeAllViews()
        host.addView(Ui.text(this, "加载中…", 12f, Ui.MUTED))
        Thread {
            try {
                val data = Api.duplicateBugs(this, runId, q)
                runOnUiThread {
                    if (dialog.isShowing) {
                        renderDuplicateCandidates(data, q, host, confirm, dialog)
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (!dialog.isShowing) return@runOnUiThread
                    host.removeAllViews()
                    val offline = e is ApiException && e.httpStatus == 0
                    host.addView(
                        Ui.text(
                            this,
                            if (offline) "服务器已断开，无法读取缺陷"
                            else (e.message ?: "加载失败"),
                            13f, Ui.FAIL
                        )
                    )
                    if (offline) {
                        snapshot = snapshot?.copy(serverOk = false)
                        renderStatus()
                    }
                }
            }
        }.start()
    }

    private fun renderDuplicateCandidates(
        data: JSONObject,
        q: String,
        host: LinearLayout,
        confirm: TextView,
        dialog: AlertDialog
    ) {
        host.removeAllViews()
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).isEnabled = dupBugId > 0
        if (q.isNotEmpty()) {
            val bugs = data.optJSONArray("bugs") ?: JSONArray()
            if (bugs.length() == 0) {
                host.addView(Ui.text(this, "没有匹配的缺陷，换个编号或标题关键词再试", 12f, Ui.MUTED))
                return
            }
            host.addView(duplicateSection("搜索结果（${bugs.length()} 条）"))
            for (i in 0 until bugs.length()) {
                bugs.optJSONObject(i)?.let { host.addView(duplicateRow(it, confirm, dialog)) }
            }
            return
        }
        val caseBugs = data.optJSONArray("case_bugs") ?: JSONArray()
        val moduleBugs = data.optJSONArray("module_bugs") ?: JSONArray()
        if (caseBugs.length() == 0 && moduleBugs.length() == 0) {
            host.addView(
                Ui.text(
                    this,
                    "当前项目暂时没有可关联的缺陷。可在上方输入编号或标题关键词搜索。",
                    12f, Ui.MUTED
                )
            )
            return
        }
        if (caseBugs.length() > 0) {
            host.addView(duplicateSection("这条用例历史上报过的缺陷"))
            for (i in 0 until caseBugs.length()) {
                caseBugs.optJSONObject(i)?.let { host.addView(duplicateRow(it, confirm, dialog)) }
            }
        }
        if (moduleBugs.length() > 0) {
            host.addView(duplicateSection("当前模块近期缺陷"))
            for (i in 0 until moduleBugs.length()) {
                moduleBugs.optJSONObject(i)?.let { host.addView(duplicateRow(it, confirm, dialog)) }
            }
        }
    }

    private fun duplicateSection(title: String): TextView =
        Ui.text(this, title, 12f, Ui.MUTED, true).apply {
            setPadding(0, Ui.dp(this@CaseActivity, 8), 0, Ui.dp(this@CaseActivity, 4))
        }

    private fun duplicateRow(
        bug: JSONObject,
        confirm: TextView,
        dialog: AlertDialog
    ): LinearLayout {
        val severity = bug.optString("severity")
        val state = bug.optString("state")
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = Ui.rounded(0xFFF7F8FA.toInt(), Ui.dp(this@CaseActivity, 8), Ui.LINE)
            setPadding(
                Ui.dp(this@CaseActivity, 10), Ui.dp(this@CaseActivity, 8),
                Ui.dp(this@CaseActivity, 10), Ui.dp(this@CaseActivity, 8)
            )
        }
        val head = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        head.addView(Ui.text(this, bug.optString("bug_no"), 13f, Ui.ACCENT, true))
        head.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 8), 1))
        head.addView(Ui.tag(this, Deficiencies.severityLabel(severity), Deficiencies.severityColor(severity)))
        head.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 8), 1))
        head.addView(
            Ui.text(this, Regression.bugStateLabel(state), 11f, Regression.bugStateColor(state))
        )
        row.addView(head)
        row.addView(Ui.text(this, bug.optString("title"), 13f, Ui.TEXT))
        row.setOnClickListener {
            dupBugId = bug.optInt("id")
            dupBugNo = bug.optString("bug_no")
            confirm.text = "将关联：$dupBugNo · ${bug.optString("title")}"
            confirm.setTextColor(Ui.ACCENT)
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).isEnabled = true
        }
        return row
    }

    private fun doSubmit(status: String, skipReason: String = "") {
        if (submitting || runId.isEmpty()) return
        if (status == "duplicate" && dupBugId <= 0) {
            toast("请先选择要关联的缺陷")
            return
        }
        submitting = true
        updateResultButtons()
        val note = noteInput?.text?.toString()?.trim() ?: ""
        val bugCount = bugs.size
        val payload = ResultPayload.build(
            status, note, ArrayList(bugs), blockType, skipReason, dupBugId
        )

        Thread {
            try {
                val resp = Api.postJson(this, "/api/test/runs/$runId/result", payload, retries = 2)
                runOnUiThread {
                    submitting = false
                    toast(
                        when {
                            status == "skip" -> "已暂缓，仍在你的待做里"
                            resp.optBoolean("duplicate") -> "结果已提交（重复提交已忽略）"
                            status == "fail" -> "结果已提交（$bugCount 条缺陷）"
                            status == "duplicate" -> "已标记为重复（$dupBugNo）"
                            else -> "结果已提交"
                        }
                    )
                    finish()
                }
            } catch (e: ApiException) {
                if (status == "duplicate") {
                    // 重复必须实时关联服务端缺陷：断网或校验失败都不进补传队列。
                    val message = if (e.httpStatus == 0) {
                        "服务器已断开，重复结果未提交"
                    } else {
                        "未提交：${e.message}"
                    }
                    runOnUiThread {
                        submitting = false
                        updateResultButtons()
                        toast(message)
                    }
                    return@Thread
                }
                when {
                    e.httpStatus == 401 -> enqueue(
                        status, note, skipReason,
                        message = "登录已过期，结果已加入待同步队列，重新登录后自动补传"
                    )
                    PendingResult.isFixCode(e.code) -> enqueue(
                        status, note, skipReason, fixReason = e.code,
                        message = PendingResult.fixMessage(e.code)
                    )
                    e.code == "run_finished" || e.code == "run_not_found" || e.code == "status_invalid" -> {
                        runOnUiThread {
                            submitting = false
                            toast("未提交：${e.message}")
                            finish()
                        }
                    }
                    else -> enqueue(status, note, skipReason, message = "网络异常，已加入待同步队列")
                }
            } catch (e: Exception) {
                if (status == "duplicate") {
                    runOnUiThread {
                        submitting = false
                        updateResultButtons()
                        toast("服务器已断开，重复结果未提交")
                    }
                    return@Thread
                }
                enqueue(status, note, skipReason, message = "网络异常，已加入待同步队列")
            }
        }.start()
    }

    private fun enqueue(
        status: String,
        note: String,
        skipReason: String,
        fixReason: String = "",
        message: String
    ) {
        ResultQueue.enqueue(
            this,
            PendingResult(
                runId = runId,
                caseTitle = caseJson.optString("title"),
                status = status,
                note = note,
                queuedAt = System.currentTimeMillis(),
                attempts = 0,
                lastError = message,
                bugs = ArrayList(bugs),
                blockType = blockType,
                skipReason = skipReason,
                fixReason = fixReason
            )
        )
        val pending = ResultQueue.count(this)
        runOnUiThread {
            submitting = false
            toast("$message（共 $pending 条）")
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
        "duplicate" -> "dup 重复"
        else -> "skip 暂缓"
    }

    private fun toast(message: String) {
        Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
    }
}
