package com.kk.babaradio

import java.io.File
import java.net.HttpURLConnection
import java.net.URL

/** 如实表明身份，不冒充浏览器。设备令牌只发给我们自己的服务器。 */
object Http {
    val UA = "BabaRadio/${BuildConfig.VERSION_NAME} (podcast client)"

    class Reply(val code: Int, val type: String, val body: ByteArray) {
        val ok get() = code in 200..299
        val text get() = String(body, Charsets.UTF_8)
    }

    private fun open(url: String, timeoutMs: Int, access: String? = null): HttpURLConnection = (URL(url).openConnection() as HttpURLConnection).apply {
        connectTimeout = timeoutMs; readTimeout = timeoutMs
        setRequestProperty("User-Agent", UA)
        if (access != null) { instanceFollowRedirects = false; setRequestProperty("X-Access", Prefs.enc(access)) }      // 正在确认的新地址
        else if (Prefs.isOurs(url)) {
            instanceFollowRedirects = false          // 令牌不跟着跳转走
            setRequestProperty("X-Device-Id", Prefs.deviceId)
            setRequestProperty("X-Device-Token", Prefs.token)
            setRequestProperty("X-Access", Prefs.accessHeader)
        }
    }

    private fun HttpURLConnection.reply(): Reply = try {
        val code = responseCode
        val s = if (code >= 400) errorStream else inputStream
        Reply(code, contentType ?: "", s?.use { it.readBytes() } ?: ByteArray(0))
    } finally { disconnect() }

    fun get(url: String, timeoutMs: Int = 15000, access: String? = null): Reply =
        open(url, timeoutMs, access).apply { setRequestProperty("Cache-Control", "no-cache"); useCaches = false }.reply()

    fun postJson(url: String, json: String, timeoutMs: Int = 15000): Reply = open(url, timeoutMs).apply {
        requestMethod = "POST"; doOutput = true
        setRequestProperty("Content-Type", "application/json")
        outputStream.use { it.write(json.toByteArray()) }
    }.reply()

    fun download(url: String, to: File, timeoutMs: Int = 60000) {
        val c = open(url, timeoutMs)
        try {
            if (c.responseCode !in 200..299) throw java.io.IOException("HTTP ${c.responseCode}")
            val tmp = File(to.path + ".part")
            c.inputStream.use { i -> tmp.outputStream().use { i.copyTo(it) } }
            if (!tmp.renameTo(to)) throw java.io.IOException("写文件失败")
        } finally { c.disconnect() }
    }

    fun resolve(url: String): String = if (url.startsWith("/")) Prefs.server + url else url
}
