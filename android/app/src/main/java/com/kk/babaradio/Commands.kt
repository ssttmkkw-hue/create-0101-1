package com.kk.babaradio

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.media.AudioManager
import android.content.pm.PackageInstaller
import android.net.Uri
import android.os.Build
import android.os.VibrationEffect
import android.os.Vibrator
import android.webkit.JavascriptInterface
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest
import kotlin.math.roundToInt

/** 外壳的全部能力，一个方法名对应一件事。网页（RadioBridge.call）和服务器的远程指令（Sync）走的是同一个入口。 */
object Commands {
    private val names = listOf("info", "ready", "reload", "setup", "player.load", "player.play", "player.pause", "player.stop", "player.seekBy",
        "player.rate", "player.duck", "player.sleep", "player.state", "say", "say.stop", "mic.open", "mic.close", "volume.get", "volume.set",
        "alarms.refresh", "alarms.list", "alarms.dismiss", "awake", "brightness", "vibrate", "store.get", "store.set", "dial", "update", "access.set", "read_sec", "open", "tts.info", "tts.set", "wake.test")

    fun call(method: String, a: JSONObject): JSONObject {
        val out = JSONObject()
        val act = MainActivity.current
        when (method) {
            "info" -> {
                Sync.info().let { i -> i.keys().forEach { out.put(it, i.get(it)) } }
                MainActivity.ui?.let { out.put("ui_source", it.source).put("ui_version", it.version).put("bad_ui_version", it.badVersion) }
                out.put("methods", org.json.JSONArray(names))
            }
            "ready" -> App.ui { act?.uiReady() }
            "reload" -> App.ui { if (a.optBoolean("force")) MainActivity.ui?.forgetBad(); act?.openUi() }
            "setup" -> App.ui { act?.openSetup() }

            "player.load" -> PlaybackService.use { it.load(a) }
            "player.play" -> PlaybackService.use { it.play() }
            "player.pause" -> PlaybackService.instance?.let { s -> App.ui { s.pause() } }
            "player.stop" -> PlaybackService.instance?.let { s -> App.ui { s.stop() } }
            "player.seekBy" -> PlaybackService.instance?.let { s -> App.ui { s.seekBy(a.optDouble("sec")) } }
            "player.rate" -> PlaybackService.use { it.setRate(a.optDouble("rate", 1.0)) }
            "player.duck" -> PlaybackService.instance?.let { s -> App.ui { s.duck(a.optBoolean("on"), a.optDouble("level", 0.12)) } }
            "player.sleep" -> PlaybackService.use { it.sleepIn(a.optLong("ms")) }
            "player.state" -> return PlaybackService.snapshot

            "say" -> PlaybackService.use { s -> s.say(a.optString("url"), a.optString("text")) { ok -> Events.emit("said", JSONObject().put("id", a.optInt("id")).put("ok", ok)) } }
            "say.stop" -> PlaybackService.instance?.let { s -> App.ui { s.stopSay() } }

            "tts.info" -> SystemVoice.tell()
            "tts.set" -> SystemVoice.set(a)

            "wake.test" -> App.io { Wake.test(a) }
            "mic.open" -> App.ui { act?.withMic { ok -> if (ok) App.io { Mic.open(a) } else Mic.fail("没有麦克风权限") } ?: Mic.fail("界面没打开") }
            "mic.close" -> Mic.close()

            "volume.get" -> out.put("value", volume())
            "volume.set" -> {
                val am = audio(); val max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
                am.setStreamVolume(AudioManager.STREAM_MUSIC, (a.optDouble("value") * max).roundToInt().coerceIn(1, max), 0)
                out.put("value", volume())
            }

            "alarms.refresh" -> App.io { Sync.run() }
            "alarms.list" -> out.put("alarms", Alarms.list())
            "alarms.dismiss" -> App.ui { AlarmService.instance?.dismiss() }

            "awake" -> App.ui { act?.keepAwake(a.optBoolean("on")) }
            "brightness" -> App.ui { act?.brightness(a.optDouble("value", -1.0).toFloat()) }
            "vibrate" -> vibrate(a.optLong("ms", 30))
            "store.get" -> out.put("value", Prefs.get(a.optString("key")) ?: JSONObject.NULL)
            "store.set" -> Prefs.set(a.optString("key"), if (a.isNull("value")) null else a.optString("value"))
            "dial" -> App.ui { act?.startActivity(Intent(Intent.ACTION_DIAL, Uri.fromParts("tel", a.optString("number"), null))) }
            "update" -> App.io { update(a.optString("url"), a.optString("sha256")) }
            "access.set" -> App.io {                                  // 换访问码：新码确实能用才换，不会把自己锁在外面
                val code = a.optString("code").trim()
                if (code.isNotEmpty() && code != Prefs.access && Sync.check(Prefs.server, code) == 200) { Prefs.access = code; App.ui { act?.openUi() } }
            }
            "read_sec" -> Prefs.readSec = a.optInt("value", 240)
            "open" -> App.ui {                                        // 打开系统的某个设置页，例如 android.settings.WIFI_SETTINGS
                val name = a.optString("action")
                if (name.startsWith("android.settings.") || name == "com.android.settings.TTS_SETTINGS") act?.startActivity(Intent(name).apply { if (a.optBoolean("self")) data = Uri.parse("package:${App.ctx.packageName}") })
            }
            else -> out.put("error", "unsupported")
        }
        return out
    }

