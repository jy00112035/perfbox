package com.youdoo.perfbox.recorder

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.InputType
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import java.util.Locale

/**
 * 录制端唯一界面：服务器/工位绑定、权限引导、状态与本地兜底停止。
 * 正常工作时固定手机无需操作，全部指令来自 Server 的 WebSocket。
 */
class MainActivity : Activity() {

    private lateinit var config: AppConfig

    private lateinit var serverEdit: EditText
    private lateinit var tokenEdit: EditText
    private lateinit var pairEdit: EditText
    private lateinit var acctUserEdit: EditText
    private lateinit var acctPassEdit: EditText
    private lateinit var bannerText: TextView
    private lateinit var stationText: TextView
    private lateinit var statusText: TextView
    private lateinit var identityText: TextView
    private lateinit var updateText: TextView
    private lateinit var permissionText: TextView
    private lateinit var queueText: TextView
    private lateinit var stopButton: Button
    private lateinit var fetchButton: Button
    private lateinit var permissionButton: Button
    private lateinit var presetButton: Button
    private lateinit var presetHint: TextView

    /** 上一秒是否处于「录制中」，用于状态切换时只提示一次。 */
    private var lastRecordingShown = false

    private val handler = Handler(Looper.getMainLooper())
    private val ticker = object : Runnable {
        override fun run() {
            refresh()
            handler.postDelayed(this, 1000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        config = AppConfig(this)
        intent?.getIntExtra(RecorderService.EXTRA_DEBUG_SLICE_BYTES, 0)
            ?.takeIf { it > 0 }?.let { config.debugSliceBytes = it }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        buildUi()
        serverEdit.setText(config.serverBase)
        tokenEdit.setText(config.token)
        if (hasCorePermissions()) {
            startRecorder(null)
        } else {
            requestPermissions()
        }
    }

    override fun onResume() {
        super.onResume()
        refresh()
        handler.removeCallbacks(ticker)
        handler.post(ticker)
        Update.maybeCheck(this) { _, _ -> runOnUiThread { refresh() } }
    }

    override fun onPause() {
        handler.removeCallbacks(ticker)
        super.onPause()
    }

    // ---- 界面 ---------------------------------------------------------------

    private fun buildUi() {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(20), dp(20), dp(32))
        }

        root.addView(textView("PerfBox 录制端 · v${Update.currentName()}", 22f, true))
        root.addView(textView("固定在工位支架上的录制手机 · 指令由 Server 经 WebSocket 下发", 13f, false).apply {
            setTextColor(Color.GRAY)
            setPadding(0, dp(4), 0, dp(16))
        })

        bannerText = textView("", 18f, true).apply {
            gravity = android.view.Gravity.CENTER
            setTextColor(Color.WHITE)
            setPadding(dp(16), dp(16), dp(16), dp(16))
            background = rounded(Color.rgb(96, 105, 125))
        }
        root.addView(bannerText, matchWidth())
        root.addView(primaryButton("打开取景框（调整机位）") {
            startActivity(Intent(this, PreviewActivity::class.java))
        })
        root.addView(textView(
            "开始录制前，先打开取景框，把电视画面和测试人员都放进虚线框内。",
            13f, false
        ).apply {
            setTextColor(Color.GRAY)
            setPadding(0, dp(6), 0, 0)
        })

        root.addView(sectionTitle("本机身份"))
        identityText = textView("", 13f, false).apply {
            setPadding(dp(14), dp(12), dp(14), dp(12))
            background = rounded(Color.rgb(245, 245, 245))
        }
        root.addView(identityText, matchWidth())
        root.addView(primaryButton("修改录制手机名称") { editRecorderName() })

        statusText = textView("", 14f, false).apply {
            setPadding(dp(14), dp(14), dp(14), dp(14))
            background = rounded(Color.rgb(245, 245, 245))
        }
        root.addView(statusText, matchWidth())
        updateText = textView("", 13f, false).apply {
            setPadding(dp(14), dp(10), dp(14), dp(10))
            background = rounded(Color.rgb(255, 241, 230))
            visibility = View.GONE
            setOnClickListener { Update.latest?.let { showUpdateDialog(it) } }
        }
        root.addView(updateText, matchWidth())

        root.addView(sectionTitle("服务器与工位"))
        serverEdit = EditText(this).apply {
            hint = "http://192.168.20.192:8765"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setTextColor(Color.BLACK)
        }
        root.addView(serverEdit, matchWidth())
        tokenEdit = EditText(this).apply {
            hint = "token（与服务端 --token 一致）"
            inputType = InputType.TYPE_CLASS_TEXT
            setTextColor(Color.BLACK)
        }
        root.addView(tokenEdit, matchWidth())

        pairEdit = EditText(this).apply {
            hint = "配对码（管理员生成，免填 IP / 口令）"
            inputType = InputType.TYPE_CLASS_TEXT
            setTextColor(Color.BLACK)
        }
        root.addView(pairEdit, matchWidth())
        root.addView(primaryButton("用配对码配对") { pairDevice() })

        acctUserEdit = EditText(this).apply {
            hint = "设备账号（管理员建，每工位一个）"
            inputType = InputType.TYPE_CLASS_TEXT
            setTextColor(Color.BLACK)
        }
        root.addView(acctUserEdit, matchWidth())
        acctPassEdit = EditText(this).apply {
            hint = "设备账号密码（至少 8 位）"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            setTextColor(Color.BLACK)
        }
        root.addView(acctPassEdit, matchWidth())
        root.addView(primaryButton("设备账号登录") { deviceAccountLogin() })

        root.addView(primaryButton("保存并重连") {
            saveConfig()
            startRecorder(RecorderService.ACTION_RELOAD)
            toast("已保存，正在重连 Server")
        })

        stationText = textView("", 14f, false).apply { setPadding(0, dp(8), 0, 0) }
        root.addView(stationText)

        fetchButton = primaryButton("读取工位列表") { fetchStations() }
        root.addView(fetchButton)

        root.addView(primaryButton("检查更新") { checkUpdate() })

        root.addView(sectionTitle("权限"))
        permissionText = textView("", 14f, false)
        root.addView(permissionText)
        permissionButton = primaryButton("授予相机 / 麦克风 / 通知权限") { requestPermissions() }
        root.addView(permissionButton)

        val settingsRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(6), 0, 0)
        }
        settingsRow.addView(primaryButton("电池优化设置") {
            openIntent(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
        }, weight())
        settingsRow.addView(primaryButton("应用详情 / 自启动") {
            openIntent(
                Intent(
                    Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.parse("package:$packageName")
                )
            )
        }, weight())
        root.addView(settingsRow)

        root.addView(sectionTitle("录制参数"))
        presetButton = primaryButton(presetLabel()) {
            config.recordPreset = config.recordPreset.next()
            presetButton.text = presetLabel()
            toast("下次录制生效：" + config.recordPreset.label)
        }
        root.addView(presetButton)
        presetHint = textView("", 13f, false).apply {
            setTextColor(Color.GRAY)
            setPadding(0, dp(6), 0, 0)
        }
        root.addView(presetHint)

        root.addView(sectionTitle("录制控制"))
        root.addView(
            textView(
                "正常流程由 Server 自动开始/停止；下面是断网或服务端异常时的本地兜底。",
                13f, false
            ).apply { setTextColor(Color.GRAY) }
        )
        stopButton = primaryButton("手动停止录制（兜底）") {
            startRecorder(RecorderService.ACTION_STOP_LOCAL)
        }
        root.addView(stopButton)

        root.addView(primaryButton("立即重试上传") {
            startRecorder(RecorderService.ACTION_RETRY_UPLOADS)
            toast("已请求立即重试")
        })

        root.addView(sectionTitle("上传队列"))
        queueText = textView("", 14f, false)
        root.addView(queueText)

        setContentView(ScrollView(this).apply { addView(root) })
    }

    private fun editRecorderName() {
        if (!config.stationReady()) {
            toast("先把服务器、口令和工位保存好")
            return
        }
        val input = EditText(this).apply {
            setText(config.displayName())
            setSelection(text.length)
        }
        val dialog = AlertDialog.Builder(this)
            .setTitle("录制手机名称")
            .setMessage("执行端按这个名字选机；1–40 字，保存后立刻同步到服务端。")
            .setView(input)
            .setPositiveButton("保存", null)
            .setNegativeButton("取消", null)
            .create()
        dialog.setOnShowListener {
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val name = input.text.toString().trim()
                if (name.isEmpty() || name.length > 40) {
                    toast("名字要 1–40 个字")
                    return@setOnClickListener
                }
                val button = dialog.getButton(AlertDialog.BUTTON_POSITIVE)
                button.isEnabled = false
                Thread {
                    val result = ServerApi.rename(config.serverBase, config.token, config.deviceKey, name)
                    runOnUiThread {
                        button.isEnabled = true
                        if (result.ok) {
                            config.serverName = name
                            RecorderState.recorderName = name
                            refresh()
                            dialog.dismiss()
                            toast("已改名：$name")
                        } else {
                            toast("改名失败：${result.message}")
                        }
                    }
                }.start()
            }
        }
        dialog.show()
    }

    private fun refresh() {
        val state = RecorderState
        val recording = state.recording

        bannerText.text = when {
            recording -> "● 录制中  " + elapsedText(state) + "\n" +
                state.caseTitle.ifEmpty { "录制任务" }
            state.starting -> "正在开始录制…"
            else -> "待命 · 等待 Server 开始录制"
        }
        bannerText.background = rounded(
            when {
                recording -> Color.rgb(198, 40, 40)
                state.starting -> Color.rgb(230, 126, 34)
                else -> Color.rgb(96, 105, 125)
            }
        )
        if (recording && !lastRecordingShown) {
            toast("已开始录制：" + state.caseTitle.ifEmpty { "录制任务" })
        }
        lastRecordingShown = recording

        val builder = StringBuilder()
        builder.append("服务：").append(if (state.serviceRunning) "运行中" else "未启动")
        builder.append('\n')
        builder.append("控制通道：").append(
            when {
                state.wsConnected -> "已连接，等待 Server 指令"
                state.wsError.isNotEmpty() -> "未连接（5 秒后重连）：" + state.wsError
                else -> "未连接（5 秒后重连）"
            }
        )
        builder.append('\n')
        builder.append("录制：").append(
            when {
                state.recording -> String.format(
                    Locale.US, "录制中 · %s · 第 %d 段 · %s",
                    state.caseTitle.ifEmpty { "录制任务" }, state.segment + 1, elapsedText(state)
                )
                state.starting -> "正在启动录制"
                else -> "空闲"
            }
        )
        if (state.lastError.isNotEmpty()) {
            builder.append('\n').append("提示：").append(state.lastError)
        }
        builder.append('\n').append("版本 v").append(Update.currentName())
        statusText.text = builder.toString()

        presetButton.text = presetLabel()
        presetHint.text = buildString {
            append("点一下切换档位，下次录制生效。延迟测量建议 720p60（每帧 16.7ms）；")
            append("1080p60 更清楚，但文件更大。")
            if (RecorderState.videoProfile.isNotEmpty()) {
                append("\n上次实际：").append(RecorderState.videoProfile)
                append("（设备不支持所选档位时会自动降级）")
            }
        }

        val name = RecorderState.recorderName.ifEmpty { config.displayName() }
        identityText.text = buildString {
            append("名称：").append(name)
            append('\n').append("身份：").append(config.deviceKey)
            append("（重装 / 重连 / 换工位都不变）")
            if (RecorderState.legacy) {
                append("\n服务端是旧版：名字沿用本机默认，升级服务端后自动对齐。")
            }
        }

        val block = Update.blocking
        val latest = Update.latest
        if (block != null) {
            updateText.text = "当前版本 v${Update.currentName()} 已停止使用，需更新到 v${block.latestName}；" +
                "更新前不会开始新的录制。点此更新。"
            updateText.visibility = View.VISIBLE
        } else if (latest != null) {
            updateText.text = "发现新版本 v${latest.latestName}，点此更新。"
            updateText.visibility = View.VISIBLE
        } else {
            updateText.visibility = View.GONE
        }

        stationText.text = if (config.stationReady()) {
            "已绑定工位：" + config.stationName + "（" + config.serverBase + "）"
        } else {
            "未绑定工位：请先保存服务器地址，再读取工位列表"
        }

        permissionText.text = String.format(
            Locale.US, "相机：%s　麦克风：%s　通知：%s",
            grantedText(Manifest.permission.CAMERA),
            grantedText(Manifest.permission.RECORD_AUDIO),
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) "无需"
            else grantedText(Manifest.permission.POST_NOTIFICATIONS)
        )
        permissionButton.isEnabled = !hasAllPermissions()

        queueText.text = String.format(
            Locale.US, "待上传 %d 段 / %.1f MB%s",
            state.pendingSegments,
            state.pendingBytes / 1024.0 / 1024.0,
            if (state.queueError.isNotEmpty()) "\n最近失败：" + state.queueError else ""
        )
        stopButton.isEnabled = state.recording || state.starting
        fetchButton.isEnabled = config.serverReady()
    }

    private fun elapsedText(state: RecorderState): String {
        if (state.startedAtMs <= 0L) return "00:00"
        val seconds = ((System.currentTimeMillis() - state.startedAtMs) / 1000L).coerceAtLeast(0L)
        return String.format(Locale.US, "%02d:%02d", seconds / 60, seconds % 60)
    }

    // ---- 配置与工位 ----------------------------------------------------------

    private fun saveConfig() {
        config.serverBase = serverEdit.text.toString()
        config.token = tokenEdit.text.toString()
        serverEdit.setText(config.serverBase)
        tokenEdit.setText(config.token)
        refresh()
    }

    /** 一次性配对码 -> 长期 token + 绑定工位（首次使用，不用手填 IP / 口令）。 */
    private fun pairDevice() {
        val code = pairEdit.text.toString().trim()
        if (code.isEmpty()) {
            toast("请输入管理员生成的配对码")
            return
        }
        val base = config.serverBase.ifEmpty { serverEdit.text.toString().trim() }
        if (base.isEmpty()) {
            toast("还没有服务器地址：请用预置安装包，或先在上面填写地址")
            return
        }
        toast("配对中…")
        Thread {
            try {
                val json = ServerApi.pair(base, code, config.displayName(),
                    config.deviceKey, Update.currentName())
                val token = json.optString("token")
                if (token.isEmpty()) throw IllegalStateException("服务端没有返回 token")
                config.serverBase = base
                config.token = token
                val sid = json.optInt("station_id", 0)
                if (sid > 0) {
                    config.stationId = sid
                    config.stationName = json.optString("station_name")
                    config.stationDevice = json.optString("station_device")
                }
                runOnUiThread {
                    serverEdit.setText(config.serverBase)
                    tokenEdit.setText(config.token)
                    pairEdit.setText("")
                    refresh()
                    startRecorder(RecorderService.ACTION_RELOAD)
                    toast("配对成功" + if (config.stationReady())
                        "：" + config.stationName else "，请在下方读取工位列表")
                }
            } catch (e: Exception) {
                runOnUiThread { toast("配对失败：" + (e.message ?: "网络不可用")) }
            }
        }.start()
    }

    /** 设备账号（每工位一个、三端共用）-> 长期 token + 绑定工位；同用途新登录踢旧设备。 */
    private fun deviceAccountLogin() {
        val username = acctUserEdit.text.toString().trim()
        val password = acctPassEdit.text.toString()
        if (username.isEmpty() || password.isEmpty()) {
            toast("请填写设备账号和密码")
            return
        }
        val base = config.serverBase.ifEmpty { serverEdit.text.toString().trim() }
        if (base.isEmpty()) {
            toast("还没有服务器地址：请用预置安装包，或先在上面填写地址")
            return
        }
        toast("登录中…")
        Thread {
            try {
                val json = ServerApi.deviceLogin(base, username, password,
                    config.displayName(), config.deviceKey, Update.currentName())
                val token = json.optString("token")
                if (token.isEmpty()) throw IllegalStateException("服务端没有返回 token")
                config.serverBase = base
                config.token = token
                val sid = json.optInt("station_id", 0)
                if (sid > 0) {
                    config.stationId = sid
                    config.stationName = json.optString("station_name")
                    config.stationDevice = json.optString("station_device")
                }
                runOnUiThread {
                    serverEdit.setText(config.serverBase)
                    tokenEdit.setText(config.token)
                    acctUserEdit.setText("")
                    acctPassEdit.setText("")
                    refresh()
                    startRecorder(RecorderService.ACTION_RELOAD)
                    toast("账号登录成功" + if (config.stationReady())
                        "：" + config.stationName else "，请在下方读取工位列表")
                }
            } catch (e: Exception) {
                runOnUiThread { toast("账号登录失败：" + (e.message ?: "网络不可用")) }
            }
        }.start()
    }

    private fun fetchStations() {
        saveConfig()
        if (!config.serverReady()) {
            toast("请先填写服务器地址和 token")
            return
        }
        fetchButton.isEnabled = false
        fetchButton.text = "读取中…"
        val base = config.serverBase
        val token = config.token
        Thread {
            try {
                val bootstrap = ServerApi.fetchBootstrap(base, token)
                val stations = bootstrap.optJSONArray("stations") ?: JSONArray()
                val names = ArrayList<String>()
                val ids = ArrayList<Int>()
                val names2 = ArrayList<String>()
                val devices = ArrayList<String>()
                for (i in 0 until stations.length()) {
                    val row = stations.optJSONObject(i) ?: continue
                    val id = row.optInt("id", 0)
                    val name = row.optString("name")
                    if (id <= 0 || name.isEmpty()) continue
                    val device = row.optString("device")
                    names.add("$name（$device）")
                    ids.add(id)
                    names2.add(name)
                    devices.add(device)
                }
                runOnUiThread {
                    fetchButton.text = "读取工位列表"
                    refresh()
                    if (names.isEmpty()) {
                        toast("Server 还没有登记工位，请先在管理页创建")
                        return@runOnUiThread
                    }
                    AlertDialog.Builder(this)
                        .setTitle("选择本机绑定的工位")
                        .setItems(names.toTypedArray()) { _, which ->
                            config.stationId = ids[which]
                            config.stationName = names2[which]
                            config.stationDevice = devices[which]
                            refresh()
                            startRecorder(RecorderService.ACTION_RELOAD)
                            toast("已绑定 " + names2[which])
                        }
                        .setNegativeButton("取消", null)
                        .show()
                }
            } catch (e: Exception) {
                runOnUiThread {
                    fetchButton.text = "读取工位列表"
                    refresh()
                    toast("读取工位失败：" + (e.message ?: "网络不可用"))
                }
            }
        }.start()
    }

    private fun checkUpdate() {
        if (!config.serverReady()) {
            toast("请先填写服务器地址和 token")
            return
        }
        toast("正在检查更新…")
        Update.maybeCheck(this, force = true) { info, must ->
            runOnUiThread {
                refresh()
                if (info == null) {
                    toast("没有可用更新（或服务端连不上）")
                } else {
                    showUpdateDialog(info, must)
                }
            }
        }
    }

    private fun showUpdateDialog(info: UpdateInfo, mandatory: Boolean = Update.blocking != null) {
        val builder = AlertDialog.Builder(this)
            .setTitle(if (mandatory) "当前版本已停止使用" else "发现新版本 v${info.latestName}")
            .setMessage(
                (if (info.notes.isNotEmpty()) info.notes + "\n\n" else "") +
                    "最新版本：v${info.latestName}"
            )
            .setPositiveButton("立即更新") { _, _ -> Update.promptInstall(this, info) }
        if (!mandatory) builder.setNegativeButton("以后再说", null)
        builder.setCancelable(!mandatory).show()
    }

    private fun startRecorder(action: String?) {
        if (!hasCorePermissions()) return
        val intent = Intent(this, RecorderService::class.java)
        if (action != null) intent.action = action
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(intent)
        } else {
            startService(intent)
        }
    }

    // ---- 权限 ---------------------------------------------------------------

    private fun requiredPermissions(): Array<String> {
        val list = mutableListOf(Manifest.permission.CAMERA, Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            list.add(Manifest.permission.POST_NOTIFICATIONS)
        }
        return list.toTypedArray()
    }

    private fun hasAllPermissions(): Boolean =
        requiredPermissions().all {
            checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED
        }

    /** 通知权限被拒不影响录制，相机/麦克风才是硬门槛。 */
    private fun hasCorePermissions(): Boolean =
        checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED &&
            checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    private fun grantedText(permission: String): String =
        if (checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED) "已授权" else "未授权"

    private fun requestPermissions() {
        requestPermissions(requiredPermissions(), REQUEST_PERMISSIONS)
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQUEST_PERMISSIONS) return
        refresh()
        if (hasCorePermissions()) {
            startRecorder(null)
            if (!hasAllPermissions()) toast("通知权限未授予，状态栏通知可能不显示，录制不受影响")
        } else {
            toast("相机/麦克风权限未授予，录制无法启动；请到应用详情里手动开启")
        }
    }

    private fun openIntent(intent: Intent) {
        try {
            startActivity(intent)
        } catch (_: Exception) {
            toast("本机没有对应的系统设置页")
        }
    }

    // ---- 小工具 -------------------------------------------------------------

    private fun textView(content: String, size: Float, bold: Boolean): TextView =
        TextView(this).apply {
            text = content
            textSize = size
            if (bold) setTypeface(typeface, android.graphics.Typeface.BOLD)
        }

    private fun sectionTitle(content: String): TextView =
        textView(content, 16f, true).apply {
            setPadding(0, dp(24), 0, dp(8))
        }

    private fun primaryButton(content: String, onClick: () -> Unit): Button =
        Button(this).apply {
            text = content
            setOnClickListener { onClick() }
        }

    private fun presetLabel(): String = "画质：" + config.recordPreset.label

    private fun matchWidth(): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)

    private fun weight(): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
            marginEnd = dp(6)
        }

    private fun rounded(color: Int): GradientDrawable =
        GradientDrawable().apply {
            setColor(color)
            cornerRadius = dp(8).toFloat()
        }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    private fun toast(message: String) {
        Toast.makeText(this, message, Toast.LENGTH_SHORT).show()
    }

    companion object {
        private const val REQUEST_PERMISSIONS = 1001
    }
}
