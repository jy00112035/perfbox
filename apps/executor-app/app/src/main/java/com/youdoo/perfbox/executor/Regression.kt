package com.youdoo.perfbox.executor

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * 缺陷回归的展示口径与离线队列（契约见 docs/bug-regression-design.md）。
 *
 * 只有两种人视角进 App：
 * - 「我提的 bug」：实行里带 regression 摘要（none/todo/doing/passed/failed）；
 * - 「我负责的回归」：任务页 kind='regression' 的待办卡。
 */
object Regression {
    /** 缺陷状态（服务端 BUG_STATE_LABELS 同一口径）。 */
    fun bugStateLabel(state: String): String = when (state) {
        "pending" -> "待确认"
        "confirmed" -> "已确认"
        "fixing" -> "修复中"
        "verifying" -> "待验证"
        "closed" -> "已关闭"
        "rejected" -> "已拒绝"
        else -> state.ifEmpty { "未知" }
    }

    fun bugStateColor(state: String): Int = when (state) {
        "pending" -> Ui.WARN
        "confirmed", "fixing" -> Ui.ACCENT
        "verifying" -> Ui.WARN
        "closed" -> Ui.OK
        "rejected" -> Ui.SKIP
        else -> Ui.MUTED
    }

    /** 回归任务态：none 未分配 / todo 待做 / doing 进行中 / passed 通过 / failed 不通过。 */
    fun stateLabel(state: String): String = when (state) {
        "none" -> "未分配回归"
        "todo" -> "待回归"
        "doing" -> "回归中"
        "passed" -> "回归通过"
        "failed" -> "回归不通过"
        else -> state.ifEmpty { "未分配回归" }
    }

    fun stateColor(state: String): Int = when (state) {
        "todo" -> Ui.WARN
        "doing" -> Ui.ACCENT
        "passed" -> Ui.OK
        "failed" -> Ui.FAIL
        else -> Ui.MUTED
    }

    /** 任务卡上的缺陷状态：修复中 / 待验证；未知值返回空串，避免把回归任务态当缺陷态显示。 */
    fun taskStateLabel(state: String): String = when (state) {
        "pending", "confirmed", "fixing", "verifying", "closed", "rejected" -> bugStateLabel(state)
        else -> ""
    }

    /**
     * 契约要求 `todo[]` 每条带 kind；同时容忍只给 bug 摘要、没给 kind 的实现，
     * 避免回归任务被当成普通用例卡打开。
     */
    fun isRegressionTask(assignment: JSONObject): Boolean {
        val kind = assignment.optString("kind")
        if (kind.equals("regression", ignoreCase = true)) return true
        if (kind.isNotEmpty()) return false
        return assignment.optInt("bug_id") > 0 || assignment.optJSONObject("bug") != null
    }

    fun isRegressionRun(run: JSONObject): Boolean =
        run.optString("kind").equals("regression", ignoreCase = true)

    /** 任务里的缺陷摘要：从 bug / regression / 顶层字段三处取，字段名不确定时也不至于空白。 */
    fun bugSummary(task: JSONObject): JSONObject {
        task.optJSONObject("bug")?.let { return it }
        task.optJSONObject("regression")?.let { return it }
        return JSONObject()
    }

    fun bugNo(item: JSONObject): String =
        item.optString("bug_no").ifEmpty {
            val id = item.optInt("bug_id").let { if (it > 0) it else item.optInt("id") }
            if (id > 0) "BUG-$id" else ""
        }

    /** 缺陷行的 id 就是缺陷 id（我提的 bug 列表）。 */
    fun bugId(item: JSONObject): Int {
        val strict = bugIdStrict(item)
        return if (strict > 0) strict else item.optInt("id")
    }

    /** 任务分配行里的缺陷 id：只认 bug_id / nested bug，绝不拿 assignment 的 id 冒充。 */
    fun bugIdStrict(item: JSONObject): Int {
        val direct = item.optInt("bug_id")
        if (direct > 0) return direct
        val nested = item.optJSONObject("bug")?.optInt("id") ?: 0
        if (nested > 0) return nested
        val n = item.optJSONObject("regression")?.optInt("bug_id") ?: 0
        return if (n > 0) n else 0
    }

