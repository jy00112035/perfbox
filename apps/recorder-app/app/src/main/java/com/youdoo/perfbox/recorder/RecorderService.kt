package com.youdoo.perfbox.recorder

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.util.Log
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.media.MediaRecorder
import android.media.ToneGenerator
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.ParcelFileDescriptor
import android.os.PowerManager
import android.os.SystemClock
import android.os.VibrationEffect
import android.os.Vibrator
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.SocketTimeoutException
import java.util.Locale
import java.util.concurrent.Executors

/**
 * 录制前台服务：常驻待命 + 单 MediaRecorder 录制 + WS 控制 + 按段上传。
 *
 * 待命状态下 WS 已连接，收到 Server 的 rec_start/rec_stop/rec_cancel 后
 * 直接在当前前台服务内起停录制，不依赖 Activity 在前台。
 */
class RecorderService : Service() {

    private lateinit var config: AppConfig
    private lateinit var uploads: UploadQueue
    private val io = Executors.newSingleThreadExecutor { r -> Thread(r, "recorder-io") }
    private val recLock = Any()

    private var recorder: MediaRecorder? = null
    private var cameraDevice: CameraDevice? = null
    private var captureSession: CameraCaptureSession? = null
    private var cameraThread: HandlerThread? = null

    /** 段号 → 已打开的 fd，等切片完成后统一关闭。 */
    private val descriptors = HashMap<Int, ParcelFileDescriptor>()

    @Volatile
    private var runId: String? = null

    @Volatile
    private var caseTitle: String = ""

    @Volatile
    private var currentSeg: Int = 0

    @Volatile
    private var armedSeg: Int = -1

    @Volatile
    private var recording = false

    @Volatile
    private var stopping = false

    /** stop 正在进行时又收到带结果的 rec_stop：先记下，停完再按它上传/删除。 */
    @Volatile
    private var pendingKeep: Boolean? = null

    @Volatile
    private var startedElapsed: Long = 0L

    private var wakeLock: PowerManager.WakeLock? = null
    private var monitor: Thread? = null
    private var tone: ToneGenerator? = null

    @Volatile
    private var wsRunning = false

    @Volatile
    private var wsClient: WsClient? = null

    private var wsThread: Thread? = null

    @Volatile
    private var wsDisconnectedAt: Long = 0L

    override fun onCreate() {
        super.onCreate()
        config = AppConfig(this)
        uploads = UploadQueue(this, config) { publishState() }
        uploads.start()
        createChannel()
        RecorderState.serviceRunning = true
        publishState()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureForeground()
        when (intent?.action) {
            ACTION_STOP_LOCAL -> requestStop("local")
            ACTION_RETRY_UPLOADS -> uploads.retryNow()
            ACTION_RELOAD -> restartWebSocket()
            else -> ensureWebSocket()
        }
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        wsRunning = false
        wsClient?.close()
        wsThread?.interrupt()
        if (recording || RecorderState.starting) {
            stopping = true
            // 结果还不知道：段先留在本地，重连后按服务端 rec_stop 的 keep 处理。
            finishRecording("service_destroyed", keep = null)
        } else {
            releaseEngine()
        }
        uploads.stop()
        io.shutdownNow()
        releaseWakeLock()
        try {
            tone?.release()
        } catch (_: Exception) {
        }
        tone = null
        RecorderState.serviceRunning = false
        RecorderState.wsConnected = false
        publishState()
        stopForeground(true)
        super.onDestroy()
    }

    // ---- 前台通知 -----------------------------------------------------------

