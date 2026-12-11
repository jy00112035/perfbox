package com.youdoo.perfbox.recorder

import android.content.Context
import android.content.SharedPreferences
import android.os.Build
import android.provider.Settings
import java.util.UUID

/**
 * 录制端本地配置：Server 地址、token、绑定的工位。
 * 首次由 MainActivity 填写并持久化，录制服务只读取这里。
 */
class AppConfig(context: Context) {

    private val appContext = context.applicationContext

    private val prefs: SharedPreferences =
        appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    /**
     * 这台录制手机的持久身份：取 Android ID，重装/重连/换工位/升级都不变；
     * 极少数取不到的设备才退化成一次生成并落盘的随机 id（重装会变，界面上会标出来）。
     */
    val deviceKey: String by lazy {
        val androidId = try {
            Settings.Secure.getString(appContext.contentResolver, Settings.Secure.ANDROID_ID).orEmpty()
        } catch (_: Exception) {
            ""
        }
        if (androidId.isNotEmpty() && androidId != "9774d56d682e549c") {
            androidId
        } else {
            prefs.getString(KEY_DEVICE_FALLBACK, "").orEmpty().ifEmpty {
                val generated = "dev-" + UUID.randomUUID().toString().replace("-", "").take(16)
                prefs.edit().putString(KEY_DEVICE_FALLBACK, generated).apply()
                generated
            }
        }
    }

    /** 服务端 ack 回来的名字，之后以它为准（改名也是写回服务端）。 */
    var serverName: String
        get() = prefs.getString(KEY_SERVER_NAME, "").orEmpty()
        set(value) {
            prefs.edit().putString(KEY_SERVER_NAME, value.trim()).apply()
        }

    /** 本地默认名：机型 + 绑定的工位；没绑工位就写未绑定。 */
    fun defaultName(): String {
        val model = Build.MODEL.ifEmpty { "Android 手机" }
        val station = stationName.ifEmpty { "未绑工位" }
        return "$model · $station"
    }

    /** 界面展示名：服务端名字优先，其次本地默认。 */
    fun displayName(): String = serverName.ifEmpty { defaultName() }

    /** 形如 http://192.168.20.192:8765，末尾不留斜杠；缺 scheme 时补 http://。 */
    var serverBase: String
        get() {
            val saved = prefs.getString(KEY_SERVER, "").orEmpty()
            if (saved.isNotEmpty()) return saved
            // 构建期注入的默认地址：安装后不用再填 IP；留空则仍回落到手填。
            var base = BuildConfig.DEFAULT_SERVER_BASE.trim().trimEnd('/')
            if (base.isNotEmpty() && !base.contains("://")) base = "http://$base"
            return base
        }
        set(value) {
            var base = value.trim().trimEnd('/')
            if (base.isNotEmpty() && !base.contains("://")) base = "http://$base"
            prefs.edit().putString(KEY_SERVER, base).apply()
        }

    fun hasDefaultServer(): Boolean = BuildConfig.DEFAULT_SERVER_BASE.trim().isNotEmpty()

    var token: String
        get() = prefs.getString(KEY_TOKEN, "").orEmpty()
        set(value) {
            prefs.edit().putString(KEY_TOKEN, value.trim()).apply()
        }

    var stationId: Int
        get() = prefs.getInt(KEY_STATION_ID, 0)
        set(value) {
            prefs.edit().putInt(KEY_STATION_ID, value).apply()
        }

    var stationName: String
        get() = prefs.getString(KEY_STATION_NAME, "").orEmpty()
        set(value) {
            prefs.edit().putString(KEY_STATION_NAME, value).apply()
        }

    /** 工位对应的 Agent device 键，WS hello 里上报，供 Server 建立工位→录制连接映射。 */
    var stationDevice: String
        get() = prefs.getString(KEY_STATION_DEVICE, "").orEmpty()
        set(value) {
            prefs.edit().putString(KEY_STATION_DEVICE, value).apply()
        }

