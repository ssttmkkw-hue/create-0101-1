package com.kk.babaradio

import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.RingtoneManager
import android.net.Uri
import android.os.Build
import android.os.IBinder
import android.provider.Settings
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * 到点提醒。清单由服务器给（Sync），存在本机，用系统闹钟触发：锁屏、断网、没开界面都能响。
 * 每条：{id, at(毫秒), daily, text, say_url, times, item?}；item 有值时念完接着播这个节目。
 */
object Alarms {
    private const val LATE = 10 * 60 * 1000L           // 晚了 10 分钟以内还念，再晚就算了
    private const val DAY = 24 * 60 * 60 * 1000L
    private val dir get() = File(App.ctx.filesDir, "alarms").apply { mkdirs() }

    private fun read(): MutableList<JSONObject> = try {
        val a = JSONArray(Prefs.sp.getString("alarms", "[]")); MutableList(a.length()) { a.getJSONObject(it) }
    } catch (_: Exception) { mutableListOf() }

    private fun write(l: List<JSONObject>) = Prefs.sp.edit().putString("alarms", JSONArray(l).toString()).apply()

    fun list(): JSONArray = JSONArray(read())

    /** 服务器给的新清单。已经到点但还没来得及响的旧提醒留着。 */
    fun merge(a: JSONArray) {
        synchronized(this) {
            val now = System.currentTimeMillis()
            val out = read().filter { it.optLong("at") <= now }.toMutableList()
            for (i in 0 until a.length()) {
                val n = a.optJSONObject(i) ?: continue
                if (n.optLong("at") > now && out.none { it.optString("id") == n.optString("id") }) out.add(n)
            }
            write(out)
        }
        scheduleNext()
        fetchAudio()
    }

    fun audioFile(a: JSONObject) = File(dir, Integer.toHexString(a.optString("say_url").hashCode()) + ".audio")

    /** 提前把要念的话下载好，到点时没网也能念 */
    private fun fetchAudio() {
        val l = read().filter { it.optString("say_url").isNotEmpty() }
        val keep = l.map { audioFile(it).name }.toSet()
        dir.listFiles()?.forEach { if (it.name !in keep) it.delete() }
        l.forEach { a -> val f = audioFile(a); if (!f.exists()) try { Http.download(Http.resolve(a.optString("say_url")), f) } catch (e: Exception) { Log.w(TAG, "提醒语音没下载到: $e") } }
    }

