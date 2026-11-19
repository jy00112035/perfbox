package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** 执行主页：底部三栏（任务 / 记录 / 我的），状态行自动刷新不退化。 */
class TaskActivity : Activity(), SyncEngine.Listener {
    private companion object {
        const val TAB_TASKS = 0
        const val TAB_RECORDS = 1
        const val TAB_MINE = 2
    }

    private val main = Handler(Looper.getMainLooper())
    private lateinit var content: LinearLayout
    private lateinit var subtitle: TextView
    private lateinit var badge: TextView
    private lateinit var statusPanel: LinkStatus.Panel
    private lateinit var errorHost: LinearLayout
    private lateinit var updateHost: LinearLayout
    private lateinit var filterRow: LinearLayout
    private lateinit var filterTodo: TextView
    private lateinit var filterDone: TextView
    private val navLabels = ArrayList<TextView>()
    private val navDots = ArrayList<View>()

    private var snapshot: LinkSnapshot? = null
    private var statusLoading = false
    private var loading = false

    private var tab = TAB_TASKS
    private var taskFilter = 0 // 0 待做，1 已完成

    private var lastTasks: JSONObject? = null
    private var completed: JSONObject? = null
    private var completedLoading = false
    private var completedError = ""
    private var completedAt = 0L

    /** 「记录」页：我跑过的全部历史（跨项目、跨版本）。 */
    private var myRuns: JSONObject? = null
    private var myRunsLoading = false
    private var myRunsError = ""
    private var myRunsAt = 0L
    private var filterProjectId = 0
    private var filterVersionId = 0
    private var versionsCatalog: JSONArray = JSONArray()
    private var projectsCatalog: JSONArray = JSONArray()
    private var catalogAt = 0L

