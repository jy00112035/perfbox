package com.youdoo.perfbox.executor

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject

/**
 * 账号登录（设计方案 4.1 / 7.1）。
 * 登录一次后令牌长期保存在本机；换服务器、改密码或服务端返回 401 时才需要重新登录。
 * 工位选择与账号无关，登录完继续走原来的工位流程。
 */
class LoginActivity : Activity() {
    private lateinit var usernameInput: EditText
    private lateinit var passwordInput: EditText
    private lateinit var status: TextView
    private lateinit var loginButton: Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (!Config.hasServer(this)) {
            go(SetupActivity::class.java)
            return
        }

        val root = Ui.screen(this)
        root.addView(
            Ui.header(
                this, "登录",
                "用测试负责人分配的账号登录 · v${Update.currentName()}"
            )
        )

        val body = Ui.body(this)
        body.addView(
            Ui.stepBanner(this, 2, 3, "用账号登录：登录一次长期有效，不用每次输密码。")
        )
        body.addView(Ui.spacer(this, 12))
        val notice = intent.getStringExtra(EXTRA_MESSAGE).orEmpty()
        if (notice.isNotEmpty()) {
            body.addView(
                Ui.text(this, notice, 13f, Ui.WARN).apply {
                    background = Ui.rounded(0x14B26A00, Ui.dp(this@LoginActivity, 8), 0x33B26A00)
                    setPadding(
                        Ui.dp(this@LoginActivity, 12), Ui.dp(this@LoginActivity, 8),
                        Ui.dp(this@LoginActivity, 12), Ui.dp(this@LoginActivity, 8)
                    )
                }
            )
            body.addView(Ui.spacer(this, 12))
        }

        val card = Ui.card(this)
        card.addView(Ui.text(this, "服务端", 12f, Ui.MUTED))
        card.addView(
            LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                addView(Ui.text(this@LoginActivity, Config.baseUrl(this@LoginActivity), 14f, Ui.TEXT, true))
                addView(Ui.text(this@LoginActivity, "  修改", 12f, Ui.ACCENT).apply {
                    setOnClickListener { go(SetupActivity::class.java) }
                })
            }
        )
        card.addView(Ui.spacer(this, 12))

        card.addView(Ui.text(this, "账号", 12f, Ui.MUTED))
        usernameInput = Ui.editText(
            this, "姓名或登录名",
            intent.getStringExtra(EXTRA_USERNAME) ?: Config.username(this)
        )
        card.addView(usernameInput)
        card.addView(Ui.spacer(this, 10))

        card.addView(Ui.text(this, "密码", 12f, Ui.MUTED))
        passwordInput = Ui.editText(this, "登录密码")
        passwordInput.inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        card.addView(passwordInput)
        card.addView(Ui.spacer(this, 14))

        loginButton = Ui.button(this, "登录")
        card.addView(loginButton)
        body.addView(card)

        status = Ui.text(this, "", 13f, Ui.FAIL)
        status.setPadding(Ui.dp(this, 4), Ui.dp(this, 12), Ui.dp(this, 4), 0)
        body.addView(status)
        body.addView(
            Ui.text(
                this,
                "登录一次长期有效；只有换服务器、改密码或服务端明确提示过期时才需要重新登录。" +
                    "本机未补传的结果会保留，登录后自动继续上传。",
                11f, Ui.MUTED
            ).apply { setPadding(Ui.dp(this@LoginActivity, 4), Ui.dp(this@LoginActivity, 8), 0, 0) }
        )

        loginButton.setOnClickListener { login() }

        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        setContentView(root)
    }

    private fun login() {
        val username = usernameInput.text.toString().trim()
        val password = passwordInput.text.toString()
        if (username.isEmpty()) {
            fail("请填写账号")
            return
        }
        if (password.isEmpty()) {
            fail("请填写密码")
            return
        }
        loginButton.isEnabled = false
        status.setTextColor(Ui.MUTED)
        status.text = "登录中…"

        Thread {
            try {
                val json = Api.login(this, username, password)
                val token = json.optString("token")
                if (token.isEmpty()) throw IllegalStateException("服务端没有返回登录令牌")
                val person = json.optJSONObject("person") ?: JSONObject()
                if (person.optInt("id") <= 0) throw IllegalStateException("服务端没有返回账号信息")
                val displayName = person.optString("name").ifEmpty { username }
                Config.setSession(
                    this,
                    token = token,
                    expiresAt = json.optDouble("expires_at", 0.0),
                    absoluteExpiresAt = json.optDouble("absolute_expires_at", 0.0),
                    personId = person.optInt("id"),
                    personName = displayName,
                    username = username,
                    role = person.optString("role").ifEmpty { "tester" },
                    mustChangePassword = json.optBoolean("must_change_password")
                )
                runOnUiThread {
                    loginButton.isEnabled = true
                    passwordInput.setText("")
                    if (Config.mustChangePassword(this)) {
                        startActivity(
                            Intent(this, ChangePasswordActivity::class.java)
                                .putExtra(ChangePasswordActivity.EXTRA_FORCED, true)
                        )
                        finish()
                    } else {
                        routeNext()
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    loginButton.isEnabled = true
                    fail(Api.accountMessage(e))
                }
            }
        }.start()
    }

    private fun routeNext() {
        val next = if (Config.stationId(this) <= 0) StationPickerActivity::class.java
        else TaskActivity::class.java
        go(next)
    }

    private fun fail(message: String) {
        status.setTextColor(Ui.FAIL)
        status.text = message
    }

    private fun go(cls: Class<*>) {
        startActivity(
            Intent(this, cls).addFlags(
                Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK
            )
        )
        finish()
    }

    companion object {
        const val EXTRA_MESSAGE = "message"
        const val EXTRA_USERNAME = "username"
    }
}
