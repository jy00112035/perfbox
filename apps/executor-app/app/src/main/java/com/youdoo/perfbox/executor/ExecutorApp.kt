package com.youdoo.perfbox.executor

import android.app.Application
import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.os.Handler
import android.os.Looper

/**
 * Process-wide retry pump for queue.json: every 30 s while alive, and right
 * after the network comes back. The APP is not a service, so this only runs
 * while the process lives; TaskActivity additionally flushes on resume and on
 * every poll tick.
 */
class ExecutorApp : Application() {
    private val main = Handler(Looper.getMainLooper())

    private val tick = object : Runnable {
        override fun run() {
            SyncEngine.flush(this@ExecutorApp)
            main.postDelayed(this, 30_000L)
        }
    }

    /** 工位心跳：进程活着就每 20 秒报一次，独立于当前在哪个页面。 */
    private val beat = object : Runnable {
        override fun run() {
            Thread { Api.heartbeat(this@ExecutorApp) }.start()
            main.postDelayed(this, 20_000L)
        }
    }

    override fun onCreate() {
        super.onCreate()
        watchNetwork()
        main.postDelayed(tick, 5_000L)
        main.postDelayed(beat, 2_000L)
        // 启动即查一次版本；失败一律放行，不影响干活
        Update.maybeCheck(this)
    }

    private fun watchNetwork() {
        try {
            val cm = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
            cm.registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    SyncEngine.flush(this@ExecutorApp)
                }
            })
        } catch (e: Exception) {
            // No default network / callback limit reached: the 30 s tick still covers it.
        }
    }
}
