package com.youdoo.perfbox.executor

import android.content.Context
import android.graphics.Color
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 执行端依赖的三条链路：
 * 1. 本机 App -> Server（这次请求本身是否成功）
 * 2. Server -> 该工位采集盒子 Agent（bootstrap.stations[].agent_online）
 * 3. Server -> 该工位录制端 App（bootstrap.stations[].recorder_online）
 *
 * 服务端已有这两个字段，执行端只消费，不再新增接口字段。
 */
data class LinkSnapshot(
    val serverOk: Boolean,
    val serverDetail: String,
    val stationFound: Boolean,
    val agentOnline: Boolean,
    val recorderOnline: Boolean,
    val checkedAt: Long,
    val device: String = "",
    /** 本工位默认（或本次已选定）的那台录制手机：名字 / 机型，来自服务端 /api/test/recorders。 */
    val recorderLabel: String = "",
    val recorderDetail: String = ""
) {
    val anyDown: Boolean get() = !serverOk || !stationFound || !agentOnline || !recorderOnline
}

object LinkStatus {
    /** 一次 GET /api/test/bootstrap，不重试（离线要尽快显形）。 */
    fun load(ctx: Context, onDone: (LinkSnapshot) -> Unit) {
        val app = ctx.applicationContext
        Thread {
            val snap = try {
                val json = Api.getJson(app, "/api/test/bootstrap", retries = 0)
                val stationId = Config.stationId(app)
                var found = false
                var agent = false
                var recorder = false
                var device = ""
                val rows = json.optJSONArray("stations") ?: JSONArray()
                for (i in 0 until rows.length()) {
                    val row = rows.optJSONObject(i) ?: continue
                    if (row.optInt("id") != stationId) continue
                    found = true
                    agent = row.optBoolean("agent_online")
                    recorder = row.optBoolean("recorder_online")
                    device = row.optString("device")
                    break
                }
                val info = recorderInfo(app, stationId)
                LinkSnapshot(
                    serverOk = true,
                    serverDetail = Config.baseUrl(app),
                    stationFound = found,
                    agentOnline = agent,
                    recorderOnline = recorder,
                    checkedAt = System.currentTimeMillis(),
                    device = device,
                    recorderLabel = info.first,
                    recorderDetail = info.second
                )
            } catch (e: Exception) {
                LinkSnapshot(
                    serverOk = false,
                    serverDetail = e.message ?: "无法连接",
                    stationFound = false,
                    agentOnline = false,
                    recorderOnline = false,
                    checkedAt = System.currentTimeMillis()
                )
            }
            Handler(Looper.getMainLooper()).post { onDone(snap) }
        }.start()
    }

    /**
     * 「我的」连接状态里要能看出具体是哪台录制手机。
     *
     * 只消费服务端 /api/test/recorders 的 name/model/station_id 字段，不自己另算：
     * - 本次在「录制手机」里指定了某台 → 显示那台；
     * - 选「不录」→ 不显示设备名（界面写「本次不录」）；
     * - 默认 → 本工位绑定的录制端（station_id 匹配，可能多台，按服务端顺序全列出）。
     * 接口不可用 / 没绑定时返回空，界面退回「在线 / 离线」。
     */
    private fun recorderInfo(ctx: Context, stationId: Int): Pair<String, String> {
        if (stationId <= 0) return Pair("", "")
        val choice = Config.recorderChoice(ctx)
        if (choice == "") return Pair("", "")
        val rows = try {
            // 默认走服务端自己的工位过滤，避免客户端另算一台。
            Api.recorders(ctx, onlineOnly = false, stationId = if (choice == null) stationId else 0)
                .optJSONArray("recorders")
        } catch (e: Exception) {
            null
        } ?: return Pair("", "")
        val picked = ArrayList<JSONObject>()
        for (i in 0 until rows.length()) {
            val row = rows.optJSONObject(i) ?: continue
            if (choice != null) {
                if (row.optString("id") == choice) {
                    picked.clear()
                    picked.add(row)
                    break
                }
            } else if (row.optInt("station_id") == stationId) {
                picked.add(row)
            }
        }
        if (picked.isEmpty()) return Pair("", "")
        val names = picked.mapNotNull { row ->
            val name = row.optString("name")
            val model = row.optString("model")
            when {
                name.isNotEmpty() && model.isNotEmpty() && !name.contains(model) -> "$name（$model）"
                name.isNotEmpty() -> name
                model.isNotEmpty() -> model
                else -> null
            }
        }.distinct()
        if (names.isEmpty()) return Pair("", "")
        val first = picked.first()
        val parts = ArrayList<String>()
        val model = first.optString("model")
        if (model.isNotEmpty()) parts.add("机型 $model")
        parts.add(ago(first.optInt("last_seen_ago_s", -1)))
        if (choice != null) parts.add("本次已选定")
        else if (picked.size > 1) parts.add("本工位绑定 ${picked.size} 台")
        return Pair(names.joinToString("、"), parts.joinToString(" · "))
    }