    fun bugNoStrict(item: JSONObject): String {
        val direct = item.optString("bug_no")
        if (direct.isNotEmpty()) return direct
        val nested = item.optJSONObject("bug")?.optString("bug_no").orEmpty()
        if (nested.isNotEmpty()) return nested
        val id = bugIdStrict(item)
        return if (id > 0) "BUG-$id" else ""
    }

    fun bugTitle(item: JSONObject): String =
        item.optString("title").ifEmpty { bugSummary(item).optString("title") }

    fun bugState(item: JSONObject): String =
        item.optString("state").ifEmpty { bugSummary(item).optString("state") }

    fun regressionState(item: JSONObject): String =
        item.optJSONObject("regression")?.optString("state")
            ?: item.optString("regression_state").ifEmpty { "none" }

    /** 我提的 bug 列表：兼容 bugs / items / results 三种包裹，避免一处字段名差异整页空白。 */
    fun bugRows(json: JSONObject): JSONArray =
        json.optJSONArray("bugs")
            ?: json.optJSONArray("items")
            ?: json.optJSONArray("results")
            ?: JSONArray()

    // ---- GET /bugs/<id>/regression 的容错解析（返回结构文档未定死） ---------

    /** 当前回归任务：兼容 current / task / assignment / regression 四种键，最后按字段形状兜底。 */
    fun currentOf(json: JSONObject): JSONObject? {
        json.optJSONObject("current")?.let { return it }
        json.optJSONObject("task")?.let { return it }
        json.optJSONObject("assignment")?.let { return it }
        json.optJSONObject("regression")?.let { return it }
        // 文档未定死返回结构：直接返回任务本体时按字段形状识别。
        if (json.has("state") || json.has("person_name") || json.has("assignment_id")) return json
        return null
    }

    /** 回归历史：兼容 history / runs / results。 */
    fun historyOf(json: JSONObject): JSONArray =
        json.optJSONArray("history")
            ?: json.optJSONArray("runs")
            ?: json.optJSONArray("results")
            ?: JSONArray()

    /** 回归任务 id：有的实现叫 id、有的叫 assignment_id，两者都认。 */
    fun assignmentIdOf(item: JSONObject?): Int {
        if (item == null) return 0
        val aid = item.optInt("assignment_id")
        if (aid > 0) return aid
        return item.optInt("id")
    }

    /**
     * 回归任务态。`/bugs/<id>/regression` 的 task 是分配行本体，state 是 0/1 整数；
     * 只有 regression 摘要才是 todo/doing/passed/failed 字符串，两种都认。
     */
    fun stateOf(current: JSONObject?, fallback: String): String {
        if (current == null) return fallback
        val nested = current.optJSONObject("regression")?.optString("state").orEmpty()
        if (nested.isNotEmpty()) return nested
        val raw = current.opt("state")
        if (raw is Number) {
            return when (raw.toInt()) {
                0 -> "todo"
                1 -> "doing"
                else -> fallback
            }
        }
        val text = current.optString("state")
        // 有的实现把整数序列化成字符串，同样按分配行状态映射。
        if (text == "0") return "todo"
        if (text == "1") return "doing"
        return text.ifEmpty { fallback }
    }

    /**
     * 是否分配给我。服务端回归摘要只给 person_id / person_name，没有 assigned_to_me，
     * 因此以人员 id 比对为主，兼容旧字段。
     */
    fun assignedToMe(current: JSONObject?, myPersonId: Int): Boolean {
        if (current == null) return false
        if (current.optBoolean("assigned_to_me") ||
            current.optString("assigned_to_me") == "1" ||
            current.optString("assigned_to_me") == "true"
        ) return true
        val pid = current.optInt("person_id")
        return myPersonId > 0 && pid == myPersonId
    }
}

/**
 * 一条待补传的回归结论。按 bug+assignment 唯一，重复提交原位替换。
 */
