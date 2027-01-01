package com.kk.babaradio

import android.app.Application
import android.content.Context
import android.os.Handler
import android.os.Looper
import android.util.Log
import org.json.JSONObject
import java.util.concurrent.Executors

const val TAG = "BabaRadio"

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        ctx = this
        Prefs.init(this)
        Alarms.scheduleNext()
        Sync.scheduleTick()
        main.post { guardedLoop() }
    }

    /**
     * media3 1.6.1 的毛病：收到来源包名为空的媒体按键时，在我们的代码之前就抛异常，整个 App 跟着崩。
     * 只拦这一种，忽略那次按键；其他异常照常抛出。
     */
    private fun guardedLoop() {
        while (true) {
            try { Looper.loop(); return }
            catch (e: IllegalArgumentException) {
                if (e.message != "packageName should be nonempty") throw e
                lastError = "忽略了一次来源不明的媒体按键"; Log.w(TAG, lastError)
            }
        }
    }

    companion object {
        lateinit var ctx: Context private set
        val main = Handler(Looper.getMainLooper())
        private val pool = Executors.newCachedThreadPool()      // 服务器刚睡醒时请求会等几十秒，不能互相堵着

        fun io(block: () -> Unit) {
            pool.execute { try { block() } catch (e: Throwable) { lastError = e.toString(); Log.w(TAG, "后台任务失败", e) } }
        }

        fun ui(block: () -> Unit) { if (Looper.myLooper() == Looper.getMainLooper()) block() else main.post(block) }

        @Volatile var lastError = ""
    }
}

/** 原生 → 网页 的事件。网页没开着时直接丢掉。 */
object Events {
    @Volatile var sink: ((String) -> Unit)? = null

    fun emit(name: String, data: JSONObject = JSONObject()) {
        val js = "window.__radioEvent&&window.__radioEvent(${JSONObject.quote(name)},$data)"
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        App.main.post { sink?.invoke(js) }
    }
}