    private fun ago(seconds: Int): String = when {
        seconds < 0 -> "心跳未知"
        seconds < 60 -> "刚刚还在"
        seconds < 3600 -> "${seconds / 60} 分钟前还在"
        else -> "${seconds / 3600} 小时前还在"
    }

    /** 0 = 未知/检查中，1 = 正常，2 = 不通。 */
    fun stateOf(snap: LinkSnapshot?, which: Int): Int {
        if (snap == null) return 0
        return when (which) {
            0 -> if (snap.serverOk) 1 else 2
            else -> {
                if (!snap.serverOk || !snap.stationFound) 0
                else if (which == 1) {
                    if (snap.agentOnline) 1 else 2
                } else {
                    if (snap.recorderOnline) 1 else 2
                }
            }
        }
    }

    /** 三个都不通时合并成一句，只讲最主要的后果。 */
    fun problemLine(snap: LinkSnapshot?): String? {
        if (snap == null) return null
        if (!snap.serverOk) return "服务器断开：无法开跑，盒子与录制端状态也读不到"
        if (!snap.stationFound) return "服务端找不到本工位：性能与录制状态未知"
        val agent = snap.agentOnline
        val recorder = snap.recorderOnline
        return when {
            !agent && !recorder -> "采集和录制都不在线：本次无性能数据、也不会录制视频"
            !agent -> "采集盒子离线：本次性能数据为空"
            !recorder -> "录制端离线：本次不会录制视频"
            else -> null
        }
    }

    /** 开跑前的非阻断提示文案；无风险返回 null。 */
    fun beforeStartMessage(snap: LinkSnapshot): String? {
        if (!snap.anyDown) return null
        val lines = ArrayList<String>()
        if (!snap.serverOk) {
            lines.add("· 与服务器的连接断开：开跑大概率会直接报错。")
        } else if (!snap.stationFound) {
            lines.add("· 服务端找不到本工位：代理/盒子状态无法确认。")
        }
        if (snap.serverOk && !snap.agentOnline) {
            lines.add("· 采集盒子不在线：本次性能数据为空。")
        }
        if (snap.serverOk && !snap.recorderOnline) {
            lines.add("· 录制端 App 不在线：本次不会录制视频。")
        }
        if (lines.isEmpty()) return null
        lines.add("")
        lines.add("可以照常开始，但上面这些后果会发生在本次执行里。")
        return lines.joinToString("\n")
    }