data class PendingRegression(
    val bugId: Int,
    val bugNo: String,
    val bugTitle: String,
    val assignmentId: Int,
    val runId: String,
    val result: String,
    val comment: String,
    val queuedAt: Long,
    var attempts: Int,
    var lastError: String,
    val needsLogin: Boolean = false
) {
    val key: String get() = "$bugId|$assignmentId"

    fun toJson(): JSONObject = JSONObject()
        .put("bug_id", bugId)
        .put("bug_no", bugNo)
        .put("bug_title", bugTitle)
        .put("assignment_id", assignmentId)
        .put("run_id", runId)
        .put("result", result)
        .put("comment", comment)
        .put("queued_at", queuedAt)
        .put("attempts", attempts)
        .put("last_error", lastError)
        .put("needs_login", needsLogin)

    fun toBody(): JSONObject = JSONObject()
        .put("assignment_id", assignmentId)
        .put("result", result)
        .put("comment", comment)
        .put("client_version", Update.currentName())
        .apply { if (runId.isNotEmpty()) put("run_id", runId) }

    companion object {
        fun fromJson(o: JSONObject): PendingRegression = PendingRegression(
            bugId = o.optInt("bug_id"),
            bugNo = o.optString("bug_no"),
            bugTitle = o.optString("bug_title"),
            assignmentId = o.optInt("assignment_id"),
            runId = o.optString("run_id"),
            result = o.optString("result"),
            comment = o.optString("comment"),
            queuedAt = o.optLong("queued_at"),
            attempts = o.optInt("attempts"),
            lastError = o.optString("last_error"),
            needsLogin = o.optBoolean("needs_login")
        )
    }
}

/** 回归结论的本地队列（files/queue_regression.json），与用例结果队列互不影响。 */
object RegressionQueue {
    private const val FILE = "queue_regression.json"
    private const val VERSION = 1

    @Synchronized
    fun all(ctx: Context): List<PendingRegression> = read(ctx)

    @Synchronized
    fun enqueue(ctx: Context, item: PendingRegression) {
        write(ctx, read(ctx).filter { it.key != item.key } + item)
    }

    @Synchronized
    fun remove(ctx: Context, key: String) {
        write(ctx, read(ctx).filter { it.key != key })
    }

    @Synchronized
    fun markAttempt(ctx: Context, key: String, error: String) {
        val items = read(ctx)
        items.firstOrNull { it.key == key }?.let {
            it.attempts += 1
            it.lastError = error
        }
        write(ctx, items)
    }

    @Synchronized
    fun markNeedsLogin(ctx: Context, key: String, error: String) {
        val items = read(ctx)
        val index = items.indexOfFirst { it.key == key }
        if (index >= 0) {
            items[index] = items[index].copy(needsLogin = true, lastError = error)
            write(ctx, items)
        }
    }

    @Synchronized
    fun clearNeedsLogin(ctx: Context) {
        val items = read(ctx)
        var changed = false
        items.forEachIndexed { i, item ->
            if (item.needsLogin) {
                items[i] = item.copy(needsLogin = false)
                changed = true
            }
        }
        if (changed) write(ctx, items)
    }

    fun count(ctx: Context): Int = all(ctx).size

    private fun file(ctx: Context) = File(ctx.applicationContext.filesDir, FILE)

    private fun read(ctx: Context): MutableList<PendingRegression> {
        val f = file(ctx)
        if (!f.isFile) return mutableListOf()
        return try {
            val root = JSONObject(f.readText(Charsets.UTF_8))
            val arr = root.optJSONArray("items") ?: JSONArray()
            val items = ArrayList<PendingRegression>(arr.length())
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                val item = runCatching { PendingRegression.fromJson(o) }.getOrNull() ?: continue
                if (item.bugId > 0 && item.result.isNotEmpty()) items.add(item)
            }
            items
        } catch (e: Exception) {
            f.renameTo(File(f.parentFile, "$FILE.bad"))
            mutableListOf()
        }
    }

    private fun write(ctx: Context, items: List<PendingRegression>) {
        val arr = JSONArray()
        items.forEach { arr.put(it.toJson()) }
        val f = file(ctx)
        val tmp = File(f.parentFile, "$FILE.tmp")
        tmp.writeText(
            JSONObject().put("version", VERSION).put("items", arr).toString(),
            Charsets.UTF_8
        )
        if (!tmp.renameTo(f)) {
            f.delete()
            tmp.renameTo(f)
        }
    }
}