    private val poll = object : Runnable {
        override fun run() {
            refresh(silent = true)
            if (needCompleted()) loadCompleted(silent = true)
            if (needMyRuns()) loadMyRuns(silent = true)
            main.postDelayed(this, 60_000L)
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
        val root = Ui.screen(this)

        val head = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(0xFFFFFFFF.toInt())
            setPadding(Ui.dp(this@TaskActivity, 16), Ui.dp(this@TaskActivity, 12),
                Ui.dp(this@TaskActivity, 16), Ui.dp(this@TaskActivity, 10))
        }
        val titleRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        titleRow.addView(Ui.text(this, "PerfBox 执行", 19f, Ui.TEXT, true))
        head.addView(titleRow)

        subtitle = Ui.text(this, "", 12f, Ui.MUTED)
        subtitle.setPadding(0, Ui.dp(this, 2), 0, Ui.dp(this, 8))
        head.addView(subtitle)

        val statusHost = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, 0, 0, Ui.dp(this@TaskActivity, 8))
        }
        // 常态一行：三圆点 + 检查时间；任务页顶部的「刷新」同时刷状态与列表。
        statusPanel = LinkStatus.Panel(this, withRefresh = false) { refreshStatus() }
        statusHost.addView(statusPanel.view)
        head.addView(statusHost)

        val actionRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        badge = Ui.text(this, "", 12f, Ui.WARN)
        actionRow.addView(badge)
        actionRow.addView(
            LinearLayout(this),
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        )
        val refreshButton = Ui.button(this, "刷新", 0xFFECEFF3.toInt(), Ui.TEXT)
        actionRow.addView(refreshButton)
        head.addView(actionRow)

        filterRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, Ui.dp(this@TaskActivity, 6), 0, 0)
        }
        filterTodo = filterLabel("待做")
        filterDone = filterLabel("已完成")
        filterRow.addView(filterTodo)
        filterRow.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 8), 1))
        filterRow.addView(filterDone)
        head.addView(filterRow)

        errorHost = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, Ui.dp(this@TaskActivity, 6), 0, 0)
        }
        head.addView(errorHost)

        updateHost = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, Ui.dp(this@TaskActivity, 6), 0, 0)
        }
        head.addView(updateHost)

        head.addView(View(this).apply {
            setBackgroundColor(Ui.LINE)
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, Ui.dp(this@TaskActivity, 1)
            )
        })
        root.addView(head)

        content = Ui.body(this)
        root.addView(
            ScrollView(this).apply { addView(content) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        root.addView(bottomBar())
        setContentView(root)

        refreshButton.setOnClickListener {
            refresh(silent = false)
            refreshStatus()
            if (needCompleted()) loadCompleted(silent = false)
            if (needMyRuns()) loadMyRuns(silent = false)
            SyncEngine.flush(this)
        }
        badge.setOnClickListener { startActivity(Intent(this, QueueActivity::class.java)) }

        renderUpdateBanner()
        updateBadge()
        updateNav()
        renderPage()
    }

    override fun onResume() {
        super.onResume()
        SyncEngine.listener = this
        subtitle.text = "${Config.stationName(this)} · ${Config.personName(this)} · v${Update.currentName()}"
        updateBadge()
        refresh(silent = true)
        refreshStatus()
        Update.maybeCheck(this) { _, _ -> runOnUiThread { renderUpdateBanner() } }
        SyncEngine.flush(this)
        if (needCompleted()) loadCompleted(silent = true)
        if (needMyRuns()) loadMyRuns(silent = true)
        main.removeCallbacks(poll)
        main.postDelayed(poll, 60_000L)
        main.removeCallbacks(statusPoll)
        main.postDelayed(statusPoll, 15_000L)
    }

    override fun onPause() {
        main.removeCallbacks(poll)
        main.removeCallbacks(statusPoll)
        if (SyncEngine.listener === this) SyncEngine.listener = null
        super.onPause()
    }

    // ---- 三栏 -------------------------------------------------------------
    private fun filterLabel(label: String): TextView = Ui.text(this, label, 14f, Ui.MUTED, true).apply {
        setPadding(Ui.dp(this@TaskActivity, 14), Ui.dp(this@TaskActivity, 6),
            Ui.dp(this@TaskActivity, 14), Ui.dp(this@TaskActivity, 6))
        setOnClickListener { setFilter(if (label == "待做") 0 else 1) }
    }

    private fun setFilter(next: Int) {
        if (taskFilter == next) return
        taskFilter = next
        errorHost.removeAllViews()
        updateFilter()
        renderPage()
        if (needCompleted()) loadCompleted(silent = true)
    }

    private fun updateFilter() {
        val todo = taskFilter == 0
        filterTodo.setTextColor(if (todo) Ui.ACCENT else Ui.MUTED)
        filterDone.setTextColor(if (todo) Ui.MUTED else Ui.ACCENT)
        filterTodo.background =
            if (todo) Ui.rounded(0x142F6FED, Ui.dp(this, 6)) else null
        filterDone.background =
            if (todo) null else Ui.rounded(0x142F6FED, Ui.dp(this, 6))
    }

    private fun bottomBar(): LinearLayout {
        val wrapper = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Ui.CARD)
        }
        wrapper.addView(View(this).apply {
            setBackgroundColor(Ui.LINE)
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, Ui.dp(this@TaskActivity, 1)
            )
        })
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, Ui.dp(this@TaskActivity, 4), 0, Ui.dp(this@TaskActivity, 4))
        }
        val labels = arrayOf("任务", "记录", "我的")
        for (i in labels.indices) {
            val item = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER
                setPadding(0, Ui.dp(this@TaskActivity, 2), 0, Ui.dp(this@TaskActivity, 2))
                setOnClickListener { selectTab(i) }
            }
            val dot = View(this).apply {
                setBackgroundColor(Color.TRANSPARENT)
                layoutParams = LinearLayout.LayoutParams(
                    Ui.dp(this@TaskActivity, 26), Ui.dp(this@TaskActivity, 2)
                )
            }
            val label = Ui.text(this, labels[i], 13f, Ui.MUTED).apply {
                gravity = Gravity.CENTER
                setPadding(0, Ui.dp(this@TaskActivity, 4), 0, 0)
            }
            item.addView(dot)
            item.addView(label)
            bar.addView(item, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
            navDots.add(dot)
            navLabels.add(label)
        }
        wrapper.addView(bar)
        return wrapper
    }

    private fun selectTab(next: Int) {
        if (tab == next) return
        tab = next
        errorHost.removeAllViews()
        filterRow.visibility = if (tab == TAB_TASKS) View.VISIBLE else View.GONE
        updateNav()
        renderUpdateBanner()
        renderPage()
        if (needCompleted()) loadCompleted(silent = true)
        if (needMyRuns()) loadMyRuns(silent = true)
    }

    private fun updateNav() {
        filterRow.visibility = if (tab == TAB_TASKS) View.VISIBLE else View.GONE
        updateFilter()
        for (i in 0 until navLabels.size) {
            val on = i == tab
            navLabels[i].setTextColor(if (on) Ui.ACCENT else Ui.MUTED)
            navLabels[i].setTypeface(
                navLabels[i].typeface,
                if (on) Typeface.BOLD else Typeface.NORMAL
            )
            navDots[i].setBackgroundColor(if (on) Ui.ACCENT else Color.TRANSPARENT)
        }
    }

    private fun needCompleted(): Boolean = tab == TAB_TASKS && taskFilter == 1

    private fun needMyRuns(): Boolean = tab == TAB_RECORDS

    private fun renderPage() {
        errorHost.removeAllViews()
        when (tab) {
            TAB_TASKS ->
                if (taskFilter == 0) {
                    val json = lastTasks
                    if (json == null) {
                        content.removeAllViews()
                        content.addView(Ui.text(this, "加载中…", 13f, Ui.MUTED))
                    } else {
                        renderTasks(json)
                    }
                } else {
                    renderCompleted()
                }
            TAB_RECORDS -> renderRecords()
            else -> renderMine()
        }
    }

    // ---- 任务：待做 -------------------------------------------------------
    private fun refresh(silent: Boolean) {
        if (loading) return
        if (Config.personId(this) <= 0 || Config.stationId(this) <= 0) {
            if (tab == TAB_TASKS && taskFilter == 0) {
                content.removeAllViews()
                content.addView(
                    Ui.text(this, "尚未选择工位或人员，请先到「我的」里设置。", 14f, Ui.MUTED)
                )
            }
            return
        }
        loading = true
        if (!silent && tab == TAB_TASKS && taskFilter == 0 && content.childCount == 0) {
            content.addView(Ui.text(this, "加载中…", 13f, Ui.MUTED))
        }
        Thread {
            try {
                val json = Api.getJson(
                    this, "/api/test/tasks",
                    mapOf(
                        "person_id" to Config.personId(this).toString(),
                        "station_id" to Config.stationId(this).toString()
                    ),
                    // 列表请求不重试：断网要立刻见红，和顶部状态同一条时间线。
                    retries = 0
                )
                runOnUiThread {
                    loading = false
                    lastTasks = json
                    hideLoadError()
                    if (tab == TAB_TASKS && taskFilter == 0) renderTasks(json) else updateSubtitle(json)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    loading = false
                    if (tab == TAB_TASKS && taskFilter == 0) {
                        val message = e.message ?: "加载失败"
                        if (lastTasks != null) showLoadError(message) else showError(message)
                    }
                }
            }
        }.start()
    }

    private fun updateSubtitle(json: JSONObject) {
        val person = json.optJSONObject("person")
        if (person != null) {
            subtitle.text =
                "${Config.stationName(this)} · ${person.optString("name")} · v${Update.currentName()}"
        }
    }

    private fun showLoadError(message: String) {
        errorHost.removeAllViews()
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = Ui.rounded(0xFFFFF4E0.toInt(), Ui.dp(this@TaskActivity, 6))
            setPadding(Ui.dp(this@TaskActivity, 10), Ui.dp(this@TaskActivity, 6),
                Ui.dp(this@TaskActivity, 10), Ui.dp(this@TaskActivity, 6))
        }
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        row.addView(
            Ui.text(this, "列表加载失败：$message", 11f, Ui.WARN).apply {
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            }
        )
        row.addView(Ui.text(this, " 重试 ", 11f, Ui.ACCENT, true).apply {
            setPadding(Ui.dp(this@TaskActivity, 8), Ui.dp(this@TaskActivity, 2), 0, Ui.dp(this@TaskActivity, 2))
            setOnClickListener { refresh(silent = false) }
        })
        box.addView(row)
        box.addView(Ui.text(this, "列表停留在上次成功加载的内容，恢复后会自动刷新。", 10f, Ui.MUTED))
        errorHost.addView(box)
    }

    private fun hideLoadError() {
        errorHost.removeAllViews()
    }

    private fun renderTasks(json: JSONObject) {
        content.removeAllViews()
        val running = json.optJSONArray("running") ?: JSONArray()
        val todo = json.optJSONArray("todo") ?: JSONArray()
        updateSubtitle(json)

        if (running.length() > 0) {
            section("进行中")
            for (i in 0 until running.length()) {
                running.optJSONObject(i)?.let { content.addView(runningCard(it)) }
                content.addView(Ui.spacer(this, 10))
            }
        }

        section("待执行（${todo.length()}）")
        if (todo.length() == 0) {
            content.addView(
                Ui.text(this, "没有待执行的用例。管理页分配后 1 分钟内会出现在这里。", 13f, Ui.MUTED)
            )
            content.addView(Ui.spacer(this, 12))
        }
        for (i in 0 until todo.length()) {
            todo.optJSONObject(i)?.let { content.addView(todoCard(it)) }
            content.addView(Ui.spacer(this, 10))
        }

        updateBadge()
    }

    private fun runningCard(run: JSONObject): LinearLayout {
        val runId = run.optString("run_id")
        val case = run.optJSONObject("case")
        val startedAt = run.optDouble("started_at", 0.0)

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
        row.addView(Ui.text(this, "开始于 ${hhmm(startedAt)}", 12f, Ui.MUTED))
        card.addView(row)
        card.addView(Ui.spacer(this, 8))
        card.addView(Ui.text(this, case?.optString("title") ?: "（用例已删除）", 16f, Ui.TEXT, true))
        card.addView(Ui.text(this, "模块：" + moduleText(case), 12f, Ui.MUTED))
        val station = run.optString("station")
        if (station.isNotEmpty()) card.addView(Ui.text(this, station, 12f, Ui.MUTED))
        card.addView(Ui.spacer(this, 10))
        val go = Ui.button(this, "继续执行")
        go.setOnClickListener { openCase(case, runId, startedAt, 0, 0) }
        card.addView(go)
        return card
    }

    private fun todoCard(assignment: JSONObject): LinearLayout {
        val case = assignment.optJSONObject("case")
        val card = Ui.card(this)

        val tagRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val suite = case?.optString("suite") ?: ""
        if (suite.isNotEmpty()) {
            tagRow.addView(Ui.tag(this, suite, Ui.MUTED))
            tagRow.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 6), 1))
        }
        tagRow.addView(Ui.tag(this, priorityLabel(case?.optInt("priority", 2) ?: 2), priorityColor(case?.optInt("priority", 2) ?: 2)))
        val runCount = assignment.optInt("run_count")
        if (runCount > 1) {
            tagRow.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 6), 1))
            tagRow.addView(Ui.tag(this, "已复测 ${runCount - 1} 次", Ui.ACCENT))
        }
        card.addView(tagRow)
        card.addView(Ui.spacer(this, 8))
        card.addView(Ui.text(this, case?.optString("title") ?: "（用例已删除）", 16f, Ui.TEXT, true))
        card.addView(Ui.text(this, "模块：" + moduleText(case), 12f, Ui.MUTED))

        val stationName = assignment.optString("station_name")
        if (stationName.isNotEmpty()) {
            card.addView(Ui.text(this, "工位：" + stationName, 12f, Ui.MUTED))
        }
        val due = assignment.optDouble("due_at", 0.0)
        if (due > 0) card.addView(Ui.text(this, "截止 ${date(due)}", 12f, Ui.MUTED))
        val lastStatus = assignment.optString("last_status").let { if (it == "null") "" else it }
        if (lastStatus.isNotEmpty()) {
            card.addView(
                Ui.text(
                    this,
                    "上次 ${Runs.statusLabel(lastStatus)} · ${Runs.dateTime(assignment.optDouble("last_ended_at", 0.0))}",
                    12f, Runs.statusColor(lastStatus)
                )
            )
        }
        card.addView(Ui.spacer(this, 10))

        val go = Ui.button(this, "查看用例", 0xFFECEFF3.toInt(), Ui.TEXT)
        go.setOnClickListener {
            openCase(
                case,
                "",
                0.0,
                assignment.optInt("case_id"),
                assignment.optInt("id")
            )
        }
        card.addView(go)
        return card
    }

    /** 三级模块，和服务端测试页的展示口径一致（A / B / C，空层级跳过）。 */
    private fun moduleText(case: JSONObject?): String = listOf(
        case?.optString("module_l1").orEmpty(),
        case?.optString("module_l2").orEmpty(),
        case?.optString("module_l3").orEmpty()
    ).map { it.trim() }
        .filter { it.isNotEmpty() && it != "未分类" }
        .joinToString(" / ")
        .ifEmpty { "未分类" }

    // ---- 任务：已完成 / 记录 ---------------------------------------------
    private fun loadCompleted(silent: Boolean) {
        if (completedLoading) return
        val personId = Config.personId(this)
        if (personId <= 0) return
        if (silent && System.currentTimeMillis() - completedAt < 15_000L && completed != null) return
        completedLoading = true
        if (!silent && needCompleted()) renderPage()
        Thread {
            try {
                val json = Api.completedRuns(this, personId)
                runOnUiThread {
                    completedLoading = false
                    completedError = ""
                    completed = json
                    completedAt = System.currentTimeMillis()
                    if (needCompleted()) renderPage()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    completedLoading = false
                    completedError = Api.friendly(e)
                    if (needCompleted()) renderPage()
                }
            }
        }.start()
    }

    private fun completedRows(): JSONArray = completed?.optJSONArray("runs") ?: JSONArray()

    private fun renderCompleted() {
        content.removeAllViews()
        section("今日已完成")
        if (completedLoading && completed == null) {
            content.addView(Ui.text(this, "正在加载今天的完成记录…", 13f, Ui.MUTED))
            return
        }
        if (completedError.isNotEmpty() && completed == null) {
            content.addView(Ui.text(this, "记录加载失败：$completedError", 13f, Ui.FAIL))
            content.addView(Ui.spacer(this, 10))
            content.addView(Ui.button(this, "重试").apply { setOnClickListener { loadCompleted(silent = false) } })
            return
        }
        val rows = completedRows()
        if (rows.length() == 0) {
            content.addView(
                Ui.text(this, "今天还没有跑完的用例。跑完一条后会出现在这里，可点开看详情并复测。", 13f, Ui.MUTED)
            )
            content.addView(Ui.spacer(this, 12))
            return
        }
        for (i in 0 until rows.length()) {
            rows.optJSONObject(i)?.let { content.addView(runCard(it, compact = true)) }
            content.addView(Ui.spacer(this, 10))
        }
        if (completedError.isNotEmpty()) {
            content.addView(Ui.text(this, "刷新失败：$completedError（显示的是上次结果）", 11f, Ui.WARN))
        }
    }

    // ---- 记录：我的全部历史（跨项目 / 版本） -------------------------------
    private fun loadMyRuns(silent: Boolean) {
        if (myRunsLoading) return
        val personId = Config.personId(this)
        if (personId <= 0) return
        if (silent && System.currentTimeMillis() - myRunsAt < 15_000L && myRuns != null) return
        myRunsLoading = true
        val projectId = filterProjectId
        val versionId = filterVersionId
        val key = "$projectId|$versionId"
        if (!silent && tab == TAB_RECORDS) renderPage()
        Thread {
            if (System.currentTimeMillis() - catalogAt > 300_000L || versionsCatalog.length() == 0) {
                val versions = runCatching { Api.versions(this) }.getOrNull()
                if (versions != null) versionsCatalog = versions
                val projects = runCatching { Api.projects(this) }.getOrNull()
                if (projects != null) projectsCatalog = projects
                if (versions != null || projects != null) catalogAt = System.currentTimeMillis()
            }
            try {
                val json = Api.myRuns(this, personId, projectId, versionId)
                runOnUiThread {
                    if (key != "$filterProjectId|$filterVersionId") {
                        myRunsLoading = false
                        loadMyRuns(silent = false)
                        return@runOnUiThread
                    }
                    myRunsLoading = false
                    myRunsError = ""
                    myRuns = json
                    myRunsAt = System.currentTimeMillis()
                    if (tab == TAB_RECORDS) renderPage()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    if (key != "$filterProjectId|$filterVersionId") {
                        myRunsLoading = false
                        loadMyRuns(silent = false)
                        return@runOnUiThread
                    }
                    myRunsLoading = false
                    myRunsError = Api.friendly(e)
                    if (tab == TAB_RECORDS) renderPage()
                }
            }
        }.start()
    }

    private fun myRunRows(): JSONArray = myRuns?.optJSONArray("results") ?: JSONArray()

    private fun renderRecords() {
        content.removeAllViews()
        section("记录")
        val pending = ResultQueue.all(this)
        if (pending.isNotEmpty()) {
            section("待同步（${pending.size}）")
            for (item in pending) {
                val card = Ui.card(this)
                card.addView(
                    Ui.text(this, Runs.statusLabel(item.status), 12f, Runs.statusColor(item.status), true)
                )
                card.addView(Ui.text(this, item.caseTitle.ifEmpty { "（用例已删除）" }, 15f, Ui.TEXT, true))
                card.addView(
                    Ui.text(
                        this,
                        "跑完于 ${Runs.dateTime(item.queuedAt / 1000.0)} · 联网后自动补传",
                        11f, Ui.MUTED
                    )
                )
                if (item.lastError.isNotEmpty()) {
                    card.addView(Ui.text(this, "上次补传失败：${item.lastError}", 10f, Ui.WARN))
                }
                content.addView(card)
                content.addView(Ui.spacer(this, 10))
            }
        }

        section("我的全部记录")
        content.addView(
            Ui.text(this, "跨项目、跨版本；只显示你本人跑过的。可点开看视频、翻这条用例的历次并复测。", 11f, Ui.MUTED)
        )
        content.addView(Ui.spacer(this, 8))
        content.addView(recordFilters())
        content.addView(Ui.spacer(this, 6))

        if (myRunsLoading && myRuns == null) {
            content.addView(Ui.text(this, "正在加载我的记录…", 13f, Ui.MUTED))
            return
        }
        if (myRunsError.isNotEmpty() && myRuns == null) {
            content.addView(Ui.text(this, "记录加载失败：$myRunsError", 13f, Ui.FAIL))
            content.addView(Ui.spacer(this, 10))
            content.addView(Ui.button(this, "重试").apply { setOnClickListener { loadMyRuns(silent = false) } })
            return
        }
        val rows = myRunRows()
        if (rows.length() == 0) {
            val filtered = filterProjectId > 0 || filterVersionId > 0
            content.addView(
                Ui.text(
                    this,
                    if (filtered) "当前筛选下没有记录。点上面的项目 / 版本可切回「全部」。"
                    else "还没有记录。跑完第一条后会出现在这里，点开可看视频、翻历次并发起复测。",
                    13f, Ui.MUTED
                )
            )
            content.addView(Ui.spacer(this, 12))
            return
        }
        val total = myRuns?.optInt("total") ?: rows.length()
        val countLine = if (total > rows.length()) "共 $total 条，显示最近 ${rows.length()} 条" else "共 $total 条"
        content.addView(Ui.text(this, countLine, 11f, Ui.MUTED))
        content.addView(Ui.spacer(this, 4))
        for (i in 0 until rows.length()) {
            rows.optJSONObject(i)?.let { content.addView(runCard(it, compact = false)) }
            content.addView(Ui.spacer(this, 10))
        }
        if (myRunsError.isNotEmpty()) {
            content.addView(Ui.text(this, "刷新失败：$myRunsError（显示的是上次结果）", 11f, Ui.WARN))
        }
    }

    /** 项目 / 版本筛选条：默认全部，只影响「我的全部记录」。 */
    private fun recordFilters(): LinearLayout {
        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        val projectName = if (filterProjectId <= 0) "全部" else projectNameById(filterProjectId)
        val versionRow = versionRow(filterVersionId)
        val versionName = if (filterVersionId <= 0) "全部"
        else {
            val name = versionRow?.optString("name").orEmpty()
            if (name.isEmpty()) "#$filterVersionId" else name
        }
        row.addView(filterChip("项目：$projectName") { pickProjectFilter() },
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 8), 1))
        row.addView(filterChip("版本：$versionName") { pickVersionFilter() },
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        return row
    }

    private fun filterChip(label: String, onClick: () -> Unit): TextView =
        Ui.text(this, label, 12f, Ui.TEXT, true).apply {
            isSingleLine = true
            ellipsize = TextUtils.TruncateAt.END
            gravity = Gravity.CENTER
            setPadding(Ui.dp(this@TaskActivity, 10), Ui.dp(this@TaskActivity, 7),
                Ui.dp(this@TaskActivity, 10), Ui.dp(this@TaskActivity, 7))
            background = Ui.rounded(0xFFECEFF3.toInt(), Ui.dp(this@TaskActivity, 16))
            setOnClickListener { onClick() }
        }

    private fun pickProjectFilter() {
        val names = ArrayList<String>()
        val ids = ArrayList<Int>()
        names.add("全部项目")
        ids.add(0)
        for (i in 0 until projectsCatalog.length()) {
            val row = projectsCatalog.optJSONObject(i) ?: continue
            val id = row.optInt("id")
            if (id <= 0) continue
            names.add(row.optString("name").ifEmpty { "#$id" })
            ids.add(id)
        }
        if (names.size == 1) {
            names.add("（项目列表没取到，可稍后重试）")
        }
        val checked = ids.indexOf(filterProjectId).coerceAtLeast(0)
        AlertDialog.Builder(this)
            .setTitle("按项目筛选")
            .setSingleChoiceItems(names.toTypedArray(), checked) { dialog, which ->
                dialog.dismiss()
                if (which >= ids.size) return@setSingleChoiceItems
                filterProjectId = ids[which]
                // 版本必须属于所选项目，否则清掉版本筛选。
                if (filterVersionId > 0 && filterProjectId > 0 &&
                    (versionRow(filterVersionId)?.optInt("project_id") ?: 0) != filterProjectId
                ) {
                    filterVersionId = 0
                }
                loadMyRuns(silent = false)
                renderPage()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun pickVersionFilter() {
        val names = ArrayList<String>()
        val ids = ArrayList<Int>()
        names.add("全部版本")
        ids.add(0)
        for (i in 0 until versionsCatalog.length()) {
            val row = versionsCatalog.optJSONObject(i) ?: continue
            val id = row.optInt("id")
            if (id <= 0) continue
            val pid = row.optInt("project_id")
            if (filterProjectId > 0 && pid != filterProjectId) continue
            val project = row.optString("project_name")
            val name = row.optString("name").ifEmpty { "#$id" }
            names.add(if (project.isEmpty()) name else "$project · $name")
            ids.add(id)
        }
        if (names.size == 1) {
            names.add("（版本列表没取到，可稍后重试）")
        }
        val checked = ids.indexOf(filterVersionId).coerceAtLeast(0)
        AlertDialog.Builder(this)
            .setTitle("按版本筛选")
            .setSingleChoiceItems(names.toTypedArray(), checked) { dialog, which ->
                dialog.dismiss()
                if (which >= ids.size) return@setSingleChoiceItems
                filterVersionId = ids[which]
                loadMyRuns(silent = false)
                renderPage()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun versionRow(versionId: Int): JSONObject? {
        if (versionId <= 0) return null
        for (i in 0 until versionsCatalog.length()) {
            val row = versionsCatalog.optJSONObject(i) ?: continue
            if (row.optInt("id") == versionId) return row
        }
        return null
    }

    private fun projectNameOf(versionId: Int): String =
        versionRow(versionId)?.optString("project_name").orEmpty()

    private fun projectNameById(projectId: Int): String {
        for (i in 0 until projectsCatalog.length()) {
            val row = projectsCatalog.optJSONObject(i) ?: continue
            if (row.optInt("id") == projectId) {
                return row.optString("name").ifEmpty { "#$projectId" }
            }
        }
        return "#$projectId"
    }

    /** 一行记录来自哪个项目、哪个版本；跨项目混在一起时靠它分辨。 */
    private fun originText(row: JSONObject): String {
        val versionId = row.optInt("version_id")
        val project = projectNameOf(versionId)
        val version = row.optString("version_name").ifEmpty {
            versionRow(versionId)?.optString("name").orEmpty()
        }
        return when {
            project.isNotEmpty() && version.isNotEmpty() -> "$project · $version"
            project.isNotEmpty() -> project
            version.isNotEmpty() -> "版本 $version"
            else -> ""
        }
    }

    /** 已完成 / 记录共用的一行；点开进详情（视频 + 历次 + 再测一次）。 */
    private fun runCard(row: JSONObject, compact: Boolean): LinearLayout {
        val card = Ui.card(this)
        val top = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val status = row.optString("status")
        top.addView(Ui.tag(this, Runs.statusLabel(status), Runs.statusColor(status)))
        val attempts = row.optInt("attempts")
        if (attempts > 1) {
            top.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 6), 1))
            top.addView(Ui.tag(this, "已复测 ${attempts - 1} 次", Ui.ACCENT))
        }
        top.addView(
            LinearLayout(this),
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        )
        if (!row.optBoolean("is_latest")) top.addView(Ui.text(this, "历史", 11f, Ui.MUTED))
        card.addView(top)

        card.addView(Ui.spacer(this, 8))
        card.addView(Ui.text(this, Runs.title(row).ifEmpty { "（用例已删除）" }, 16f, Ui.TEXT, true))
        val origin = originText(row)
        if (origin.isNotEmpty()) card.addView(Ui.text(this, origin, 11f, Ui.MUTED))
        val ended = row.optDouble("ended_at", 0.0)
        card.addView(
            Ui.text(
                this,
                "完成于 ${Runs.clock(ended)} · 用时 ${Runs.duration(row.optDouble("duration_s", -1.0))}",
                12f, Ui.MUTED
            )
        )
        if (!compact) {
            val station = row.optString("station")
            if (station.isNotEmpty()) card.addView(Ui.text(this, station, 12f, Ui.MUTED))
        }
        val attemptText = Runs.attemptText(row.optInt("attempt"), attempts)
        if (attemptText.isNotEmpty()) card.addView(Ui.text(this, attemptText, 11f, Ui.MUTED))
        card.addView(Ui.spacer(this, 8))
        val open = Ui.button(this, "看详情 / 再测一次", 0xFFECEFF3.toInt(), Ui.TEXT)
        open.setOnClickListener { openDetail(row) }
        card.addView(open)
        return card
    }

    private fun openDetail(row: JSONObject) {
        // 详情页要显示「项目 · 版本」，项目名由版本目录补进去（服务端结果行只有 version_name）。
        val extra = JSONObject(row.toString())
        extra.put("project_name", projectNameOf(row.optInt("version_id")))
        startActivity(
            Intent(this, RecordDetailActivity::class.java)
                .putExtra("run", extra.toString())
        )
    }

    // ---- 我的 -------------------------------------------------------------
    private fun renderMine() {
        content.removeAllViews()
        section("我的")

        val account = Ui.card(this)
        account.addView(Ui.text(this, "服务器与口令", 13f, Ui.MUTED))
        account.addView(Ui.text(this, Config.baseUrl(this).ifEmpty { "未填写" }, 15f, Ui.TEXT, true))
        account.addView(Ui.text(this, "口令 ${Config.token(this)}", 12f, Ui.MUTED))
        account.addView(Ui.spacer(this, 10))
        account.addView(Ui.button(this, "修改服务器 / 口令", 0xFFECEFF3.toInt(), Ui.TEXT).apply {
            setOnClickListener {
                startActivity(
                    Intent(this@TaskActivity, SetupActivity::class.java)
                        .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK)
                )
                finish()
            }
        })
        content.addView(account)
        content.addView(Ui.spacer(this, 10))

        content.addView(linkCard())
        content.addView(Ui.spacer(this, 10))
        content.addView(stationCard())
        content.addView(Ui.spacer(this, 10))
        content.addView(recorderCard())
        content.addView(Ui.spacer(this, 10))
        content.addView(personCard())
        content.addView(Ui.spacer(this, 10))
        content.addView(versionCard())
        content.addView(Ui.spacer(this, 12))
    }

    private fun linkCard(): LinearLayout {
        val card = Ui.card(this)
        val head = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        head.addView(Ui.text(this, "连接状态", 13f, Ui.MUTED))
        head.addView(
            LinearLayout(this),
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        )
        val snap = snapshot
        if (snap != null) {
            head.addView(
                Ui.text(
                    this,
                    SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date(snap.checkedAt)) + " · 自动刷新",
                    10f, Ui.MUTED
                )
            )
        }
        card.addView(head)

        card.addView(
            linkRow(
                "服务器",
                when {
                    snap == null -> "检查中"
                    snap.serverOk -> "已连接"
                    else -> "未连接"
                },
                when {
                    snap == null -> Ui.MUTED
                    snap.serverOk -> Ui.OK
                    else -> Ui.FAIL
                },
                if (snap == null) "" else snap.serverDetail
            )
        )
        val unknown = snap == null || !snap.serverOk || !snap.stationFound
        card.addView(
            linkRow(
                "采集盒子",
                when {
                    snap == null -> "检查中"
                    unknown -> "未知"
                    snap.agentOnline -> "在线"
                    else -> "离线"
                },
                when {
                    snap == null || unknown -> Ui.MUTED
                    snap.agentOnline -> Ui.OK
                    else -> Ui.FAIL
                },
                when {
                    snap == null -> ""
                    !snap.stationFound -> "服务端找不到本工位，无法确认"
                    snap.device.isEmpty() -> ""
                    else -> "设备号 ${snap.device}"
                }
            )
        )
        val choiceOff = Config.recorderChoice(this) == ""
        val recorderValue = when {
            snap == null -> "检查中"
            unknown -> "未知"
            choiceOff -> "本次不录（已选）"
            snap.recorderLabel.isNotEmpty() ->
                "${snap.recorderLabel}（${if (snap.recorderOnline) "在线" else "离线"}）"
            snap.recorderOnline -> "在线"
            else -> "离线"
        }
        val recorderColor = when {
            snap == null || unknown -> Ui.MUTED
            choiceOff -> Ui.MUTED
            snap.recorderOnline -> Ui.OK
            else -> Ui.FAIL
        }
        val recorderNote = when {
            snap == null || unknown -> ""
            choiceOff -> "本次开跑不会生成视频；可在下面「录制手机」里改"
            snap.recorderDetail.isNotEmpty() && !snap.recorderOnline ->
                "${snap.recorderDetail}；本次不会录制视频"
            snap.recorderDetail.isNotEmpty() -> snap.recorderDetail
            !snap.recorderOnline -> "本次不会录制视频（结果照常提交，事后无法回看）。"
            else -> ""
        }
        card.addView(linkRow("录制端", recorderValue, recorderColor, recorderNote))
        val problem = LinkStatus.problemLine(snap)
        if (problem != null) {
            card.addView(
                Ui.text(this, problem, 11f, Ui.WARN).apply {
                    setPadding(0, Ui.dp(this@TaskActivity, 6), 0, 0)
                }
            )
        }
        return card
    }

    private fun linkRow(name: String, value: String, color: Int, note: String): LinearLayout {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, Ui.dp(this@TaskActivity, 6), 0, 0)
        }
        val line = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        line.addView(View(this).apply {
            setBackground(Ui.rounded(color, Ui.dp(this@TaskActivity, 4)))
            layoutParams = LinearLayout.LayoutParams(Ui.dp(this@TaskActivity, 7), Ui.dp(this@TaskActivity, 7))
        })
        line.addView(Ui.text(this, name, 12f, Ui.MUTED).apply {
            layoutParams = LinearLayout.LayoutParams(Ui.dp(this@TaskActivity, 74), LinearLayout.LayoutParams.WRAP_CONTENT)
                .apply { leftMargin = Ui.dp(this@TaskActivity, 6) }
        })
        line.addView(Ui.text(this, value, 12f, color, true))
        box.addView(line)
        if (note.isNotEmpty()) {
            box.addView(Ui.text(this, note, 11f, Ui.MUTED).apply {
                setPadding(Ui.dp(this@TaskActivity, 13), 0, 0, 0)
            })
        }
        return box
    }

    private fun stationCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "工位", 13f, Ui.MUTED))
        val name = Config.stationName(this).ifEmpty { "未选工位" }
        card.addView(Ui.text(this, name, 17f, Ui.TEXT, true))
        val snap = snapshot
        if (snap != null) {
            if (snap.device.isNotEmpty()) {
                card.addView(Ui.text(this, "采集设备号 ${snap.device}", 12f, Ui.MUTED))
            }
            val badges = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                setPadding(0, Ui.dp(this@TaskActivity, 4), 0, 0)
            }
            badges.addView(
                Ui.tag(this, if (snap.agentOnline) "采集在线" else "采集离线", if (snap.agentOnline) Ui.OK else Ui.FAIL)
            )
            card.addView(badges)
            if (!snap.agentOnline) {
                card.addView(
                    Ui.text(this, "缺采集：本次跑完没有性能数据（FPS / 内存等为空），视频不受影响。", 11f, Ui.WARN)
                        .apply { setPadding(0, Ui.dp(this@TaskActivity, 6), 0, 0) }
                )
            }
        }
        card.addView(
            Ui.text(
                this,
                "换工位只换采集端；录制手机在开跑前单独选，不受工位影响。",
                11f, Ui.MUTED
            ).apply { setPadding(0, Ui.dp(this@TaskActivity, 4), 0, 0) }
        )
        card.addView(Ui.spacer(this, 10))
        card.addView(Ui.button(this, "换工位", 0xFFECEFF3.toInt(), Ui.TEXT).apply {
            setOnClickListener {
                startActivity(Intent(this@TaskActivity, StationPickerActivity::class.java))
            }
        })
        return card
    }

    /** 录制手机：开跑前独立选，默认 / 不录 / 按名字挑在线设备。 */
    private fun recorderCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "录制手机", 13f, Ui.MUTED))
        card.addView(Ui.text(this, RecorderChoice.summary(this), 15f, Ui.TEXT, true))
        card.addView(
            Ui.text(
                this,
                "开跑前也可改；列表按名字、在线状态、最近心跳展示，可跨工位。",
                11f, Ui.MUTED
            )
        )
        card.addView(Ui.spacer(this, 10))
        card.addView(Ui.button(this, "选择录制手机", 0xFFECEFF3.toInt(), Ui.TEXT).apply {
            setOnClickListener {
                RecorderChoice.pick(this@TaskActivity) { renderMine() }
            }
        })
        return card
    }

    private fun personCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "人员", 13f, Ui.MUTED))
        card.addView(Ui.text(this, Config.personName(this).ifEmpty { "未选人员" }, 17f, Ui.TEXT, true))
        card.addView(Ui.spacer(this, 10))
        card.addView(Ui.button(this, "重选人员", 0xFFECEFF3.toInt(), Ui.TEXT).apply {
            setOnClickListener {
                Config.clearPerson(this@TaskActivity)
                startActivity(Intent(this@TaskActivity, PersonPickerActivity::class.java))
            }
        })
        return card
    }

    private fun versionCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(
            Ui.text(this, "当前版本 v${Update.currentName()}（${Update.currentCode()}）", 13f, Ui.TEXT, true)
        )
        val hint = Ui.text(this, "更新由服务端判定；断网或服务端异常时不会拦你干活。", 11f, Ui.MUTED)
        card.addView(hint)
        card.addView(Ui.text(this, "检查更新", 12f, Ui.ACCENT, true).apply {
            setPadding(0, Ui.dp(this@TaskActivity, 8), 0, 0)
            setOnClickListener { checkUpdate(hint) }
        })
        return card
    }

    private fun checkUpdate(hint: TextView) {
        if (!Config.hasServer(this)) {
            hint.text = "先连接服务器再检查更新"
            return
        }
        hint.text = "正在检查…"
        Update.maybeCheck(this, force = true) { info, must ->
            if (info == null) {
                hint.text = "已是最新版本（v${Update.currentName()}）"
                return@maybeCheck
            }
            hint.text = "发现新版本 v${info.latestName}${if (must) "（强制）" else ""}"
            val builder = AlertDialog.Builder(this)
                .setTitle(if (must) "当前版本已停止使用" else "发现新版本 v${info.latestName}")
                .setMessage(
                    (if (must) "需更新到 v${info.latestName} 才能继续执行。\n\n" else "") +
                        (if (info.notes.isEmpty()) "是否现在更新？" else info.notes)
                )
                .setPositiveButton("立即更新") { _, _ -> Update.promptInstall(this, info) }
            if (!must) builder.setNegativeButton("稍后", null)
            builder.setCancelable(!must).show()
        }
    }

    // ---- 公共 -------------------------------------------------------------
    /** 只有服务端明确判定强制更新时才出现；不拦列表浏览，只拦开始执行。 */
    private fun renderUpdateBanner() {
        updateHost.removeAllViews()
        if (tab != TAB_TASKS) return
        val info = Update.blocking ?: return
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = Ui.rounded(0xFFFFEBEE.toInt(), Ui.dp(this@TaskActivity, 6))
            setPadding(Ui.dp(this@TaskActivity, 10), Ui.dp(this@TaskActivity, 6),
                Ui.dp(this@TaskActivity, 10), Ui.dp(this@TaskActivity, 6))
        }
        box.addView(
            Ui.text(this, "当前版本 v${Update.currentName()} 已停止使用，需更新到 v${info.latestName}", 11f, Ui.FAIL, true)
        )
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        row.addView(
            Ui.text(this, "更新前无法开始新的执行（正在进行的执行不受影响）。", 10f, Ui.MUTED).apply {
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            }
        )
        row.addView(Ui.text(this, " 立即更新 ", 11f, Ui.ACCENT, true).apply {
            setPadding(Ui.dp(this@TaskActivity, 8), Ui.dp(this@TaskActivity, 2), 0, Ui.dp(this@TaskActivity, 2))
            setOnClickListener { Update.promptInstall(this@TaskActivity, info) }
        })
        box.addView(row)
        updateHost.addView(box)
    }

    private fun showError(message: String) {
        content.removeAllViews()
        content.addView(Ui.text(this, message, 14f, Ui.FAIL))
        content.addView(Ui.spacer(this, 12))
        content.addView(Ui.button(this, "重试").apply { setOnClickListener { refresh(false) } })
        content.addView(Ui.spacer(this, 8))
        content.addView(
            Ui.text(this, "断网时仍可继续查看已加载内容；结果会先存本地，联网后自动补传。", 12f, Ui.MUTED)
        )
    }

    // ---- connection status ----------------------------------------------
    private fun refreshStatus() {
        if (statusLoading) return
        if (Config.stationId(this) <= 0) return
        statusLoading = true
        statusPanel.update(snapshot, true)
        val before = snapshot
        LinkStatus.load(this) { snap ->
            statusLoading = false
            snapshot = snap
            statusPanel.update(snapshot, false)
            // 状态没变化就不重建「我的」，避免每 15 s 把页面顶回顶部。
            if (tab == TAB_MINE && snap != before) renderMine()
        }
    }

    private fun section(title: String) {
        val tv = Ui.text(this, title, 13f, Ui.MUTED, true)
        tv.setPadding(Ui.dp(this, 4), Ui.dp(this, 10), 0, Ui.dp(this, 6))
        content.addView(tv)
    }

    private fun openCase(case: JSONObject?, runId: String, startedAt: Double, caseId: Int, assignmentId: Int) {
        startActivity(
            Intent(this, CaseActivity::class.java).apply {
                putExtra("case", case?.toString() ?: "{}")
                putExtra("run_id", runId)
                putExtra("started_at", startedAt)
                putExtra("case_id", if (caseId > 0) caseId else case?.optInt("id") ?: 0)
                putExtra("assignment_id", assignmentId)
            }
        )
    }

    // ---- badge -----------------------------------------------------------
    private fun updateBadge() {
        val pending = ResultQueue.count(this)
        if (pending > 0) {
            badge.text = "  待同步 $pending 条  "
            badge.setTextColor(Ui.WARN)
            badge.background = Ui.rounded(0x14B26A00, Ui.dp(this, 4))
        } else {
            badge.text = "  已全部同步  "
            badge.setTextColor(Ui.MUTED)
            badge.background = Ui.rounded(0x146B7280, Ui.dp(this, 4))
        }
    }

    override fun onQueueChanged(remaining: Int, delivered: Int, lastError: String) {
        updateBadge()
        if (delivered > 0) {
            Toast.makeText(this, "已补传 $delivered 条结果", Toast.LENGTH_SHORT).show()
            refresh(silent = true)
        }
    }

    // ---- helpers ---------------------------------------------------------
    private fun priorityLabel(priority: Int) = when (priority) {
        1 -> "高优先级"
        3 -> "低优先级"
        else -> "中优先级"
    }

    private fun priorityColor(priority: Int) = when (priority) {
        1 -> Ui.FAIL
        3 -> Ui.MUTED
        else -> Ui.WARN
    }

    private fun hhmm(epoch: Double): String =
        if (epoch <= 0) "--:--"
        else SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date((epoch * 1000).toLong()))

    private fun date(epoch: Double): String =
        SimpleDateFormat("MM-dd HH:mm", Locale.getDefault()).format(Date((epoch * 1000).toLong()))
}