    /**
     * 常态只占一行的状态条：三个圆点 + 简称，右侧是检查时间与刷新入口。
     * 只有出问题时才多一行后果提示；点这一行展开/收起逐项详情。
     * 视图只建一次，之后原地更新，状态没变化时不动任何控件（不闪、不重排）。
     */
    class Panel(
        ctx: Context,
        private val withRefresh: Boolean = true,
        private val onRefresh: () -> Unit
    ) {
        private val ctx: Context = ctx
        private val dots = arrayOfNulls<View>(3)
        private val dotState = intArrayOf(-1, -1, -1)
        private val stamp: TextView
        private val problem: TextView
        private val detail: LinearLayout
        private var expanded = false
        private var detailKey = ""
        private var lastSnap: LinkSnapshot? = null

        val view: LinearLayout

        init {
            view = LinearLayout(ctx).apply {
                orientation = LinearLayout.VERTICAL
                background = Ui.rounded(Color.WHITE, Ui.dp(ctx, 8), Ui.LINE)
                setPadding(Ui.dp(ctx, 12), Ui.dp(ctx, 5), Ui.dp(ctx, 12), Ui.dp(ctx, 5))
            }
            detail = LinearLayout(ctx).apply {
                orientation = LinearLayout.VERTICAL
                visibility = View.GONE
            }

            val line = LinearLayout(ctx).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            val labels = arrayOf("服务器", "采集", "录制")
            for (i in labels.indices) {
                val dot = View(ctx).apply {
                    layoutParams = LinearLayout.LayoutParams(Ui.dp(ctx, 7), Ui.dp(ctx, 7))
                }
                dots[i] = dot
                line.addView(LinearLayout(ctx).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    setPadding(0, 0, Ui.dp(ctx, 10), 0)
                    addView(dot)
                    addView(Ui.text(ctx, labels[i], 11f, Ui.MUTED).apply {
                        isSingleLine = true
                        setPadding(Ui.dp(ctx, 4), 0, 0, 0)
                    })
                })
            }
            line.addView(
                LinearLayout(ctx),
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            )
            stamp = Ui.text(ctx, "未检查", 10f, Ui.MUTED).apply { isSingleLine = true }
            line.addView(stamp)
            if (withRefresh) {
                line.addView(Ui.text(ctx, " 刷新 ", 11f, Ui.ACCENT, true).apply {
                    setPadding(Ui.dp(ctx, 8), Ui.dp(ctx, 3), 0, Ui.dp(ctx, 3))
                    setOnClickListener { onRefresh() }
                })
            }
            line.setOnClickListener {
                expanded = !expanded
                detail.visibility = if (expanded) View.VISIBLE else View.GONE
                if (expanded) rebuildDetail(lastSnap, true)
            }
            view.addView(line)

            problem = Ui.text(ctx, "", 10f, Ui.WARN).apply { visibility = View.GONE }
            view.addView(problem)
            view.addView(detail)
        }

        fun update(snap: LinkSnapshot?, loading: Boolean) {
            lastSnap = snap
            for (i in 0..2) {
                val state = stateOf(snap, i)
                if (dotState[i] != state) {
                    dotState[i] = state
                    dots[i]?.background = Ui.rounded(
                        when (state) {
                            1 -> Ui.OK
                            2 -> Ui.FAIL
                            else -> Ui.MUTED
                        },
                        Ui.dp(ctx, 4)
                    )
                }
            }

            val text = when {
                snap != null -> SimpleDateFormat("HH:mm:ss", Locale.getDefault())
                    .format(Date(snap.checkedAt))
                loading -> "检查中…"
                else -> "未检查"
            }
            if (stamp.text.toString() != text) stamp.text = text

            val note = problemLine(snap)
            if (note == null) {
                if (problem.visibility != View.GONE) problem.visibility = View.GONE
            } else {
                val line = "$note（点状态行看详情）"
                if (problem.text.toString() != line) problem.text = line
                if (problem.visibility != View.VISIBLE) problem.visibility = View.VISIBLE
            }

            if (expanded) rebuildDetail(snap, false)
        }

