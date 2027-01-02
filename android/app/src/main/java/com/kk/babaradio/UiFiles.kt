package com.kk.babaradio

import android.content.Context
import android.util.Log
import android.webkit.WebResourceResponse
import org.json.JSONObject
import java.io.ByteArrayInputStream
import java.io.File

/**
 * 界面文件的来源管理：服务器优先，坏了能退回。
 *
 * 刚打开 App 时直接用本机存的页面，马上能用；页面连上服务器后发现有新版，会自己刷新，那时才走下面的流程。
 * 刷新时先问服务器版本号：
 *   问到了 → 从服务器拿全套文件，边用边存到 pending；网页报"启动成功"后，pending 转正成 good。
 *   问不到 → 用上次存下的 good；从没存过就用打包在 APK 里的那份。
 * 新界面没报成功 → 记住这个坏版本号，退回 good；服务器上再出新版本号时才重新尝试。
 */
class UiFiles(private val ctx: Context) {
    private val good = File(ctx.filesDir, "ui/good")
    private val pending = File(ctx.filesDir, "ui/pending")

    @Volatile var source = "builtin"; private set       // network | saved | builtin
    @Volatile var version = ""; private set
    @Volatile private var netFailed = false
    @Volatile private var forceSaved = false
    @Volatile private var localFirst = true             // 刚打开 App：先用本机的页面，不等服务器睡醒
    val badVersion: String get() = Prefs.sp.getString("bad_ui", "") ?: ""

    init {
        if (Prefs.sp.getInt("shell_code", 0) != BuildConfig.VERSION_CODE) {     // 外壳升级后自带的界面可能更新
            good.deleteRecursively()
            Prefs.sp.edit().putInt("shell_code", BuildConfig.VERSION_CODE).apply()
        }
    }

    /** 在 WebView 的后台线程里被调用。path 形如 /app/js/app.js */
    fun serve(path: String): WebResourceResponse {
        val rel = path.removePrefix("/app/").ifEmpty { "index.html" }
        if (rel.split('/').any { it == ".." }) return reply(rel, 404, ByteArray(0))
        if (rel == "index.html") begin()
        if (source == "network") {
            try {
                val r = Http.get("${Prefs.server}/app/$rel")
                if (r.ok) {
                    File(pending, rel).apply { parentFile?.mkdirs() }.writeBytes(r.body)
                    return reply(rel, 200, r.body)
                }
                if (r.code >= 500) netFailed = true
                return reply(rel, r.code, ByteArray(0))
            } catch (e: Exception) {
                Log.w(TAG, "界面文件没拿到 $rel: $e")
                netFailed = true
                return reply(rel, 504, ByteArray(0))
            }
        }
        return saved(rel)?.let { reply(rel, 200, it) } ?: reply(rel, 404, ByteArray(0))
    }

    private fun begin() {
        netFailed = false
        val v = if (forceSaved || localFirst) null else try {
            Http.get("${Prefs.server}/app/version.json", 7000).takeIf { it.ok }?.text?.let { parseVersion(it) }
        } catch (_: Exception) { null }
        forceSaved = false; localFirst = false
        if (!v.isNullOrEmpty() && v != badVersion) {
            pending.deleteRecursively(); pending.mkdirs()
            File(pending, "version.json").writeText(JSONObject().put("version", v).toString())
            source = "network"; version = v
        } else {
            source = if (File(good, "index.html").exists()) "saved" else "builtin"
            version = saved("version.json")?.let { parseVersion(String(it)) } ?: ""
        }
        Log.i(TAG, "界面来源 $source 版本 $version（服务器 $v，坏版本 $badVersion）")
    }

    private fun parseVersion(s: String) = try { JSONObject(s).optString("version") } catch (_: Exception) { "" }

    private fun saved(rel: String): ByteArray? = try {
        if (source == "saved") File(good, rel).takeIf { it.isFile }?.readBytes()
        else ctx.assets.open("ui/$rel").use { it.readBytes() }
    } catch (_: Exception) { null }

    /** 网页报告启动成功 */
    @Synchronized fun ready() {
        if (source != "network" || netFailed || !File(pending, "index.html").exists()) return
        good.deleteRecursively()
        if (pending.renameTo(good)) Prefs.sp.edit().remove("bad_ui").apply()
    }

    /** 网页迟迟没有报告成功。返回 true = 可以重新加载试试退回的版本 */
    @Synchronized fun failed(): Boolean {
        Log.w(TAG, "界面没启动成功：$source $version netFailed=$netFailed")
        App.lastError = "界面 $version 没启动成功（$source）"
        when (source) {
            "network" -> { if (!netFailed) Prefs.sp.edit().putString("bad_ui", version).apply(); forceSaved = true }
            "saved" -> { good.deleteRecursively(); forceSaved = true }
            else -> return false
        }
        return true
    }

    fun forgetBad() = Prefs.sp.edit().remove("bad_ui").apply()

    private fun reply(rel: String, code: Int, body: ByteArray): WebResourceResponse {
        val mime = when (rel.substringAfterLast('.')) {
            "html" -> "text/html"; "js" -> "application/javascript"; "css" -> "text/css"; "json" -> "application/json"
            "svg" -> "image/svg+xml"; "png" -> "image/png"; "jpg", "jpeg" -> "image/jpeg"; "webp" -> "image/webp"
            "woff2" -> "font/woff2"; "mp3" -> "audio/mpeg"; "m4a" -> "audio/mp4"; else -> "application/octet-stream"
        }
        val text = mime.startsWith("text") || mime.endsWith("javascript") || mime.endsWith("json")
        val reason = if (code == 200) "OK" else "Error"
        return WebResourceResponse(mime, if (text) "utf-8" else null, if (code in 300..399) 502 else code, reason,
            mapOf("Cache-Control" to "no-store"), ByteArrayInputStream(body))
    }
}
