package com.youdoo.perfbox.recorder

/**
 * 服务与界面的进程内状态快照。
 * 服务写、界面每秒读一次，字段全部 @Volatile，不持有 Context。
 */
object RecorderState {

    @Volatile
    var serviceRunning: Boolean = false

    @Volatile
    var wsConnected: Boolean = false

    @Volatile
    var wsError: String = ""

    @Volatile
    var recording: Boolean = false

    @Volatile
    var starting: Boolean = false

    @Volatile
    var runId: String = ""

    @Volatile
    var caseTitle: String = ""

    /** 当前正在写的段号（0 起，与服务端 upload 的 seg 一致）。 */
    @Volatile
    var segment: Int = 0

    @Volatile
    var startedAtMs: Long = 0L

    @Volatile
    var lastError: String = ""

    /** 实际生效的录制画质档位（设备不支持所选档位时会降级，界面据此显示真值）。 */
    @Volatile
    var videoProfile: String = ""

    @Volatile
    var pendingSegments: Int = 0

    @Volatile
    var pendingBytes: Long = 0L

    @Volatile
    var queueError: String = ""

    /** 本机录制身份与名字（名字以服务端 ack 为准）。 */
    @Volatile
    var recorderId: String = ""

    @Volatile
    var recorderName: String = ""

    /** 老服务端没认出新字段时置 true，界面上提示「名字以本地为准」。 */
    @Volatile
    var legacy: Boolean = false

    fun resetRecording() {
        recording = false
        starting = false
        runId = ""
        caseTitle = ""
        segment = 0
        startedAtMs = 0L
    }}
