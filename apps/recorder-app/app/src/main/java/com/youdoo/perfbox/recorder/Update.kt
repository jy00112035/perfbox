package com.youdoo.perfbox.recorder

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.security.MessageDigest

/** One successful /api/test/app/version answer that says "newer build exists". */
data class UpdateInfo(
    val latestCode: Int,
    val latestName: String,
    val mandatory: Boolean,
    val urlPath: String,
    val size: Long,
    val sha256: String,
    val notes: String
)

/**
 * 录制端自更新：只查自己的 /api/test/app/version?app=recorder&code=<当前 code>。
 *
 * 服务端判定强制与否；本端只做两件事：
 * 1. 成功拿到「强制更新」结论时，拦住下一次开始录制（绝不打断进行中的录制）；
 * 2. 断网、超时、字段异常、policy != ok 一律按可放行处理，绝不把 App 锁死。
 */
object Update {
    const val APP = "recorder"
    private const val CHECK_INTERVAL_MS = 10 * 60 * 1000L
    private const val TIMEOUT_MS = 5000
    private val main = Handler(Looper.getMainLooper())

    /** 只有一次成功且完整的响应才会置位；离线永远不会。 */
    @Volatile
    var blocking: UpdateInfo? = null
        private set

    /** 最近一次成功查到的新版本（含非强制），用于展示。 */
    @Volatile
    var latest: UpdateInfo? = null
        private set

    private var checking = false
    private var lastCheckAt = 0L

    fun currentCode(): Int = BuildConfig.VERSION_CODE
    fun currentName(): String = BuildConfig.VERSION_NAME

    /** 回前台时调用；10 分钟内不重复查，force 用于「检查更新」入口。 */
    fun maybeCheck(ctx: Context, force: Boolean = false, cb: ((UpdateInfo?, Boolean) -> Unit)? = null) {
        val config = AppConfig(ctx)
        if (!config.serverReady()) return
        if (checking) return
        val now = System.currentTimeMillis()
        if (!force && now - lastCheckAt < CHECK_INTERVAL_MS) return
        checking = true
        lastCheckAt = now
        Thread {
            var info: UpdateInfo? = null
            var must = false
            try {
                val json = getJson(
                    config.serverBase, config.token, "/api/test/app/version",
                    mapOf("app" to APP, "code" to currentCode().toString())
                )
                // no_release / degraded 都是明确的可放行信号
                if (json.optString("policy") == "ok" && json.optBoolean("update")) {
                    val latest = json.optJSONObject("latest")
                    if (latest != null) {
                        info = UpdateInfo(
                            latestCode = latest.optInt("code"),
                            latestName = latest.optString("name"),
                            mandatory = json.optBoolean("mandatory"),
                            urlPath = json.optString("url"),
                            size = json.optLong("size"),
                            sha256 = json.optString("sha256").lowercase(),
                            notes = json.optString("notes")
                        )
                        must = info.mandatory && info.latestCode > currentCode() &&
                            info.urlPath.isNotEmpty()
                    }
                }
            } catch (e: Exception) {
                // 断网 / 401 / 字段异常：一律放行
                info = null
                must = false
            }
            checking = false
            latest = info
            blocking = if (must) info else null
            main.post { cb?.invoke(info, must) }
        }.start()
    }

    fun promptInstall(activity: Activity, info: UpdateInfo) {
        if (!activity.packageManager.canRequestPackageInstalls()) {
            report(activity, info.latestCode, "install_rejected", fileName(info), "unknown_sources_disabled")
            AlertDialog.Builder(activity)
                .setTitle("需要允许安装应用")
                .setMessage("请允许「PerfBox 录制端」安装应用，然后回来再点一次「立即更新」。")
                .setPositiveButton("去设置") { _, _ ->
                    runCatching {
                        activity.startActivity(
                            Intent(
                                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                                Uri.parse("package:" + activity.packageName)
                            )
                        )
                    }
                }
                .setNegativeButton("取消", null)
                .show()
            return
        }

        val dialog = AlertDialog.Builder(activity)
            .setTitle("正在下载更新")
            .setMessage("0%")
            .setCancelable(false)
            .create()
        dialog.show()

        Thread {
            var failure: String? = null
            try {
                val file = download(activity, info) { percent ->
                    main.post { dialog.setMessage("$percent%") }
                }
                if (!signatureMatches(activity, file)) {
                    report(activity, info.latestCode, "verify_failed", file.name, "signature_mismatch")
                    failure = "下载包签名与已安装版本不一致，已取消安装。"
                } else {
                    main.post {
                        dialog.dismiss()
                        launchInstaller(activity, file, info.latestCode)
                    }
                }
            } catch (e: Exception) {
                report(activity, info.latestCode, "download_failed", fileName(info), e.message ?: "")
                failure = "下载失败：${e.message ?: "未知错误"}"
            }
            if (failure != null) {
                main.post {
                    dialog.dismiss()
                    AlertDialog.Builder(activity)
                        .setTitle("更新失败")
                        .setMessage(failure)
                        .setPositiveButton("知道了", null)
                        .show()
                }
            }
        }.start()
    }

    private fun fileName(info: UpdateInfo): String = "$APP-${info.latestCode}-${info.latestName}.apk"

