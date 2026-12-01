package com.youdoo.perfbox.recorder

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.Locale

/**
 * 按段的断点续传上传队列。
 *
 * - 录制期间只落本地，一个字节都不上传；
 * - rec_stop 确认结果是 fail 后才把该 run 的段入队（[uploadRun]）；
 * - 队列持久化在 filesDir/upload_queue.json，进程重启后继续；
 * - 单线程顺序处理，但某段失败只给该段 30 s 退避，不阻塞其他段；
 * - 每段最多重试 10 次，之后留在队列（改成 10 分钟慢速重试），可手动“立即重试”；
 * - 上传成功（200/409）立即删除本地文件并从队列移除。
 */
class UploadQueue(
    private val context: Context,
    private val config: AppConfig,
    private val onChanged: () -> Unit
) {

    class Item(
        var runId: String,
        var seg: Int,
        var fileName: String,
        var attempts: Int = 0,
        var nextAt: Long = 0L,
        var lastError: String = ""
    )

    private val queueFile = File(context.filesDir, "upload_queue.json")
    private val items = ArrayList<Item>()
    private val lock = Any()

    @Volatile
    private var running = false

    private var worker: Thread? = null

    fun start() {
        synchronized(lock) {
            load()
            importOrphans()
            persist()
        }
        publish()
        running = true
        val thread = Thread({ loop() }, "upload-queue")
        thread.isDaemon = true
        worker = thread
        thread.start()
    }

    fun stop() {
        running = false
        worker?.interrupt()
        worker = null
    }

    /** 把一段加入上传队列；只由 [uploadRun] 在结单结果为 fail 时调用。 */
    fun enqueue(runId: String, seg: Int) {
        val file = RecorderFiles.file(context, runId, seg)
        if (!file.isFile || file.length() <= 0L) return
        synchronized(lock) {
            val exists = items.any { it.runId == runId && it.seg == seg }
            if (!exists) {
                items.add(Item(runId, seg, file.name, 0, 0L, ""))
                persist()
            }
        }
        publish()
    }

    /** rec_stop 且结果为 fail：把这个 run 已录好的所有段入队上传。 */
    fun uploadRun(runId: String) {
        RecorderFiles.runFiles(context, runId).forEach { file ->
            val parsed = RecorderFiles.parse(file.name) ?: return@forEach
            if (file.length() > 0L) enqueue(parsed.first, parsed.second)
        }
    }

    /** rec_stop 且结果不是 fail：本地文件全部删除，队列里的段也一并移除。 */
    fun discardRun(runId: String) = cancelRun(runId)

    /** rec_cancel：该 run 的段全部作废，本地文件立即删除。 */
    fun cancelRun(runId: String) {
        synchronized(lock) {
            items.removeAll { it.runId == runId }
            RecorderFiles.runFiles(context, runId).forEach { it.delete() }
            persist()
        }
        publish()
    }

    fun retryNow() {
        synchronized(lock) {
            items.forEach {
                it.nextAt = 0L
                if (it.attempts >= MAX_ATTEMPTS) it.attempts = 0
            }
            persist()
        }
        publish()
    }

    fun hasRun(runId: String): Boolean = synchronized(lock) { items.any { it.runId == runId } }

    private fun loop() {
        while (running) {
            val item = synchronized(lock) {
                items.filter { it.nextAt <= System.currentTimeMillis() }
                    .minByOrNull { it.nextAt }
            }
            if (item == null) {
                sleep(1000)
                continue
            }
            upload(item)
        }
    }

    private fun upload(item: Item) {
        val file = File(RecorderFiles.dir(context), item.fileName)
        if (!file.isFile || file.length() <= 0L) {
            removeItem(item)
            file.delete()
            return
        }
        if (!config.serverReady()) {
            synchronized(lock) {
                item.lastError = "未配置 Server 地址或 token"
                item.nextAt = System.currentTimeMillis() + RETRY_BACKOFF_MS
                RecorderState.queueError = item.lastError
                persist()
            }
            publish()
            return
        }
        val result = ServerApi.uploadSegment(
            config.serverBase, config.token, item.runId, item.seg, file
        )
        if (result.ok) {
            file.delete()
            removeItem(item)
            return
        }
        synchronized(lock) {
            if (!items.contains(item)) return
            item.attempts += 1
            item.lastError = result.message
            item.nextAt = System.currentTimeMillis() +
                if (item.attempts >= MAX_ATTEMPTS) SLOW_RETRY_MS else RETRY_BACKOFF_MS
            RecorderState.queueError = String.format(
                Locale.US, "%s（第 %d 段，第 %d 次）", result.message, item.seg, item.attempts
            )
            persist()
        }
        publish()
    }

    private fun removeItem(item: Item) {
        synchronized(lock) {
            items.remove(item)
            persist()
        }
        publish()
    }

    /**
     * 启动时只清理空文件。录好的段要等 rec_stop 带上结果才决定上传/删除，
     * 所以这里不再像旧版那样把孤儿文件直接塞进上传队列。
     */
    private fun importOrphans() {
        RecorderFiles.dir(context).listFiles().orEmpty().forEach { file ->
            if (!file.isFile) return@forEach
            if (RecorderFiles.parse(file.name) == null) return@forEach
            if (file.length() <= 0L) file.delete()
        }
    }

    private fun persist() {
        val array = JSONArray()
        items.forEach { item ->
            array.put(JSONObject().apply {
                put("run_id", item.runId)
                put("seg", item.seg)
                put("file", item.fileName)
                put("attempts", item.attempts)
                put("next_at", item.nextAt)
                put("last_error", item.lastError)
            })
        }
        val tmp = File(queueFile.parentFile, queueFile.name + ".tmp")
        try {
            tmp.writeText(array.toString(), Charsets.UTF_8)
            if (!tmp.renameTo(queueFile)) {
                queueFile.writeText(array.toString(), Charsets.UTF_8)
                tmp.delete()
            }
        } catch (_: Exception) {
        }
    }

    private fun load() {
        if (!queueFile.isFile) return
        try {
            val array = JSONArray(queueFile.readText(Charsets.UTF_8))
            for (i in 0 until array.length()) {
                val obj = array.optJSONObject(i) ?: continue
                val runId = obj.optString("run_id")
                if (runId.isEmpty()) continue
                items.add(
                    Item(
                        runId = runId,
                        seg = obj.optInt("seg", 0),
                        fileName = obj.optString("file", RecorderFiles.name(runId, obj.optInt("seg", 0))),
                        attempts = obj.optInt("attempts", 0),
                        nextAt = obj.optLong("next_at", 0L),
                        lastError = obj.optString("last_error", "")
                    )
                )
            }
        } catch (_: Exception) {
            items.clear()
        }
    }

    private fun publish() {
        synchronized(lock) {
            RecorderState.pendingSegments = items.size
            RecorderState.pendingBytes = items.sumOf { item ->
                val f = File(RecorderFiles.dir(context), item.fileName)
                if (f.isFile) f.length() else 0L
            }
            if (items.isEmpty()) RecorderState.queueError = ""
        }
        onChanged()
    }

    private fun sleep(ms: Long) {
        try {
            Thread.sleep(ms)
        } catch (_: InterruptedException) {
        }
    }

    companion object {
        private const val RETRY_BACKOFF_MS = 30_000L
        private const val SLOW_RETRY_MS = 10 * 60_000L
        private const val MAX_ATTEMPTS = 10
    }
}
