package com.kk.babaradio

import android.media.AudioAttributes
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

/** 手机自带的朗读。用哪个引擎、哪个音色、多快、多高，都由网页设置（tts.set），记在本机。 */
object SystemVoice {
    private var tts: TextToSpeech? = null
    private var engine: String? = null                 // 现在这个实例用的引擎；null = 还没有实例
    private var ready = false
    private val tried = HashSet<String>()              // 这一轮试过、不能说中文的引擎
    private val waiting = ArrayList<(Boolean) -> Unit>()
    private var done: ((Boolean) -> Unit)? = null

    private var pEngine: String
        get() = Prefs.sp.getString("tts_engine", "") ?: ""
        set(v) = Prefs.sp.edit().putString("tts_engine", v).apply()
    private val pVoice: String get() = Prefs.sp.getString("tts_voice", "") ?: ""
    private val pRate: Float get() = Prefs.sp.getFloat("tts_rate", 0.9f)
    private val pPitch: Float get() = Prefs.sp.getFloat("tts_pitch", 1f)

    /** 引擎准备好（能说中文）再做事。都在主线程 */
    private fun prepare(cb: (Boolean) -> Unit) {
        val want = pEngine
        if (ready && engine == want) { cb(true); return }
        waiting.add(cb)
        if (tts != null && !ready && engine == want) return           // 正在启动
        tts?.shutdown()
        ready = false; engine = want
        var me: TextToSpeech? = null
        me = TextToSpeech(App.ctx, { st ->
            App.main.post {                                           // 绑定失败时会在构造函数里就回调，推迟一下再处理
                if (me !== tts) return@post
                val t = tts
                ready = st == TextToSpeech.SUCCESS && t != null && t.setLanguage(Locale.SIMPLIFIED_CHINESE) >= TextToSpeech.LANG_AVAILABLE
                if (!ready) {
                    // 选的引擎不行（比如卸载了）→ 系统默认的 → 挨个试装着的。系统不会自动选用后装的引擎，得我们来选
                    tried.add(want)
                    val next = (listOf("") + (t?.engines.orEmpty().map { it.name })).firstOrNull { it !in tried }
                    t?.shutdown(); tts = null
                    pEngine = next ?: ""
                    if (next != null) { val w = waiting.toList(); waiting.clear(); w.forEach { prepare(it) }; return@post }
                }
                tried.clear()
                val w = waiting.toList(); waiting.clear(); w.forEach { it(ready) }
            }
        }, want.ifEmpty { null })
        tts = me
    }

    fun speak(text: String, alarm: Boolean = false, cb: (Boolean) -> Unit) = App.ui {
        finish(false)
        done = cb
        prepare { ok -> if (done === cb) { if (ok) start(text, alarm) else finish(false) } }
    }

    private fun chinese(t: TextToSpeech) = try {
        t.voices.orEmpty().filter { it.locale.language.let { l -> l == "zh" || l == "cmn" || l == "zho" } && it.locale.country.let { c -> c != "TW" && c != "HK" } &&
            TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED !in it.features.orEmpty() }.sortedBy { it.name }
    } catch (_: Exception) { emptyList() }                            // 有的引擎不支持列音色

    private fun start(text: String, alarm: Boolean) {
        val t = tts ?: return finish(false)
        val v = if (pVoice.isEmpty()) null else chinese(t).firstOrNull { it.name == pVoice }
        if (v != null) t.voice = v else t.setLanguage(Locale.SIMPLIFIED_CHINESE)
        t.setSpeechRate(pRate); t.setPitch(pPitch)
        t.setAudioAttributes(AudioAttributes.Builder().setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .setUsage(if (alarm) AudioAttributes.USAGE_ALARM else AudioAttributes.USAGE_MEDIA).build())
        val id = "u" + System.nanoTime()
        current = id
        t.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(u: String?) {}
            override fun onDone(u: String?) = App.ui { if (u == current) finish(true) }
            @Deprecated("Deprecated in Java") override fun onError(u: String?) = App.ui { if (u == current) finish(false) }
        })
        if (t.speak(text, TextToSpeech.QUEUE_FLUSH, null, id) != TextToSpeech.SUCCESS) {
            ready = false; engine = null                              // 引擎被系统关掉了，下次重新启动它
            finish(false)
        }
    }
    private var current = ""

    fun stop() = App.ui { done = null; current = ""; tts?.stop() }
    private fun finish(ok: Boolean) { val f = done; done = null; f?.invoke(ok) }

    /** 把能选的引擎和音色告诉网页（事件 tts） */
    fun tell() = App.ui {
        prepare { ok ->
            val t = tts
            val es = JSONArray(); val vs = JSONArray()
            if (t != null) t.engines.forEach { es.put(JSONObject().put("name", it.name).put("label", it.label)) }
            if (t != null && ok) chinese(t).forEach { vs.put(JSONObject().put("name", it.name).put("net", it.isNetworkConnectionRequired)) }
            Events.emit("tts", JSONObject().put("ok", ok).put("engine", pEngine.ifEmpty { t?.defaultEngine ?: "" }).put("engines", es).put("voices", vs)
                .put("voice", pVoice.ifEmpty { try { t?.voice?.name } catch (_: Exception) { null } ?: "" })
                .put("rate", num(pRate)).put("pitch", num(pPitch)))
        }
    }
    private fun num(f: Float) = Math.round(f * 100) / 100.0           // 0.9f 直接转会变成 0.8999…

    fun set(a: JSONObject) = Prefs.sp.edit().apply {
        if (a.has("engine")) putString("tts_engine", a.optString("engine"))
        if (a.has("voice")) putString("tts_voice", a.optString("voice"))
        if (a.has("rate")) putFloat("tts_rate", a.optDouble("rate", 0.9).toFloat().coerceIn(0.3f, 2.5f))
        if (a.has("pitch")) putFloat("tts_pitch", a.optDouble("pitch", 1.0).toFloat().coerceIn(0.3f, 2f))
    }.apply()
}
