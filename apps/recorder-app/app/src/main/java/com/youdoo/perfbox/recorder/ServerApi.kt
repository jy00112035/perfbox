package com.youdoo.perfbox.recorder

import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.util.Locale
import java.util.Random

/**
 * 与服务端的 HTTP 交互，只有两个动作：
 *   1. 首次配置时拉 /api/test/bootstrap 选工位；
 *   2. 按段上传视频（multipart/form-data，字段名 file）。
 * 全部走 HttpURLConnection + org.json，不引入任何第三方库。
 */
object ServerApi {

    private const val CONNECT_TIMEOUT_MS = 10000
    private const val READ_TIMEOUT_MS = 60000
    private const val MAX_RESPONSE_CHARS = 8 * 1024 * 1024

    fun fetchBootstrap(base: String, token: String): JSONObject {
        val url = URL(base.trimEnd('/') + "/api/test/bootstrap?token=" + encode(token))
        val conn = url.openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "GET"
            conn.connectTimeout = CONNECT_TIMEOUT_MS
            conn.readTimeout = CONNECT_TIMEOUT_MS
            val code = conn.responseCode
            val text = readAll(conn, code)
            if (code != 200) {
                throw IOException("HTTP $code " + errorMessage(text))
            }
            return JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }

    /**
     * 设备配对：一次性配对码换长期 token（这个接口刻意不带 token）。
     * 成功后调用方把服务器地址、token 和配对码绑定的工位一起写进本地。
     */
    fun pair(base: String, code: String, name: String, deviceKey: String,
             version: String): JSONObject {
        val url = URL(base.trimEnd('/') + "/api/pair/redeem")
        val conn = url.openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.connectTimeout = CONNECT_TIMEOUT_MS
            conn.readTimeout = CONNECT_TIMEOUT_MS
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            val body = JSONObject()
                .put("code", code)
                .put("purpose", "recorder")
                .put("name", name)
                .put("device_key", deviceKey)
                .put("version", version)
                .toString().toByteArray(Charsets.UTF_8)
            conn.setFixedLengthStreamingMode(body.size)
            conn.outputStream.use { it.write(body) }
            val status = conn.responseCode
            val text = readAll(conn, status)
            if (status !in 200..299) {
                val error = try {
                    JSONObject(text).optString("error")
                } catch (_: Exception) {
                    ""
                }
                val message = when (error) {
                    "code_required" -> "请输入配对码"
                    "code_invalid" -> "配对码不存在，请核对后重试"
                    "code_used" -> "配对码已经被使用，请让管理员重新生成"
                    "code_expired" -> "配对码已过期，请让管理员重新生成"
                    "code_revoked" -> "配对码已被吊销，请让管理员重新生成"
                    "purpose_mismatch" -> "这个配对码不是给录制端的"
                    else -> errorMessage(text).ifEmpty { "HTTP $status" }
                }
                throw IOException(message)
            }
            return JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }

    /**
     * 设备账号登录（每工位一个、三端共用）：POST /api/device/login，
     * 与配对码一样换长期 token + 绑定工位，成功后调用方写进本地。
     */
    fun deviceLogin(base: String, username: String, password: String,
                    name: String, deviceKey: String, version: String): JSONObject {
        val url = URL(base.trimEnd('/') + "/api/device/login")
        val conn = url.openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.connectTimeout = CONNECT_TIMEOUT_MS
            conn.readTimeout = CONNECT_TIMEOUT_MS
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            val body = JSONObject()
                .put("username", username)
                .put("password", password)
                .put("purpose", "recorder")
                .put("name", name)
                .put("device_key", deviceKey)
                .put("version", version)
                .toString().toByteArray(Charsets.UTF_8)
            conn.setFixedLengthStreamingMode(body.size)
            conn.outputStream.use { it.write(body) }
            val status = conn.responseCode
            val text = readAll(conn, status)
            if (status !in 200..299) {
                val error = try {
                    JSONObject(text).optString("error")
                } catch (_: Exception) {
                    ""
                }
                val message = when (error) {
                    "credentials_required" -> "请输入设备账号和密码"
                    "invalid_credentials" -> "账号或密码不正确"
                    "account_revoked" -> "设备账号已被吊销，请联系管理员"
                    "purpose_invalid" -> "用途不合法"
                    else -> errorMessage(text).ifEmpty { "HTTP $status" }
                }
                throw IOException(message)
            }
            return JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }

