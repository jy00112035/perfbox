package com.youdoo.perfbox.executor

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/** One result submission waiting for the network (files dir / queue.json). */
data class PendingResult(
    val runId: String,
    val caseTitle: String,
    val status: String,
    val note: String,
    val queuedAt: Long,
    var attempts: Int,
    var lastError: String
) {
    fun toJson(): JSONObject = JSONObject()
        .put("run_id", runId)
        .put("case_title", caseTitle)
        .put("status", status)
        .put("note", note)
        .put("queued_at", queuedAt)
        .put("attempts", attempts)
        .put("last_error", lastError)

    companion object {
        fun fromJson(o: JSONObject) = PendingResult(
            runId = o.optString("run_id"),
            caseTitle = o.optString("case_title"),
            status = o.optString("status"),
            note = o.optString("note"),
            queuedAt = o.optLong("queued_at"),
            attempts = o.optInt("attempts"),
            lastError = o.optString("last_error")
        )
    }
}

/**
 * Durable queue of failed result submissions. One entry per run: re-enqueuing
 * the same run replaces the old entry, so a run can never be sent twice with
 * two different states.
 */
object ResultQueue {
    private const val FILE = "queue.json"

    @Synchronized
    fun all(ctx: Context): List<PendingResult> = read(ctx)

    @Synchronized
    fun enqueue(ctx: Context, item: PendingResult) {
        write(ctx, read(ctx).filter { it.runId != item.runId } + item)
    }

    @Synchronized
    fun remove(ctx: Context, runId: String) {
        write(ctx, read(ctx).filter { it.runId != runId })
    }

    @Synchronized
    fun markAttempt(ctx: Context, runId: String, error: String) {
        val items = read(ctx)
        items.firstOrNull { it.runId == runId }?.let {
            it.attempts += 1
            it.lastError = error
        }
        write(ctx, items)
    }

    fun count(ctx: Context): Int = all(ctx).size

    private fun file(ctx: Context) = File(ctx.applicationContext.filesDir, FILE)

    private fun read(ctx: Context): MutableList<PendingResult> {
        val f = file(ctx)
        if (!f.isFile) return mutableListOf()
        return try {
            val arr = JSONObject(f.readText(Charsets.UTF_8)).optJSONArray("items") ?: JSONArray()
            (0 until arr.length())
                .map { PendingResult.fromJson(arr.getJSONObject(it)) }
                .filter { it.runId.isNotEmpty() }
                .toMutableList()
        } catch (e: Exception) {
            // A corrupt queue must not brick the APP; keep the bytes for inspection.
            f.renameTo(File(f.parentFile, "$FILE.bad"))
            mutableListOf()
        }
    }

    private fun write(ctx: Context, items: List<PendingResult>) {
        val arr = JSONArray()
        items.forEach { arr.put(it.toJson()) }
        val f = file(ctx)
        val tmp = File(f.parentFile, "$FILE.tmp")
        tmp.writeText(JSONObject().put("items", arr).toString(), Charsets.UTF_8)
        if (!tmp.renameTo(f)) {
            f.delete()
            tmp.renameTo(f)
        }
    }
}
