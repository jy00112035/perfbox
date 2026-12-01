package com.youdoo.perfbox.executor

import android.app.Activity
import android.content.Intent
import android.os.Bundle

/** Entry router: server -> login -> station -> task page. */
class MainActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val next = when {
            !Config.hasServer(this) -> SetupActivity::class.java
            !Config.isLoggedIn(this) -> LoginActivity::class.java
            Config.mustChangePassword(this) -> ChangePasswordActivity::class.java
            Config.stationId(this) <= 0 -> StationPickerActivity::class.java
            else -> TaskActivity::class.java
        }
        startActivity(Intent(this, next))
        finish()
    }
}
