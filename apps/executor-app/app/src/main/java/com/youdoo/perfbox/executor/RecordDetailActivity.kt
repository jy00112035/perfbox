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
import android.widget.TextView
import android.widget.Toast
import android.widget.VideoView
import org.json.JSONArray
import org.json.JSONObject

/**
 * 一条已完成记录的详情：结果 / 视频 / 历次。
 *
 * 复测口径是「保留历史」：点「再测一次」只是对同一分配新开一条 run，
 * 旧的判定、性能、视频都留在历次里。
 */
class RecordDetailActivity : Activity() {
    private lateinit var body: LinearLayout
    private lateinit var historyHost: LinearLayout
    private lateinit var restartButton: android.widget.Button
    private val run = JSONObject()
    private var videoOfCurrent = ""

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        runCatching { JSONObject(intent.getStringExtra("run") ?: "{}") }.getOrNull()?.let {
            it.keys().forEach { key -> run.put(key, it.get(key)) }
        }

        val root = Ui.screen(this)
        root.addView(Ui.header(this, "记录详情", "复测会新增一条记录，旧的判定、性能、视频都保留"))
        body = Ui.body(this)
        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        setContentView(root)

        renderSummary()
        historyHost = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        body.addView(historyHost)
        renderRestart()
        loadHistory()
    }

    // ---- 顶部摘要 ---------------------------------------------------------
    private fun renderSummary() {
        val card = Ui.card(this)
        val tagRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        tagRow.addView(Ui.tag(this, Runs.statusLabel(run.optString("status")), Runs.statusColor(run.optString("status"))))
        val attempt = run.optInt("attempt")
        val attempts = run.optInt("attempts")
        val attemptText = Runs.attemptText(attempt, attempts)
        if (attemptText.isNotEmpty()) {
            tagRow.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 6), 1))
            tagRow.addView(Ui.tag(this, attemptText, Ui.MUTED))
        }
        if (attempts > 1 && run.optBoolean("is_latest")) {
            tagRow.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 6), 1))
            tagRow.addView(Ui.tag(this, "当前最新", Ui.ACCENT))
        }
        card.addView(tagRow)
        card.addView(Ui.spacer(this, 8))
        card.addView(Ui.text(this, Runs.title(run).ifEmpty { "（用例已删除）" }, 17f, Ui.TEXT, true))

        val lines = ArrayList<String>()
        val ended = run.optDouble("ended_at", 0.0)
        lines.add("完成于 ${Runs.dateTime(ended)} · 用时 ${Runs.duration(run.optDouble("duration_s", -1.0))}")
        val station = run.optString("station")
        if (station.isNotEmpty()) lines.add("工位：$station")
        val project = run.optString("project_name")
        val version = run.optString("version_name")
        if (project.isNotEmpty() || version.isNotEmpty()) {
            lines.add(
                "项目 / 版本：" + listOf(project, version).filter { it.isNotEmpty() }.joinToString(" · ")
            )
        }
        val note = run.optString("note")
        if (note.isNotEmpty()) lines.add("备注：$note")
        lines.add("录制手机：${Runs.recorderText(run)}")
        val recReason = run.optString("rec_reason")
        if (recReason.isNotEmpty()) lines.add("录制说明：${Runs.recReasonText(recReason)}")
        for (line in lines) card.addView(Ui.text(this, line, 12f, Ui.MUTED))

        body.addView(card)
        body.addView(Ui.spacer(this, 10))

        // 视频（历史行里才有完整地址；先按 has_video 占位，拿到历次后再补播放入口）
        val videoCard = Ui.card(this)
        videoCard.addView(Ui.text(this, "视频", 13f, Ui.MUTED))
        val videoPath = run.optString("video")
        val hasVideo = videoPath.isNotEmpty() || run.optBoolean("has_video")
        videoCard.addView(Ui.text(this, videoStateText(hasVideo), 13f, if (hasVideo) Ui.TEXT else Ui.MUTED))
        if (hasVideo) {
            videoCard.addView(Ui.spacer(this, 8))
            videoCard.addView(Ui.button(this, "播放视频", 0xFFECEFF3.toInt(), Ui.TEXT).apply {
                setOnClickListener {
                    val path = videoOfCurrent.ifEmpty { videoPath }
                    if (path.isEmpty()) toast("视频地址还没拿到，稍后重试") else play(path)
                }
            })
        }
        body.addView(videoCard)
        body.addView(Ui.spacer(this, 10))
    }

    private fun videoStateText(hasVideo: Boolean): String {
        val state = run.optString("video_state")
        return if (hasVideo) {
            "有视频" + if (state.isEmpty() || state == "none") "" else "（$state）"
        } else {
            "这条没有视频" + if (state.isEmpty() || state == "none") "" else "（$state）"
        }
    }

    // ---- 历次 -------------------------------------------------------------
    private fun loadHistory() {
        val caseId = Runs.caseId(run)
        historyHost.removeAllViews()
        val head = Ui.text(this, "历次记录", 13f, Ui.MUTED, true)
        head.setPadding(0, Ui.dp(this, 4), 0, Ui.dp(this, 6))
        historyHost.addView(head)
        historyHost.addView(Ui.text(this, "正在加载历次记录…", 12f, Ui.MUTED))
        if (caseId <= 0) {
            historyHost.removeAllViews()
            historyHost.addView(Ui.text(this, "这条记录缺少用例信息，无法翻历次。", 12f, Ui.MUTED))
            return
        }
        Thread {
            try {
                val json = Api.history(this, caseId, Config.personId(this))
                runOnUiThread { renderHistory(json.optJSONArray("results") ?: JSONArray()) }
            } catch (e: Exception) {
                runOnUiThread {
                    historyHost.removeAllViews()
                    historyHost.addView(Ui.text(this, "历次加载失败：${Api.friendly(e)}", 12f, Ui.FAIL))
                    historyHost.addView(Ui.spacer(this, 8))
                    historyHost.addView(
                        Ui.button(this, "重试", 0xFFECEFF3.toInt(), Ui.TEXT).apply {
                            setOnClickListener { loadHistory() }
                        }
                    )
                }
            }
        }.start()
    }

    private fun renderHistory(results: JSONArray) {
        historyHost.removeAllViews()
        val head = Ui.text(this, "这条用例的历次（${results.length()}）", 13f, Ui.MUTED, true)
        head.setPadding(0, Ui.dp(this, 4), 0, Ui.dp(this, 4))
        historyHost.addView(head)
        historyHost.addView(
            Ui.text(this, "只含这一条用例；你跨项目、跨版本的全部记录在「记录」页。", 11f, Ui.MUTED)
        )
        historyHost.addView(Ui.spacer(this, 6))
        if (results.length() == 0) {
            historyHost.addView(Ui.text(this, "还没有其他记录。", 12f, Ui.MUTED))
            return
        }
        val currentId = run.optString("run_id")
        for (i in 0 until results.length()) {
            val row = results.optJSONObject(i) ?: continue
            historyHost.addView(historyCard(row, row.optString("run_id") == currentId))
            historyHost.addView(Ui.spacer(this, 8))
            if (row.optString("run_id") == currentId) {
                videoOfCurrent = row.optString("video")
            }
        }
    }

    private fun historyCard(row: JSONObject, current: Boolean): LinearLayout {
        val card = Ui.card(this)
        val top = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        top.addView(Ui.tag(this, Runs.statusLabel(row.optString("status")), Runs.statusColor(row.optString("status"))))
        val attempt = row.optInt("attempt")
        val attempts = row.optInt("attempts")
        val attemptText = Runs.attemptText(attempt, attempts)
        if (attemptText.isNotEmpty()) {
            top.addView(LinearLayout(this), LinearLayout.LayoutParams(Ui.dp(this, 6), 1))
            top.addView(Ui.tag(this, attemptText, Ui.MUTED))
        }
        top.addView(
            LinearLayout(this),
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        )
        if (current) top.addView(Ui.text(this, "当前", 11f, Ui.ACCENT, true))
        else if (row.optBoolean("is_latest")) top.addView(Ui.text(this, "最新", 11f, Ui.ACCENT))
        card.addView(top)

        card.addView(Ui.spacer(this, 6))
        val ended = row.optDouble("ended_at", 0.0)
        card.addView(
            Ui.text(
                this,
                "${Runs.dateTime(ended)} · 用时 ${Runs.duration(row.optDouble("duration_s", -1.0))}",
                12f, Ui.MUTED
            )
        )
        val note = row.optString("note")
        if (note.isNotEmpty()) card.addView(Ui.text(this, "备注：$note", 12f, Ui.MUTED))
        val project = run.optString("project_name")
        val version = row.optString("version_name")
        if (project.isNotEmpty() || version.isNotEmpty()) {
            card.addView(
                Ui.text(
                    this,
                    "项目 / 版本：" + listOf(project, version).filter { it.isNotEmpty() }.joinToString(" · "),
                    11f, Ui.MUTED
                )
            )
        }
        val video = row.optString("video")
        if (video.isNotEmpty()) {
            card.addView(Ui.text(this, "播放视频", 12f, Ui.ACCENT, true).apply {
                setPadding(0, Ui.dp(this@RecordDetailActivity, 6), 0, 0)
                setOnClickListener { play(video) }
            })
        } else {
            card.addView(Ui.text(this, "无视频", 11f, Ui.MUTED).apply {
                setPadding(0, Ui.dp(this@RecordDetailActivity, 4), 0, 0)
            })
        }
        return card
    }

    // ---- 再测一次 ---------------------------------------------------------
    private fun renderRestart() {
        val assignmentId = run.optInt("assignment_id")
        val running = run.optString("status") == "running"
        val card = Ui.card(this)
        val hint = Ui.text(this, "", 11f, Ui.MUTED)
        restartButton = Ui.button(this, "再测一次")
        when {
            running -> hint.text = "这条还在跑，结束后才能复测；点按钮会给出提示。"
            assignmentId <= 0 -> hint.text = "这条记录没有关联分配，无法发起复测；点按钮会给出提示。"
            else -> hint.text = "复测会新增一条记录，旧的判定、性能、视频都会保留；列表里能看到「已复测 N 次」。"
        }
        card.addView(restartButton)
        card.addView(Ui.spacer(this, 8))
        card.addView(hint)
        body.addView(Ui.spacer(this, 4))
        body.addView(card)
        body.addView(Ui.spacer(this, 10))

        // 按钮始终可点；不能复测时就地说明原因，避免点了没反应。
        restartButton.setOnClickListener {
            if (running) {
                Toast.makeText(this, "这条还在跑，结束后才能复测", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            if (assignmentId <= 0) {
                Toast.makeText(this, "这条记录没有关联分配，无法发起复测", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            AlertDialog.Builder(this)
                .setTitle("再测一次")
                .setMessage("将为这条用例新开一次执行，旧记录保留。确认现在开始？")
                .setNegativeButton("取消", null)
                .setPositiveButton("开始复测") { _, _ -> doRerun(assignmentId) }
                .show()
        }
    }

    private fun doRerun(assignmentId: Int) {
        restartButton.isEnabled = false
        restartButton.text = "正在创建复测…"
        Thread {
            try {
                val resp = Api.rerun(this, assignmentId, Config.recorderChoice(this))
                runOnUiThread {
                    Toast.makeText(
                        this,
                        "已创建第 ${resp.optInt("attempt", 1)} 次执行，旧记录已保留",
                        Toast.LENGTH_SHORT
                    ).show()
                    openRun(resp)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    restartButton.isEnabled = true
                    restartButton.text = "再测一次"
                    AlertDialog.Builder(this)
                        .setTitle("复测没有开始")
                        .setMessage(Api.rerunMessage(e))
                        .setPositiveButton("知道了", null)
                        .show()
                }
            }
        }.start()
    }

    private fun openRun(resp: JSONObject) {
        startActivity(
            Intent(this, CaseActivity::class.java).apply {
                putExtra("case", (resp.optJSONObject("case") ?: JSONObject()).toString())
                putExtra("run_id", resp.optString("run_id"))
                putExtra("started_at", resp.optDouble("started_at", 0.0))
                putExtra("case_id", Runs.caseId(resp))
                putExtra("assignment_id", resp.optInt("assignment_id"))
            }
        )
        finish()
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
            toast("视频打不开：可能还在上传，稍后再试")
            dialog.dismiss()
            true
        }
        dialog.show()
        vv.setMediaController(MediaController(this).apply { setAnchorView(vv) })
        vv.setVideoURI(Uri.parse(url))
        vv.start()
    }

    private fun toast(message: String) = Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
}
