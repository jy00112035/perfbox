package com.youdoo.perfbox.executor

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.UUID

/** 一条随结单一起提交的缺陷（离线补传时保持原样）。 */
data class PendingBug(
    val clientUid: String,
    val title: String,
    val description: String,
    val severity: String,
    val reproSteps: String = "",
    val probability: String = DEFAULT_PROBABILITY,
    val probabilityDetail: String = "",
    val environment: String = ""
) {
    fun toJson(): JSONObject = JSONObject()
        .put("client_uid", clientUid)
        .put("title", title)
        .put("description", description)
        .put("severity", severity)
        .put("repro_steps", reproSteps)
        .put("probability", probability)
        .put("probability_detail", probabilityDetail)
        .put("environment", environment)

    companion object {
        /** 五档出现概率的英文码；顺序与表单一致。 */
        val PROBABILITIES = listOf("always", "high", "occasional", "rare", "once")

        /** 表单新建缺陷时默认选中间档「偶现」：不夸大也不淡化。 */
        const val DEFAULT_PROBABILITY = "occasional"

        fun isKnownProbability(code: String): Boolean = code in PROBABILITIES

        fun create(
            title: String,
            description: String,
            severity: String,
            reproSteps: String,
            clientUid: String = UUID.randomUUID().toString(),
            probability: String = DEFAULT_PROBABILITY,
            probabilityDetail: String = "",
            environment: String = ""
        ) = PendingBug(
            clientUid, title, description, severity, reproSteps,
            probability, probabilityDetail, environment
        )

        /**
         * 旧队列条目没有这三个字段：概率留空（服务端认可空串=未标注），
         * 两个文本留空。兼容时不臆造概率，也不会因此卡住补传或标成坏数据。
         */
        fun fromJson(o: JSONObject): PendingBug {
            val probability = o.optString("probability")
                .takeIf { isKnownProbability(it) }.orEmpty()
            val severity = o.optString("severity")
            return PendingBug(
                clientUid = o.optString("client_uid").ifEmpty { UUID.randomUUID().toString() },
                title = o.optString("title"),
                description = o.optString("description"),
                severity = severity.ifEmpty { "major" },
                reproSteps = o.optString("repro_steps"),
                probability = probability,
                probabilityDetail = o.optString("probability_detail"),
                environment = o.optString("environment")
            )
        }
    }
}

/**
 * One result submission waiting for the network (files dir / queue.json).
 *
 * v2 起随结果一起缓存缺陷（fail 可多条）、阻塞类型与暂缓原因。
 * fixReason 非空表示服务端明确要求补录（缺缺陷 / 缺阻塞类型），停止自动补传；
 * needsLogin 表示补传遇到 401，等重新登录后再继续。
 */
