package com.youdoo.perfbox.executor

import android.content.Context
import android.os.Handler
import android.os.Looper
import org.json.JSONObject
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Replays queue.json against POST /api/test/runs/<id>/result.
 *
 * Idempotent on both sides: the queue keeps at most one entry per run, and the
 * server answers duplicate (same status) with 200 duplicate:true. Retryable
 * failures (network / 5xx / 408 / 429) stay queued; terminal answers
 * (run_finished / run_not_found / other 4xx) are dropped so a dead run cannot
 * block the queue forever.
 */
object SyncEngine {
    interface Listener {
        fun onQueueChanged(remaining: Int, delivered: Int, lastError: String)
    }

    private val worker = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())
    private val busy = AtomicBoolean(false)

    @Volatile
    var listener: Listener? = null

    fun flush(ctx: Context) {
        if (!Config.hasServer(ctx)) return
        if (ResultQueue.count(ctx) == 0) {
            main.post { listener?.onQueueChanged(0, 0, "") }
            return
        }
        if (!busy.compareAndSet(false, true)) return
        val app = ctx.applicationContext
        worker.execute {
            var delivered = 0
            var lastError = ""
            for (item in ResultQueue.all(app)) {
                try {
                    Api.postJson(
                        app,
                        "/api/test/runs/${item.runId}/result",
                        JSONObject().put("status", item.status).put("note", item.note),
                        retries = 1
                    )
                    ResultQueue.remove(app, item.runId)
                    delivered++
                } catch (e: ApiException) {
                    when {
                        e.code == "run_finished" || e.code == "run_not_found" -> {
                            ResultQueue.remove(app, item.runId)
                            lastError = e.message
                        }
                        e.httpStatus == 0 || e.httpStatus == 408 || e.httpStatus == 429 ||
                            e.httpStatus >= 500 -> {
                            ResultQueue.markAttempt(app, item.runId, e.message)
                            lastError = e.message
                            if (e.httpStatus == 0) break // no network: stop hammering
                        }
                        else -> {
                            // 4xx that can never succeed (e.g. status_invalid).
                            ResultQueue.remove(app, item.runId)
                            lastError = e.message
                        }
                    }
                } catch (e: Exception) {
                    ResultQueue.markAttempt(app, item.runId, e.message ?: "unknown")
                    lastError = e.message ?: "unknown"
                }
            }
            val remaining = ResultQueue.count(app)
            busy.set(false)
            main.post { listener?.onQueueChanged(remaining, delivered, lastError) }
        }
    }
}
