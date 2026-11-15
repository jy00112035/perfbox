package com.youdoo.perfbox.executor

import android.app.Activity
import android.content.Intent
import android.os.Bundle

/** Entry router: server -> station -> person -> task page. */
class MainActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val next = when {
            !Config.hasServer(this) -> SetupActivity::class.java
            Config.stationId(this) <= 0 -> StationPickerActivity::class.java
            Config.personId(this) <= 0 -> PersonPickerActivity::class.java
            else -> TaskActivity::class.java
        }
        startActivity(Intent(this, next))
        finish()
    }
}