data class PendingResult(
    val runId: String,
    val caseTitle: String,
    val status: String,
    val note: String,
    val queuedAt: Long,
    var attempts: Int,
    var lastError: String,
    val bugs: List<PendingBug> = emptyList(),
    val blockType: String = "",
    val skipReason: String = "",
    val fixReason: String = "",
    val needsLogin: Boolean = false
) {
    val needsFix: Boolean get() = fixReason.isNotEmpty()

    fun toJson(): JSONObject {
        val bugsJson = JSONArray()
        bugs.forEach { bugsJson.put(it.toJson()) }
        return JSONObject()
            .put("run_id", runId)
            .put("case_title", caseTitle)
            .put("status", status)
            .put("note", note)
            .put("queued_at", queuedAt)
            .put("attempts", attempts)
            .put("last_error", lastError)
            .put("bugs", bugsJson)
            .put("block_type", blockType)
            .put("skip_reason", skipReason)
            .put("fix_reason", fixReason)
            .put("needs_login", needsLogin)
    }

    companion object {
        fun fromJson(o: JSONObject, queueVersion: Int): PendingResult {
            val status = o.optString("status")
            var fix = o.optString("fix_reason")
            // 旧格式（无 version 字段）：fail 没缺陷、blocked 没类型，服务端会硬拦，
            // 转「待补录」，既不崩也不悄悄丢。
            if (fix.isEmpty() && queueVersion < 2) {
                if (status == "fail") fix = CODE_BUG_REQUIRED
                else if (status == "blocked") fix = CODE_BLOCK_TYPE_INVALID
            }
            val bugs = ArrayList<PendingBug>()
            val arr = o.optJSONArray("bugs")
            if (arr != null) {
                for (i in 0 until arr.length()) {
                    arr.optJSONObject(i)?.let { bugs.add(PendingBug.fromJson(it)) }
                }
            }
            return PendingResult(
                runId = o.optString("run_id"),
                caseTitle = o.optString("case_title"),
                status = status,
                note = o.optString("note"),
                queuedAt = o.optLong("queued_at"),
                attempts = o.optInt("attempts"),
                lastError = o.optString("last_error"),
                bugs = bugs,
                blockType = o.optString("block_type"),
                skipReason = o.optString("skip_reason"),
                fixReason = fix,
                needsLogin = o.optBoolean("needs_login")
            )
        }

        const val CODE_BUG_REQUIRED = "bug_required"
        const val CODE_BUG_INVALID = "bug_invalid"
        const val CODE_BUG_PROBABILITY_INVALID = "bug_probability_invalid"
        const val CODE_BUG_ENVIRONMENT_INVALID = "bug_environment_invalid"
        const val CODE_BLOCK_TYPE_INVALID = "block_type_invalid"
        const val CODE_BLOCK_NOTE_REQUIRED = "block_note_required"
        const val CODE_BLOCK_NOTE_INVALID = "block_note_invalid"

        val FIX_CODES = setOf(
            CODE_BUG_REQUIRED, CODE_BUG_INVALID,
            CODE_BUG_PROBABILITY_INVALID, CODE_BUG_ENVIRONMENT_INVALID,
            CODE_BLOCK_TYPE_INVALID, CODE_BLOCK_NOTE_REQUIRED, CODE_BLOCK_NOTE_INVALID
        )

        /** 服务端要求补录的 400：不丢弃整单，转「待补录」等用户补齐后重传。 */
        fun isFixCode(code: String): Boolean =
            code in FIX_CODES ||
                code.contains("probability", ignoreCase = true) ||
                code.contains("environment", ignoreCase = true)

        /** 补录提示：概率/环境非法点名到具体字段，其余按缺陷/阻塞统一话术。 */
        fun fixMessage(code: String): String = when {
            code.contains("probability", ignoreCase = true) ->
                "服务端判定缺陷的出现概率不合法，已保存为待补录"
            code.contains("environment", ignoreCase = true) ->
                "服务端判定缺陷的测试环境不合法，已保存为待补录"
            else -> "服务端要求补充缺陷 / 阻塞信息，已保存为待补录"
        }
    }
}

/**
 * 结单请求体的统一拼装：在线提交与离线补传共用，避免两处字段不一致。
 * 字段以设计方案 6.3 的契约为准。
 */
object ResultPayload {
    const val MAX_DESCRIPTION = 4000
    const val MAX_PROBABILITY_DETAIL = 200
    const val MAX_ENVIRONMENT = 500

    /** 表单上的「复现步骤」拼进描述，接口只认 description。 */
    fun descriptionOf(bug: PendingBug): String {
        val desc = bug.description.trim()
        val steps = bug.reproSteps.trim()
        if (steps.isEmpty()) return desc.take(MAX_DESCRIPTION)
        val combined = desc + "\n\n复现步骤：\n" + steps
        return combined.take(MAX_DESCRIPTION)
    }

