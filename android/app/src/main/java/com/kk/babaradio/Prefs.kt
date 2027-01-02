package com.kk.babaradio

import android.content.Context
import android.content.SharedPreferences
import java.net.URL
import java.util.UUID

object Prefs {
    lateinit var sp: SharedPreferences private set

    fun init(c: Context) {
        sp = c.getSharedPreferences("shell", Context.MODE_PRIVATE)
        if (!sp.contains("device_id")) sp.edit()
            .putString("device_id", UUID.randomUUID().toString().take(8))
            .putString("token", UUID.randomUUID().toString().replace("-", "")).apply()
        if (server.isEmpty() && BuildConfig.SERVER_URL.isNotBlank()) server = normalize(BuildConfig.SERVER_URL) ?: ""
        if (access.isEmpty() && BuildConfig.ACCESS_CODE.isNotBlank()) access = BuildConfig.ACCESS_CODE
    }

    /** 服务器地址，只保留 协议://主机:端口。空 = 还没设置。 */
    var server: String
        get() = sp.getString("server", "") ?: ""
        set(v) = sp.edit().putString("server", v).apply()

    /** 备用地址：由服务器下发；主地址连不上时换用。 */
    var backup: String
        get() = sp.getString("backup", "") ?: ""
        set(v) = sp.edit().putString("backup", v).apply()

    var setupDone: Boolean
        get() = sp.getBoolean("setup_done", false)
        set(v) = sp.edit().putBoolean("setup_done", v).apply()

    /** 播放器最多等服务器多久（秒）。AI 节目要现做，可以在线调；下次打开 App 生效 */
    var readSec: Int
        get() = sp.getInt("read_sec", 240)
        set(v) = sp.edit().putInt("read_sec", v.coerceIn(20, 900)).apply()

    /** 访问码：只发给自己的服务器 */
    var access: String
        get() = sp.getString("access", "") ?: ""
        set(v) = sp.edit().putString("access", v).apply()
    val accessHeader: String get() = enc(access)
    fun enc(s: String): String = java.net.URLEncoder.encode(s, "UTF-8").replace("+", "%20")

    /** 替服务器保管的一份数据（提醒、收听进度），服务器清空后交回去 */
    var keep: String
        get() = sp.getString("keep", "") ?: ""
        set(v) = sp.edit().putString("keep", v).apply()
    var syncMin: Int
        get() = sp.getInt("sync_min", 30)
        set(v) = sp.edit().putInt("sync_min", v).apply()

    val deviceId: String get() = sp.getString("device_id", "") ?: ""
    val token: String get() = sp.getString("token", "") ?: ""

    fun get(k: String): String? = sp.getString("web.$k", null)
    fun set(k: String, v: String?) = sp.edit().apply { if (v == null) remove("web.$k") else putString("web.$k", v) }.apply()

    /** 手输的地址补全成标准形式；不像地址就返回 null。没写协议时：内网地址用 http，其他用 https。 */
    fun normalize(input: String): String? {
        var s = input.trim().replace("：", ":").replace("。", ".")
        if (s.isEmpty()) return null
        if (!s.startsWith("http://", true) && !s.startsWith("https://", true)) {
            val lan = Regex("^(localhost|127\\.|10\\.|192\\.168\\.|172\\.(1[6-9]|2\\d|3[01])\\.)").containsMatchIn(s)
            s = (if (lan) "http://" else "https://") + s
        }
        return try {
            val u = URL(s)
            if (u.host.isNullOrEmpty() || u.host.contains(' ')) null
            else origin(u)
        } catch (_: Exception) { null }
    }

    private fun origin(u: URL) =
        u.protocol.lowercase() + "://" + u.host.lowercase() + if (u.port == -1 || u.port == u.defaultPort) "" else ":${u.port}"

    fun isOurs(url: String?): Boolean =
        url != null && server.isNotEmpty() && try { origin(URL(url)) == server } catch (_: Exception) { false }
}
