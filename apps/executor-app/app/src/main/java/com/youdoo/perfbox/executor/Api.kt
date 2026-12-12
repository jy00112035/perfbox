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

    fun postJson(
        ctx: Context,
        path: String,
        body: JSONObject,
        retries: Int,
        session: String? = null
    ): JSONObject = request(ctx, "POST", path, emptyMap(), body, retries, session)

    /**
     * Fail 点击即停录：此时 run 还是 running，keep=true 让录制端立刻停止、
     * 保留并上传已录段，而不是等缺陷表单提交后才停。
     */
    fun stopRecordingKeep(ctx: Context, runId: String): JSONObject =
        postJson(
            ctx,
            "/api/test/runs/$runId/rec",
            JSONObject().put("action", "stop").put("keep", true),
            retries = 1
        )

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

    /**
     * 设备配对：一次性配对码换长期 token。这个接口刻意不带 ?token=，
     * 配对码本身就是凭据；成功后调用方把 base/token/工位一起写进本地。
     */
    fun pair(base: String, code: String, name: String, deviceKey: String): JSONObject {
        val conn = URL(base.trimEnd('/') + "/api/pair/redeem").openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.connectTimeout = TIMEOUT_MS
            conn.readTimeout = TIMEOUT_MS
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            val body = JSONObject()
                .put("code", code)
                .put("purpose", "executor")
                .put("name", name)
                .put("device_key", deviceKey)
                .put("version", BuildConfig.VERSION_NAME)
            conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            val status = conn.responseCode
            val stream = if (status in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            val json = if (text.isBlank()) JSONObject()
            else runCatching { JSONObject(text) }.getOrElse { JSONObject() }
            if (status !in 200..299) {
                throw ApiException(status, json.optString("error", "http_$status"),
                    json.optString("message", "配对失败"))
            }
            return json
        } finally {
            conn.disconnect()
        }
    }

    /** 配对失败码 -> 人话。 */
    fun pairMessage(e: Exception): String {
        if (e !is ApiException) return e.message ?: "配对失败"
        return when (e.code) {
            "code_required" -> "请输入配对码"
            "code_invalid" -> "配对码不存在，请核对后重试"
            "code_used" -> "配对码已经被使用，请让管理员重新生成"
            "code_expired" -> "配对码已过期，请让管理员重新生成"
            "code_revoked" -> "配对码已被吊销，请让管理员重新生成"
            "purpose_mismatch" -> "这个配对码不是给执行端的"
            "purpose_invalid" -> "配对码用途不合法"
            else -> if (e.httpStatus == 0)
                "网络不可用：检查地址、WiFi 和服务器是否在运行" else e.message
        }
    }

    /**
     * 设备账号登录（每工位一个、三端共用）：POST /api/device/login，
     * 与配对码一样换长期 token + 绑定工位，成功后写进本地。
     */
    fun deviceLogin(base: String, username: String, password: String,
                    name: String, deviceKey: String): JSONObject {
        val conn = URL(base.trimEnd('/') + "/api/device/login").openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.connectTimeout = TIMEOUT_MS
            conn.readTimeout = TIMEOUT_MS
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            val body = JSONObject()
                .put("username", username)
                .put("password", password)
                .put("purpose", "executor")
                .put("name", name)
                .put("device_key", deviceKey)
                .put("version", BuildConfig.VERSION_NAME)
            conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            val status = conn.responseCode
            val stream = if (status in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() } ?: ""
            val json = if (text.isBlank()) JSONObject()
            else runCatching { JSONObject(text) }.getOrElse { JSONObject() }
            if (status !in 200..299) {
                throw ApiException(status, json.optString("error", "http_$status"),
                    json.optString("message", "账号登录失败"))
            }
            return json
        } finally {
            conn.disconnect()
        }
    }

    /** 设备账号登录错误码 -> 人话。 */
    fun deviceLoginMessage(e: Exception): String {
        if (e !is ApiException) return e.message ?: "账号登录失败"
        return when (e.code) {
            "credentials_required" -> "请输入设备账号和密码"
            "invalid_credentials" -> "账号或密码不正确"
            "account_revoked" -> "设备账号已被吊销，请联系管理员"
            "purpose_invalid" -> "用途不合法"
            "username_taken" -> "设备账号已被占用"
            else -> if (e.httpStatus == 0)
                "网络不可用：检查地址、WiFi 和服务器是否在运行" else e.message
        }
    }

    private fun request(
        ctx: Context,
        method: String,
        path: String,
        params: Map<String, String>,
        body: JSONObject?,
        retries: Int,
        session: String? = null
    ): JSONObject {
        var attempt = 0
        while (true) {
            try {
                return once(ctx, method, path, params, body, session)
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
        body: JSONObject?,
        sessionOverride: String? = null
    ): JSONObject {
        val conn = URL(url(ctx, path, params)).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = method
            conn.connectTimeout = TIMEOUT_MS
            conn.readTimeout = TIMEOUT_MS
            conn.setRequestProperty("Accept", "application/json")
            // 账号会话：登录后所有请求都带 Bearer；服务端以会话为准。
            // 旧共享 token 仍放在 query 上，机器身份（Agent / 录制端）与兼容期接口继续可用。
            val session = sessionOverride ?: Config.sessionToken(ctx)
            if (session.isNotEmpty()) {
                conn.setRequestProperty("Authorization", "Bearer $session")
            }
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
            // 会话滑动续期后的过期时间，客户端只用于本地提示
            conn.getHeaderField("X-Session-Expires-At")?.toDoubleOrNull()?.let {
                Config.updateSessionExpiry(ctx, it)
            }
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

    /** 带会话的请求失败时统一提示；本地待补传队列不会丢。 */
    fun sessionExpiredMessage(): String = "登录已过期，请重新登录（本机待补传的结果不会丢）"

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

    /** 重复 bug 的候选缺陷：默认本用例历史 + 同模块近期，q 非空时全项目搜索。 */
    fun duplicateBugs(ctx: Context, runId: String, q: String): JSONObject {
        val params = LinkedHashMap<String, String>()
        if (q.isNotBlank()) params["q"] = q
        return getJson(ctx, "/api/test/runs/$runId/duplicate-bugs", params, retries = 0)
    }

    /** 视频地址：历史行里给的是 /api/test/video/<file> 相对路径。 */
    fun videoUrl(ctx: Context, path: String): String =
        if (path.startsWith("http")) path
        else Config.baseUrl(ctx) + path + "?token=" + enc(Config.token(ctx))

    // ---- 缺陷回归（契约：docs/bug-regression-design.md §2.7） ---------------

    /** 我提交的缺陷（reporter=当前会话/人员）；可按项目 / 版本 / 模块筛。 */
    fun bugsMine(
        ctx: Context,
        state: String,
        projectId: Int,
        versionId: Int,
        module: String
    ): JSONObject {
        val params = LinkedHashMap<String, String>()
        if (state.isNotEmpty()) params["state"] = state
        if (projectId > 0) params["project_id"] = projectId.toString()
        if (versionId > 0) params["version_id"] = versionId.toString()
        if (module.isNotEmpty()) params["module"] = module
        return getJson(ctx, "/api/test/bugs/mine", params, retries = 0)
    }

    /** 某个缺陷的当前回归任务与历史（run 列表、结论）。 */
    fun bugRegression(ctx: Context, bugId: Int): JSONObject =
        getJson(ctx, "/api/test/bugs/$bugId/regression", emptyMap(), retries = 0)

    /**
     * 缺陷详情（服务端既有接口）：{bug, events, run}。
     * 回归展示「原缺陷内容」与「我提的 bug」详情都靠它；tester 只能看自己提/负责的。
     */
    fun bugDetail(ctx: Context, bugId: Int): JSONObject =
        getJson(ctx, "/api/test/bugs/$bugId", emptyMap(), retries = 0)

    /**
     * 回写回归结论：result=pass|fail；不通过时 comment 必填。
     * 契约里 run_id 可选（纯验证回归不带 run），本轮不发 new_bugs（团队已定不自动挂子缺陷）。
     */
    fun submitRegressionResult(
        ctx: Context,
        bugId: Int,
        assignmentId: Int,
        runId: String,
        result: String,
        comment: String
    ): JSONObject {
        val body = JSONObject()
            .put("assignment_id", assignmentId)
            .put("result", result)
            .put("comment", comment)
            .put("client_version", Update.currentName())
        if (runId.isNotEmpty()) body.put("run_id", runId)
        return postJson(ctx, "/api/test/bugs/$bugId/regression/result", body, retries = 2)
    }

    /** 回归接口错误码 -> 人话。 */
    fun regressionMessage(e: Exception): String {
        if (e !is ApiException) return e.message ?: "回归提交失败"
        return when (e.code) {
            "bug_state_invalid" -> "这个缺陷当前不在「待验证」状态，无法提交回归结论"
            "regression_exists" -> "这个缺陷已有一条进行中的回归任务"
            "bug_not_found" -> "缺陷不存在或已被删除"
            "assignment_not_found" -> "找不到这条回归任务（可能已被取消）"
            "subject_not_found" -> "回归执行人不存在，请联系管理员"
            "forbidden" -> "这条回归不是分配给你的，不能执行"
            "run_not_regression" -> "关联的执行记录不属于这次回归"
            "bad_token" -> "口令不对，去「我的」里核对 token"
            else -> friendly(e)
        }
    }

    // ---- 账号 / 会话 ---------------------------------------------------------

    /** POST /api/auth/login：成功返回 token / expires_at / absolute_expires_at / person。 */
    fun login(ctx: Context, username: String, password: String): JSONObject = postJson(
        ctx, "/api/auth/login",
        JSONObject().put("username", username).put("password", password).put("client", "app"),
        retries = 0,
        // 登录页可能残留过期会话，显式不带 Bearer，避免服务端先按旧会话判 401。
        session = ""
    )

    /** 注销只影响当前会话；失败不打扰用户，本地照常清空。 */
    fun logout(ctx: Context, token: String = Config.sessionToken(ctx)) {
        if (token.isEmpty()) return
        runCatching { postJson(ctx, "/api/auth/logout", JSONObject(), retries = 0, session = token) }
    }

    /** POST /api/auth/password：改密后服务端会让旧会话失效，调用方需要重新登录。 */
    fun changePassword(ctx: Context, oldPassword: String, newPassword: String): JSONObject = postJson(
        ctx, "/api/auth/password",
        JSONObject().put("old_password", oldPassword).put("new_password", newPassword),
        retries = 0
    )

    /** 登录 / 改密的错误码翻成人话。 */
    fun accountMessage(e: Exception): String {
        if (e !is ApiException) return e.message ?: "请求失败"
        return when (e.code) {
            "invalid_credentials", "bad_credentials", "wrong_password", "bad_username_or_password" ->
                "用户名或密码不正确"
            "account_locked", "locked" -> e.message.ifEmpty { "登录失败次数过多，请稍后再试" }
            "person_inactive", "account_disabled" -> "账号已停用，请联系管理员"
            "must_change_password" -> "请先修改初始密码"
            "weak_password" -> "新密码太短，请换一个"
            "old_password_invalid", "bad_old_password" -> "原密码不正确"
            else -> if (e.httpStatus == 404 || e.httpStatus == 405) {
                "服务端还没有账号接口（HTTP ${e.httpStatus}），请让管理员先升级服务端"
            } else friendly(e)
        }
    }

    private fun enc(value: String): String = URLEncoder.encode(value, "UTF-8")
}
