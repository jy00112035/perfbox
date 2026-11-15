package com.youdoo.perfbox.executor

import android.content.Context
import android.content.SharedPreferences

/** Local state: server address, token, chosen station and person. */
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

    const val DEFAULT_TOKEN = "perfbox"

    private fun prefs(ctx: Context): SharedPreferences =
        ctx.applicationContext.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    fun baseUrl(ctx: Context): String = prefs(ctx).getString(KEY_BASE, "") ?: ""
    fun token(ctx: Context): String = prefs(ctx).getString(KEY_TOKEN, DEFAULT_TOKEN) ?: DEFAULT_TOKEN
    fun stationId(ctx: Context): Int = prefs(ctx).getInt(KEY_STATION_ID, 0)
    fun stationName(ctx: Context): String = prefs(ctx).getString(KEY_STATION_NAME, "") ?: ""
    fun personId(ctx: Context): Int = prefs(ctx).getInt(KEY_PERSON_ID, 0)
    fun personName(ctx: Context): String = prefs(ctx).getString(KEY_PERSON_NAME, "") ?: ""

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

    /** "192.168.1.2:8765" -> "http://192.168.1.2:8765"; null when empty. */
    fun normaliseBase(raw: String): String? {
        var base = raw.trim()
        if (base.isEmpty()) return null
        if (!base.startsWith("http://") && !base.startsWith("https://")) base = "http://$base"
        return base.trimEnd('/')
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
