package com.kk.babaradio

import android.app.PendingIntent
import android.content.ComponentName
import android.content.Intent
import android.content.Context
import android.net.Uri
import android.os.PowerManager
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.datasource.ResolvingDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.session.MediaController
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import androidx.media3.session.SessionToken
import com.google.common.util.concurrent.ListenableFuture
import org.json.JSONObject

/** 网络音频的取法：如实的 User-Agent；AI 节目要等服务器生成，所以读超时放得很长；令牌只给自己的服务器。 */
@OptIn(UnstableApi::class)
object Media {
    fun sources(c: Context): DefaultMediaSourceFactory {
        val http = DefaultHttpDataSource.Factory().setUserAgent(Http.UA)
            .setConnectTimeoutMs(20000).setReadTimeoutMs(Prefs.readSec * 1000).setAllowCrossProtocolRedirects(true)
        val resolving = ResolvingDataSource.Factory(DefaultDataSource.Factory(c, http)) { spec ->
            if (Prefs.isOurs(spec.uri.toString()))
                spec.withAdditionalHeaders(mapOf("X-Device-Id" to Prefs.deviceId, "X-Device-Token" to Prefs.token, "X-Access" to Prefs.accessHeader))
            else spec
        }
        return DefaultMediaSourceFactory(resolving)
    }

    fun player(c: Context, usage: Int = C.USAGE_MEDIA): ExoPlayer = ExoPlayer.Builder(c)
        .setMediaSourceFactory(sources(c))
        // 内容类型用 MUSIC：别的声音要求"压低"时就压低，而不是整个暂停
        .setAudioAttributes(AudioAttributes.Builder().setUsage(usage).setContentType(C.AUDIO_CONTENT_TYPE_MUSIC).build(), false)
        .setWakeMode(C.WAKE_MODE_NETWORK)
        .build()
}

/**
 * 节目播放。通用积木：只认"地址 + 标题"，不知道什么是评书、新闻。
 *   next_url      播完后（或锁屏上点下一个）去问这个地址要下一段，返回 {say_url, action:{item}}，锁屏时也能自动接着播
 *   progress_url  定期把 {item, position} 报到这个地址
 */
@OptIn(UnstableApi::class)
class PlaybackService : MediaSessionService() {
    private lateinit var main: ExoPlayer
    private lateinit var voice: ExoPlayer
    private lateinit var session: MediaSession

    private var item: JSONObject? = null
    private var opts = JSONObject()
    private var error = false
    private var advancing = false
    private var gen = 0                       // 换节目就加一，作废还没回来的"下一段"
    private var retries = 0
    private var ducked = false
    private var rate = 1f
    private var sleepAt = 0L
    private var lastReport = 0L
    private var lastStatus = ""
    private var liveReported = false
    private var lastKeep = 0L
    private var ticks = 0
    private var onSaid: ((Boolean) -> Unit)? = null

    override fun onCreate() {
        super.onCreate()
        main = Media.player(this).apply { setAudioAttributes(audioAttributes, true); setHandleAudioBecomingNoisy(true) }
        voice = Media.player(this)
        main.addListener(object : Player.Listener {
            override fun onEvents(player: Player, events: Player.Events) = changed()
            override fun onPlayerError(e: PlaybackException) = failed(e)
            override fun onPlaybackStateChanged(state: Int) {
                if (state == Player.STATE_READY) retries = 0
                if (state == Player.STATE_ENDED) ended()
            }
        })
        voice.addListener(object : Player.Listener {
            override fun onPlaybackStateChanged(state: Int) { if (state == Player.STATE_ENDED) said(true) }
            override fun onPlayerError(e: PlaybackException) { Log.w(TAG, "播报失败: ${e.message}"); said(false) }
        })
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        session = MediaSession.Builder(this, Remote(main)).setSessionActivity(open).build()
        addSession(session)
        instance = this
        App.main.post(tick)
        queue.toList().also { queue.clear() }.forEach { it(this) }
    }

    /** 锁屏、通知栏、蓝牙耳机上的"上一个/下一个" */
    private inner class Remote(p: Player) : ForwardingPlayer(p) {
        private val skip = intArrayOf(COMMAND_SEEK_TO_NEXT, COMMAND_SEEK_TO_PREVIOUS, COMMAND_SEEK_TO_NEXT_MEDIA_ITEM, COMMAND_SEEK_TO_PREVIOUS_MEDIA_ITEM)
        override fun getAvailableCommands(): Player.Commands = super.getAvailableCommands().buildUpon().addAll(*skip).build()
        override fun isCommandAvailable(command: Int) = command in skip || super.isCommandAvailable(command)
        override fun seekToNext() = goNext()
        override fun seekToNextMediaItem() = goNext()
        override fun seekToPrevious() = Events.emit("remote", JSONObject().put("action", "previous"))
        override fun seekToPreviousMediaItem() = seekToPrevious()
    }

