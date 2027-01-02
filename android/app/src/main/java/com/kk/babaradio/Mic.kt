package com.kk.babaradio

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import android.util.Base64
import android.util.Log
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * 麦克风：把 16kHz 单声道 PCM 一小块一小块交给网页。"说完没有"由网页判断，这样以后能在线调。
 * 带着 wake 打开时先不交：在手机上听有没有人叫名字，叫到了才发 wake 事件（带上前 2 秒的声音），接着照常交。
 */
object Mic {
    private const val RATE = 16000
    private const val CHUNK = 640                      // 40 毫秒
    private const val BEFORE = 50                      // 叫到名字时带上之前 2 秒
    @Volatile private var running: Any? = null
    @Volatile private var words: String? = null        // 正在等的名字；null = 直接交给网页
    private var source = ""
    private var worker: Thread? = null

    @SuppressLint("MissingPermission")
    @Synchronized fun open(a: JSONObject) {
        val w = a.optString("wake").ifEmpty { null }
        val key = "${a.optString("source")} ${a.optBoolean("aec", true)} ${a.optBoolean("ns", true)}"
        if (running != null && (w == null || key == source)) { words = w; Events.emit("mic", JSONObject().put("open", true)); return }
        running = null
        worker?.let { if (it.isAlive) it.join(1500) }  // 换通道：等上一个放手
        words = w; source = key
        val src = when (a.optString("source")) {            // 各家手机的脾气不一样，用哪个由网页决定，可以在线换
            "communication" -> MediaRecorder.AudioSource.VOICE_COMMUNICATION
            "mic" -> MediaRecorder.AudioSource.MIC
            "camcorder" -> MediaRecorder.AudioSource.CAMCORDER
            "default" -> MediaRecorder.AudioSource.DEFAULT
            else -> MediaRecorder.AudioSource.VOICE_RECOGNITION
        }
        val rec = try {
            val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            AudioRecord(src, RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(min, CHUNK * 2 * 40))
                .also { if (it.state != AudioRecord.STATE_INITIALIZED) { it.release(); throw IllegalStateException("麦克风打不开") } }
        } catch (e: Exception) { fail(e.message); return }
        val fx = listOfNotNull(
            if (a.optBoolean("aec", true) && AcousticEchoCanceler.isAvailable()) AcousticEchoCanceler.create(rec.audioSessionId) else null,
            if (a.optBoolean("ns", true) && NoiseSuppressor.isAvailable()) NoiseSuppressor.create(rec.audioSessionId) else null)
        fx.forEach { try { it.enabled = true } catch (_: Exception) {} }
        try { rec.startRecording() } catch (e: Exception) { rec.release(); fail(e.message); return }
        if (rec.recordingState != AudioRecord.RECORDSTATE_RECORDING) { rec.release(); fail("麦克风被占用"); return }

        val me = Any()
        running = me
        Events.emit("mic", JSONObject().put("open", true))
        worker = thread(name = "mic") {
            val buf = ByteArray(CHUNK * 2)
            val before = ArrayDeque<ByteArray>()
            var ear: Wake.Ear? = null
            var earFor: String? = null
            var again = 0                              // 刚叫到名字后的 1.5 秒里，留意是不是又叫了一遍（"小白小白"）
            while (running === me) {
                var n = 0
                while (n < buf.size && running === me) {
                    val r = rec.read(buf, n, buf.size - n)
                    if (r <= 0) { Log.w(TAG, "录音中断 $r"); n = -1; break }
                    n += r
                }
                if (n < 0) { if (running === me) { running = null; fail("录音中断") }; break }
                val w = words
                if (w !== earFor) {
                    ear?.release(); ear = null; earFor = w; before.clear(); again = 0
                    if (w != null) try { ear = Wake.Ear(w) } catch (e: Throwable) {
                        Log.w(TAG, "本地唤醒用不了", e); App.lastError = "本地唤醒用不了：$e"
                        Events.emit("wake", JSONObject().put("error", e.toString()))
                    }
                }
                if (w == null) {
                    if (running === me) Events.emit("pcm", JSONObject().put("d", Base64.encodeToString(buf, Base64.NO_WRAP)))
                    if (again > 0) {
                        again--
                        if (ear?.feed(buf) != null) { again = 0; if (running === me) Events.emit("wake", JSONObject().put("again", true)) }
                        if (again == 0) { ear?.release(); ear = null }
                    }
                    continue
                }
                before.addLast(buf.copyOf()); if (before.size > BEFORE) before.removeFirst()
                val name = ear?.feed(buf) ?: continue
                if (words !== w || running !== me) continue
                words = null; earFor = null
                ear?.release(); ear = Wake.Ear(w); again = 38
                before.takeLast(12).forEach { ear?.feed(it) }      // 认出来要晚零点几秒，第二声可能已经开头了
                val all = ByteArray(before.size * CHUNK * 2)
                before.forEachIndexed { i, b -> b.copyInto(all, i * CHUNK * 2) }
                Log.i(TAG, "有人叫 $name")
                Events.emit("wake", JSONObject().put("name", name).put("d", Base64.encodeToString(all, Base64.NO_WRAP)))
            }
            ear?.release()
            try { rec.stop() } catch (_: Exception) {}
            fx.forEach { it.release() }
            rec.release()
        }
    }

    @Synchronized fun close() { running = null }

    fun fail(msg: String?) = Events.emit("mic", JSONObject().put("open", false).put("error", msg ?: "麦克风用不了"))
}