    private fun download(ctx: Context, info: UpdateInfo, onProgress: (Int) -> Unit): File {
        val config = AppConfig(ctx)
        val dir = File(ctx.cacheDir, "update").apply { mkdirs() }
        val target = File(dir, fileName(info))
        if (target.exists() && target.length() == info.size &&
            sha256(target) == info.sha256
        ) {
            onProgress(100)
            return target
        }
        val part = File(dir, target.name + ".part")
        part.delete()

        val url = config.serverBase.trimEnd('/') + info.urlPath +
            (if (info.urlPath.contains('?')) '&' else '?') + "token=" + enc(config.token)
        val conn = URL(url).openConnection() as HttpURLConnection
        try {
            conn.connectTimeout = 15_000
            conn.readTimeout = 60_000
            val total = if (info.size > 0) info.size else conn.contentLengthLong
            conn.inputStream.use { input ->
                FileOutputStream(part).use { out ->
                    val buffer = ByteArray(64 * 1024)
                    var written = 0L
                    var lastPercent = -1
                    while (true) {
                        val read = input.read(buffer)
                        if (read <= 0) break
                        out.write(buffer, 0, read)
                        written += read
                        if (total > 0) {
                            val percent = (written * 100 / total).toInt().coerceIn(0, 100)
                            if (percent != lastPercent) {
                                lastPercent = percent
                                onProgress(percent)
                            }
                        }
                    }
                    out.fd.sync()
                }
            }
            if (info.size > 0 && part.length() != info.size) {
                throw IllegalStateException("文件长度不符（${part.length()} != ${info.size}）")
            }
        } finally {
            conn.disconnect()
        }
        if (info.sha256.isNotEmpty() && sha256(part) != info.sha256) {
            part.delete()
            throw IllegalStateException("SHA-256 校验失败")
        }
        if (!part.renameTo(target)) {
            part.delete()
            throw IllegalStateException("无法保存安装包")
        }
        return target
    }

    private fun launchInstaller(activity: Activity, file: File, code: Int) {
        val uri = ApkProvider.uriFor(activity, file)
        val intent = Intent(Intent.ACTION_VIEW)
            .setDataAndType(uri, "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        try {
            activity.startActivity(intent)
        } catch (e: Exception) {
            report(activity, code, "install_failed", file.name, e.message ?: "")
            AlertDialog.Builder(activity)
                .setTitle("无法启动安装")
                .setMessage("安装器没有响应：${e.message ?: "未知错误"}")
                .setPositiveButton("知道了", null)
                .show()
        }
    }

    /** 用已安装包的证书校验下载包，防止被替换。 */
    private fun signatureMatches(ctx: Context, apk: File): Boolean {
        val pm = ctx.packageManager
        @Suppress("DEPRECATION")
        val self = pm.getPackageInfo(ctx.packageName, android.content.pm.PackageManager.GET_SIGNATURES)
        @Suppress("DEPRECATION")
        val installed = self.signatures?.firstOrNull()?.toByteArray() ?: return false
        @Suppress("DEPRECATION")
        val archive = pm.getPackageArchiveInfo(
            apk.absolutePath,
            android.content.pm.PackageManager.GET_SIGNATURES
        )
        @Suppress("DEPRECATION")
        val candidate = archive?.signatures?.firstOrNull()?.toByteArray() ?: return false
        return MessageDigest.isEqual(installed, candidate)
    }

    private fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val read = input.read(buffer)
                if (read <= 0) break
                digest.update(buffer, 0, read)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it.toInt() and 0xFF) }
    }

    /** 留痕永不阻断：失败只吞掉。 */
    fun report(ctx: Context, code: Int, event: String, file: String, detail: String) {
        Thread {
            runCatching {
                val config = AppConfig(ctx)
                postJson(
                    config.serverBase, config.token, "/api/test/app/report",
                    JSONObject()
                        .put("app", APP)
                        .put("code", code)
                        .put("event", event)
                        .put("file", file)
                        .put("detail", detail)
                )
            }
        }.start()
    }

    // ---- 最小 HTTP（与 ServerApi 同风格，不引依赖） --------------------------

    private fun getJson(
        base: String,
        token: String,
        path: String,
        params: Map<String, String>
    ): JSONObject {
        val sb = StringBuilder(base.trimEnd('/')).append(path)
        sb.append(if (path.contains('?')) '&' else '?').append("token=").append(enc(token))
        for ((key, value) in params) {
            sb.append('&').append(enc(key)).append('=').append(enc(value))
        }
        val conn = URL(sb.toString()).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "GET"
            conn.connectTimeout = TIMEOUT_MS
            conn.readTimeout = TIMEOUT_MS
            conn.setRequestProperty("Accept", "application/json")
            val status = conn.responseCode
            val stream = if (status in 200..299) conn.inputStream else conn.errorStream
            val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
            if (status !in 200..299) throw IOException("HTTP $status")
            return JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }

    private fun postJson(base: String, token: String, path: String, body: JSONObject) {
        val url = base.trimEnd('/') + path + "?token=" + enc(token)
        val conn = URL(url).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.connectTimeout = TIMEOUT_MS
            conn.readTimeout = TIMEOUT_MS
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            conn.responseCode
        } finally {
            conn.disconnect()
        }
    }

    private fun enc(text: String): String = URLEncoder.encode(text, "UTF-8")
}