        private fun rebuildDetail(snap: LinkSnapshot?, force: Boolean) {
            val key = "${snap?.serverOk}|${snap?.stationFound}|${snap?.agentOnline}|" +
                "${snap?.recorderOnline}|${snap?.serverDetail}|${snap?.device}|" +
                "${snap?.recorderLabel}|${snap?.recorderDetail}"
            if (!force && key == detailKey) return
            detailKey = key

            detail.removeAllViews()
            detail.addView(Ui.spacer(ctx, 2))
            val serverUp = snap?.serverOk == true
            detail.addView(
                row(
                    snap == null,
                    serverUp,
                    "服务器",
                    when {
                        snap == null -> "检查中…"
                        serverUp -> "已连接"
                        else -> "未连接"
                    },
                    when {
                        snap == null -> ""
                        serverUp -> snap.serverDetail
                        else -> "无法开跑，也读不到盒子与录制端状态；已提交的结果会留在本地，联网后自动补传。" +
                            "\n" + snap.serverDetail
                    }
                )
            )
            detail.addView(
                row(
                    snap == null || !serverUp || !snap.stationFound,
                    snap?.agentOnline == true,
                    "采集盒子",
                    when {
                        snap == null -> "检查中…"
                        !serverUp || !snap.stationFound -> "未知"
                        snap.agentOnline -> "在线"
                        else -> "离线"
                    },
                    when {
                        snap == null || !serverUp -> ""
                        !snap.stationFound -> "服务端找不到本工位，无法确认；本次性能数据为空。"
                        snap.agentOnline -> ""
                        else -> "本次性能数据为空（run 照常创建，只是没有 FPS / 内存 / 错误数据）。"
                    }
                )
            )
            detail.addView(
                row(
                    snap == null || !serverUp || !snap.stationFound,
                    snap?.recorderOnline == true,
                    "录制端",
                    when {
                        snap == null -> "检查中…"
                        !serverUp || !snap.stationFound -> "未知"
                        snap.recorderLabel.isNotEmpty() ->
                            "${snap.recorderLabel}（${if (snap.recorderOnline) "在线" else "离线"}）"
                        snap.recorderOnline -> "在线"
                        else -> "离线"
                    },
                    when {
                        snap == null || !serverUp -> ""
                        !snap.stationFound -> "服务端找不到本工位，无法确认；本次不会录制视频。"
                        snap.recorderDetail.isNotEmpty() && !snap.recorderOnline ->
                            "${snap.recorderDetail}；本次不会录制视频（结果照常提交，事后无法回看）。"
                        snap.recorderDetail.isNotEmpty() -> snap.recorderDetail
                        snap.recorderOnline -> ""
                        else -> "本次不会录制视频（结果照常提交，事后无法回看）。"
                    }
                )
            )
        }

        private fun row(
            unknown: Boolean,
            online: Boolean,
            name: String,
            value: String,
            note: String
        ): LinearLayout {
            val color = when {
                unknown -> Ui.MUTED
                online -> Ui.OK
                else -> Ui.FAIL
            }
            val box = LinearLayout(ctx).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(0, Ui.dp(ctx, 2), 0, Ui.dp(ctx, 2))
            }
            val line = LinearLayout(ctx).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            line.addView(View(ctx).apply {
                setBackground(Ui.rounded(color, Ui.dp(ctx, 4)))
                layoutParams = LinearLayout.LayoutParams(Ui.dp(ctx, 7), Ui.dp(ctx, 7))
            })
            line.addView(Ui.text(ctx, name, 11f, Ui.MUTED).apply {
                isSingleLine = true
                layoutParams = LinearLayout.LayoutParams(Ui.dp(ctx, 68), LinearLayout.LayoutParams.WRAP_CONTENT)
                    .apply { leftMargin = Ui.dp(ctx, 6); rightMargin = Ui.dp(ctx, 4) }
            })
            line.addView(Ui.text(ctx, value, 11f, color, true).apply { isSingleLine = true })
            box.addView(line)
            if (note.isNotEmpty()) {
                box.addView(Ui.text(ctx, note, 10f, if (unknown || online) Ui.MUTED else Ui.WARN).apply {
                    setPadding(Ui.dp(ctx, 13), Ui.dp(ctx, 1), 0, 0)
                    setLineSpacing(0f, 1f)
                })
            }
            return box
        }
    }
}