    /**
     * 取景界面的屏幕方向（ActivityInfo.SCREEN_ORIENTATION_*）；-1 表示跟随手机。
     * 手机平放在支架上时系统判断不出横竖，只能靠「旋转画面」手动定方向，所以这里要记住。
     */
    var previewOrientation: Int
        get() = prefs.getInt(KEY_PREVIEW_ORIENTATION, -1)
        set(value) {
            prefs.edit().putInt(KEY_PREVIEW_ORIENTATION, value).apply()
        }

    /** 录制分辨率/帧率档位；测延迟时选 60fps，采样粒度可从 33ms 提到 16.7ms。 */
    var recordPreset: RecordPreset
        get() = RecordPreset.of(prefs.getString(KEY_RECORD_PRESET, ""))
        set(value) {
            prefs.edit().putString(KEY_RECORD_PRESET, value.key).apply()
        }

    /** 仅调试：切片字节阈值覆盖，0 = 走默认 15 分钟；非法值按默认处理。 */
    var debugSliceBytes: Int
        get() = prefs.getInt(KEY_DEBUG_SLICE_BYTES, 0)
        set(value) {
            val v = if (value <= 0) 0
            else value.toLong().coerceIn(MIN_DEBUG_SLICE_BYTES, RecorderService.SLICE_BYTES).toInt()
            prefs.edit().putInt(KEY_DEBUG_SLICE_BYTES, v).apply()
        }

    fun serverReady(): Boolean = serverBase.isNotEmpty() && token.isNotEmpty()

    fun stationReady(): Boolean = stationId > 0

    companion object {
        private const val PREFS_NAME = "recorder_config"
        private const val KEY_SERVER = "server_base"
        private const val KEY_TOKEN = "token"
        private const val KEY_STATION_ID = "station_id"
        private const val KEY_STATION_NAME = "station_name"
        private const val KEY_STATION_DEVICE = "station_device"
        private const val KEY_DEBUG_SLICE_BYTES = "debug_slice_bytes"
        private const val KEY_DEVICE_FALLBACK = "device_fallback"
        private const val KEY_SERVER_NAME = "server_name"
        private const val KEY_PREVIEW_ORIENTATION = "preview_orientation_v3"
        private const val KEY_RECORD_PRESET = "record_preset"
        private const val MIN_DEBUG_SLICE_BYTES = 1_000_000L
    }
}

/**
 * 录制画质档位：分辨率 + 帧率 + 码率一起定。
 *
 * 帧率直接决定延迟测量的粒度：30fps 每帧 33ms，60fps 每帧 16.7ms。
 * 码率按分辨率/帧率给够，避免 1080p60 因为码率太低糊成一片、反而没法数帧。
 */
enum class RecordPreset(
    val key: String,
    val label: String,
    val width: Int,
    val height: Int,
    val fps: Int,
    val bitrate: Int,
    val selectable: Boolean = true
) {
    P720_30("720p30", "720p · 30fps", 1280, 720, 30, 2_500_000),
    P720_60("720p60", "720p · 60fps", 1280, 720, 60, 5_000_000),
    P1080_30("1080p30", "1080p · 30fps", 1920, 1080, 30, 5_000_000),
    P1080_60("1080p60", "1080p · 60fps", 1920, 1080, 60, 8_000_000),

    /** 兜底档位：连 720p30 都录不起来时才用，不出现在切换列表里。 */
    FALLBACK_480P("480p30", "480p · 30fps", 640, 480, 30, 1_000_000, selectable = false);

    fun next(): RecordPreset {
        val list = values().filter { it.selectable }
        val index = list.indexOf(this).coerceAtLeast(0)
        return list[(index + 1) % list.size]
    }

    companion object {
        /** 默认 720p30（最省空间、最稳），未知/空值都回落它。 */
        fun of(key: String?): RecordPreset =
            values().firstOrNull { it.key == key && it.selectable } ?: P720_30
    }
}

