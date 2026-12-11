package com.youdoo.perfbox.executor

import android.content.Context
import android.content.SharedPreferences

/** Local state: server address, machine token, account session, station and person. */
object Config {
    private const val FILE = "executor"
    private const val KEY_BASE = "server_base"
    private const val KEY_TOKEN = "token"
    private const val KEY_STATION_ID = "station_id"
    private const val KEY_STATION_NAME = "station_name"
    private const val KEY_PERSON_ID = "person_id"
    private const val KEY_PERSON_NAME = "person_name"
    private const val KEY_RECORDER_SET = "recorder_set"
    private const val KEY_RECORDER_ID = "recorder_id"
    private const val KEY_RECORDER_NAME = "recorder_name"

    // 账号会话（登录一次长期保持；工位选择保持独立）
    private const val KEY_SESSION_TOKEN = "session_token"
    private const val KEY_SESSION_BASE = "session_base"
    private const val KEY_SESSION_EXPIRES = "session_expires_at"
    private const val KEY_SESSION_ABSOLUTE = "session_absolute_expires_at"
    private const val KEY_USERNAME = "username"
    private const val KEY_ROLE = "role"
    private const val KEY_MUST_CHANGE = "must_change_password"

    const val DEFAULT_TOKEN = "perfbox"

    private fun prefs(ctx: Context): SharedPreferences =
        ctx.applicationContext.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    fun baseUrl(ctx: Context): String {
        val saved = prefs(ctx).getString(KEY_BASE, "") ?: ""
        if (saved.isNotEmpty()) return saved
        // 构建期注入的默认地址：安装后不用再填 IP；没注入就仍走手填流程。
        return BuildConfig.DEFAULT_SERVER_BASE.trim().trimEnd('/')
    }

    fun hasDefaultServer(): Boolean = BuildConfig.DEFAULT_SERVER_BASE.trim().isNotEmpty()
    fun token(ctx: Context): String = prefs(ctx).getString(KEY_TOKEN, DEFAULT_TOKEN) ?: DEFAULT_TOKEN
    fun stationId(ctx: Context): Int = prefs(ctx).getInt(KEY_STATION_ID, 0)
    fun stationName(ctx: Context): String = prefs(ctx).getString(KEY_STATION_NAME, "") ?: ""
    fun personId(ctx: Context): Int = prefs(ctx).getInt(KEY_PERSON_ID, 0)
    fun personName(ctx: Context): String = prefs(ctx).getString(KEY_PERSON_NAME, "") ?: ""

    // ---- 账号会话 ---------------------------------------------------------
    fun sessionToken(ctx: Context): String = prefs(ctx).getString(KEY_SESSION_TOKEN, "") ?: ""
    fun username(ctx: Context): String = prefs(ctx).getString(KEY_USERNAME, "") ?: ""
    fun role(ctx: Context): String = prefs(ctx).getString(KEY_ROLE, "tester") ?: "tester"
    fun mustChangePassword(ctx: Context): Boolean = prefs(ctx).getBoolean(KEY_MUST_CHANGE, false)

    /** 本地只做提前提示，最终以服务端 expires/absolute_expires 为准。 */
    fun isLoggedIn(ctx: Context): Boolean {
        val p = prefs(ctx)
        val token = p.getString(KEY_SESSION_TOKEN, "") ?: ""
        if (token.isEmpty()) return false
        if ((p.getString(KEY_SESSION_BASE, "") ?: "") != baseUrl(ctx)) return false
        val absolute = p.getLong(KEY_SESSION_ABSOLUTE, 0L)
        return absolute <= 0L || System.currentTimeMillis() < absolute * 1000
    }

    fun setSession(
        ctx: Context,
        token: String,
        expiresAt: Double,
        absoluteExpiresAt: Double,
        personId: Int,
        personName: String,
        username: String,
        role: String,
        mustChangePassword: Boolean
    ) {
        prefs(ctx).edit()
            .putString(KEY_SESSION_TOKEN, token)
            .putString(KEY_SESSION_BASE, baseUrl(ctx))
            .putLong(KEY_SESSION_EXPIRES, expiresAt.toLong())
            .putLong(KEY_SESSION_ABSOLUTE, absoluteExpiresAt.toLong())
            .putString(KEY_USERNAME, username)
            .putString(KEY_ROLE, role)
            .putBoolean(KEY_MUST_CHANGE, mustChangePassword)
            .putInt(KEY_PERSON_ID, personId)
            .putString(KEY_PERSON_NAME, personName)
            .apply()
    }

