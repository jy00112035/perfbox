package com.youdoo.perfbox.recorder

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.pm.PackageManager
import android.content.pm.ActivityInfo
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.DashPathEffect
import android.graphics.Paint
import android.graphics.RectF
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.params.StreamConfigurationMap
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.util.Size
import android.view.Gravity
import android.view.PixelCopy
import android.view.Surface
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.Button
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import java.util.Locale
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.math.abs

/**
 * 录制取景界面：固定在支架上的手机用它调整机位，保证一帧同时拍到电视与测试人员。
 *
 * 相机生命周期：
 * - 空闲（未录制）时本界面独占相机做实时预览；
 * - 服务端下发 rec_start 时，服务通过 [PreviewBridge] 请求本界面先关相机，
 *   关掉后才起录，避免两个 CameraDevice 抢同一个摄像头；
 * - 录制中不再开相机，改为展示关相机前的最后一帧定格图 + 红色「录制中」提示；
 * - 录制结束后本界面自动恢复实时预览。
 */
class PreviewActivity : Activity() {

    private lateinit var surfaceView: SurfaceView
    private lateinit var lockedImage: ImageView
    private lateinit var guideView: GuideOverlayView
    private lateinit var previewBox: FrameLayout
    private lateinit var statusChip: TextView
    private lateinit var timerText: TextView
    private lateinit var hintText: TextView
    private lateinit var recordingOverlay: LinearLayout
    private lateinit var recordingTimer: TextView
    private lateinit var startFlash: TextView

    private val main = Handler(Looper.getMainLooper())

    private lateinit var config: AppConfig

    private var cameraThread: HandlerThread? = null
    private var cameraDevice: CameraDevice? = null
    private var session: CameraCaptureSession? = null
    private var previewSize: Size? = null

    /** SurfaceView 的缓冲区尺寸；用 setFixedSize 锁死，屏幕方向和出图方向一致。 */
    private var bufferSize: Size? = null

    @Volatile
    private var surfaceReady = false

    /** 成片方向（顺时针角度），录制端用它写成片元数据。 */
    private var relativeRotation = 0

    private var sensorOrientation = -1
    private var facingBack = true

    @Volatile
    private var opening = false

    @Volatile
    private var wantPreview = false

    @Volatile
    private var resumed = false

    @Volatile
    private var closeWaiter: (() -> Unit)? = null

    private var lastRecording = false
    private var lastStarting = false
    private var flashUntil = 0L
    private var nextPreviewAttemptAt = 0L
    private var previewError = ""
    private var lastErrorToastAt = 0L