    fun scheduleNext() {
        val am = App.ctx.getSystemService(Context.ALARM_SERVICE) as AlarmManager
        val pi = PendingIntent.getBroadcast(App.ctx, 1, Intent(App.ctx, AlarmReceiver::class.java).setAction("alarm"),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val at = synchronized(this) { read().minOfOrNull { it.optLong("at") } } ?: run { am.cancel(pi); return }
        val show = PendingIntent.getActivity(App.ctx, 3, Intent(App.ctx, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        try { am.setAlarmClock(AlarmManager.AlarmClockInfo(maxOf(at, System.currentTimeMillis() + 500), show), pi) }
        catch (e: SecurityException) { Log.w(TAG, "没有精确闹钟权限", e); am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pi) }
    }

    /** 取出到点的，每天的顺延，一次性的删掉 */
    @Synchronized fun takeDue(): List<JSONObject> {
        val now = System.currentTimeMillis()
        val (due, later) = read().partition { it.optLong("at") <= now + 1000 }
        write(later + due.filter { it.optBoolean("daily") }.map { a ->
            JSONObject(a.toString()).apply { var t = optLong("at"); while (t <= now + 1000) t += DAY; put("at", t) }
        })
        return due.filter { now - it.optLong("at") < LATE }
    }
}

class AlarmReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) {
        if (i.action == "tick") {
            val p = goAsync()
            val once = java.util.concurrent.atomic.AtomicBoolean()
            val end = { if (once.compareAndSet(false, true)) p.finish() }
            App.main.postDelayed({ end() }, 9000)                 // 服务器刚睡醒会很慢，超时不还系统会当成卡死
            App.io { try { Sync.run() } finally { end() } }
            return
        }
        val due = Alarms.takeDue()
        Alarms.scheduleNext()
        if (due.isNotEmpty()) ContextCompat.startForegroundService(c, Intent(c, AlarmService::class.java).putExtra("due", JSONArray(due).toString()))
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) {
        Alarms.scheduleNext(); Sync.scheduleTick()
        // 给了"显示在其他应用上层"权限才允许开机、自我升级后自己打开界面
        if (i.action in listOf(Intent.ACTION_BOOT_COMPLETED, Intent.ACTION_MY_PACKAGE_REPLACED) && Settings.canDrawOverlays(c))
            try { c.startActivity(Intent(c, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } catch (e: Exception) { Log.w(TAG, "开机自启失败", e) }
    }
}

/** 念提醒：压低节目声 → 念两遍 → 恢复。走闹钟音量，媒体音量调到 0 也听得见。 */
class AlarmService : Service() {
    private val queue = ArrayDeque<JSONObject>()
    private var now: JSONObject? = null
    private var left = 0
    private var step = 0                              // 念一遍算一步，用来作废过期的回调
    private lateinit var player: ExoPlayer
    private var focus: AudioFocusRequest? = null

    override fun onBind(i: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        instance = this
        player = Media.player(this, C.USAGE_ALARM)
        player.addListener(object : Player.Listener {
            override fun onPlaybackStateChanged(state: Int) { if (state == Player.STATE_ENDED) again() }
            override fun onPlayerError(e: PlaybackException) { Log.w(TAG, "提醒语音播不了: ${e.message}"); fallback() }
        })
    }

    override fun onStartCommand(i: Intent?, flags: Int, id: Int): Int {
        val a = JSONArray(i?.getStringExtra("due") ?: "[]")
        for (k in 0 until a.length()) queue.add(a.getJSONObject(k))
        foreground(now ?: queue.firstOrNull())
        if (now == null) next()
        return START_NOT_STICKY
    }

    private fun foreground(a: JSONObject?) {
        val nm = getSystemService(NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26) nm.createNotificationChannel(
            NotificationChannel("alarm", "提醒", NotificationManager.IMPORTANCE_HIGH).apply { setSound(null, null) })
        val ok = PendingIntent.getBroadcast(this, 4, Intent(this, DismissReceiver::class.java), PendingIntent.FLAG_IMMUTABLE)
        val open = PendingIntent.getActivity(this, 5, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val n = NotificationCompat.Builder(this, "alarm").setSmallIcon(R.drawable.ic_note).setContentTitle(a?.optString("text") ?: "提醒")
            .setPriority(NotificationCompat.PRIORITY_MAX).setCategory(NotificationCompat.CATEGORY_ALARM)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC).setContentIntent(open).addAction(0, "知道了", ok).build()
        ServiceCompat.startForeground(this, 77, n, if (Build.VERSION.SDK_INT >= 29) ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK else 0)
    }

    private fun next() {
        val a = queue.removeFirstOrNull()
        now = a
        if (a == null) { finish(); return }
        foreground(a)
        quiet(true)
        left = a.optInt("times", 2).coerceIn(1, 5)
        Events.emit("alarm", JSONObject().put("text", a.optString("text")))
        speak()
    }

    private fun speak() {
        val a = now ?: return
        step++
        val f = Alarms.audioFile(a)
        when {
            f.exists() -> { player.setMediaItem(MediaItem.fromUri(Uri.fromFile(f))); player.prepare(); player.play() }
            a.optString("say_url").isNotEmpty() -> { player.setMediaItem(MediaItem.fromUri(Http.resolve(a.optString("say_url")))); player.prepare(); player.play() }
            else -> fallback()
        }
    }

    /** 下载的语音和在线语音都不行 → 系统朗读 → 再不行就响铃 */
    private fun fallback() {
        val a = now ?: return
        val s = step
        SystemVoice.speak("提醒您：" + a.optString("text").removePrefix("提醒您："), alarm = true) { ok ->
            if (s != step || now == null) return@speak
            if (ok) { again(); return@speak }
            val r = RingtoneManager.getRingtone(this, RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM) ?: RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION))
            r?.audioAttributes = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM).build()
            r?.play(); ring = r
            App.main.postDelayed({ if (s == step) { r?.stop(); ring = null; again() } }, 8000)
        }
    }
    private var ring: android.media.Ringtone? = null

    private fun again() {
        left--
        val s = ++step
        App.main.postDelayed({ if (s == step) { if (left > 0) speak() else done() } }, 700)
    }

    private fun done() {
        val it = now?.optJSONObject("item")
        now = null
        if (it != null) PlaybackService.use { s -> s.duck(false); s.load(JSONObject(it.toString()).let { j -> if (j.has("item")) j else JSONObject().put("item", j) }) }
        next()
    }

    fun dismiss() { step++; player.stop(); SystemVoice.stop(); ring?.stop(); ring = null; done() }

    private fun finish() {
        quiet(false)
        Events.emit("alarm", JSONObject().put("end", true))
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun quiet(on: Boolean) {
        PlaybackService.instance?.duck(on)
        if (Build.VERSION.SDK_INT < 26 || PlaybackService.snapshot.optString("status") == "playing") return    // 自己的节目已经压低了
        val am = getSystemService(AUDIO_SERVICE) as AudioManager
        if (on && focus == null) {
            focus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_ALARM).build()).build().also { am.requestAudioFocus(it) }
        } else if (!on) focus?.let { am.abandonAudioFocusRequest(it); focus = null }
    }

    override fun onDestroy() { instance = null; step++; focus?.let { (getSystemService(AUDIO_SERVICE) as AudioManager).also { am -> if (Build.VERSION.SDK_INT >= 26) am.abandonAudioFocusRequest(it) } }; player.release(); super.onDestroy() }

    companion object { var instance: AlarmService? = null; private set }
}

class DismissReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) { AlarmService.instance?.dismiss() }
}
