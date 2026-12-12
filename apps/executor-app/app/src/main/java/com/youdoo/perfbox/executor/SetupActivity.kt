package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.provider.Settings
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
    private lateinit var pairInput: EditText
    private lateinit var pairStatus: TextView
    private lateinit var pairButton: Button
    private lateinit var acctUser: EditText
    private lateinit var acctPass: EditText
    private lateinit var acctStatus: TextView
    private lateinit var acctButton: Button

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
                Ui.stepBanner(
                    this, 1, 3,
                    if (Config.hasDefaultServer())
                        "服务器地址已预置：输入配对码即可；也可以手工填地址和口令。"
                    else
                        "输入管理员给的配对码，或手填服务器地址和口令；之后用账号登录。"
                )
            )
            body.addView(Ui.spacer(this, 12))
        }

        body.addView(pairCard())
        body.addView(Ui.spacer(this, 12))
        body.addView(accountCard())
        body.addView(Ui.spacer(this, 12))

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

    private fun pairCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "配对码（免填 IP / 口令）", 13f, Ui.MUTED))
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = android.view.Gravity.CENTER_VERTICAL
        }
        pairInput = Ui.editText(this, "管理员生成的 8 位配对码", "")
        row.addView(pairInput, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        pairButton = Ui.button(this, "配对")
        row.addView(pairButton, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { leftMargin = Ui.dp(this@SetupActivity, 8) })
        card.addView(row)
        pairStatus = Ui.text(
            this,
            if (Config.hasDefaultServer())
                "服务器地址已预置，配一次即可长期使用；配对成功后去登录。"
            else
                "先在下面填服务端地址，再输入配对码；配对成功后去登录。",
            11f, Ui.MUTED
        )
        pairStatus.setPadding(0, Ui.dp(this, 6), 0, 0)
        card.addView(pairStatus)
        pairButton.setOnClickListener { pair() }
        return card
    }

    /** 设备账号登录：每工位一个、三端共用；不用配对码，同用途新登录踢旧设备。 */
    private fun accountCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "设备账号登录（免配对码）", 13f, Ui.MUTED))
        acctUser = Ui.editText(this, "管理员建的设备账号", "")
        card.addView(acctUser)
        card.addView(Ui.spacer(this, 8))
        acctPass = Ui.editText(this, "账号密码（至少 8 位）", "")
        acctPass.inputType = android.text.InputType.TYPE_CLASS_TEXT or
            android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD
        card.addView(acctPass)
        card.addView(Ui.spacer(this, 10))
        acctButton = Ui.button(this, "账号登录")
        card.addView(acctButton)
        acctStatus = Ui.text(
            this,
            "每工位一个账号，采集端 / 执行端 / 录制端共用；登录后自动绑定该账号的工位。",
            11f, Ui.MUTED
        )
        acctStatus.setPadding(0, Ui.dp(this, 6), 0, 0)
        card.addView(acctStatus)
        acctButton.setOnClickListener { accountLogin() }
        return card
    }

    private fun accountLogin() {
        val username = acctUser.text.toString().trim()
        val password = acctPass.text.toString()
        if (username.isEmpty() || password.isEmpty()) {
            acctStatus.setTextColor(Ui.FAIL)
            acctStatus.text = "请填写设备账号和密码"
            return
        }
        val base = Config.normaliseBase(serverInput.text.toString()) ?: Config.baseUrl(this)
        if (base.isEmpty()) {
            acctStatus.setTextColor(Ui.FAIL)
            acctStatus.text = "还没有服务器地址：先在下面填写，或让管理员提供预置安装包"
            return
        }
        acctButton.isEnabled = false
        acctStatus.setTextColor(Ui.MUTED)
        acctStatus.text = "登录中…"
        Thread {
            try {
                val json = Api.deviceLogin(base, username, password,
                    Config.username(this).ifEmpty { deviceKey() }, deviceKey())
                val token = json.optString("token")
                if (token.isEmpty()) throw IllegalStateException("服务端没有返回 token")
                if (base != Config.baseUrl(this) || token != Config.token(this)) {
                    Config.setServer(this, base, token)
                }
                val stationId = json.optInt("station_id", 0)
                if (stationId > 0) {
                    Config.setStation(this, stationId, json.optString("station_name"))
                }
                runOnUiThread {
                    acctButton.isEnabled = true
                    acctPass.text.clear()
                    acctStatus.setTextColor(Ui.OK)
                    val station = json.optString("station_name")
                    acctStatus.text = "账号登录成功" +
                        (if (station.isNotEmpty()) "，已绑定 $station" else "") +
                        "，接下来用账号登录。"
                    route()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    acctButton.isEnabled = true
                    acctStatus.setTextColor(Ui.FAIL)
                    acctStatus.text = Api.deviceLoginMessage(e)
                }
            }
        }.start()
    }

    private fun deviceKey(): String {
        val androidId = try {
            Settings.Secure.getString(contentResolver, Settings.Secure.ANDROID_ID).orEmpty()
        } catch (e: Exception) {
            ""
        }
        return if (androidId.isNotEmpty()) androidId else "${Build.MODEL}-android"
    }

    private fun pair() {
        val code = pairInput.text.toString().trim()
        if (code.isEmpty()) {
            pairStatus.setTextColor(Ui.FAIL)
            pairStatus.text = "请输入配对码"
            return
        }
        val typed = Config.normaliseBase(serverInput.text.toString())
        val base = typed ?: Config.baseUrl(this)
        if (base.isEmpty()) {
            pairStatus.setTextColor(Ui.FAIL)
            pairStatus.text = "还没有服务器地址：先在下面填写，或让管理员提供预置安装包"
            return
        }
        pairButton.isEnabled = false
        pairStatus.setTextColor(Ui.MUTED)
        pairStatus.text = "配对中…"
        Thread {
            try {
                val json = Api.pair(base, code, Config.username(this).ifEmpty { deviceKey() },
                    deviceKey())
                val token = json.optString("token")
                if (token.isEmpty()) throw IllegalStateException("服务端没有返回 token")
                if (base != Config.baseUrl(this) || token != Config.token(this)) {
                    Config.setServer(this, base, token)
                }
                val stationId = json.optInt("station_id", 0)
                if (stationId > 0) {
                    Config.setStation(this, stationId, json.optString("station_name"))
                }
                runOnUiThread {
                    pairButton.isEnabled = true
                    pairInput.setText("")
                    pairStatus.setTextColor(Ui.OK)
                    val station = json.optString("station_name")
                    pairStatus.text = "配对成功" + (if (station.isNotEmpty()) "：$station" else "") +
                        "，接下来用账号登录。"
                    route()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    pairButton.isEnabled = true
                    pairStatus.setTextColor(Ui.FAIL)
                    pairStatus.text = Api.pairMessage(e)
                }
            }
        }.start()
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