    fun bugArray(bugs: List<PendingBug>): JSONArray {
        val arr = JSONArray()
        bugs.forEach { bug ->
            val probability = bug.probability
                .takeIf { PendingBug.isKnownProbability(it) }.orEmpty()
            arr.put(
                JSONObject()
                    .put("client_uid", bug.clientUid)
                    .put("title", bug.title.trim())
                    .put("description", descriptionOf(bug))
                    .put("severity", bug.severity)
                    .put("assignee_person_id", 0)
                    .put("probability", probability)
                    .put("probability_detail", bug.probabilityDetail.trim().take(MAX_PROBABILITY_DETAIL))
                    .put("environment", bug.environment.trim().take(MAX_ENVIRONMENT))
            )
        }
        return arr
    }

    fun build(
        status: String,
        note: String,
        bugs: List<PendingBug>,
        blockType: String,
        skipReason: String,
        dupBugId: Int = 0
    ): JSONObject {
        val body = JSONObject()
            .put("status", status)
            .put("note", note)
            .put("client_version", Update.currentName())
        if (status == "fail") body.put("bugs", bugArray(bugs))
        if (status == "blocked" && blockType.isNotEmpty()) body.put("block_type", blockType)
        if (status == "skip" && skipReason.isNotEmpty()) body.put("skip_reason", skipReason)
        if (status == "duplicate" && dupBugId > 0) body.put("dup_bug_id", dupBugId)
        return body
    }

    fun of(item: PendingResult): JSONObject =
        build(item.status, item.note, item.bugs, item.blockType, item.skipReason)
}

/**
 * Durable queue of failed result submissions. One entry per run: re-enqueuing
 * the same run replaces the old entry, so a run can never be sent twice with
 * two different states.
 */
object ResultQueue {
    private const val FILE = "queue.json"
    private const val VERSION = 2

    @Synchronized
    fun all(ctx: Context): List<PendingResult> = read(ctx)

    @Synchronized
    fun enqueue(ctx: Context, item: PendingResult) {
        write(ctx, read(ctx).filter { it.runId != item.runId } + item)
    }

    /** 补录缺陷 / 补选阻塞类型后原位替换。 */
    @Synchronized
    fun update(ctx: Context, item: PendingResult) {
        val items = read(ctx)
        val index = items.indexOfFirst { it.runId == item.runId }
        if (index < 0) items.add(item) else items[index] = item
        write(ctx, items)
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

    /** 服务端要求补录：停止自动重试，等用户补齐。 */
    @Synchronized
    fun markNeedsFix(ctx: Context, runId: String, reason: String, error: String) {
        val items = read(ctx)
        val index = items.indexOfFirst { it.runId == runId }
        if (index >= 0) {
            val old = items[index]
            items[index] = old.copy(fixReason = reason, lastError = error, attempts = old.attempts + 1)
            write(ctx, items)
        }
    }

    /** 401：保留条目，等重新登录后继续补传。 */
    @Synchronized
    fun markNeedsLogin(ctx: Context, runId: String, error: String) {
        val items = read(ctx)
        val index = items.indexOfFirst { it.runId == runId }
        if (index >= 0) {
            val old = items[index]
            items[index] = old.copy(needsLogin = true, lastError = error)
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

    fun fixCount(ctx: Context): Int = all(ctx).count { it.needsFix }

    private fun file(ctx: Context) = File(ctx.applicationContext.filesDir, FILE)

    private fun read(ctx: Context): MutableList<PendingResult> {
        val f = file(ctx)
        if (!f.isFile) return mutableListOf()
        return try {
            val root = JSONObject(f.readText(Charsets.UTF_8))
            val version = root.optInt("version", 1)
            val arr = root.optJSONArray("items") ?: JSONArray()
            val items = ArrayList<PendingResult>(arr.length())
            for (i in 0 until arr.length()) {
                // 单条坏数据只跳过自己，不能拖垮整个队列
                val o = arr.optJSONObject(i) ?: continue
                val item = runCatching { PendingResult.fromJson(o, version) }.getOrNull() ?: continue
                if (item.runId.isNotEmpty()) items.add(item)
            }
            items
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
