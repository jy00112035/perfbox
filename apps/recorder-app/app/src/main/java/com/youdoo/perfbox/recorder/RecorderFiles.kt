package com.youdoo.perfbox.recorder

import android.content.Context
import java.io.File
import java.util.Locale

/**
 * 本地视频段命名，与 protocol.md / server/testapi.py 完全一致：
 *   seg 0   -> <run_id>.mp4
 *   seg N   -> <run_id>-NN.mp4   (两位补零，N = 1..99)
 * 同一 run 的所有段共用 run_id 前缀，单看文件名即可归组。
 */
object RecorderFiles {

    private val RUN_RE = Regex("^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")
    private val NAME_RE = Regex("^([0-9]{8}-[0-9]{6}-[0-9a-f]{4})(?:-(\\d{2}))?\\.mp4$")

    fun dir(context: Context): File = File(context.filesDir, "rec").also { it.mkdirs() }

    fun name(runId: String, seg: Int): String =
        if (seg == 0) "$runId.mp4" else String.format(Locale.US, "%s-%02d.mp4", runId, seg)

    fun file(context: Context, runId: String, seg: Int): File = File(dir(context), name(runId, seg))

    fun validRunId(runId: String): Boolean = RUN_RE.matches(runId)

    /** 从文件名反解 (run_id, seg)，不符合命名返回 null。 */
    fun parse(fileName: String): Pair<String, Int>? {
        val m = NAME_RE.matchEntire(fileName) ?: return null
        val seg = m.groupValues[2]
        return m.groupValues[1] to if (seg.isEmpty()) 0 else seg.toInt()
    }

    fun runFiles(context: Context, runId: String): List<File> =
        dir(context).listFiles().orEmpty().filter { parse(it.name)?.first == runId }
}