    override fun onGetSession(info: MediaSession.ControllerInfo) = session

    override fun onDestroy() {
        instance = null
        App.main.removeCallbacks(tick)
        session.release(); main.release(); voice.release()
        super.onDestroy()
    }

    // ───── 节目 ─────
    fun load(a: JSONObject) {
        val it = a.optJSONObject("item") ?: return
        gen++; advancing = false; error = false; retries = 0
        report(true)
        item = it; opts = a
        val live = it.optBoolean("live")
        val media = MediaItem.Builder().setUri(Uri.parse(Http.resolve(it.optString("url"))))
            .setMediaMetadata(MediaMetadata.Builder().setTitle(it.optString("title")).setArtist(getString(R.string.app_name)).build())
            .build()
        val startMs = (it.optDouble("start_at", 0.0) * 1000).toLong()
        if (live || startMs <= 0) main.setMediaItem(media) else main.setMediaItem(media, startMs)
        main.setPlaybackSpeed(if (live) 1f else rate)
        main.prepare(); main.play()
        lastReport = 0
        liveReported = false
        changed()
    }

    fun play() {
        if (item == null) return
        if (error || main.playbackState == Player.STATE_IDLE) { error = false; main.prepare() }
        if (item!!.optBoolean("live")) main.seekToDefaultPosition()       // 直播暂停后回到"现在"
        main.play()
    }

    fun pause() { gen++; advancing = false; main.pause(); report(true); changed() }

    fun stop() {
        gen++; advancing = false; report(true)
        item = null; error = false; sleepAt = 0
        main.stop(); main.clearMediaItems()
        changed()
    }

    fun seekBy(sec: Double) {
        if (item == null || item!!.optBoolean("live") || main.duration == C.TIME_UNSET) return
        main.seekTo((main.currentPosition + (sec * 1000).toLong()).coerceIn(0, (main.duration - 1000).coerceAtLeast(0)))
    }

    fun setRate(r: Double) { rate = r.toFloat().coerceIn(0.5f, 2f); if (item?.optBoolean("live") != true) main.setPlaybackSpeed(rate) }
    fun duck(on: Boolean, level: Double = 0.12) { ducked = on; main.volume = if (on) level.toFloat().coerceIn(0f, 1f) else 1f }
    fun sleepIn(ms: Long) { sleepAt = if (ms > 0) System.currentTimeMillis() + ms else 0; if (!ducked) main.volume = 1f; changed() }

    private fun failed(e: PlaybackException) {
        Log.w(TAG, "播放出错 ${e.errorCodeName}")
        if (e.errorCode == PlaybackException.ERROR_CODE_BEHIND_LIVE_WINDOW) { main.seekToDefaultPosition(); main.prepare(); return }
        if (retries++ < 2) {                                          // 网络抖一下不算坏，过 3 秒原地再试
            val g = gen
            App.main.postDelayed({ if (g == gen && item != null) main.prepare() }, 3000)
            return
        }
        error = true; App.lastError = "播放出错 ${e.errorCodeName}"
        changed()
    }

    private fun ended() { report(true); if (opts.optString("next_url").isNotEmpty()) goNext() else changed() }

