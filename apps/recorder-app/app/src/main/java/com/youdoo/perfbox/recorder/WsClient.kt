package com.youdoo.perfbox.recorder

import android.util.Base64
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.DataInputStream
import java.io.IOException
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketTimeoutException
import java.net.URI
import java.net.URLEncoder
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Locale
import javax.net.ssl.SSLContext

/**
 * 极简 RFC 6455 WebSocket 客户端（纯 JDK/Android，无第三方库）。
 *
 * 只覆盖服务端实际用到的能力：文本帧、单帧、客户端 mask、ping/pong、close。
 * common/ws.py 明确不支持分片与扩展，所以这里也不需要。
 */
class WsClient(serverBase: String, token: String) {

    private val uri = URI(serverBase.trim())
    private val secure = uri.scheme.equals("https", ignoreCase = true)
    private val host = uri.host ?: throw IOException("Server 地址缺少主机名")
    private val port = if (uri.port > 0) uri.port else if (secure) 443 else 80
    private val path = "/ws?role=recorder&token=" + URLEncoder.encode(token, "UTF-8")

    private var socket: Socket? = null
    private var input: DataInputStream? = null
    private var output: OutputStream? = null
    private val sendLock = Any()
    private val random = SecureRandom()

    /** 最近一次收到任何帧的时间，心跳超时判定用。 */
    @Volatile
    var lastRx: Long = System.currentTimeMillis()
        private set

    fun connect() {
        val sock = if (secure) {
            SSLContext.getDefault().socketFactory.createSocket() as Socket
        } else {
            Socket()
        }
        sock.tcpNoDelay = true
        sock.connect(InetSocketAddress(host, port), CONNECT_TIMEOUT_MS)
        sock.soTimeout = READ_TIMEOUT_MS
        socket = sock

        val key = ByteArray(16).also { random.nextBytes(it) }
        val keyText = Base64.encodeToString(key, Base64.NO_WRAP)
        val request = buildString {
            append("GET ").append(path).append(" HTTP/1.1\r\n")
            append("Host: ").append(host).append(':').append(port).append("\r\n")
            append("Upgrade: websocket\r\n")
            append("Connection: Upgrade\r\n")
            append("Sec-WebSocket-Key: ").append(keyText).append("\r\n")
            append("Sec-WebSocket-Version: 13\r\n\r\n")
        }
        sock.getOutputStream().write(request.toByteArray(Charsets.US_ASCII))
        sock.getOutputStream().flush()

        val buffered = BufferedInputStream(sock.getInputStream())
        val status = readHttpLine(buffered)
        if (status == null || !status.contains(" 101 ")) {
            throw IOException("WebSocket 握手失败：${status ?: "连接被关闭"}")
        }
        var accept = ""
        while (true) {
            val line = readHttpLine(buffered) ?: break
            if (line.isEmpty()) break
            val idx = line.indexOf(':')
            if (idx > 0 && line.substring(0, idx).trim().equals("Sec-WebSocket-Accept", true)) {
                accept = line.substring(idx + 1).trim()
            }
        }
        if (accept.isNotEmpty() && accept != expectedAccept(keyText)) {
            throw IOException("WebSocket 握手校验失败")
        }
        input = DataInputStream(buffered)
        output = sock.getOutputStream()
        lastRx = System.currentTimeMillis()
    }

    fun isOpen(): Boolean = socket?.isConnected == true && !socket!!.isClosed

    fun sendJson(json: JSONObject): Boolean = try {
        sendFrame(OP_TEXT, json.toString().toByteArray(Charsets.UTF_8))
        true
    } catch (e: IOException) {
        false
    }

    fun sendPing() {
        try {
            sendFrame(OP_PING, ByteArray(0))
        } catch (_: IOException) {
        }
    }

