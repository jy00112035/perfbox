package com.youdoo.perfbox.executor

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.widget.LinearLayout
import android.widget.ScrollView
import org.json.JSONArray
import org.json.JSONObject

/** Person list from GET /api/test/bootstrap（首次引导第 3 步，姓名即身份，无密码）。 */
class PersonPickerActivity : Activity() {
    private lateinit var connHost: LinearLayout
    private lateinit var content: LinearLayout

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = Ui.screen(this)
        root.addView(Ui.header(this, "选择执行人", "第 3 步 / 共 3 步 · 结果记在这个名字下"))

        val body = Ui.body(this)
        body.addView(Ui.stepBanner(this, 3, 3, "选你本人：之后跑的每条结果都记在这个名字下。"))
        connHost = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        body.addView(connHost)

        val links = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, Ui.dp(this@PersonPickerActivity, 2), 0, Ui.dp(this@PersonPickerActivity, 10))
        }
        val backStation = Ui.text(this, "← 改工位", 12f, Ui.ACCENT).apply {
            setOnClickListener { goStation() }
        }
        links.addView(backStation)
        links.addView(
            LinearLayout(this),
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        )
        links.addView(Ui.text(this, "改服务器 / 口令", 12f, Ui.ACCENT).apply {
            setOnClickListener { editServer() }
        })
        body.addView(links)

        content = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        body.addView(content)

        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        setContentView(root)
        load()
    }

    private fun goStation() {
        startActivity(
            Intent(this, StationPickerActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK)
        )
        finish()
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
        content.addView(Ui.text(this, "正在加载人员…", 13f, Ui.MUTED))
        Thread {
            try {
                // 列表请求不重试：连不上就立刻显形，别让人干等。
                val json = Api.getJson(this, "/api/test/bootstrap", retries = 0)
                runOnUiThread {
                    val count = json.optJSONArray("persons")?.length() ?: 0
                    setConn(true, "已连接 ${Config.baseUrl(this)} · 人员 $count 人")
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
        val persons = json.optJSONArray("persons") ?: JSONArray()
        if (persons.length() == 0) {
            content.addView(
                Ui.text(this, "服务端还没有登记人员，请先在管理页「工位 / 人员」里创建。", 14f, Ui.MUTED)
            )
            content.addView(Ui.spacer(this, 12))
            content.addView(Ui.button(this, "重试").apply { setOnClickListener { load() } })
            return
        }
        val current = Config.personId(this)
        for (i in 0 until persons.length()) {
            val p = persons.optJSONObject(i) ?: continue
            val id = p.optInt("id")
            val name = p.optString("name")
            val code = p.optString("code")

            val card = Ui.card(this)
            card.addView(Ui.text(this, name, 17f, Ui.TEXT, true))
            if (code.isNotEmpty()) card.addView(Ui.text(this, "工号 $code", 12f, Ui.MUTED))
            if (id == current) {
                card.addView(Ui.spacer(this, 6))
                card.addView(Ui.text(this, "当前执行人", 12f, Ui.ACCENT))
            }
            card.setOnClickListener {
                Config.setPerson(this, id, name)
                startActivity(
                    Intent(this, TaskActivity::class.java)
                        .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK)
                )
                finish()
            }
            content.addView(card)
            content.addView(Ui.spacer(this, 10))
        }
    }

    private fun showError(message: String) {
        content.removeAllViews()
        content.addView(Ui.text(this, message, 14f, Ui.FAIL))
        content.addView(Ui.spacer(this, 12))
        content.addView(Ui.button(this, "重试").apply { setOnClickListener { load() } })
    }
}