    /** 服务端每次响应都会带新的滑动过期时间，本地跟着更新即可。 */
    fun updateSessionExpiry(ctx: Context, expiresAt: Double) {
        if (expiresAt <= 0) return
        prefs(ctx).edit().putLong(KEY_SESSION_EXPIRES, expiresAt.toLong()).apply()
    }

    fun setMustChangePassword(ctx: Context, value: Boolean) {
        prefs(ctx).edit().putBoolean(KEY_MUST_CHANGE, value).apply()
    }

    /** 只清身份，不清服务器与工位（文档 4.6 第 8 条）。 */
    fun clearSession(ctx: Context) {
        prefs(ctx).edit()
            .remove(KEY_SESSION_TOKEN)
            .remove(KEY_SESSION_BASE)
            .remove(KEY_SESSION_EXPIRES)
            .remove(KEY_SESSION_ABSOLUTE)
            .remove(KEY_USERNAME)
            .remove(KEY_ROLE)
            .remove(KEY_MUST_CHANGE)
            .remove(KEY_PERSON_ID)
            .remove(KEY_PERSON_NAME)
            .apply()
    }

    /**
     * 录制手机选择：null = 跟随服务端默认（沿用上次 → 工位默认 → 不录）；
     * "" = 这次不录；其他 = 指定录制手机的 id。
     */
    fun recorderChoice(ctx: Context): String? =
        if (prefs(ctx).getBoolean(KEY_RECORDER_SET, false))
            prefs(ctx).getString(KEY_RECORDER_ID, "") ?: ""
        else null

    fun recorderName(ctx: Context): String =
        prefs(ctx).getString(KEY_RECORDER_NAME, "") ?: ""

    fun setRecorderChoice(ctx: Context, id: String?, name: String) {
        val p = prefs(ctx).edit()
        if (id == null) {
            p.remove(KEY_RECORDER_SET).remove(KEY_RECORDER_ID).remove(KEY_RECORDER_NAME)
        } else {
            p.putBoolean(KEY_RECORDER_SET, true)
                .putString(KEY_RECORDER_ID, id)
                .putString(KEY_RECORDER_NAME, name)
        }
        p.apply()
    }

    fun hasServer(ctx: Context): Boolean = baseUrl(ctx).isNotEmpty()

    /**
     * "example.com" -> "https://example.com"; "192.168.20.192:8765" stays plain
     * http, and an explicit scheme is always kept as typed.
     */
    fun normaliseBase(raw: String): String? {
        var base = raw.trim()
        if (base.isEmpty()) return null
        if (!base.startsWith("http://") && !base.startsWith("https://")) {
            base = (if (isLanHost(base)) "http://" else "https://") + base
        }
        return base.trimEnd('/')
    }

    /** Boxes on the factory LAN (bare IP / localhost) cannot speak TLS. */
    private fun isLanHost(raw: String): Boolean {
        val host = raw.substringBefore('/').substringBefore(':')
        if (host.isEmpty()) return false
        if (host == "localhost") return true
        val parts = host.split('.')
        return parts.size == 4 && parts.all { it.isNotEmpty() && it.all(Char::isDigit) }
    }

    /** Changing the server invalidates the station/person picked on the old one. */
    fun setServer(ctx: Context, base: String, token: String) {
        val p = prefs(ctx)
        val changed = p.getString(KEY_BASE, "") != base ||
            p.getString(KEY_TOKEN, DEFAULT_TOKEN) != token
        p.edit().putString(KEY_BASE, base).putString(KEY_TOKEN, token).apply()
        if (changed) clearSelection(ctx)
    }

    fun setStation(ctx: Context, id: Int, name: String) {
        prefs(ctx).edit().putInt(KEY_STATION_ID, id).putString(KEY_STATION_NAME, name).apply()
    }

    fun setPerson(ctx: Context, id: Int, name: String) {
        prefs(ctx).edit().putInt(KEY_PERSON_ID, id).putString(KEY_PERSON_NAME, name).apply()
    }

    fun clearStation(ctx: Context) {
        prefs(ctx).edit().remove(KEY_STATION_ID).remove(KEY_STATION_NAME).apply()
    }

    fun clearPerson(ctx: Context) {
        prefs(ctx).edit().remove(KEY_PERSON_ID).remove(KEY_PERSON_NAME).apply()
    }

    fun clearSelection(ctx: Context) {
        clearStation(ctx)
        clearPerson(ctx)
    }
}