    private val ticker = object : Runnable {
        override fun run() {
            refresh()
            main.postDelayed(this, 500)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        config = AppConfig(this)
        // 取景界面用于把电视和测试人员同时拍进来，固定横屏：
        // 屏幕方向和相机出图方向一致，画面因此无需旋转即可正向，也就能等比铺满屏幕。
        // 手机平放在支架上时系统分不清横竖，交给重力感应反而会横竖乱跳。
        requestedOrientation =
            if (config.previewOrientation == ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE) {
                ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE
            } else {
                ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
            }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        window.statusBarColor = Color.BLACK
        window.navigationBarColor = Color.BLACK
        @Suppress("DEPRECATION")
        window.decorView.systemUiVisibility = (
            View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                or View.SYSTEM_UI_FLAG_FULLSCREEN
                or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
            )
        buildUi()
    }

    override fun onResume() {
        super.onResume()
        resumed = true
        PreviewBridge.releaseAction = { latch -> requestRelease(latch) }
        main.removeCallbacks(ticker)
        main.post(ticker)
        refresh()
    }

    override fun onPause() {
        resumed = false
        main.removeCallbacks(ticker)
        PreviewBridge.releaseAction = null
        stopPreview()
        super.onPause()
    }

    override fun onDestroy() {
        PreviewBridge.releaseAction = null
        stopPreview()
        super.onDestroy()
    }

    // ---- 界面 ---------------------------------------------------------------

    private fun buildUi() {
        val root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }

        previewBox = FrameLayout(this).apply {
            layoutParams = FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT,
                Gravity.CENTER
            )
            // 预览按等比铺满放大后会超出取景区域，超出的部分由容器裁掉（居中裁剪，不拉伸）。
            clipChildren = true
            clipToPadding = true
        }
        val size = previewSizeOrNull() ?: Size(1280, 720)
        previewSize = size
        surfaceView = SurfaceView(this)
        // 必须在 surface 创建之前锁定缓冲区尺寸：Camera2 按这个尺寸出图，
        // 画面比例由我们自己掌握，不再被控件尺寸二次拉伸。
        surfaceView.holder.setFixedSize(size.width, size.height)
        bufferSize = size
        surfaceView.holder.addCallback(object : SurfaceHolder.Callback {
            override fun surfaceCreated(h: SurfaceHolder) {
                surfaceReady = true
                startPreview()
            }

            override fun surfaceChanged(h: SurfaceHolder, format: Int, width: Int, height: Int) {
                layoutPreview()
            }

            override fun surfaceDestroyed(h: SurfaceHolder) {
                surfaceReady = false
                stopPreview()
            }
        })
        previewBox.addView(surfaceView, matchParent())
        previewBox.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> layoutPreview() }

        lockedImage = ImageView(this).apply {
            scaleType = ImageView.ScaleType.FIT_XY
            visibility = View.INVISIBLE
        }
        previewBox.addView(lockedImage, matchParent())

        guideView = GuideOverlayView(this)
        previewBox.addView(guideView, matchParent())

        recordingOverlay = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.argb(110, 0, 0, 0))
            visibility = View.GONE
        }
        recordingOverlay.addView(textView("●", 54f, true).apply {
            setTextColor(Color.rgb(255, 82, 82))
            gravity = Gravity.CENTER
        })
        recordingOverlay.addView(textView("录制中", 34f, true).apply {
            setTextColor(Color.WHITE)
            gravity = Gravity.CENTER
        })
        recordingTimer = textView("00:00", 30f, true).apply {
            setTextColor(Color.WHITE)
            gravity = Gravity.CENTER
            setPadding(0, dp(6), 0, 0)
        }
        recordingOverlay.addView(recordingTimer)
        recordingOverlay.addView(textView("画面已锁定 · 停止后自动恢复取景", 15f, false).apply {
            setTextColor(Color.argb(230, 255, 255, 255))
            gravity = Gravity.CENTER
            setPadding(0, dp(12), 0, 0)
        })
        previewBox.addView(recordingOverlay, matchParent())

        startFlash = textView("● 开始录制\n画面已锁定，请开始操作", 30f, true).apply {
            setTextColor(Color.WHITE)
            gravity = Gravity.CENTER
            setPadding(dp(32), dp(22), dp(32), dp(22))
            background = rounded(Color.rgb(198, 40, 40), 14)
            visibility = View.GONE
        }
        previewBox.addView(
            startFlash,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.CENTER
            )
        )

        root.addView(previewBox)

        val topBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(14), dp(10), dp(14), dp(10))
            setBackgroundColor(Color.argb(140, 0, 0, 0))
        }
        statusChip = textView("相机未就绪", 15f, true).apply {
            setTextColor(Color.WHITE)
            setPadding(dp(14), dp(8), dp(14), dp(8))
            background = rounded(Color.rgb(80, 88, 104), 10)
        }
        topBar.addView(statusChip)
        timerText = textView("", 18f, true).apply {
            setTextColor(Color.WHITE)
            setPadding(dp(14), 0, 0, 0)
            visibility = View.GONE
        }
        topBar.addView(timerText)
        topBar.addView(View(this), LinearLayout.LayoutParams(0, 1, 1f))
        topBar.addView(Button(this).apply {
            text = "翻转画面"
            setOnClickListener {
                // 手机倒装在支架上时画面会上下颠倒，一键翻 180°；方向会记下来，下次进来照旧。
                val flip = requestedOrientation != ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE
                val next =
                    if (flip) ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE
                    else ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
                config.previewOrientation = next
                requestedOrientation = next
            }
        })
        root.addView(
            topBar,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP
            )
        )

        val bottomBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(14), dp(10), dp(14), dp(10))
            setBackgroundColor(Color.argb(140, 0, 0, 0))
        }
        hintText = textView("", 14f, false).apply {
            setTextColor(Color.WHITE)
        }
        bottomBar.addView(
            hintText,
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        )
        bottomBar.addView(Button(this).apply {
            text = "返回"
            setOnClickListener { finish() }
        })
        root.addView(
            bottomBar,
            FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM
            )
        )

        setContentView(root)
    }

    // ---- 状态刷新 -----------------------------------------------------------

    private fun refresh() {
        val recording = RecorderState.recording
        val starting = RecorderState.starting
        val active = PreviewBridge.active || opening

        when {
            recording -> {
                statusChip.text = "● 录制中"
                statusChip.background = rounded(Color.rgb(198, 40, 40), 10)
                timerText.text = elapsedText()
                timerText.visibility = View.VISIBLE
            }

            starting -> {
                statusChip.text = "正在开始录制…"
                statusChip.background = rounded(Color.rgb(230, 126, 34), 10)
                timerText.visibility = View.GONE
            }

            active -> {
                statusChip.text = "取景中 · 请调整机位"
                statusChip.background = rounded(Color.rgb(46, 125, 50), 10)
                timerText.visibility = View.GONE
            }

            else -> {
                statusChip.text = if (previewError.isEmpty()) "相机未就绪" else "相机不可用 · 自动重试"
                statusChip.background = rounded(Color.rgb(80, 88, 104), 10)
                timerText.visibility = View.GONE
            }
        }

        hintText.text = when {
            recording -> "画面已锁定 · 录制中，停止后自动恢复取景"
            starting -> "正在开始录制，取景即将锁定"
            else -> "把电视画面和测试人员都放进虚线框内；画面上下颠倒就点右上角「翻转画面」"
        }

        // 进入「正在起录」时先抓一帧，防止关相机后画面变黑
        if (starting && !lastStarting) {
            lastStarting = true
            captureLockedFrame()
        }
        if (!starting) lastStarting = false

        recordingOverlay.visibility = if (recording) View.VISIBLE else View.GONE
        if (recording) {
            recordingTimer.text = elapsedText()
            if (!lastRecording) {
                lastRecording = true
                captureLockedFrame()
                showStartFlash()
            }
        } else if (lastRecording) {
            lastRecording = false
            lockedImage.setImageDrawable(null)
            lockedImage.visibility = View.INVISIBLE
            surfaceView.visibility = View.VISIBLE
            startFlash.visibility = View.GONE
        }

        if (System.currentTimeMillis() > flashUntil) startFlash.visibility = View.GONE

        if (resumed && !recording && !starting && !opening && cameraDevice == null &&
            System.currentTimeMillis() >= nextPreviewAttemptAt
        ) {
            startPreview()
        }
    }

    private fun elapsedText(): String {
        val started = RecorderState.startedAtMs
        if (started <= 0L) return "00:00"
        val seconds = ((System.currentTimeMillis() - started) / 1000L).coerceAtLeast(0L)
        return String.format(Locale.US, "%02d:%02d", seconds / 60, seconds % 60)
    }

    private fun showStartFlash() {
        startFlash.visibility = View.VISIBLE
        flashUntil = System.currentTimeMillis() + 2500L
    }

    /** 定格当前预览画面：录制开始后相机要交给服务，定格图就是最终取景效果。 */
    private fun captureLockedFrame() {
        if (!surfaceReady || surfaceView.visibility != View.VISIBLE) return
        if (lockedImage.visibility == View.VISIBLE) return
        val width = surfaceView.width
        val height = surfaceView.height
        if (width <= 0 || height <= 0) return
        // SurfaceView 拿不到 TextureView.bitmap，改用 PixelCopy 把当前这一帧拷出来。
        val bitmap = try {
            Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        } catch (_: Exception) {
            return
        }
        try {
            PixelCopy.request(
                surfaceView,
                bitmap,
                { result ->
                    if (result != PixelCopy.SUCCESS || isFinishing) return@request
                    // 定格图和预览区域等比对齐，避免定格瞬间画面跳一下。
                    val lp = lockedImage.layoutParams as FrameLayout.LayoutParams
                    val preview = surfaceView.layoutParams as FrameLayout.LayoutParams
                    lp.width = preview.width
                    lp.height = preview.height
                    lp.gravity = preview.gravity
                    lockedImage.layoutParams = lp
                    lockedImage.setImageBitmap(bitmap)
                    lockedImage.visibility = View.VISIBLE
                    surfaceView.visibility = View.INVISIBLE
                },
                main
            )
        } catch (_: Exception) {
        }
    }

    // ---- 相机 ---------------------------------------------------------------

    private fun startPreview() {
        if (!resumed) return
        if (RecorderState.recording || RecorderState.starting) return
        if (opening || cameraDevice != null || wantPreview) return
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            statusChip.text = "没有相机权限"
            return
        }
        val st = surfaceView.holder.surface ?: return
        if (!surfaceReady || !st.isValid) return

        opening = true
        wantPreview = true
        PreviewBridge.active = true

        val thread = HandlerThread("recorder-preview")
        thread.start()
        cameraThread = thread
        val handler = Handler(thread.looper)

        try {
            val manager = getSystemService(Context.CAMERA_SERVICE) as CameraManager
            val cameraId = chooseCamera(manager)
            val characteristics = manager.getCameraCharacteristics(cameraId)
            val map = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            val size = choosePreviewSize(map)
            previewSize = size
            sensorOrientation = characteristics.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 0
            facingBack =
                characteristics.get(CameraCharacteristics.LENS_FACING) !=
                    CameraCharacteristics.LENS_FACING_FRONT
            if (bufferSize != size) {
                bufferSize = size
                surfaceView.holder.setFixedSize(size.width, size.height)
            }
            layoutPreview()
            relativeRotation = recordingRotation()
            PreviewBridge.rotation = relativeRotation
            val previewSurface = st

            manager.openCamera(cameraId, object : CameraDevice.StateCallback() {
                override fun onOpened(device: CameraDevice) {
                    if (!wantPreview) {
                        device.close()
                        return
                    }
                    cameraDevice = device
                    val request = device.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW)
                    request.addTarget(previewSurface)
                    try {
                        device.createCaptureSession(
                            listOf(previewSurface),
                            object : CameraCaptureSession.StateCallback() {
                                override fun onConfigured(configured: CameraCaptureSession) {
                                    if (!wantPreview || cameraDevice !== device) {
                                        configured.close()
                                        return
                                    }
                                    session = configured
                                    try {
                                        configured.setRepeatingRequest(request.build(), null, handler)
                                    } catch (_: Exception) {
                                    }
                                    opening = false
                                    previewError = ""
                                    nextPreviewAttemptAt = 0L
                                    PreviewBridge.rotation = relativeRotation
                                    main.post { refresh() }
                                }

                                override fun onConfigureFailed(failed: CameraCaptureSession) {
                                    opening = false
                                    PreviewBridge.active = false
                                    previewError = "相机配置失败"
                                    nextPreviewAttemptAt = System.currentTimeMillis() + 3000L
                                    main.post {
                                        maybeToast("相机配置失败，正在自动重试")
                                        stopPreview()
                                    }
                                }
                            },
                            handler
                        )
                    } catch (e: Exception) {
                        opening = false
                        PreviewBridge.active = false
                        previewError = describe(e)
                        nextPreviewAttemptAt = System.currentTimeMillis() + 3000L
                        main.post {
                            maybeToast("打开取景失败：" + describe(e))
                            stopPreview()
                        }
                    }
                }

                override fun onDisconnected(device: CameraDevice) {
                    device.close()
                    if (cameraDevice === device) {
                        cameraDevice = null
                        session = null
                        opening = false
                        PreviewBridge.active = false
                        previewError = "相机已断开"
                        nextPreviewAttemptAt = System.currentTimeMillis() + 1000L
                        main.post { refresh() }
                    }
                }

                override fun onError(device: CameraDevice, error: Int) {
                    device.close()
                    if (cameraDevice === device) {
                        cameraDevice = null
                        session = null
                        opening = false
                        PreviewBridge.active = false
                        previewError = "相机出错（$error）"
                        nextPreviewAttemptAt = System.currentTimeMillis() + 3000L
                        main.post {
                            maybeToast("相机出错（$error），正在自动重试")
                            refresh()
                        }
                    }
                }
            }, handler)
        } catch (e: Exception) {
            opening = false
            PreviewBridge.active = false
            previewError = describe(e)
            nextPreviewAttemptAt = System.currentTimeMillis() + 3000L
            maybeToast("相机不可用：" + describe(e))
            stopPreview()
        }
    }

    /**
     * 关相机。只有 onClosed 回调之后才算真正释放，
     * 服务端要等这个回调才会开始录制（见 [PreviewBridge.releaseForRecording]）。
     */
    private fun stopPreview(onClosed: (() -> Unit)? = null) {
        wantPreview = false
        val device = cameraDevice
        val currentSession = session
        session = null
        cameraDevice = null
        opening = false
        try {
            currentSession?.close()
        } catch (_: Exception) {
        }
        if (device == null) {
            finishStop(onClosed)
            return
        }
        closeWaiter = { finishStop(onClosed) }
        try {
            device.close()
        } catch (_: Exception) {
            val waiter = closeWaiter
            closeWaiter = null
            waiter?.invoke()
        }
    }

    private fun finishStop(onClosed: (() -> Unit)?) {
        PreviewBridge.active = false
        cameraThread?.quitSafely()
        cameraThread = null
        onClosed?.invoke()
        main.post { refresh() }
    }

    /** 服务端起录前的请求：抓定格图 → 关相机 → 通知服务可以开始了。 */
    private fun requestRelease(latch: CountDownLatch) {
        main.post {
            captureLockedFrame()
            if (cameraDevice == null && !opening) {
                PreviewBridge.active = false
                latch.countDown()
                return@post
            }
            stopPreview { latch.countDown() }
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
        return fallback ?: throw IllegalStateException("设备没有可用摄像头")
    }

    /**
     * 按相机缓冲区的宽高比等比放大到铺满取景区域：居中裁剪，不拉伸、不留黑边。
     *
     * 缓冲区尺寸由 [SurfaceView] 的 setFixedSize 锁定，控件只是把这个引脚的画面
     * 按控件尺寸铺满，所以只要控件宽高比等于缓冲区宽高比，画面就不会变形。
     * 屏幕比例（如 20:9）比相机（16:9）更宽时，控件在竖直方向超出屏幕，由容器裁掉。
     */
    private fun layoutPreview() {
        val size = previewSize ?: return
        val boxWidth = previewBox.width
        val boxHeight = previewBox.height
        if (boxWidth <= 0 || boxHeight <= 0) return
        // 相机出图方向跟传感器走，不跟屏幕转：手机倒装（反向横屏）时画面会上下颠倒，
        // 需要把预览整体再转 180°；转 180° 不改变外框尺寸，依旧是等比铺满。
        val flipped = requestedOrientation == ActivityInfo.SCREEN_ORIENTATION_REVERSE_LANDSCAPE
        val rotation = if (flipped) 180f else 0f
        if (surfaceView.rotation != rotation) {
            surfaceView.rotation = rotation
            lockedImage.rotation = rotation
        }
        val bufferAspect = size.width.toFloat() / size.height.toFloat()
        val width: Int
        val height: Int
        if (boxWidth.toFloat() / boxHeight > bufferAspect) {
            width = boxWidth
            height = (boxWidth / bufferAspect).toInt()
        } else {
            height = boxHeight
            width = (boxHeight * bufferAspect).toInt()
        }
        val params = surfaceView.layoutParams as FrameLayout.LayoutParams
        if (params.width == width && params.height == height && params.gravity == Gravity.CENTER) {
            return
        }
        params.width = width
        params.height = height
        params.gravity = Gravity.CENTER
        surfaceView.layoutParams = params
    }

    /**
     * 成片方向：取景界面固定横屏，屏幕横放时相机横着出图，成片天然正向；
     * 反向横屏（手机倒装在支架上）则写成 180°。
     */
    private fun recordingRotation(): Int {
        if (sensorOrientation < 0) return 0
        val degrees = displayRotationDegrees()
        return if (facingBack) {
            ((sensorOrientation - degrees) % 360 + 360) % 360
        } else {
            (sensorOrientation + degrees) % 360
        }
    }

    @Suppress("DEPRECATION")
    private fun displayRotationDegrees(): Int =
        when (windowManager.defaultDisplay.rotation) {
            Surface.ROTATION_90 -> 90
            Surface.ROTATION_180 -> 180
            Surface.ROTATION_270 -> 270
            else -> 0
        }

    /** 优先 16:9（与录制的 1280x720 一致），其次取最接近 1280 宽的一档。 */
    private fun choosePreviewSize(map: StreamConfigurationMap?): Size {
        val sizes = map?.getOutputSizes(SurfaceHolder::class.java)?.toList().orEmpty()
        if (sizes.isEmpty()) return Size(1280, 720)
        val target = 16f / 9f
        val wide = sizes.filter {
            abs(it.width.toFloat() / it.height.toFloat() - target) < 0.01f && it.width <= 1920
        }
        if (wide.isNotEmpty()) return wide.maxByOrNull { it.width } ?: wide.first()
        return sizes.minByOrNull { abs(it.width - 1280) } ?: Size(1280, 720)
    }

    /** 提前问一次相机支持哪些尺寸，好在 surface 创建之前就把缓冲区锁死。 */
    private fun previewSizeOrNull(): Size? {
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            return null
        }
        return try {
            val manager = getSystemService(Context.CAMERA_SERVICE) as CameraManager
            val id = chooseCamera(manager)
            val map = manager.getCameraCharacteristics(id)
                .get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            choosePreviewSize(map)
        } catch (_: Exception) {
            null
        }
    }

    private fun describe(e: Exception): String =
        e.message?.takeIf { it.isNotBlank() } ?: e.javaClass.simpleName

    // ---- 小工具 -------------------------------------------------------------

    private fun textView(content: String, size: Float, bold: Boolean): TextView =
        TextView(this).apply {
            text = content
            textSize = size
            if (bold) setTypeface(typeface, android.graphics.Typeface.BOLD)
        }

    private fun matchParent(): FrameLayout.LayoutParams =
        FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.MATCH_PARENT
        )

    private fun rounded(color: Int, radiusDp: Int = 8): android.graphics.drawable.GradientDrawable =
        android.graphics.drawable.GradientDrawable().apply {
            setColor(color)
            cornerRadius = dp(radiusDp).toFloat()
        }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    private fun toast(message: String) {
        Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
    }

    /** 相机可能被别的应用短暂占用：失败时不要每 0.5 秒弹一次提示。 */
    private fun maybeToast(message: String) {
        val now = System.currentTimeMillis()
        if (now - lastErrorToastAt < 10_000L) return
        lastErrorToastAt = now
        toast(message)
    }
}

