package com.youdoo.perfbox.executor

import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject

/**
 * 服务器接入页：登录工位账号（每工位一个，三端共用）即可。
 * 配对码、手填 token 与"连接并继续"已随配对码下线一起移除；地址输入仅作
 * 内网回落（预置包已带地址）。登录成功自动绑工位，账号配了默认执行人时
 * 连"谁在测"都自动带出，直接进任务页。
 */
class SetupActivity : Activity() {
    private lateinit var serverInput: EditText
    private lateinit var acctUser: EditText
    private lateinit var acctPass: EditText
    private lateinit var acctStatus: TextView
    private lateinit var acctButton: android.widget.Button

    /** 工位或身份没配齐就算首次：只有首次才展示引导，配过的进来是「设置」。 */
    private val guided: Boolean
        get() = !(Config.hasServer(this) && Config.stationId(this) > 0 && Config.isLoggedIn(this))

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = Ui.screen(this)
        root.addView(
            Ui.header(
                this, "PerfBox 执行端",
                if (guided) "首次使用：登录工位账号即可 · v${Update.currentName()}"
                else "连接局域网测试服务器 · v${Update.currentName()}"
            )
        )

        val body = Ui.body(this)
        if (guided) {
            body.addView(
                Ui.stepBanner(
                    this, 1, 1,
                    if (Config.hasDefaultServer())
                        "服务器地址已预置：填工位账号密码登录即可。"
                    else
                        "填管理员给的工位账号和密码；内网部署先在下面填服务器地址。"
                )
            )
            body.addView(Ui.spacer(this, 12))
        }

        body.addView(accountCard())
        body.addView(Ui.spacer(this, 12))

        val card = Ui.card(this)
        card.addView(Ui.text(this, "服务器地址（内网回落用）", 13f, Ui.MUTED))
        serverInput = Ui.editText(this, "http://192.168.20.192:8765", Config.baseUrl(this))
        card.addView(serverInput)
        card.addView(Ui.spacer(this, 6))
        card.addView(
            Ui.text(
                this,
                "预置安装包已带地址，一般无需修改；地址形如 192.168.20.192:8765" +
                    "（内网 IP 自动补 http，域名自动补 https）。",
                11f, Ui.MUTED
            )
        )
        body.addView(card)

        body.addView(Ui.spacer(this, 14))
        body.addView(updateCard())

        if (Config.hasServer(this)) {
            body.addView(Ui.spacer(this, 18))
            body.addView(selectionCard())
        }

        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f
            )
        )
        setContentView(root)
    }

    /** 工位账号登录：每工位一个、三端共用；同用途新登录踢旧设备。 */
    private fun accountCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "工位账号登录", 13f, Ui.MUTED))
        acctUser = Ui.editText(this, "管理员建的工位账号", "")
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
            "每工位一个账号，采集端 / 执行端 / 录制端共用；登录后自动绑定工位，" +
                "账号配了默认执行人时直接进入任务列表。",
            11f, Ui.MUTED
        )
        acctStatus.setPadding(0, Ui.dp(this, 6), 0, 0)
        card.addView(acctStatus)
        acctButton.setOnClickListener { accountLogin() }
        return card
    }

    private fun deviceKey(): String {
        val androidId = try {
            Settings.Secure.getString(contentResolver, Settings.Secure.ANDROID_ID).orEmpty()
        } catch (e: Exception) {
            ""
        }
        return if (androidId.isNotEmpty()) androidId else "${Build.MODEL}-android"
    }

    private fun accountLogin() {
        val username = acctUser.text.toString().trim()
        val password = acctPass.text.toString()
        if (username.isEmpty() || password.isEmpty()) {
            acctStatus.setTextColor(Ui.FAIL)
            acctStatus.text = "请填写工位账号和密码"
            return
        }
        val base = Config.normaliseBase(serverInput.text.toString()) ?: Config.baseUrl(this)
        if (base.isEmpty()) {
            acctStatus.setTextColor(Ui.FAIL)
            acctStatus.text = "还没有服务器地址：先在上面填写，或让管理员提供预置安装包"
            return
        }
        acctButton.isEnabled = false
        acctStatus.setTextColor(Ui.MUTED)
        acctStatus.text = "登录中…"
        Thread {
            try {
                val json = Api.deviceLogin(base, username, password,
                    Config.username(this).ifEmpty { deviceKey() }, deviceKey())
                applyLogin(base, json)
                runOnUiThread {
                    acctButton.isEnabled = true
                    acctPass.text.clear()
                    acctStatus.setTextColor(Ui.OK)
                    val station = json.optString("station_name")
                    val person = json.optString("person_name")
                    acctStatus.text = "登录成功" +
                        (if (station.isNotEmpty()) "，已绑定 $station" else "") +
                        (if (person.isNotEmpty()) "，执行人 $person" else "")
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

    /** 登录响应落地：服务器地址 + 设备 token + 工位；账号配了默认执行人则一并带上。 */
    private fun applyLogin(base: String, json: JSONObject) {
        val token = json.optString("token")
        if (token.isEmpty()) throw IllegalStateException("服务端没有返回 token")
        if (base != Config.baseUrl(this) || token != Config.token(this)) {
            Config.setServer(this, base, token)
        }
        val stationId = json.optInt("station_id", 0)
        if (stationId > 0) {
            Config.setStation(this, stationId, json.optString("station_name"))
        }
        val personId = json.optInt("person_id", 0)
        if (personId > 0) {
            Config.setPerson(this, personId, json.optString("person_name"))
        }
    }

    private fun selectionCard(): LinearLayout {
        val card = Ui.card(this)
        card.addView(Ui.text(this, "当前选择", 13f, Ui.MUTED))
        val station = Config.stationName(this).ifEmpty { "未选工位" }
        val account = if (Config.isLoggedIn(this)) {
            Config.personName(this).ifEmpty { Config.username(this) }
        } else if (Config.personId(this) > 0) {
            Config.personName(this).ifEmpty { "已选执行人" }
        } else {
            "未选执行人"
        }
        card.addView(Ui.text(this, "$station · $account", 16f, Ui.TEXT, true))
        card.addView(Ui.spacer(this, 10))

        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        val reStation = Ui.button(this, "重选工位", 0xFFECEFF3.toInt(), Ui.TEXT)
        val reAccount = Ui.button(
            this,
            if (Config.isLoggedIn(this) || Config.personId(this) > 0) "重选执行人" else "选执行人",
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
        reAccount.setOnClickListener { go(LoginActivity::class.java) }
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
            hint.text = "先登录服务器再检查更新"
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

    /**
     * 工位账号登录已把工位（和默认执行人）写进本地：工位或执行人缺哪项补哪项。
     * 没配默认执行人才去账号登录页，此后与本页的登录互不冲突。
     */
    private fun route() {
        val next = when {
            Config.stationId(this) <= 0 -> StationPickerActivity::class.java
            Config.personId(this) <= 0 -> LoginActivity::class.java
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
}
