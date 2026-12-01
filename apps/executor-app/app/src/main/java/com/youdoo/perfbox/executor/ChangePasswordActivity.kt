package com.youdoo.perfbox.executor

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.text.InputType
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/**
 * 修改密码（设计方案 4.4）。首次登录被服务端标记 must_change_password 时必须先改。
 * 改密会让旧会话全部失效，所以成功后用新密码自动重新登录，避免让人再输一遍。
 */
class ChangePasswordActivity : Activity() {
    private lateinit var oldInput: EditText
    private lateinit var newInput: EditText
    private lateinit var confirmInput: EditText
    private lateinit var status: TextView
    private lateinit var submit: Button

    private val forced: Boolean
        get() = intent.getBooleanExtra(EXTRA_FORCED, false) || Config.mustChangePassword(this)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = Ui.screen(this)
        root.addView(
            Ui.header(
                this, "修改密码",
                if (forced) "首次登录，请先把初始密码改掉" else "账号 ${Config.username(this)}"
            )
        )

        val body = Ui.body(this)
        if (forced) {
            body.addView(
                Ui.text(
                    this,
                    "初始密码是测试负责人发的临时密码，改完才能继续执行用例。",
                    13f, Ui.WARN
                ).apply {
                    background = Ui.rounded(0x14B26A00, Ui.dp(this@ChangePasswordActivity, 8), 0x33B26A00)
                    setPadding(
                        Ui.dp(this@ChangePasswordActivity, 12), Ui.dp(this@ChangePasswordActivity, 8),
                        Ui.dp(this@ChangePasswordActivity, 12), Ui.dp(this@ChangePasswordActivity, 8)
                    )
                }
            )
            body.addView(Ui.spacer(this, 12))
        }

        val card = Ui.card(this)
        card.addView(Ui.text(this, "原密码", 12f, Ui.MUTED))
        oldInput = passwordInput("原密码")
        card.addView(oldInput)
        card.addView(Ui.spacer(this, 10))

        card.addView(Ui.text(this, "新密码", 12f, Ui.MUTED))
        newInput = passwordInput("新密码")
        card.addView(newInput)
        card.addView(Ui.spacer(this, 10))

        card.addView(Ui.text(this, "确认新密码", 12f, Ui.MUTED))
        confirmInput = passwordInput("再输一次新密码")
        card.addView(confirmInput)
        card.addView(Ui.spacer(this, 14))

        submit = Ui.button(this, "保存并重新登录")
        card.addView(submit)
        body.addView(card)

        status = Ui.text(this, "", 13f, Ui.FAIL)
        status.setPadding(Ui.dp(this, 4), Ui.dp(this, 12), Ui.dp(this, 4), 0)
        body.addView(status)

        if (!forced) {
            body.addView(
                Ui.text(this, "退出当前账号", 12f, Ui.ACCENT, true).apply {
                    setPadding(0, Ui.dp(this@ChangePasswordActivity, 16), 0, 0)
                    setOnClickListener { logout() }
                }
            )
        }

        submit.setOnClickListener { change() }

        root.addView(
            ScrollView(this).apply { addView(body) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        )
        setContentView(root)
    }

    private fun passwordInput(hint: String): EditText = Ui.editText(this, hint).apply {
        inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
    }

    private fun change() {
        val oldPassword = oldInput.text.toString()
        val newPassword = newInput.text.toString()
        val confirm = confirmInput.text.toString()
        if (oldPassword.isEmpty()) {
            fail("请填写原密码")
            return
        }
        if (newPassword.length < 6) {
            fail("新密码至少 6 位")
            return
        }
        if (newPassword == oldPassword) {
            fail("新密码不能和原密码一样")
            return
        }
        if (newPassword != confirm) {
            fail("两次输入的新密码不一致")
            return
        }
        submit.isEnabled = false
        status.setTextColor(Ui.MUTED)
        status.text = "保存中…"

        val username = Config.username(this)
        Thread {
            var passwordChanged = false
            try {
                Api.changePassword(this, oldPassword, newPassword)
                passwordChanged = true
                // 改密后旧会话已失效，清掉本地会话再用新密码换一个新的
                Config.clearSession(this)
                val json = Api.login(this, username, newPassword)
                val token = json.optString("token")
                if (token.isEmpty()) throw IllegalStateException("密码已修改，请重新登录")
                val person = json.optJSONObject("person")
                Config.setSession(
                    this,
                    token = token,
                    expiresAt = json.optDouble("expires_at", 0.0),
                    absoluteExpiresAt = json.optDouble("absolute_expires_at", 0.0),
                    personId = person?.optInt("id") ?: 0,
                    personName = person?.optString("name").orEmpty(),
                    username = username,
                    role = person?.optString("role").orEmpty().ifEmpty { "tester" },
                    mustChangePassword = false
                )
                runOnUiThread {
                    submit.isEnabled = true
                    android.widget.Toast.makeText(this, "密码已修改", android.widget.Toast.LENGTH_SHORT).show()
                    routeNext()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    submit.isEnabled = true
                    if (passwordChanged) {
                        android.widget.Toast.makeText(
                            this, "密码已修改，请用新密码重新登录", android.widget.Toast.LENGTH_LONG
                        ).show()
                        startActivity(
                            Intent(this, LoginActivity::class.java)
                                .putExtra(LoginActivity.EXTRA_MESSAGE, "密码已修改，请用新密码登录")
                                .putExtra(LoginActivity.EXTRA_USERNAME, username)
                                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK)
                        )
                        finish()
                    } else {
                        fail(Api.accountMessage(e))
                    }
                }
            }
        }.start()
    }

    private fun routeNext() {
        val next = when {
            !Config.isLoggedIn(this) -> LoginActivity::class.java
            Config.stationId(this) <= 0 -> StationPickerActivity::class.java
            else -> TaskActivity::class.java
        }
        startActivity(
            Intent(this, next).addFlags(
                Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK
            )
        )
        finish()
    }

    private fun logout() {
        val token = Config.sessionToken(this)
        Thread { Api.logout(this, token) }.start()
        Config.clearSession(this)
        startActivity(
            Intent(this, LoginActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK or Intent.FLAG_ACTIVITY_NEW_TASK)
        )
        finish()
    }

    @Deprecated("Forced first-login password change must not be skipped")
    override fun onBackPressed() {
        if (forced) {
            android.widget.Toast.makeText(this, "请先修改初始密码", android.widget.Toast.LENGTH_SHORT).show()
            return
        }
        super.onBackPressed()
    }

    private fun fail(message: String) {
        status.setTextColor(Ui.FAIL)
        status.text = message
    }

    companion object {
        const val EXTRA_FORCED = "forced"
    }
}
