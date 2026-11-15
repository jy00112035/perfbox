package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Bundle
import android.widget.LinearLayout
import android.widget.ScrollView
import org.json.JSONArray
import org.json.JSONObject

/** Station list from GET /api/test/bootstrap（首次引导第 2 步）。 */
class StationPickerActivity : Activity() {
    private lateinit var connHost: LinearLayout
    private lateinit var content: LinearLayout

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = Ui.screen(this)
        root.addView(Ui.header(this, "选择工位", "第 2 步 / 共 3 步 · 决定跑哪台设备、录哪路视频"))

        val body = Ui.body(this)
        body.addView(
            Ui.stepBanner(this, 2, 3, "选这台手机所在的工位：它决定执行机（Agent）和该工位的录制端。")
        )
        connHost = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        body.addView(connHost)
        body.addView(
            Ui.text(this, "← 改服务器 / 口令", 12f, Ui.ACCENT).apply {
                setPadding(0, Ui.dp(this@StationPickerActivity, 2), 0, Ui.dp(this@StationPickerActivity, 10))
                setOnClickListener { editServer() }
            }
        )
        content = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        body.addView(content)

        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        setContentView(root)
        load()
    }

    private fun editServer() {
        startActivity(
            Intent(this, SetupActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK)
        )
        finish()
    }

    private fun setConn(ok: Boolean?, text: String) {
        connHost.removeAllViews()
        connHost.addView(Ui.connRow(this, ok, text))
    }

    private fun load() {
        content.removeAllViews()
        setConn(null, "正在检查与服务器的连接…")
        content.addView(Ui.text(this, "正在加载工位…", 13f, Ui.MUTED))
        Thread {
            try {
                // 列表请求不重试：连不上就立刻显形，别让人干等。
                val json = Api.getJson(this, "/api/test/bootstrap", retries = 0)
                runOnUiThread {
                    val count = json.optJSONArray("stations")?.length() ?: 0
                    setConn(true, "已连接 ${Config.baseUrl(this)} · 工位 $count 个")
                    render(json)
                }
            } catch (e: Exception) {
                runOnUiThread {
                    setConn(false, Api.friendly(e))
                    showError(Api.friendly(e))
                }
            }
        }.start()
    }

    private fun render(json: JSONObject) {
        content.removeAllViews()
        val stations = json.optJSONArray("stations") ?: JSONArray()
        if (stations.length() == 0) {
            content.addView(
                Ui.text(this, "服务端还没有登记工位，请先在管理页「工位 / 人员」里创建。", 14f, Ui.MUTED)
            )
            content.addView(Ui.spacer(this, 12))
            content.addView(Ui.button(this, "重试").apply { setOnClickListener { load() } })
            return
        }
        val current = Config.stationId(this)
        for (i in 0 until stations.length()) {
            val st = stations.optJSONObject(i) ?: continue
            val id = st.optInt("id")
            val name = st.optString("name")
            val device = st.optString("device")
            val agent = st.optBoolean("agent_online")

            val card = Ui.card(this)
            val titleRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            titleRow.addView(Ui.text(this, name, 16f, Ui.TEXT, true))
            titleRow.addView(Ui.spacer(this, 1).apply {
                layoutParams = LinearLayout.LayoutParams(0, 1, 1f)
            })
            titleRow.addView(
                Ui.tag(this, if (agent) "Agent 在线" else "Agent 离线", if (agent) Ui.OK else Ui.MUTED)
            )
            card.addView(titleRow)
            card.addView(Ui.text(this, "采集设备 $device", 12f, Ui.MUTED))

            val badges = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                setPadding(0, Ui.dp(this@StationPickerActivity, 6), 0, 0)
            }
            badges.addView(
                Ui.tag(this, if (agent) "采集在线" else "采集离线", if (agent) Ui.OK else Ui.FAIL)
            )
            card.addView(badges)

            if (!agent) {
                card.addView(
                    Ui.text(this, "这个工位缺采集：跑了没有性能数据（录制不受影响）。", 11f, Ui.WARN).apply {
                        setPadding(0, Ui.dp(this@StationPickerActivity, 6), 0, 0)
                    }
                )
            }
            if (id == current) {
                card.addView(Ui.spacer(this, 6))
                card.addView(Ui.text(this, "当前工位", 12f, Ui.ACCENT))
            }
            card.setOnClickListener { confirmSwitch(id, name, device, agent) }
            content.addView(card)
            content.addView(Ui.spacer(this, 10))
        }
    }

    /** 换工位只换采集端；录制手机在开跑前单独选，确认框里不掺在一起。 */
    private fun confirmSwitch(id: Int, name: String, device: String, agent: Boolean) {
        val lines = ArrayList<String>()
        lines.add("采集设备：${device.ifEmpty { "未登记" }}（${if (agent) "在线" else "离线"}）")
        if (!agent) lines.add("\n换成它后：本次没有性能数据；录制手机不受影响。")
        lines.add("\n录制手机在开跑前单独选，换工位不会改它。")
        AlertDialog.Builder(this)
            .setTitle("把采集端换成「$name」？")
            .setMessage(lines.joinToString("\n"))
            .setNegativeButton("取消", null)
            .setPositiveButton("确认切换") { _, _ -> choose(id, name) }
            .show()
    }

    private fun showError(message: String) {
        content.removeAllViews()
        content.addView(Ui.text(this, message, 14f, Ui.FAIL))
        content.addView(Ui.spacer(this, 12))
        content.addView(Ui.button(this, "重试").apply { setOnClickListener { load() } })
    }

    private fun choose(id: Int, name: String) {
        Config.setStation(this, id, name)
        val next = if (Config.personId(this) > 0) TaskActivity::class.java else PersonPickerActivity::class.java
        startActivity(
            Intent(this, next).addFlags(
                Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK
            )
        )
        finish()
    }
}
