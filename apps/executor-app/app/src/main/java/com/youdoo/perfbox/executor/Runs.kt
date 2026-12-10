package com.youdoo.perfbox.executor

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** 记录行的统一展示口径（已完成列表 / 记录页 / 详情页共用）。 */
object Runs {
    fun statusLabel(status: String): String = when (status) {
        "pass" -> "pass 通过"
        "fail" -> "fail 失败"
        "skip" -> "skip 暂缓"
        "blocked" -> "blocked 阻塞"
        "duplicate" -> "dup 重复"
        "running" -> "执行中"
        "voided" -> "已作废"
        else -> status.ifEmpty { "未知" }
    }

    fun statusColor(status: String): Int = when (status) {
        "pass" -> Ui.OK
        "fail" -> Ui.FAIL
        "skip", "voided" -> Ui.SKIP
        "blocked" -> Ui.WARN
        "duplicate" -> 0xFF6D28D9.toInt()
        "running" -> Ui.ACCENT
        else -> Ui.MUTED
    }

    /** "1:05"；空值返回 "--:--"。 */
    fun duration(seconds: Double?): String {
        if (seconds == null || seconds < 0) return "--:--"
        val total = seconds.toInt()
        return String.format(Locale.getDefault(), "%d:%02d", total / 60, total % 60)
    }

    fun clock(epoch: Double?): String =
        if (epoch == null || epoch <= 0) "--:--"
        else SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date((epoch * 1000).toLong()))

    fun dateTime(epoch: Double?): String =
        if (epoch == null || epoch <= 0) "--"
        else SimpleDateFormat("MM-dd HH:mm", Locale.getDefault()).format(Date((epoch * 1000).toLong()))

    /** "第 2 次 · 共 3 次"；接口没给就返回空串。 */
    fun attemptText(attempt: Int, attempts: Int): String = when {
        attempt <= 0 -> ""
        attempts > 1 -> "第 $attempt 次 · 共 $attempts 次"
        else -> ""
    }

    /** 服务端返回的行：completed 是扁平字段，history 里 case 是对象。 */
    fun title(row: org.json.JSONObject): String =
        row.optString("title").ifEmpty { row.optJSONObject("case")?.optString("title") ?: "" }

    fun caseId(row: org.json.JSONObject): Int =
        if (row.has("case_id")) row.optInt("case_id")
        else row.optJSONObject("case")?.optInt("id") ?: 0

    /** 录制相关原因码翻成人话。 */
    fun recReasonText(reason: String): String = when (reason) {
        "recorder_offline" -> "指定的录制手机当时不在线，这次不会有视频"
        "no_recorder" -> "这次没有可用的录制手机，跑完不会有视频"
        "recorder_not_found" -> "选的录制手机不存在，已按未录制处理"
        "recorder_id_invalid" -> "录制手机参数不合法，已按未录制处理"
        else -> reason
    }

    /** 结果行里的「哪台录的」；旧 run 没有这个对象。 */
    fun recorderText(row: org.json.JSONObject): String {
        val rec = row.optJSONObject("recorder")
        val name = rec?.optString("name").orEmpty()
        if (name.isEmpty()) return "未记录（旧 run）"
        val offline = if (rec != null && !rec.optBoolean("online", true)) "（当时离线）" else ""
        return name + offline
    }
}
