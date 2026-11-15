package com.youdoo.perfbox.executor

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

/** Server-side error or unreachable server (httpStatus == 0). */
class ApiException(
    val httpStatus: Int,
    val code: String,
    override val message: String
) : Exception(message)

/**
 * Client for the /api/test/ endpoints: HttpURLConnection + org.json only.
 *
 * protocol.md v0.4 + server/testapi.py require ?token= on every call.
 * 10 s timeouts. GET (and the idempotent result POST) retry twice on I/O
 * errors; creating a run is deliberately not retried so a lost response can
 * never leave two runs on the same station.
 */
object Api {
    private const val TIMEOUT_MS = 10_000

    fun url(ctx: Context, path: String, params: Map<String, String> = emptyMap()): String {
        val sb = StringBuilder(Config.baseUrl(ctx)).append(path)
        sb.append(if (path.contains('?')) '&' else '?')
        sb.append("token=").append(enc(Config.token(ctx)))
        for ((key, value) in params) {
            sb.append('&').append(enc(key)).append('=').append(enc(value))
        }
        return sb.toString()
    }

    fun getJson(
        ctx: Context,
        path: String,
        params: Map<String, String> = emptyMap(),
        retries: Int = 2
    ): JSONObject = request(ctx, "GET", path, params, null, retries)

    fun postJson(ctx: Context, path: String, body: JSONObject, retries: Int): JSONObject =
        request(ctx, "POST", path, emptyMap(), body, retries)

    /**
     * 工位心跳：服务端只按 `station_heartbeats` 里最后一次心跳判定「执行 App 在线」，
     * 不再靠「多久前有过接口请求」推测。没选工位（0）不发；失败静默，下一轮自动重试。
     */
    fun heartbeat(ctx: Context) {
        if (Config.stationId(ctx) <= 0) return
        try {
            postJson(ctx, "/api/test/stations/heartbeat", JSONObject(), retries = 0)
        } catch (e: Exception) {
            // 心跳失败不打扰测试员，灯会在下一次成功时自己变绿
        }
    }

    private fun request(
        ctx: Context,
        method: String,
        path: String,
        params: Map<String, String>,
        body: JSONObject?,
        retries: Int
    ): JSONObject {
        var attempt = 0
        while (true) {
            try {
                return once(ctx, method, path, params, body)
            } catch (e: IOException) {
                if (attempt++ >= retries) {
                    throw ApiException(0, "network", "网络不可用：${e.message ?: e.javaClass.simpleName}")
                }
                Thread.sleep(400L * attempt)
            }
        }
    }

    private fun once(
        ctx: Context,
        method: String,
        path: String,
        params: Map<String, String>,
        body: JSONObject?
    ): JSONObject {
        val conn = URL(url(ctx, path, params)).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = method
            conn.connectTimeout = TIMEOUT_MS
            conn.readTimeout = TIMEOUT_MS
            conn.setRequestProperty("Accept", "application/json")
            // 工位身份：网页连接总览靠它识别「执行 App」。每次尝试都重新读，换工位后立即生效；
            // 还没选工位（0）就不带，不伪造身份。
            val stationId = Config.stationId(ctx)
            if (stationId > 0) {
                conn.setRequestProperty("X-PerfBox-Station", stationId.toString())
            }
            // 人员身份：只传 id，服务端按人员表取名字（改名自动生效）。同样每次尝试重读，
            // 换人后立即生效；没选人员（0）不带，也不传空串。
            val personId = Config.personId(ctx)
            if (personId > 0) {
                conn.setRequestProperty("X-PerfBox-Person", personId.toString())
            }
            if (body != null) {
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            }
            val status = conn.responseCode
            val stream = if (status in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            val json = if (text.isBlank()) JSONObject() else runCatching { JSONObject(text) }.getOrElse { JSONObject() }
            if (status !in 200..299) {
                throw ApiException(
                    status,
                    json.optString("error", "http_$status"),
                    json.optString("message", "服务端返回 HTTP $status")
                )
            }
            return json
        } finally {
            conn.disconnect()
        }
    }

    /** 把网络/服务端异常翻成用户能看懂的一句话（首次配置填错时要能对号入座）。 */
    fun friendly(e: Exception): String = when {
        e is ApiException && e.httpStatus == 401 ->
            "口令不对（服务端返回 401）：核对负责人给的 token 后重试"
        e is ApiException && e.httpStatus == 400 ->
            "请求被服务端拒绝（400）：检查地址和口令格式"
        e is ApiException && e.httpStatus == 0 ->
            e.message + "：检查地址有没有写错、手机和服务器是否同一局域网"
        else -> e.message ?: "连接失败"
    }