    /**
     * 阻塞读取下一条文本消息。ping/pong 在这里消化，close 抛 IOException。
     * 读超时抛 SocketTimeoutException，由调用方决定是否发心跳。
     */
    fun readMessage(): JSONObject? {
        val din = input ?: throw IOException("未连接")
        while (true) {
            val b1 = din.readUnsignedByte()
            val b2 = din.readUnsignedByte()
            val opcode = b1 and 0x0F
            var length = (b2 and 0x7F).toLong()
            if (length == 126L) {
                length = din.readUnsignedShort().toLong()
            } else if (length == 127L) {
                length = din.readLong()
                if (length < 0) throw IOException("帧长度非法")
            }
            if (length > MAX_FRAME_BYTES) throw IOException("帧过大：$length")
            if (b2 and 0x80 != 0) {
                val mask = ByteArray(4)
                din.readFully(mask)
                val payload = ByteArray(length.toInt())
                din.readFully(payload)
                for (i in payload.indices) {
                    payload[i] = (payload[i].toInt() xor mask[i and 3].toInt()).toByte()
                }
                // 服务端不应发 mask 帧，仍按规范解出来
                lastRx = System.currentTimeMillis()
                if (opcode == OP_TEXT) return JSONObject(String(payload, Charsets.UTF_8))
                continue
            }
            when (opcode) {
                OP_TEXT -> {
                    val payload = ByteArray(length.toInt())
                    din.readFully(payload)
                    lastRx = System.currentTimeMillis()
                    return JSONObject(String(payload, Charsets.UTF_8))
                }
                OP_PING -> {
                    val payload = ByteArray(length.toInt())
                    din.readFully(payload)
                    lastRx = System.currentTimeMillis()
                    try {
                        sendFrame(OP_PONG, payload)
                    } catch (_: IOException) {
                    }
                }
                OP_PONG -> {
                    din.readFully(ByteArray(length.toInt()))
                    lastRx = System.currentTimeMillis()
                }
                OP_CLOSE -> throw IOException("Server 关闭了连接")
                else -> {
                    din.readFully(ByteArray(length.toInt()))
                }
            }
        }
    }

    fun close() {
        val sock = socket ?: return
        socket = null
        input = null
        output = null
        try {
            sock.close()
        } catch (_: IOException) {
        }
    }

    private fun sendFrame(opcode: Int, payload: ByteArray) {
        val out = output ?: throw IOException("未连接")
        val head = ByteArrayOutputStream()
        head.write(0x80 or opcode)
        val n = payload.size
        when {
            n < 126 -> head.write(0x80 or n)
            n < 65536 -> {
                head.write(0x80 or 126)
                head.write((n ushr 8) and 0xFF)
                head.write(n and 0xFF)
            }
            else -> {
                head.write(0x80 or 127)
                for (shift in 56 downTo 0 step 8) {
                    head.write(((n.toLong() ushr shift) and 0xFF).toInt())
                }
            }
        }
        val mask = ByteArray(4).also { random.nextBytes(it) }
        head.write(mask)
        val masked = ByteArray(n)
        for (i in 0 until n) {
            masked[i] = (payload[i].toInt() xor mask[i and 3].toInt()).toByte()
        }
        synchronized(sendLock) {
            out.write(head.toByteArray())
            out.write(masked)
            out.flush()
        }
    }

    private fun expectedAccept(key: String): String {
        val digest = MessageDigest.getInstance("SHA-1")
        val raw = digest.digest((key + GUID).toByteArray(Charsets.US_ASCII))
        return Base64.encodeToString(raw, Base64.NO_WRAP)
    }

    private fun readHttpLine(input: BufferedInputStream): String? {
        val bytes = ByteArrayOutputStream()
        while (true) {
            val b = input.read()
            if (b < 0) return if (bytes.size() == 0) null else bytes.toString("ISO-8859-1")
            if (b == '\n'.code) break
            if (b != '\r'.code) bytes.write(b)
        }
        return bytes.toString("ISO-8859-1")
    }

    companion object {
        private const val GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        private const val OP_TEXT = 0x1
        private const val OP_CLOSE = 0x8
        private const val OP_PING = 0x9
        private const val OP_PONG = 0xA
        private const val CONNECT_TIMEOUT_MS = 8000
        private const val READ_TIMEOUT_MS = 20000
        private const val MAX_FRAME_BYTES = 4L * 1024 * 1024

        fun buildHello(
            stationId: Int,
            stationName: String,
            device: String,
            recorderId: String,
            model: String,
            name: String
        ): JSONObject {
            val hello = JSONObject()
            hello.put("type", "hello")
            hello.put("role", "recorder")
            if (recorderId.isNotEmpty()) hello.put("recorder_id", recorderId)
            if (model.isNotEmpty()) hello.put("model", model)
            if (name.isNotEmpty()) hello.put("name", name)
            hello.put("station_id", stationId)
            hello.put("station_name", stationName)
            hello.put("device", device)
            hello.put("recorder", "android")
            hello.put("version", BuildConfig.VERSION_NAME)
            hello.put("version_code", BuildConfig.VERSION_CODE)
            hello.put("agent_time", System.currentTimeMillis() / 1000.0)
            return hello
        }

        fun errorText(e: Exception): String {
            val msg = e.message?.takeIf { it.isNotBlank() } ?: e.javaClass.simpleName
            return String.format(Locale.US, "%s", msg)
        }
    }
}