    private fun goNext() {
        val url = opts.optString("next_url")
        if (url.isEmpty()) { Events.emit("remote", JSONObject().put("action", "next")); return }
        if (advancing) return
        val g = ++gen
        advancing = true; changed()
        main.pause()
        val lock = (getSystemService(POWER_SERVICE) as PowerManager).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "$TAG:next")
        lock.acquire(90_000)
        App.io {
            val r = try { Http.get(Http.resolve(url), 30000).takeIf { it.ok }?.let { JSONObject(it.text) } } catch (_: Exception) { null }
            App.ui {
                if (g != gen) { if (lock.isHeld) lock.release(); return@ui }
                val next = r?.optJSONObject("action")?.optJSONObject("item")
                say(r?.optString("say_url") ?: "", if (r == null) "网络不太好，下一段没接上。" else r.optString("say")) {
                    if (g == gen) {
                        advancing = false
                        if (next != null) {
                            load(JSONObject().put("item", next).put("next_url", nextUrlOf(next)).put("progress_url", opts.optString("progress_url"))
                                .put("next_template", opts.optString("next_template")))
                            Events.emit("item", JSONObject().put("item", next).put("say", r.optString("say")))
                        } else changed()
                    }
                    if (lock.isHeld) lock.release()
                }
            }
        }
    }

    /** next_template 里的 {字段} 用新条目的同名字段填上，例如 …?work_id={work_id}&episode={episode} */
    private fun nextUrlOf(n: JSONObject): String =
        Regex("\\{(\\w+)\\}").replace(opts.optString("next_template")) { Uri.encode(n.optString(it.groupValues[1])) }

    // ───── 播报（和节目是两路声音）─────
    fun say(url: String, text: String, done: (Boolean) -> Unit) {
        stopSay()
        if (url.isEmpty() && text.isEmpty()) { done(false); return }
        onSaid = { ok ->
            if (ok || text.isEmpty()) done(ok)
            else { onSaid = done; SystemVoice.speak(text) { App.ui { said(it) } } }     // 服务器合成不了 → 用平板自带的朗读
        }
        if (url.isEmpty()) { said(false); return }
        voice.setMediaItem(MediaItem.fromUri(Http.resolve(url)))
        voice.prepare(); voice.play()
    }

    private fun said(ok: Boolean) { val f = onSaid; onSaid = null; f?.invoke(ok) }

    fun stopSay() {
        val f = onSaid; onSaid = null
        voice.stop(); voice.clearMediaItems(); SystemVoice.stop()
        // 被打断时不再走"换系统朗读"那条路：用 true 结束
        f?.invoke(true)
    }

    // ───── 状态 ─────
    private fun status() = when {
        item == null -> "idle"
        error -> "error"
        advancing -> "loading"
        main.playbackState == Player.STATE_ENDED -> "ended"
        main.isPlaying -> "playing"
        main.playbackState == Player.STATE_BUFFERING && main.playWhenReady -> "loading"
        main.playbackState == Player.STATE_IDLE && main.playWhenReady -> "loading"        // 正在等 3 秒后重试
        else -> "paused"
    }

    private fun positionSec() = main.currentPosition / 1000.0

    private fun changed() {
        val st = status()
        snapshot = JSONObject().put("status", st).put("position", positionSec())
            .put("duration", if (main.duration == C.TIME_UNSET || item?.optBoolean("live") == true) 0.0 else main.duration / 1000.0)
            .put("live", item?.optBoolean("live") == true).put("sleep_at", sleepAt).put("item", item ?: JSONObject.NULL)
        if (st != lastStatus && lastStatus == "playing") report(true)
        lastStatus = st
        Events.emit("player", JSONObject(snapshot.toString()).apply { remove("item") })
    }

    private val tick = object : Runnable {
        override fun run() {
            ticks++
            val playing = main.isPlaying
            if (playing && (MainActivity.visible || ticks % 10 == 0)) changed()
            if (playing) { if (item?.optBoolean("live") == true && !liveReported) { liveReported = true; report(true) } else report(false) }
            if (sleepAt > 0) {
                val left = sleepAt - System.currentTimeMillis()
                if (left <= 0) { sleepAt = 0; pause(); main.volume = if (ducked) 0.12f else 1f; Events.emit("sleep") }
                else if (left < 15_000 && !ducked) main.volume = (left / 15_000f).coerceIn(0.05f, 1f)      // 最后 15 秒慢慢变小声
            }
            App.main.postDelayed(this, 500)
        }
    }

    private fun report(force: Boolean) {
        val it = item ?: return
        val url = opts.optString("progress_url")
        val now = System.currentTimeMillis()
        if (url.isEmpty() || (!force && (it.optBoolean("live") || now - lastReport < 10_000))) return      // 直播没有进度，不用一直叫醒服务器
        if (error || main.playbackState == Player.STATE_IDLE || main.playbackState == Player.STATE_BUFFERING) return   // 位置还不准，别把进度冲掉
        lastReport = now
        val body = JSONObject().put("item", it).put("position", if (it.optBoolean("live")) 0.0 else positionSec()).toString()
        // 停下来时、以及长时间听着的时候，顺便对一次表：把进度存到平板上，服务器休眠清空了也不丢
        val keep = !it.optBoolean("live") && (force || now - lastKeep > 5 * 60_000)
        if (keep) lastKeep = now
        App.io { Http.postJson(Http.resolve(url), body); if (keep) Sync.run() }
    }

    companion object {
        @Volatile var instance: PlaybackService? = null; private set
        @Volatile var snapshot: JSONObject = JSONObject().put("status", "idle").put("position", 0).put("duration", 0).put("live", false); private set
        private val queue = ArrayList<(PlaybackService) -> Unit>()
        private var controller: ListenableFuture<MediaController>? = null

        /** 在主线程对播放服务做一件事；服务还没起来就先把它叫起来 */
        fun use(block: (PlaybackService) -> Unit) = App.ui {
            val s = instance
            if (s != null) block(s)
            else {
                queue.add(block)
                controller?.let { MediaController.releaseFuture(it) }
                controller = MediaController.Builder(App.ctx, SessionToken(App.ctx, ComponentName(App.ctx, PlaybackService::class.java))).buildAsync()
            }
        }
    }
}