    // ---- 记录 / 复测（字段以 server/testapi.py 实现为准） -------------------

    /** 某人今天跑完的记录（按结束时间落在当天）。 */
    fun completedRuns(ctx: Context, personId: Int): JSONObject = getJson(
        ctx, "/api/test/runs/completed",
        mapOf("person_id" to personId.toString(), "page_size" to "100"),
        retries = 0
    )

    /** 某人跑过的全部记录（跨项目、跨版本；latest=0 保留每一次）。 */
    fun myRuns(ctx: Context, personId: Int, projectId: Int, versionId: Int): JSONObject {
        val params = LinkedHashMap<String, String>()
        params["person_id"] = personId.toString()
        params["latest"] = "0"
        params["page_size"] = "200"
        if (projectId > 0) params["project_id"] = projectId.toString()
        if (versionId > 0) params["version_id"] = versionId.toString()
        return getJson(ctx, "/api/test/results", params, retries = 0)
    }

    fun projects(ctx: Context): JSONArray =
        getJson(ctx, "/api/test/projects", mapOf("all" to "1"), retries = 0)
            .optJSONArray("projects") ?: JSONArray()

    fun versions(ctx: Context): JSONArray =
        getJson(ctx, "/api/test/versions", emptyMap(), retries = 0)
            .optJSONArray("versions") ?: JSONArray()

    /** 按用例翻历次（含作废以外的全部执行）。 */
    fun history(ctx: Context, caseId: Int, personId: Int): JSONObject = getJson(
        ctx, "/api/test/results/history",
        mapOf(
            "case_id" to caseId.toString(),
            "person_id" to personId.toString(),
            "page_size" to "100"
        ),
        retries = 0
    )

    /** 对已完成的分配发起复测：新增一条 run，旧记录原样保留。 */
    fun rerun(ctx: Context, assignmentId: Int, recorderId: String?): JSONObject {
        val body = JSONObject()
            .put("executor_version", BuildConfig.VERSION_NAME)
            .put("executor_code", BuildConfig.VERSION_CODE)
        // null = 不传，走服务端默认；"" = 这次不录；其他 = 指定录制手机。
        if (recorderId != null) body.put("recorder_id", recorderId)
        return postJson(ctx, "/api/test/assignments/$assignmentId/rerun", body, retries = 0)
    }

    /** 录制手机列表（online=1 只看在线；station_id=0 的可跨工位用）。 */
    fun recorders(ctx: Context, onlineOnly: Boolean, stationId: Int = 0): JSONObject {
        val params = LinkedHashMap<String, String>()
        if (onlineOnly) params["online"] = "1"
        if (stationId > 0) params["station_id"] = stationId.toString()
        return getJson(ctx, "/api/test/recorders", params, retries = 0)
    }

    /** 复测错误码 -> 人话（不把码直接怼给测试员）。 */
    fun rerunMessage(e: Exception): String {
        if (e !is ApiException) return e.message ?: "复测失败"
        return when (e.code) {
            "assignment_cancelled" -> "这条分配已取消，不能再测"
            "case_disabled" -> "这条用例已停用，不能再测"
            "person_inactive" -> "执行人已停用，请联系管理员"
            "version_not_found" -> "这条记录关联的版本不存在，请让管理员检查"
            "case_not_in_version" -> "这条用例不在该版本里，不能在这个版本下复测"
            "pkg_invalid" -> "包名格式不对，先检查用例配置"
            "rerun_not_ready" -> "这条还没跑完过，不能复测"
            "assignment_not_found" -> "找不到这条分配（可能已被删除）"
            "run_running" -> "这条还在跑，等它结束再点"
            "station_busy" -> "这个工位正有别的用例在跑，等它结束再点"
            "bad_token" -> "口令不对，去「我的」里核对 token"
            "case_not_found" -> "用例已被删除，联系管理员"
            else -> e.message
        }
    }

    /** 视频地址：历史行里给的是 /api/test/video/<file> 相对路径。 */
    fun videoUrl(ctx: Context, path: String): String =
        if (path.startsWith("http")) path
        else Config.baseUrl(ctx) + path + "?token=" + enc(Config.token(ctx))

    private fun enc(value: String): String = URLEncoder.encode(value, "UTF-8")
}
