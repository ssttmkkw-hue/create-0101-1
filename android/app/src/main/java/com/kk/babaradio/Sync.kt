package com.kk.babaradio

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.os.BatteryManager
import android.os.Build
import android.os.SystemClock
import android.util.Log
import android.webkit.WebView
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 和服务器对表：上报设备状态，取回提醒、新地址、远程指令。界面没开着（锁屏、被系统关掉）时也会做。
 * 服务器可以返回：{alarms:[…], server_url, backup_url, commands:[{method,args}], sync_min, keep}
 * keep 是替服务器保管的数据（免费服务器一休眠就清空），原样存着，下次对表原样交回。
 */
object Sync {
    private var fails = 0
    private val busy = AtomicBoolean()
    private val again = AtomicBoolean()

    fun scheduleTick(first: Long = 60_000) {
        val am = App.ctx.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        val pi = PendingIntent.getBroadcast(App.ctx, 2, Intent(App.ctx, AlarmReceiver::class.java).setAction("tick"),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        am.setInexactRepeating(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + first, Prefs.syncMin * 60_000L, pi)
    }

    fun info(): JSONObject {
        val c = App.ctx
        val bat = c.getSystemService(Context.BATTERY_SERVICE) as BatteryManager
        val cm = c.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        val wv = if (Build.VERSION.SDK_INT >= 26) WebView.getCurrentWebViewPackage()?.versionName ?: "" else ""
        return JSONObject()
            .put("device_id", Prefs.deviceId).put("server", Prefs.server)
            .put("shell_version", BuildConfig.VERSION_NAME).put("shell_code", BuildConfig.VERSION_CODE)
            .put("model", "${Build.MANUFACTURER} ${Build.MODEL}").put("android", Build.VERSION.RELEASE).put("webview", wv)
            .put("battery", bat.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)).put("charging", bat.isCharging)
            .put("online", cm.activeNetwork != null)
            .put("last_error", App.lastError)
    }

    /** 已经在对表时不排队，只记一笔：这次完了再来一次 */
    fun run() {
        again.set(true)
        while (again.get() && busy.compareAndSet(false, true)) {
            again.set(false)
            try { once() } finally { busy.set(false) }
        }
    }

    private fun once() {
        if (Prefs.server.isEmpty()) return
        val r = try {
            Http.postJson("${Prefs.server}/api/ui/device/sync", info().apply { if (Prefs.keep.isNotEmpty()) put("keep", JSONObject(Prefs.keep)) }.toString(), 90000)
        } catch (e: Exception) {
            Log.w(TAG, "对表失败: $e"); null
        }
        if (r == null || !r.ok) {
            if (++fails >= 3) { fails = 0; moveTo(Prefs.backup) }
            return
        }
        fails = 0
        val j = JSONObject(r.text)
        j.optJSONObject("keep")?.let { Prefs.keep = it.toString() }
        val every = j.optInt("sync_min", Prefs.syncMin).coerceIn(15, 1440)
        if (every != Prefs.syncMin) { Prefs.syncMin = every; scheduleTick(every * 60_000L) }
        j.optJSONArray("alarms")?.let { Alarms.merge(it) }
        if (j.has("backup_url")) Prefs.backup = Prefs.normalize(j.optString("backup_url")) ?: ""
        val cmds = j.optJSONArray("commands") ?: JSONArray()
        for (i in 0 until cmds.length()) cmds.optJSONObject(i)?.let { Commands.call(it.optString("method"), it.optJSONObject("args") ?: JSONObject()) }
        if (j.optBoolean("restored")) Events.emit("synced")      // 服务器刚从平板恢复了数据，让界面重新取
        moveTo(j.optString("server_url"))
    }

    /** 换服务器地址：先确认新地址真的是我们的后端，再切过去，旧地址留作备用。 */
    private fun moveTo(raw: String) {
        val to = Prefs.normalize(raw) ?: return
        if (to == Prefs.server || check(to, Prefs.access) != 200) return
        Log.i(TAG, "服务器地址换成 $to")
        Prefs.backup = Prefs.server
        Prefs.server = to
        App.ui { MainActivity.current?.openUi() }
    }

    /** 200 = 是我们的后端；401 = 访问码不对；0 = 连不上或不是。Render 免费档醒来要一分钟左右，所以等得久 */
    fun check(server: String, access: String): Int = try {
        Http.get("$server/api/ui/config", 90000, access).let { if (it.ok) (if (JSONObject(it.text).has("ui_version")) 200 else 0) else if (it.code == 401) 401 else 0 }
    } catch (_: Exception) { 0 }
}