    data class UploadResult(val ok: Boolean, val code: Int, val message: String)

    /**
     * 上传一个段。服务端对同 run 同 seg 重传是覆盖（200），旧版返回 409
     * already_uploaded，两者都视为成功，调用方据此删本地文件。
     */
    fun uploadSegment(base: String, token: String, runId: String, seg: Int, file: File): UploadResult {
        val boundary = "----perfbox" + String.format(Locale.US, "%016x", Random().nextLong())
        val url = URL(
            base.trimEnd('/') + "/api/test/upload?run=" + encode(runId) +
                "&seg=" + seg + "&token=" + encode(token)
        )
        val head = (
            "--$boundary\r\n" +
                "Content-Disposition: form-data; name=\"file\"; filename=\"${file.name}\"\r\n" +
                "Content-Type: video/mp4\r\n\r\n"
            ).toByteArray(Charsets.UTF_8)
        val tail = "\r\n--$boundary--\r\n".toByteArray(Charsets.UTF_8)
        val total = head.size.toLong() + file.length() + tail.size

        val conn = url.openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.connectTimeout = CONNECT_TIMEOUT_MS
            conn.readTimeout = READ_TIMEOUT_MS
            conn.setRequestProperty("Content-Type", "multipart/form-data; boundary=$boundary")
            conn.setFixedLengthStreamingMode(total)
            conn.outputStream.use { out ->
                out.write(head)
                file.inputStream().use { input ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = input.read(buf)
                        if (n <= 0) break
                        out.write(buf, 0, n)
                    }
                }
                out.write(tail)
                out.flush()
            }
            val code = conn.responseCode
            val text = readAll(conn, code)
            if (code == 200 || code == 409) {
                return UploadResult(true, code, "")
            }
            return UploadResult(false, code, "HTTP $code " + errorMessage(text))
        } catch (e: IOException) {
            return UploadResult(false, -1, e.message ?: e.javaClass.simpleName)
        } finally {
            conn.disconnect()
        }
    }

    /** 改这台录制手机的名字：PUT /api/test/recorders/<id>，body {"name": "..."}。 */
    fun rename(base: String, token: String, recorderId: String, name: String): UploadResult {
        val url = URL(
            base.trimEnd('/') + "/api/test/recorders/" + encode(recorderId) + "?token=" + encode(token)
        )
        val conn = url.openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "PUT"
            conn.doOutput = true
            conn.connectTimeout = CONNECT_TIMEOUT_MS
            conn.readTimeout = CONNECT_TIMEOUT_MS
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            val body = JSONObject().put("name", name).toString().toByteArray(Charsets.UTF_8)
            conn.setFixedLengthStreamingMode(body.size)
            conn.outputStream.use { it.write(body) }
            val code = conn.responseCode
            val text = readAll(conn, code)
            if (code == 200) return UploadResult(true, code, "")
            val error = try {
                JSONObject(text).optString("error")
            } catch (_: Exception) {
                ""
            }
            val message = when (error) {
                "name_invalid" -> "名字要 1–40 个字"
                "recorder_not_found" -> "服务端还没登记这台录制端，先保存并重连一次"
                "bad_token" -> "口令不对"
                else -> errorMessage(text).ifEmpty { "HTTP $code" }
            }
            return UploadResult(false, code, message)
        } catch (e: IOException) {
            return UploadResult(false, -1, e.message ?: "网络不可用")
        } finally {
            conn.disconnect()
        }
    }

    private fun readAll(conn: HttpURLConnection, code: Int): String {
        val stream = if (code in 200..299) conn.inputStream else conn.errorStream
        val text = try {
            stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
        } catch (_: IOException) {
            ""
        }
        if (text.length > MAX_RESPONSE_CHARS) {
            throw IOException("响应过大（${text.length} 字符），已超过安全上限")
        }
        return text
    }

    private fun errorMessage(body: String): String {
        if (body.isBlank()) return ""
        return try {
            val json = JSONObject(body)
            json.optString("message").ifEmpty { json.optString("error") }
        } catch (_: Exception) {
            body.take(160)
        }
    }

    private fun encode(text: String): String = URLEncoder.encode(text, "UTF-8")
}