/**
 * 服务与取景界面之间的相机交接。
 *
 * 服务在起录前调用 [releaseForRecording]，取景界面关闭 CameraDevice 并通过
 * CountDownLatch 回调，服务最多等 3 秒后继续，避免两个 CameraDevice 抢同一颗摄像头。
 */
object PreviewBridge {

    @Volatile
    var releaseAction: ((CountDownLatch) -> Unit)? = null

    /** 取景界面是否正持有（或正在打开）相机。 */
    @Volatile
    var active: Boolean = false

    /** 取景画面所用的顺时针旋转角度；录制端用它写成片方向，保证所见即所得。-1 表示未知。 */
    @Volatile
    var rotation: Int = -1

    fun releaseForRecording(timeoutMs: Long = 3000L) {
        if (!active) return
        val action = releaseAction
        if (action == null) {
            // 取景界面恰好退到后台：它已经在 onPause 里关相机，等释放完成即可。
            val deadline = System.currentTimeMillis() + 1500L
            while (active && System.currentTimeMillis() < deadline) {
                try {
                    Thread.sleep(50L)
                } catch (_: InterruptedException) {
                    return
                }
            }
            return
        }
        val latch = CountDownLatch(1)
        try {
            action(latch)
        } catch (_: Exception) {
            return
        }
        try {
            latch.await(timeoutMs, TimeUnit.MILLISECONDS)
        } catch (_: InterruptedException) {
        }
    }
}

