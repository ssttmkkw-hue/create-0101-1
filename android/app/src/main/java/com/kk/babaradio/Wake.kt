package com.kk.babaradio

import android.os.SystemClock
import android.util.Log
import com.k2fsa.sherpa.onnx.FeatureConfig
import com.k2fsa.sherpa.onnx.KeywordSpotter
import com.k2fsa.sherpa.onnx.KeywordSpotterConfig
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlineStream
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.abs

/** 在手机上认名字（sherpa-onnx）。keywords.txt 必须有，缺了底层直接退出整个 App；里面只放一个没人会说的占位词。
 * 声音不出手机。叫什么、多灵敏都由网页给，能在线改。 */
object Wake {
    private var spotter: KeywordSpotter? = null
    private val tokens by lazy { App.ctx.assets.open("wake/tokens.txt").bufferedReader().useLines { l -> l.map { it.substringBefore(' ') }.toHashSet() } }

    @Synchronized private fun spotter(): KeywordSpotter = spotter ?: KeywordSpotter(App.ctx.assets, KeywordSpotterConfig(
        featConfig = FeatureConfig(16000, 80),
        modelConfig = OnlineModelConfig(
            transducer = OnlineTransducerModelConfig("wake/encoder.onnx", "wake/decoder.onnx", "wake/joiner.onnx"),
            tokens = "wake/tokens.txt", numThreads = 1),
        keywordsFile = "wake/keywords.txt")).also { spotter = it }

    /** words 每行一个，例如 "x iǎo b ái :1.5 #0.2 @小白"。认不得的音会让底层崩掉，先挑出去。这个机型用不了就抛异常。 */
    class Ear(words: String) {
        private val s: KeywordSpotter = spotter()
        private val stream: OnlineStream
        private var top = 0f                     // 最近的音量，用来把轻声放大

        init {
            val ok = words.lines().map { it.trim() }.filter { l ->
                l.contains('@') && l.substringBefore('@').trim().split(' ').all { it in tokens || Regex("[:#][0-9.]+").matches(it) } }
            require(ok.isNotEmpty()) { "没有能用的名字" }
            stream = s.createStream(ok.joinToString("/"))
        }

        /** 喂一小块 16 位 PCM，听到名字就返回它 */
        fun feed(pcm: ByteArray): String? {
            val f = FloatArray(pcm.size / 2) { ((pcm[2 * it].toInt() and 0xff) or (pcm[2 * it + 1].toInt() shl 8)) / 32768f }
            var m = 0f
            for (v in f) if (abs(v) > m) m = abs(v)
            top = maxOf(m, top * 0.985f)         // 约 2 秒降一半
            val g = (0.4f / maxOf(top, 0.0001f)).coerceIn(1f, 30f)
            for (i in f.indices) f[i] *= g
            stream.acceptWaveform(f, 16000)
            while (s.isReady(stream)) {
                s.decode(stream)
                val k = s.getResult(stream).keyword
                if (k.isNotEmpty() && k != "-") return k
            }
            return null
        }

        fun release() = stream.release()
    }

    /** 放一段录音文件进去试，看这台手机认不认得、快不快。结果发事件 waketest */
    fun test(a: JSONObject) {
        val out = JSONObject()
        try {
            val t0 = SystemClock.elapsedRealtime()
            val wav = Http.get(Http.resolve(a.optString("url")), 60000).also { require(it.ok) { "HTTP ${it.code}" } }.body
            val t1 = SystemClock.elapsedRealtime()
            var ear = Ear(a.optString("words"))
            val t2 = SystemClock.elapsedRealtime()
            val hits = JSONArray()
            var i = 44
            while (i + 1280 <= wav.size) {
                ear.feed(wav.copyOfRange(i, i + 1280))?.let { hits.put(JSONObject().put("name", it).put("at", i / 32000.0)); ear.release(); ear = Ear(a.optString("words")) }
                i += 1280
            }
            ear.release()
            out.put("hits", hits).put("fetch_ms", t1 - t0).put("load_ms", t2 - t1).put("run_ms", SystemClock.elapsedRealtime() - t2).put("audio_ms", wav.size / 32)
        } catch (e: Throwable) { out.put("error", e.toString()) }
        Log.i(TAG, "唤醒测试 $out")
        Events.emit("waketest", out)
    }
}
