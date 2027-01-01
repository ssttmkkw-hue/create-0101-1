package com.kk.babaradio

import android.media.AudioAttributes
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import java.util.Locale

/** 平板自带的朗读。服务器的语音合成用不了（没网、没配 key）时兜底，免得没声音。 */
object SystemVoice {
    private var tts: TextToSpeech? = null
    private var ready = false
    private var done: ((Boolean) -> Unit)? = null

    fun speak(text: String, alarm: Boolean = false, cb: (Boolean) -> Unit) = App.ui {
        finish(false)
        done = cb
        if (ready) start(text, alarm)
        else {
            tts?.shutdown()
            tts = TextToSpeech(App.ctx) { st ->
                App.ui {
                    val t = tts
                    val lang = if (st == TextToSpeech.SUCCESS && t != null) t.setLanguage(Locale.SIMPLIFIED_CHINESE) else TextToSpeech.LANG_NOT_SUPPORTED
                    ready = lang >= TextToSpeech.LANG_AVAILABLE
                    if (ready) start(text, alarm) else finish(false)
                }
            }
        }
    }

    private fun start(text: String, alarm: Boolean) {
        val t = tts ?: return finish(false)
        t.setSpeechRate(0.9f)
        t.setAudioAttributes(AudioAttributes.Builder().setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .setUsage(if (alarm) AudioAttributes.USAGE_ALARM else AudioAttributes.USAGE_MEDIA).build())
        t.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(id: String?) {}
            override fun onDone(id: String?) = App.ui { finish(true) }
            @Deprecated("Deprecated in Java") override fun onError(id: String?) = App.ui { finish(false) }
        })
        if (t.speak(text, TextToSpeech.QUEUE_FLUSH, null, "u") != TextToSpeech.SUCCESS) finish(false)
    }

    fun stop() = App.ui { done = null; tts?.stop() }
    private fun finish(ok: Boolean) { val f = done; done = null; f?.invoke(ok) }
}