/** 取景安全框：框外压暗 + 虚线框 + 四角粗标记。 */
private class GuideOverlayView(context: Context) : View(context) {

    private val dim = Paint().apply { color = Color.argb(96, 0, 0, 0) }

    private val dashed = Paint().apply {
        isAntiAlias = true
        color = Color.argb(235, 255, 255, 255)
        style = Paint.Style.STROKE
        strokeWidth = dp(2.0)
        pathEffect = DashPathEffect(floatArrayOf(dp(10.0), dp(7.0)), 0f)
    }

    private val corner = Paint().apply {
        isAntiAlias = true
        color = Color.WHITE
        style = Paint.Style.STROKE
        strokeWidth = dp(4.0)
        strokeCap = Paint.Cap.ROUND
    }

    private val frame = RectF()

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0f || h <= 0f) return
        frame.set(w * 0.08f, h * 0.10f, w * 0.92f, h * 0.90f)

        canvas.drawRect(0f, 0f, w, frame.top, dim)
        canvas.drawRect(0f, frame.bottom, w, h, dim)
        canvas.drawRect(0f, frame.top, frame.left, frame.bottom, dim)
        canvas.drawRect(frame.right, frame.top, w, frame.bottom, dim)

        canvas.drawRoundRect(frame, dp(10.0), dp(10.0), dashed)

        val len = minOf(w, h) * 0.09f
        val inset = dp(4.0)
        val left = frame.left + inset
        val top = frame.top + inset
        val right = frame.right - inset
        val bottom = frame.bottom - inset

        canvas.drawLine(left, top, left + len, top, corner)
        canvas.drawLine(left, top, left, top + len, corner)

        canvas.drawLine(right, top, right - len, top, corner)
        canvas.drawLine(right, top, right, top + len, corner)

        canvas.drawLine(left, bottom, left + len, bottom, corner)
        canvas.drawLine(left, bottom, left, bottom - len, corner)

        canvas.drawLine(right, bottom, right - len, bottom, corner)
        canvas.drawLine(right, bottom, right, bottom - len, corner)
    }

    private fun dp(value: Double): Float = (value * resources.displayMetrics.density).toFloat()
}
