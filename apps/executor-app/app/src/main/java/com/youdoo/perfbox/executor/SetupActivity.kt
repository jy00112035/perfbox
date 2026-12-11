package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Bundle
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject

/** Server address + token (protocol.md v0.4 requires ?token= on every test API call). */
class SetupActivity : Activity() {
    private lateinit var serverInput: EditText
    private lateinit var tokenInput: EditText
    private lateinit var status: TextView
    private lateinit var connectButton: Button

    /** 三项之一没配齐就算首次：只有首次才展示分步引导，配过的进来是「设置」。 */
    private val guided: Boolean
        get() = !(Config.hasServer(this) && Config.stationId(this) > 0 && Config.isLoggedIn(this))

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = Ui.screen(this)
        root.addView(
            Ui.header(
                this, "PerfBox 执行端",
                if (guided) "首次使用：3 步完成配置 · v${Update.currentName()}"
                else "连接局域网测试服务器 · v${Update.currentName()}"
            )
        )

        val body = Ui.body(this)
        if (guided) {
            body.addView(
                Ui.stepBanner(this, 1, 3, "填服务器地址和口令，下一步用账号登录；之后长期保持登录。")
            )
            body.addView(Ui.spacer(this, 12))
        }

        val card = Ui.card(this)
        card.addView(Ui.text(this, "服务端地址", 13f, Ui.MUTED))
        serverInput = Ui.editText(this, "http://192.168.20.192:8765", Config.baseUrl(this))
        card.addView(serverInput)
        card.addView(Ui.spacer(this, 10))
        card.addView(Ui.text(this, "访问 token（?token=）", 13f, Ui.MUTED))
        tokenInput = Ui.editText(this, Config.DEFAULT_TOKEN, Config.token(this))
        card.addView(tokenInput)
        card.addView(Ui.spacer(this, 6))
        card.addView(
            Ui.text(this, "地址形如 192.168.20.192:8765（内网 IP 自动补 http，域名自动补 https）；口令找测试负责人要。", 11f, Ui.MUTED)
        )
        card.addView(Ui.spacer(this, 14))
        connectButton = Ui.button(this, if (guided) "连接并继续" else "重新连接")
        card.addView(connectButton)
        body.addView(card)

        status = Ui.text(this, "", 13f, Ui.FAIL)
        status.setPadding(Ui.dp(this, 4), Ui.dp(this, 12), Ui.dp(this, 4), 0)
        body.addView(status)

        if (guided) {
            body.addView(
                Ui.text(
                    this,
                    "填错会当场显示：地址不对 →「网络不可用…」；口令不对 →「口令不对（401）」。" +
                        "照着提示改上面的输入框再点一次即可。",
                    11f, Ui.MUTED
                ).apply { setPadding(Ui.dp(this@SetupActivity, 4), Ui.dp(this@SetupActivity, 6), 0, 0) }
            )
        }

        body.addView(Ui.spacer(this, 14))
        body.addView(updateCard())

        if (Config.hasServer(this)) {
            body.addView(Ui.spacer(this, 18))
            body.addView(selectionCard())
        }

        connectButton.setOnClickListener { connect() }

        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f
            )
        )
        setContentView(root)
    }

    private fun selectionCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "当前选择", 13f, Ui.MUTED))
        val station = Config.stationName(this).ifEmpty { "未选工位" }
        val account = if (Config.isLoggedIn(this)) {
            Config.personName(this).ifEmpty { Config.username(this) }
        } else {
            "未登录"
        }
        card.addView(Ui.text(this, "$station · $account", 16f, Ui.TEXT, true))
        card.addView(Ui.spacer(this, 10))

        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        val reStation = Ui.button(this, "重选工位", 0xFFECEFF3.toInt(), Ui.TEXT)
        val reAccount = Ui.button(
            this,
            if (Config.isLoggedIn(this)) "退出登录" else "去登录",
            0xFFECEFF3.toInt(), Ui.TEXT
        )
        row.addView(
            reStation,
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                .apply { rightMargin = Ui.dp(this@SetupActivity, 8) }
        )
        row.addView(
            reAccount,
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        )
        card.addView(row)
        reStation.setOnClickListener {
            Config.clearStation(this)
            go(StationPickerActivity::class.java)
        }
        reAccount.setOnClickListener {
            if (Config.isLoggedIn(this)) {
                val token = Config.sessionToken(this)
                Thread { Api.logout(this, token) }.start()
                Config.clearSession(this)
            }
            go(LoginActivity::class.java)
        }
        return card
    }

    private fun updateCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(
            Ui.text(this, "当前版本 v${Update.currentName()}（${Update.currentCode()}）", 13f, Ui.TEXT, true)
        )
        val hint = Ui.text(this, "更新由服务端判定；断网或服务端异常时不会拦你干活。", 11f, Ui.MUTED)
        card.addView(hint)
        card.addView(Ui.text(this, "检查更新", 12f, Ui.ACCENT, true).apply {
            setPadding(0, Ui.dp(this@SetupActivity, 8), 0, 0)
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

    private fun connect() {
        val base = Config.normaliseBase(serverInput.text.toString())
        if (base == null) {
            status.setTextColor(Ui.FAIL)
            status.text = "请填写服务端地址"
            return
        }
        val token = tokenInput.text.toString().trim().ifEmpty { Config.DEFAULT_TOKEN }
        val previous = Snapshot(
            Config.baseUrl(this), Config.token(this),
            Config.stationId(this), Config.stationName(this),
            Config.personId(this), Config.personName(this)
        )
        Config.setServer(this, base, token)
        connectButton.isEnabled = false
        status.setTextColor(Ui.MUTED)
        status.text = "连接中…"

        Thread {
            try {
                // 与列表请求一致：不重试，填错/断网尽快显形（最多等一个 10 s 超时）。
                val json = Api.getJson(this, "/api/test/bootstrap", retries = 0)
                val stations = json.optJSONArray("stations")?.length() ?: 0
                val persons = json.optJSONArray("persons")?.length() ?: 0
                runOnUiThread {
                    status.setTextColor(Ui.OK)
                    status.text = "已连接：工位 $stations 个 · 人员 $persons 人"
                    connectButton.isEnabled = true
                    route()
                }
            } catch (e: Exception) {
                restore(previous)
                runOnUiThread {
                    status.setTextColor(Ui.FAIL)
                    status.text = Api.friendly(e)
                    connectButton.isEnabled = true
                }
            }
        }.start()
    }

    private fun restore(s: Snapshot) {
        Config.setServer(this, s.base, s.token)
        if (s.stationId > 0) Config.setStation(this, s.stationId, s.stationName)
        if (s.personId > 0) Config.setPerson(this, s.personId, s.personName)
    }

    private fun route() {
        val next = when {
            !Config.isLoggedIn(this) -> LoginActivity::class.java
            Config.mustChangePassword(this) -> ChangePasswordActivity::class.java
            Config.stationId(this) <= 0 -> StationPickerActivity::class.java
            else -> TaskActivity::class.java
        }
        go(next)
    }

    private fun go(cls: Class<*>) {
        startActivity(
            Intent(this, cls).addFlags(
                Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK
            )
        )
        finish()
    }

    private data class Snapshot(
        val base: String,
        val token: String,
        val stationId: Int,
        val stationName: String,
        val personId: Int,
        val personName: String
    )
}