    private fun audio() = App.ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private fun volume() = audio().let { it.getStreamVolume(AudioManager.STREAM_MUSIC).toDouble() / it.getStreamMaxVolume(AudioManager.STREAM_MUSIC) }

    @Suppress("DEPRECATION")
    private fun vibrate(ms: Long) {
        val v = App.ctx.getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
        val t = ms.coerceIn(1, 2000)
        if (android.os.Build.VERSION.SDK_INT >= 26) v.vibrate(VibrationEffect.createOneShot(t, VibrationEffect.DEFAULT_AMPLITUDE)) else v.vibrate(t)
    }

    /** 升级外壳自己：只从自己的服务器下载，校验指纹后交给系统安装。
     *  安卓 12 起，App 更新自己时系统可以不问人直接装（要先给过"以后自动更新"的权限）；更早的系统会弹窗，要有人点一下。 */
    private fun update(url: String, sha256: String) {
        val full = Http.resolve(url)
        if (!Prefs.isOurs(full) || sha256.length != 64) return
        if (PlaybackService.snapshot.optString("status") in listOf("playing", "loading")) return      // 正听着就不打断，停下来对表时再装
        val f = File(App.ctx.cacheDir, "update/app.apk").apply { parentFile?.mkdirs() }
        Http.download(full, f)
        val sum = MessageDigest.getInstance("SHA-256").digest(f.readBytes()).joinToString("") { "%02x".format(it) }
        if (!sum.equals(sha256, true)) { f.delete(); App.lastError = "新外壳校验不对"; return }
        val pi = App.ctx.packageManager.packageInstaller
        val p = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
            setAppPackageName(App.ctx.packageName)
            if (Build.VERSION.SDK_INT >= 31) setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        }
        pi.openSession(pi.createSession(p)).use { s ->
            s.openWrite("app", 0, f.length()).use { o -> f.inputStream().use { it.copyTo(o) }; s.fsync(o) }
            val back = PendingIntent.getBroadcast(App.ctx, 3, Intent(App.ctx, InstallReceiver::class.java),
                PendingIntent.FLAG_UPDATE_CURRENT or if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)      // 系统要往里填结果
            s.commit(back.intentSender)
        }
        f.delete()
    }
}

/** 系统安装的结果：要人确认就弹出确认页，失败就记下来随对表上报 */
class InstallReceiver : BroadcastReceiver() {
    @Suppress("DEPRECATION")
    override fun onReceive(c: Context, i: Intent) {
        when (val st = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_SUCCESS -> {}
            PackageInstaller.STATUS_PENDING_USER_ACTION -> i.getParcelableExtra<Intent>(Intent.EXTRA_INTENT)?.let {
                try { c.startActivity(it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } catch (e: Exception) { App.lastError = "安装确认页打不开 $e" }
            }
            else -> App.lastError = "升级没装上 $st ${i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)}"
        }
    }
}

/** 注入到网页里的唯一对象。只有当前页面是我们自己的服务器时才应答。 */
class Bridge {
    @Volatile var trusted = false

    @JavascriptInterface fun call(method: String, args: String?): String {
        if (!trusted) return "{\"error\":\"untrusted\"}"
        return try { Commands.call(method, if (args.isNullOrEmpty()) JSONObject() else JSONObject(args)).toString() }
        catch (e: Exception) { App.lastError = "$method: $e"; JSONObject().put("error", e.toString()).toString() }
    }
}