    private fun ensureForeground() {
        val notification = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val type = foregroundServiceType()
            try {
                if (type != 0) {
                    startForeground(NOTIF_ID, notification, type)
                } else {
                    startForeground(NOTIF_ID, notification)
                }
            } catch (_: Exception) {
                startForeground(NOTIF_ID, notification)
            }
        } else {
            startForeground(NOTIF_ID, notification)
        }
    }

    private fun foregroundServiceType(): Int {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return 0
        var type = 0
        if (hasCameraPermission()) {
            type = type or ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA
        }
        if (hasAudioPermission()) {
            type = type or ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
        }
        return type
    }

    private fun createChannel() {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val channel = NotificationChannel(CHANNEL_ID, "录制状态", NotificationManager.IMPORTANCE_LOW)
        channel.setShowBadge(false)
        channel.setSound(null, null)
        manager.createNotificationChannel(channel)
    }

    private fun buildNotification(): Notification {
        val title: String
        val text: String
        when {
            recording -> {
                title = "录制中 · " + caseTitle.ifEmpty { "录制任务" }
                text = String.format(
                    Locale.US, "第 %d 段 · 已录 %s · 待上传 %d 段",
                    currentSeg + 1, elapsedText(), RecorderState.pendingSegments
                )
            }
            RecorderState.starting -> {
                title = "正在启动录制"
                text = caseTitle
            }
            else -> {
                title = "录制待命"
                val station = if (config.stationReady()) "工位：" + config.stationName else "未绑定工位"
                val link = if (RecorderState.wsConnected) "Server 已连接" else "Server 未连接"
                text = "$station · $link"
            }
        }
        val builder = Notification.Builder(this, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_menu_camera)
            .setContentTitle(title)
            .setContentText(text)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setContentIntent(activityIntent())
        if (recording) {
            builder.addAction(android.R.drawable.ic_media_pause, "停止录制", stopIntent())
        }
        return builder.build()
    }

    private fun updateNotification() {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        try {
            manager.notify(NOTIF_ID, buildNotification())
        } catch (_: Exception) {
        }
    }

    private fun activityIntent(): PendingIntent = PendingIntent.getActivity(
        this, 0, Intent(this, MainActivity::class.java),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
    )

    private fun stopIntent(): PendingIntent = PendingIntent.getService(
        this, 1, Intent(this, RecorderService::class.java).setAction(ACTION_STOP_LOCAL),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
    )

    private fun elapsedText(): String {
        if (startedElapsed <= 0L) return "00:00"
        val total = ((SystemClock.elapsedRealtime() - startedElapsed) / 1000L).coerceAtLeast(0L)
        return String.format(Locale.US, "%02d:%02d", total / 60, total % 60)
    }

    // ---- WebSocket 控制通道 --------------------------------------------------

    private fun ensureWebSocket() {
        if (wsThread?.isAlive == true) return
        wsRunning = true
        val thread = Thread({ wsLoop() }, "recorder-ws")
        thread.isDaemon = true
        wsThread = thread
        thread.start()
    }

    private fun restartWebSocket() {
        wsClient?.close()
        if (wsThread?.isAlive != true) ensureWebSocket()
    }

    private fun wsLoop() {
        while (wsRunning) {
            if (!config.serverReady()) {
                RecorderState.wsError = "未配置 Server 地址或 token"
                publishState()
                sleep(2000)
                continue
            }
            var client: WsClient? = null
            try {
                client = WsClient(config.serverBase, config.token)
                client.connect()
                wsClient = client
                RecorderState.wsConnected = true
                RecorderState.wsError = ""
                wsDisconnectedAt = 0L
                client.sendJson(
                    WsClient.buildHello(
                        config.stationId,
                        config.stationName,
                        config.stationDevice,
                        config.deviceKey,
                        android.os.Build.MODEL.orEmpty(),
                        config.displayName()
                    )
                )
                RecorderState.recorderId = config.deviceKey
                RecorderState.recorderName = config.displayName()
                publishState()
                while (wsRunning) {
                    val message = try {
                        client.readMessage()
                    } catch (_: SocketTimeoutException) {
                        client.sendPing()
                        if (System.currentTimeMillis() - client.lastRx > HEARTBEAT_TIMEOUT_MS) {
                            throw IOException("心跳超时")
                        }
                        continue
                    }
                    if (message != null) handleControl(message)
                }
            } catch (e: Exception) {
                RecorderState.wsError = WsClient.errorText(e)
            } finally {
                RecorderState.wsConnected = false
                wsDisconnectedAt = System.currentTimeMillis()
                wsClient = null
                client?.close()
                publishState()
            }
            if (wsRunning) sleep(WS_RETRY_MS)
        }
    }

    private fun handleControl(message: JSONObject) {
        val type = message.optString("type")
        if (type == "rec_hello_ack") {
            val name = message.optString("name")
            val id = message.optString("recorder_id")
            RecorderState.legacy = message.optBoolean("legacy")
            if (id.isNotEmpty()) RecorderState.recorderId = id
            if (name.isNotEmpty()) {
                config.serverName = name
                RecorderState.recorderName = name
            } else {
                RecorderState.recorderName = config.displayName()
            }
            publishState()
            return
        }
        val action = when (type) {
            "rec_start", "recorder_start" -> "start"
            "rec_stop", "recorder_stop" -> "stop"
            "rec_cancel", "recorder_cancel" -> "cancel"
            "rec" -> message.optString("action")
            else -> return
        }
        val target = message.optString("run_id").ifEmpty { message.optString("run") }
        if (target.isEmpty()) return
        when (action) {
            "start" -> beginRecording(target, message.optString("case_title"))
            // rec_stop 由服务端结单时下发：只有 fail 才带 keep=true。
            "stop" -> requestStop("server", target, message.optBoolean("keep", false))
            "cancel" -> requestCancel(target)
        }
    }

    private fun sendRecEvent(run: String, status: String, reason: String) {
        if (run.isEmpty()) return
        val event = JSONObject()
        event.put("type", "rec_event")
        event.put("run_id", run)
        event.put("event", status)
        if (reason.isNotEmpty()) event.put("reason", reason)
        event.put("segments", RecorderFiles.runFiles(this, run).size)
        event.put("ts", System.currentTimeMillis() / 1000.0)
        // 断网时事件发不出去：服务端会在重连后按 run 状态补发指令，
        // 本地已停止/入队，重复指令按幂等处理。
        wsClient?.sendJson(event)
    }

    // ---- 录制 ---------------------------------------------------------------

    private fun beginRecording(target: String, title: String) {
        if (!RecorderFiles.validRunId(target)) {
            sendRecEvent(target, "failed", "invalid_run_id")
            return
        }
        if (recording || RecorderState.starting || stopping) {
            if (target == runId) {
                sendRecEvent(target, "started", "already_recording")
            } else {
                sendRecEvent(target, "failed", "recorder_busy")
            }
            return
        }
        // 强制更新只拦「开始下一次录制」，绝不打断进行中的录制与上传
        val updateBlock = Update.blocking
        if (updateBlock != null) {
            sendRecEvent(target, "failed", "update_required")
            RecorderState.lastError =
                "当前版本 v${Update.currentName()} 已停止使用，需更新到 v${updateBlock.latestName}"
            publishState()
            updateNotification()
            return
        }
        if (!hasCameraPermission() || !hasAudioPermission()) {
            sendRecEvent(target, "failed", "permission_missing")
            RecorderState.lastError = "缺少相机或麦克风权限"
            publishState()
            updateNotification()
            return
        }
        if (!config.serverReady()) {
            sendRecEvent(target, "failed", "server_not_configured")
            return
        }
        runId = target
        caseTitle = title.ifEmpty { "录制任务" }
        currentSeg = 0
        armedSeg = -1
        stopping = false
        pendingKeep = null
        RecorderState.starting = true
        RecorderState.runId = target
        RecorderState.caseTitle = caseTitle
        RecorderState.segment = 0
        RecorderState.lastError = ""
        publishState()
        ensureForeground()
        updateNotification()
        io.execute { startEngine(target) }
    }

    private fun startEngine(target: String) {
        // 取景界面空闲时占着相机，起录前必须先让它释放，否则 openCamera 会失败。
        PreviewBridge.releaseForRecording()
        // MediaRecorder 的 OnError/OnInfo 回调要求创建线程带 Looper，
        // 因此编码器与相机会话都放在这个带 Looper 的线程上完成。
        val thread = HandlerThread("recorder-camera")
        thread.start()
        cameraThread = thread
        Handler(thread.looper).post { startEngineOnCameraThread(target) }
    }

    private fun startEngineOnCameraThread(target: String) {
        val handler = Handler(cameraThread!!.looper)
        try {
            val manager = getSystemService(Context.CAMERA_SERVICE) as CameraManager
            val cameraId = chooseCamera(manager)
            val hint = recordingOrientation()
            Log.i(TAG, "record orientation: hint=$hint")
            val pair = buildRecorder(target, 0, hint)
            if (stopping || runId != target) {
                // 起录过程中已经收到停止/取消，直接丢弃刚建好的编码器
                try {
                    pair.first.release()
                } catch (_: Exception) {
                }
                try {
                    pair.second.close()
                } catch (_: IOException) {
                }
                RecorderFiles.file(this, target, 0).delete()
                return
            }
            synchronized(recLock) {
                recorder = pair.first
                descriptors[0] = pair.second
            }
            val surface = pair.first.surface
            manager.openCamera(cameraId, object : CameraDevice.StateCallback() {
                override fun onOpened(device: CameraDevice) {
                    if (stopping || runId != target) {
                        device.close()
                        return
                    }
                    cameraDevice = device
                    val request = device.createCaptureRequest(CameraDevice.TEMPLATE_RECORD)
                    request.addTarget(surface)
                    @Suppress("DEPRECATION")
                    device.createCaptureSession(listOf(surface), object : CameraCaptureSession.StateCallback() {
                        override fun onConfigured(session: CameraCaptureSession) {
                            if (stopping || runId != target) {
                                session.close()
                                return
                            }
                            captureSession = session
                            try {
                                session.setRepeatingRequest(request.build(), null, handler)
                                synchronized(recLock) { pair.first.start() }
                                recording = true
                                RecorderState.starting = false
                                startedElapsed = SystemClock.elapsedRealtime()
                                RecorderState.startedAtMs = System.currentTimeMillis()
                                acquireWakeLock()
                                armNextSegment(1)
                                startMonitor()
                                updateNotification()
                                publishState()
                                promptRecordingStarted()
                                sendRecEvent(target, "started", "")
                            } catch (e: Exception) {
                                failStart("recorder_start_failed: " + describe(e))
                            }
                        }

                        override fun onConfigureFailed(session: CameraCaptureSession) {
                            failStart("camera_session_failed")
                        }
                    }, handler)
                }

                override fun onDisconnected(device: CameraDevice) {
                    device.close()
                    if (recording) requestStop("camera_disconnected") else failStart("camera_disconnected")
                }

                override fun onError(device: CameraDevice, error: Int) {
                    device.close()
                    if (recording) requestStop("camera_error_$error") else failStart("camera_error_$error")
                }
            }, handler)
        } catch (e: Exception) {
            failStart("camera_open_failed: " + describe(e))
        }
    }

    private fun failStart(reason: String) {
        val failedRun = runId
        recording = false
        RecorderState.starting = false
        RecorderState.lastError = reason
        releaseEngine()
        runId = null
        caseTitle = ""
        currentSeg = 0
        armedSeg = -1
        stopping = false
        RecorderState.resetRecording()
        RecorderState.lastError = reason
        updateNotification()
        publishState()
        if (failedRun != null) sendRecEvent(failedRun, "failed", reason)
    }

    /**
     * 成片方向：手机在支架上横放，相机本身就横着出图，成片不需要旋转（0°）；
     * 只有把取景界面翻成反向横屏（手机倒装）时才是 180°。
     *
     * 不能按屏幕旋转去推算：支架上的手机是平放的，系统一直以为界面是竖屏，
     * 照屏幕方向算会把横拍的片子写成竖的，播放器里就成了转向 90° 的画面。
     */
    private fun recordingOrientation(): Int {
        val fromPreview = PreviewBridge.rotation
        if (fromPreview >= 0) return fromPreview
        // 取景界面没开过时按挂载方式推算：正常横放就是正向，翻成反向横屏才转 180°。
        return if (config.previewOrientation == ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE) {
            180
        } else {
            0
        }
    }

    /**
     * 相机能不能按这个档位出图：分辨率要在输出尺寸列表里，帧率要有 AE 区间覆盖。
     * 直接拿 MediaRecorder 去试也行，但会在相机侧留下一次失败会话，不如先问清楚。
     */
    private fun cameraSupports(preset: RecordPreset): Boolean {
        return try {
            val manager = getSystemService(Context.CAMERA_SERVICE) as CameraManager
            val characteristics = manager.getCameraCharacteristics(chooseCamera(manager))
            val map = characteristics.get(
                CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP
            ) ?: return true
            val sizes = map.getOutputSizes(MediaRecorder::class.java) ?: return true
            if (sizes.none { it.width == preset.width && it.height == preset.height }) return false
            val ranges = characteristics.get(
                CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES
            ) ?: return true
            ranges.any { it.upper >= preset.fps }
        } catch (_: Exception) {
            // 查不到就交给 MediaRecorder.prepare 去判定，不在这里拦
            true
        }
    }

    /**
     * 建 MediaRecorder：720p/2.5 Mbps/30 fps/AAC 128 kbps；
     * 设备不接受时按设计降级到 640x480 再试一次。
     */
    private fun buildRecorder(
        target: String,
        seg: Int,
        orientationHint: Int
    ): Pair<MediaRecorder, ParcelFileDescriptor> {
        var lastError: Exception? = null
        // 优先用户选的档位；设备不支持（相机/编码器拒绝）就退回 720p30，
        // 再不行退到 480p，保证任何情况下都录得上。
        val wanted = config.recordPreset
        val attempts = buildList {
            add(wanted)
            if (wanted != RecordPreset.P720_30) add(RecordPreset.P720_30)
            add(RecordPreset.FALLBACK_480P)
        }
        for (preset in attempts) {
            if (!cameraSupports(preset)) {
                Log.w(TAG, "相机不支持 ${preset.label}，跳过")
                continue
            }
            val file = RecorderFiles.file(this, target, seg)
            file.delete()
            val descriptor = ParcelFileDescriptor.open(
                file,
                ParcelFileDescriptor.MODE_CREATE or
                    ParcelFileDescriptor.MODE_READ_WRITE or
                    ParcelFileDescriptor.MODE_TRUNCATE
            )
            val recorder = newRecorder()
            try {
                configureRecorder(recorder, descriptor, preset, orientationHint)
                if (preset != wanted) {
                    Log.w(TAG, "record preset ${wanted.key} 不受支持，已降级到 ${preset.label}")
                }
                RecorderState.videoProfile = preset.label
                return recorder to descriptor
            } catch (e: Exception) {
                lastError = e
                try {
                    recorder.release()
                } catch (_: Exception) {
                }
                try {
                    descriptor.close()
                } catch (_: IOException) {
                }
                file.delete()
            }
        }
        throw IOException(lastError?.message ?: "没有可用的录制参数")
    }

    @Suppress("DEPRECATION")
    private fun newRecorder(): MediaRecorder =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) MediaRecorder(this) else MediaRecorder()

    private fun configureRecorder(
        recorder: MediaRecorder,
        descriptor: ParcelFileDescriptor,
        preset: RecordPreset,
        orientationHint: Int
    ) {
        recorder.setAudioSource(MediaRecorder.AudioSource.MIC)
        recorder.setVideoSource(MediaRecorder.VideoSource.SURFACE)
        recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4)
        recorder.setVideoEncodingBitRate(preset.bitrate)
        recorder.setVideoFrameRate(preset.fps)
        recorder.setVideoSize(preset.width, preset.height)
        recorder.setVideoEncoder(MediaRecorder.VideoEncoder.H264)
        recorder.setAudioEncodingBitRate(AUDIO_BITRATE)
        recorder.setAudioSamplingRate(AUDIO_SAMPLE_RATE)
        recorder.setAudioChannels(1)
        recorder.setAudioEncoder(MediaRecorder.AudioEncoder.AAC)
        recorder.setOrientationHint(orientationHint)
        recorder.setOutputFile(descriptor.fileDescriptor)
        // 切片按体积驱动：阈值约 295 MB（由标称码率折算），MediaRecorder 到阈值
        // 自动切到下一个 fd，录制不中断。实测静态画面约 0.75–0.8 Mbps，单段
        // 时长可能显著超过 15 分钟，故不承诺"每 15 分钟一段"。
        // debugSliceBytes 只在联调时由 intent 注入，默认 0 仍走 295 MB 阈值。
        recorder.setMaxFileSize(
            config.debugSliceBytes.takeIf { it > 0 }?.toLong() ?: SLICE_BYTES)
        recorder.setOnErrorListener { _, what, extra ->
            if (recording) requestStop("recorder_error_${what}_$extra")
        }
        recorder.prepare()
    }

    private fun armNextSegment(seg: Int) {
        if (seg < 0 || seg > MAX_SEGMENT) return
        val target = runId ?: return
        if (armedSeg == seg) return
        val file = RecorderFiles.file(this, target, seg)
        file.delete()
        try {
            val descriptor = ParcelFileDescriptor.open(
                file,
                ParcelFileDescriptor.MODE_CREATE or
                    ParcelFileDescriptor.MODE_READ_WRITE or
                    ParcelFileDescriptor.MODE_TRUNCATE
            )
            synchronized(recLock) {
                val active = recorder
                if (active == null || !recording) {
                    descriptor.close()
                    file.delete()
                    return
                }
                active.setNextOutputFile(descriptor.fileDescriptor)
                descriptors[seg] = descriptor
            }
            armedSeg = seg
        } catch (_: Exception) {
            armedSeg = -1
            file.delete()
        }
    }

    /** 下一个段文件开始有数据，说明上一次切片已经发生。 */
    private fun checkRotation() {
        val armed = armedSeg
        if (armed < 0) return
        val target = runId ?: return
        val next = RecorderFiles.file(this, target, armed)
        if (!next.isFile || next.length() <= 0L) return
        val previous = armed - 1
        armedSeg = -1
        currentSeg = armed
        if (previous >= 0) {
            // 切片只落本地；等结单结果出来再决定上传或删除。
            closeDescriptor(previous)
        }
        RecorderState.segment = armed
        armNextSegment(armed + 1)
        publishState()
        updateNotification()
    }

    private fun startMonitor() {
        val thread = Thread({ monitorLoop() }, "recorder-monitor")
        thread.isDaemon = true
        monitor = thread
        thread.start()
    }

    private fun monitorLoop() {
        var lastNotification = 0L
        while (recording) {
            sleep(1000)
            if (!recording) break
            try {
                checkRotation()
            } catch (_: Exception) {
            }
            checkOfflineLimit()
            val now = System.currentTimeMillis()
            if (now - lastNotification >= 5000) {
                lastNotification = now
                updateNotification()
                publishState()
            }
        }
    }

    /** 断网后最多再录一段（15 分钟），之后自动停，等重连后服务端补发指令。 */
    private fun checkOfflineLimit() {
        if (!recording || RecorderState.wsConnected) {
            if (RecorderState.wsConnected) wsDisconnectedAt = 0L
            return
        }
        val now = System.currentTimeMillis()
        if (wsDisconnectedAt == 0L) wsDisconnectedAt = now
        if (now - wsDisconnectedAt >= OFFLINE_LIMIT_MS) {
            RecorderState.lastError = "断网超过 15 分钟，已自动停止录制"
            requestStop("offline_limit")
        }
    }

    private fun requestStop(reason: String, expectedRun: String? = null,
                            keep: Boolean? = null) {
        val active = runId
        if (active == null) {
            if (expectedRun != null) {
                decideLocal(expectedRun, keep)
                sendRecEvent(expectedRun, "stopped", "already_stopped")
            }
            return
        }
        if (expectedRun != null && expectedRun != active) {
            decideLocal(expectedRun, keep)
            sendRecEvent(expectedRun, "stopped", "already_stopped")
            return
        }
        if (stopping) {
            // 已经有停止流程在跑：把结果记下来，finishRecording 会用最新决定。
            if (keep != null && (expectedRun == null || expectedRun == active)) {
                pendingKeep = keep
            }
            return
        }
        stopping = true
        io.execute { finishRecording(reason, keep) }
    }

    /** 已经停录、还没拿到结果的 run：按结单结果上传或删除本地文件。 */
    private fun decideLocal(target: String, keep: Boolean?) {
        when (keep) {
            true -> uploads.uploadRun(target)
            false -> uploads.discardRun(target)
            null -> Unit
        }
    }

    private fun requestCancel(target: String) {
        val active = runId
        if (active == null || active != target) {
            uploads.cancelRun(target)
            sendRecEvent(target, "stopped", "cancelled")
            return
        }
        if (stopping) return
        stopping = true
        io.execute { finishRecording("cancelled", false) }
    }

    /**
     * 停止录制。keep 的含义：
     *   true  -> 结单结果为 fail：段全部入队上传；
     *   false -> 结单结果不是 fail：本地段全部删除；
     *   null  -> 本地原因自行停录（断网/相机异常）：先留在本地，等 rec_stop 带结果再决定。
     * 本方法只从 io 线程（或 onDestroy）调用。
     */
    private fun finishRecording(reason: String, keep: Boolean?) {
        val target = runId
        val lastSeg = currentSeg
        val wasRecording = recording
        recording = false
        monitor?.let {
            it.interrupt()
            try {
                it.join(1500)
            } catch (_: InterruptedException) {
            }
        }
        monitor = null
        try {
            synchronized(recLock) {
                try {
                    captureSession?.stopRepeating()
                } catch (_: Exception) {
                }
                try {
                    recorder?.stop()
                } catch (e: Exception) {
                    // 仅诊断日志：把 MediaRecorder.stop() 的真实异常打进 logcat，不改停止逻辑
                    Log.e(TAG, "MediaRecorder.stop failed (run=$target seg=$lastSeg)", e)
                    RecorderState.lastError = "停止录制时出错：" + describe(e)
                }
            }
        } finally {
            releaseEngine()
        }
        if (wasRecording) promptRecordingStopped()
        val decision = keep ?: pendingKeep
        pendingKeep = null
        if (target != null) {
            when (decision) {
                true -> {
                    // fail：全量入队上传（含已切片和最后一段）
                    uploads.uploadRun(target)
                    RecorderFiles.runFiles(this, target)
                        .filter { it.length() == 0L }
                        .forEach { it.delete() }
                    sendRecEvent(target, "stopped", reason)
                }
                false -> {
                    uploads.discardRun(target)
                    val why = if (reason == "cancelled") "cancelled" else "discarded"
                    sendRecEvent(target, "stopped", why)
                }
                null -> {
                    // 结果未知：有数据的段留着等结单；预开的空文件直接清掉。
                    RecorderFiles.runFiles(this, target)
                        .filter { it.length() == 0L }
                        .forEach { it.delete() }
                    sendRecEvent(target, "stopped", reason)
                }
            }
        }
        runId = null
        caseTitle = ""
        currentSeg = 0
        armedSeg = -1
        stopping = false
        releaseWakeLock()
        RecorderState.resetRecording()
        updateNotification()
        publishState()
    }

    private fun releaseEngine() {
        synchronized(recLock) {
            try {
                recorder?.reset()
            } catch (_: Exception) {
            }
            try {
                recorder?.release()
            } catch (_: Exception) {
            }
            recorder = null
            descriptors.values.forEach {
                try {
                    it.close()
                } catch (_: IOException) {
                }
            }
            descriptors.clear()
        }
        try {
            captureSession?.close()
        } catch (_: Exception) {
        }
        captureSession = null
        try {
            cameraDevice?.close()
        } catch (_: Exception) {
        }
        cameraDevice = null
        cameraThread?.quitSafely()
        cameraThread = null
    }

    private fun closeDescriptor(seg: Int) {
        synchronized(recLock) {
            descriptors.remove(seg)?.let {
                try {
                    it.close()
                } catch (_: IOException) {
                }
            }
        }
    }

    private fun chooseCamera(manager: CameraManager): String {
        var fallback: String? = null
        for (id in manager.cameraIdList) {
            val facing = manager.getCameraCharacteristics(id)
                .get(CameraCharacteristics.LENS_FACING)
            if (facing == CameraCharacteristics.LENS_FACING_BACK) return id
            if (fallback == null) fallback = id
        }
        return fallback ?: throw IOException("设备没有可用摄像头")
    }

    // ---- 电源与状态 ----------------------------------------------------------

    /** 起录/停录提示音：现场不看屏幕也能听出状态变化；起录的一声也会留在录像里当同步标记。 */
    private fun promptRecordingStarted() {
        beep(ToneGenerator.TONE_PROP_BEEP2, 320)
        vibrate(longArrayOf(0, 130, 110, 130))
    }

    private fun promptRecordingStopped() {
        beep(ToneGenerator.TONE_PROP_BEEP, 260)
        vibrate(longArrayOf(0, 220))
    }

    private fun beep(which: Int, durationMs: Int) {
        try {
            val generator = tone ?: ToneGenerator(AudioManager.STREAM_MUSIC, 100).also { tone = it }
            generator.startTone(which, durationMs)
        } catch (_: Exception) {
        }
    }

    private fun vibrate(pattern: LongArray) {
        try {
            val vibrator = getSystemService(Context.VIBRATOR_SERVICE) as? Vibrator ?: return
            if (vibrator.hasVibrator()) {
                vibrator.vibrate(VibrationEffect.createWaveform(pattern, -1))
            }
        } catch (_: Exception) {
        }
    }

    private fun acquireWakeLock() {
        if (wakeLock == null) {
            val manager = getSystemService(Context.POWER_SERVICE) as PowerManager
            wakeLock = manager.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "perfbox:recorder").apply {
                setReferenceCounted(false)
            }
        }
        wakeLock?.acquire(MAX_WAKE_LOCK_MS)
    }

    private fun releaseWakeLock() {
        try {
            if (wakeLock?.isHeld == true) wakeLock?.release()
        } catch (_: Exception) {
        }
    }

    private fun publishState() {
        RecorderState.recording = recording
        RecorderState.segment = currentSeg
        RecorderState.runId = runId ?: ""
        RecorderState.caseTitle = caseTitle
    }

    private fun hasCameraPermission(): Boolean =
        checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

    private fun hasAudioPermission(): Boolean =
        checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    private fun describe(e: Exception): String =
        e.message?.takeIf { it.isNotBlank() } ?: e.javaClass.simpleName

    private fun sleep(ms: Long) {
        try {
            Thread.sleep(ms)
        } catch (_: InterruptedException) {
        }
    }

    companion object {
        const val TAG = "PerfBoxRecorder"
        const val ACTION_ENSURE = "com.youdoo.perfbox.recorder.ENSURE"
        const val ACTION_STOP_LOCAL = "com.youdoo.perfbox.recorder.STOP_LOCAL"
        const val ACTION_RETRY_UPLOADS = "com.youdoo.perfbox.recorder.RETRY_UPLOADS"
        const val ACTION_RELOAD = "com.youdoo.perfbox.recorder.RELOAD"

        /** 调试用：`am start -n .MainActivity --ei debug_slice_bytes 8000000`。 */
        const val EXTRA_DEBUG_SLICE_BYTES = "debug_slice_bytes"

        private const val CHANNEL_ID = "recorder_status"
        private const val NOTIF_ID = 1001

        /** 切片阈值按默认档位（720p30）折算，切多大不随画质档位变化。 */
        private const val VIDEO_BITRATE = 2_500_000
        private const val AUDIO_BITRATE = 128_000
        private const val AUDIO_SAMPLE_RATE = 44_100

        // 按体积切片，阈值 = 标称码率(2.5 Mbps + 128 kbps) × 15 分钟 ≈ 295 MB；
        // 15 分钟只是折算依据，不是时长承诺（实测码率低时段时长会显著更长）。
        private const val SLICE_MS = 15 * 60 * 1000L
        internal const val SLICE_BYTES = SLICE_MS * (VIDEO_BITRATE + AUDIO_BITRATE) / 8000L
        private const val OFFLINE_LIMIT_MS = SLICE_MS
        private const val MAX_SEGMENT = 99
        private const val WS_RETRY_MS = 5000L
        private const val HEARTBEAT_TIMEOUT_MS = 60_000L
        private const val MAX_WAKE_LOCK_MS = 6 * 60 * 60 * 1000L
    }
}
