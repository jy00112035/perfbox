package com.youdoo.perfbox.executor

import android.content.Context
import android.os.Handler
import android.os.Looper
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
 *
 * 两条特殊分支（设计方案 7.5）：
 * - 服务端要求补录（bug_required / bug_invalid / 概率或环境非法 /
 *   block_type_invalid / block_note_required）：留在队列里标「待补录」，不再自动重试，等用户补齐。
 * - 401：保留队列并标记需要重新登录，登录成功后自动继续补传。
 */
object SyncEngine {
    interface Listener {
        fun onQueueChanged(remaining: Int, delivered: Int, lastError: String)

        /** 补传时发现会话失效；默认空实现，避免各处都要关心。 */
        fun onAuthRequired() {}
    }

    private val worker = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())
    private val busy = AtomicBoolean(false)

    @Volatile
    var listener: Listener? = null

    fun flush(ctx: Context) {
        if (!Config.hasServer(ctx)) return
        if (ResultQueue.count(ctx) == 0 && RegressionQueue.count(ctx) == 0) {
            main.post { listener?.onQueueChanged(0, 0, "") }
            return
        }
        if (!busy.compareAndSet(false, true)) return
        val app = ctx.applicationContext
        worker.execute {
            var delivered = 0
            var lastError = ""
            var authRequired = false
            for (item in ResultQueue.all(app)) {
                // 待补录 / 待重新登录的条目不再自动打服务端，避免刷日志和误丢数据。
                if (item.needsFix || item.needsLogin) continue
                try {
                    Api.postJson(
                        app,
                        "/api/test/runs/${item.runId}/result",
                        ResultPayload.of(item),
                        retries = 1
                    )
                    ResultQueue.remove(app, item.runId)
                    delivered++
                } catch (e: ApiException) {
                    when {
                        e.httpStatus == 401 -> {
                            ResultQueue.markNeedsLogin(app, item.runId, Api.sessionExpiredMessage())
                            lastError = Api.sessionExpiredMessage()
                            authRequired = true
                            break
                        }
                        PendingResult.isFixCode(e.code) -> {
                            ResultQueue.markNeedsFix(app, item.runId, e.code, e.message)
                            lastError = e.message
                        }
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
            // 回归结论只在成功后出队：拿不准一律保留，宁可多试一次也不丢结论。
            if (!authRequired) {
                for (item in RegressionQueue.all(app)) {
                    if (item.needsLogin) continue
                    try {
                        Api.postJson(
                            app,
                            "/api/test/bugs/${item.bugId}/regression/result",
                            item.toBody(),
                            retries = 1
                        )
                        RegressionQueue.remove(app, item.key)
                        delivered++
                    } catch (e: ApiException) {
                        if (e.httpStatus == 401) {
                            RegressionQueue.markNeedsLogin(app, item.key, Api.sessionExpiredMessage())
                            lastError = Api.sessionExpiredMessage()
                            authRequired = true
                            break
                        }
                        RegressionQueue.markAttempt(app, item.key, e.message)
                        lastError = e.message
                        if (e.httpStatus == 0) break
                    } catch (e: Exception) {
                        RegressionQueue.markAttempt(app, item.key, e.message ?: "unknown")
                        lastError = e.message ?: "unknown"
                    }
                }
            }
            val remaining = ResultQueue.count(app) + RegressionQueue.count(app)
            busy.set(false)
            main.post {
                listener?.onQueueChanged(remaining, delivered, lastError)
                if (authRequired) listener?.onAuthRequired()
            }
        }
    }
}
