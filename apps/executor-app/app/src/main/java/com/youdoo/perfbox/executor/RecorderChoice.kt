package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import org.json.JSONArray
import org.json.JSONObject

/**
 * 录制手机选择：录制端已从工位里拆出来，开跑前独立挑。
 * 默认 / 不录 / 指定某台在线录制手机；列表来自 GET /api/test/recorders?online=1。
 */
object RecorderChoice {

    fun summary(ctx: Context): String = when (val id = Config.recorderChoice(ctx)) {
        null -> "默认（沿用上次 → 工位默认 → 不录）"
        "" -> "不录（本次不生成视频）"
        else -> {
            val name = Config.recorderName(ctx)
            if (name.isEmpty()) "已选录制手机" else name
        }
    }

    /** 拉在线列表再弹选择框；拉不到就只给「默认 / 不录」，不挡流程。 */
    fun pick(activity: Activity, onChange: () -> Unit) {
        val current = Config.recorderChoice(activity)
        val ctx = activity.applicationContext
        val status = AlertDialog.Builder(activity)
            .setTitle("录制手机")
            .setMessage("正在读取在线录制手机…")
            .setNegativeButton("取消", null)
            .create()
        status.show()
        Thread {
            val list = try {
                Api.recorders(ctx, true).optJSONArray("recorders")
            } catch (e: Exception) {
                null
            }
            activity.runOnUiThread {
                status.dismiss()
                show(activity, list, current, onChange)
            }
        }.start()
    }

    private fun show(
        activity: Activity,
        recorders: JSONArray?,
        current: String?,
        onChange: () -> Unit
    ) {
        val items = ArrayList<String>()
        items.add("默认（沿用上次 → 工位默认 → 不录）")
        items.add("不录（本次不生成视频）")
        var checked = when (current) {
            null -> 0
            "" -> 1
            else -> 0
        }
        val ids = ArrayList<String>()
        ids.add("__default__")
        ids.add("")
        if (recorders != null) {
            for (i in 0 until recorders.length()) {
                val row = recorders.optJSONObject(i) ?: continue
                val id = row.optString("id")
                if (id.isEmpty()) continue
                if (id == current) checked = items.size
                ids.add(id)
                items.add(rowLabel(row))
            }
        }
        val message = if (recorders == null) {
            "在线列表没取到（网络不通或服务端异常），这次只能选默认 / 不录。"
        } else {
            "在线 ${recorders.length()} 台；station_id=0 的可跨工位用。"
        }
        AlertDialog.Builder(activity)
            .setTitle("录制手机")
            .setMessage(message)
            .setSingleChoiceItems(items.toTypedArray(), checked) { dialog, which ->
                val id = ids[which]
                if (id == "__default__") {
                    Config.setRecorderChoice(activity, null, "")
                } else if (id.isEmpty()) {
                    Config.setRecorderChoice(activity, "", "")
                } else {
                    Config.setRecorderChoice(activity, id, nameOf(recorders, id))
                }
                onChange()
                dialog.dismiss()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun nameOf(recorders: JSONArray?, id: String): String {
        if (recorders == null) return ""
        for (i in 0 until recorders.length()) {
            val row = recorders.optJSONObject(i) ?: continue
            if (row.optString("id") == id) return row.optString("name")
        }
        return ""
    }

    private fun rowLabel(row: JSONObject): String {
        val name = row.optString("name").ifEmpty { row.optString("model") }
        val parts = ArrayList<String>()
        parts.add(if (row.optBoolean("online")) "在线" else "离线")
        parts.add(ago(row.optInt("last_seen_ago_s", -1)))
        val station = row.optString("station_name")
        parts.add(if (station.isEmpty()) "未绑工位（可跨工位用）" else station)
        if (row.optBoolean("legacy")) parts.add("旧版录制端")
        return name + " · " + parts.joinToString(" · ")
    }

    private fun ago(seconds: Int): String = when {
        seconds < 0 -> "心跳未知"
        seconds < 60 -> "刚刚还在"
        seconds < 3600 -> "${seconds / 60} 分钟前还在"
        else -> "${seconds / 3600} 小时前还在"
    }
}
