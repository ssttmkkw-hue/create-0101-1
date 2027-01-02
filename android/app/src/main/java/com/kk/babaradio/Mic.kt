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

/** 麦克风：只管把 16kHz 单声道 PCM 一小块一小块交给网页。"说完没有"由网页判断，这样以后能在线调。 */
object Mic {
    private const val RATE = 16000
    private const val CHUNK = 640                      // 40 毫秒
    @Volatile private var running: Any? = null

    @SuppressLint("MissingPermission")
    @Synchronized fun open(a: JSONObject) {
        if (running != null) { Events.emit("mic", JSONObject().put("open", true)); return }
        val src = when (a.optString("source")) {            // 各家手机的脾气不一样，用哪个由网页决定，可以在线换
            "communication" -> MediaRecorder.AudioSource.VOICE_COMMUNICATION
            "mic" -> MediaRecorder.AudioSource.MIC
            "camcorder" -> MediaRecorder.AudioSource.CAMCORDER
            "default" -> MediaRecorder.AudioSource.DEFAULT
            else -> MediaRecorder.AudioSource.VOICE_RECOGNITION
        }
        val rec = try {
            val min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
            AudioRecord(src, RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(min, CHUNK * 2 * 8))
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
        thread(name = "mic") {
            val buf = ByteArray(CHUNK * 2)
            while (running === me) {
                var n = 0
                while (n < buf.size && running === me) {
                    val r = rec.read(buf, n, buf.size - n)
                    if (r <= 0) { Log.w(TAG, "录音中断 $r"); n = -1; break }
                    n += r
                }
                if (n < 0) { if (running === me) { running = null; fail("录音中断") }; break }
                if (running === me) Events.emit("pcm", JSONObject().put("d", Base64.encodeToString(buf, Base64.NO_WRAP)))
            }
            try { rec.stop() } catch (_: Exception) {}
            fx.forEach { it.release() }
            rec.release()
        }
    }

    @Synchronized fun close() { running = null }

    fun fail(msg: String?) = Events.emit("mic", JSONObject().put("open", false).put("error", msg ?: "麦克风用不了"))
}
