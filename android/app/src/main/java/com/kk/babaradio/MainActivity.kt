package com.kk.babaradio

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.text.InputType
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.webkit.ConsoleMessage
import android.webkit.PermissionRequest
import android.webkit.CookieManager
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import org.json.JSONObject

/** 唯一的界面：全屏网页。没有服务器地址时显示"第一次设置"。 */
class MainActivity : ComponentActivity() {
    private lateinit var root: FrameLayout
    private var web: WebView? = null
    private val bridge = Bridge()
    private var isReady = false
    private val backs = ArrayDeque<Long>()
    private var micCb: ((Boolean) -> Unit)? = null
    private var refreshRows: (() -> Unit)? = null

    private val askMic = registerForActivityResult(ActivityResultContracts.RequestPermission()) { ok -> micCb?.invoke(ok); micCb = null; refreshRows?.invoke() }
    private val askNote = registerForActivityResult(ActivityResultContracts.RequestPermission()) { refreshRows?.invoke() }

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        current = this
        if (ui == null) ui = UiFiles(applicationContext)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        root = FrameLayout(this).apply { setBackgroundColor(SKY) }
        setContentView(root)
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, i ->
            val x = i.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout() or WindowInsetsCompat.Type.ime())
            v.setPadding(x.left, x.top, x.right, x.bottom)
            WindowInsetsCompat.CONSUMED
        }
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) { override fun handleOnBackPressed() = back() })
        if (Prefs.server.isEmpty() || !Prefs.setupDone) openSetup(first = true) else openUi()      // 出厂填好了网址也要走一遍授权
    }

    override fun onStart() { super.onStart(); visible = true; Events.emit("visible", JSONObject().put("on", true)); App.io { Sync.run() } }
    override fun onStop() { visible = false; Mic.close(); Events.emit("visible", JSONObject().put("on", false)); super.onStop() }
    override fun onResume() { super.onResume(); refreshRows?.invoke() }
    override fun onDestroy() { if (current === this) { current = null; Events.sink = null }; dropWeb(); super.onDestroy() }

    override fun onWindowFocusChanged(f: Boolean) {
        super.onWindowFocusChanged(f)
        if (f) WindowCompat.getInsetsController(window, root).apply {
            systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            if (web != null) hide(WindowInsetsCompat.Type.systemBars()) else show(WindowInsetsCompat.Type.systemBars())
        }
    }

    /** 返回键交给网页，不会退出 App。5 秒内连按 7 下：打开设置（界面坏到点不动时的后门）。 */
    private fun back() {
        val now = System.currentTimeMillis()
        backs.addLast(now); while (backs.first() < now - 5000) backs.removeFirst()
        if (backs.size >= 7) { backs.clear(); openSetup() }
        else if (web == null) { if (Prefs.server.isNotEmpty() && Prefs.setupDone) openUi() }      // 授权还没做完，返回键不跳过
        else Events.emit("back")
    }

    // ───── 网页 ─────
    @SuppressLint("SetJavaScriptEnabled")
    fun openUi() {
        refreshRows = null
        dropWeb(); root.removeAllViews()
        isReady = false
        val w = WebView(this)
        web = w
        w.setBackgroundColor(SKY)
        w.isLongClickable = false; w.setOnLongClickListener { true }; w.isHapticFeedbackEnabled = false
        w.settings.apply {
            javaScriptEnabled = true; domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            textZoom = 100                                     // 字号由界面自己管，不受系统"大字体"影响，免得撑破排版
            setSupportZoom(false)
            allowFileAccess = false; allowContentAccess = false
            userAgentString = "$userAgentString ${Http.UA}"
        }
        if (Build.VERSION.SDK_INT >= 26) w.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, false)
        w.addJavascriptInterface(bridge, "RadioBridge")
        w.webChromeClient = object : WebChromeClient() {
            // 后备：原生录音在某台机器上不行时，网页可以改用浏览器自己的录音，不用换 APK
            override fun onPermissionRequest(r: PermissionRequest) = App.ui {
                val want = r.resources.filter { it == PermissionRequest.RESOURCE_AUDIO_CAPTURE }.toTypedArray()
                if (want.isEmpty() || !Prefs.isOurs(r.origin.toString())) r.deny()
                else withMic { ok -> if (ok) r.grant(want) else r.deny() }
            }
            override fun onConsoleMessage(m: ConsoleMessage): Boolean {
                if (m.messageLevel() == ConsoleMessage.MessageLevel.ERROR) App.lastError = "网页 ${m.message()} (${m.sourceId().substringAfterLast('/')}:${m.lineNumber()})"
                Log.i(TAG, "网页: ${m.message()} ${m.sourceId()}:${m.lineNumber()}"); return true
            }
        }
        w.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(v: WebView, r: WebResourceRequest): WebResourceResponse? {
                val p = r.url.path ?: return null
                return if (r.method == "GET" && p.startsWith("/app/") && Prefs.isOurs(r.url.toString())) ui!!.serve(p) else null
            }
            override fun shouldOverrideUrlLoading(v: WebView, r: WebResourceRequest) = !Prefs.isOurs(r.url.toString())      // 只开自己的网站
            override fun onPageStarted(v: WebView, url: String, icon: android.graphics.Bitmap?) { isReady = false; bridge.trusted = Prefs.isOurs(url) }
            override fun onPageFinished(v: WebView, url: String) {
                App.main.postDelayed({
                    if (web === v && !isReady && ui!!.failed()) openUi()
                }, 8000)
            }
            override fun onRenderProcessGone(v: WebView, d: RenderProcessGoneDetail): Boolean {
                App.lastError = "网页进程没了"
                if (web === v) openUi()
                return true
            }
        }
        root.addView(w, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        Events.sink = { js -> if (web === w) w.evaluateJavascript(js, null) }
        bridge.trusted = true            // 这里打开的一定是自己的服务器；等 onPageStarted 再放行可能赶不上网页的第一个调用
        val https = Prefs.server.startsWith("https")
        CookieManager.getInstance().setCookie(Prefs.server, "access=${Prefs.accessHeader}; Path=/; Max-Age=34560000; HttpOnly; SameSite=Lax" + if (https) "; Secure" else "")
        w.loadUrl("${Prefs.server}/app/")
        onWindowFocusChanged(true)
    }

    fun uiReady() { isReady = true; ui?.ready() }

    private fun dropWeb() {
        Mic.close(); bridge.trusted = false; Events.sink = null
        web?.let { root.removeView(it); it.stopLoading(); it.destroy() }
        web = null
    }

    fun withMic(cb: (Boolean) -> Unit) {
        if (has(Manifest.permission.RECORD_AUDIO)) { cb(true); return }
        micCb = cb; askMic.launch(Manifest.permission.RECORD_AUDIO)
    }

    fun keepAwake(on: Boolean) = window.run { if (on) addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) else clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) }
    fun brightness(v: Float) { window.attributes = window.attributes.apply { screenBrightness = if (v < 0) -1f else v.coerceIn(0.01f, 1f) } }

    private fun has(p: String) = ContextCompat.checkSelfPermission(this, p) == PackageManager.PERMISSION_GRANTED

    // ───── 第一次设置（安装那天用一次）─────
    @SuppressLint("BatteryLife")
    fun openSetup(first: Boolean = false) {
        dropWeb(); root.removeAllViews()
        val d = resources.displayMetrics.density
        fun px(v: Int) = (v * d).toInt()
        fun box(color: Int, r: Int = 20) = GradientDrawable().apply { setColor(color); cornerRadius = px(r).toFloat() }
        val col = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(px(20), px(20), px(20), px(20)) }
        fun lp(h: Int = WRAP_CONTENT, top: Int = 12) = LinearLayout.LayoutParams(MATCH_PARENT, h).apply { topMargin = px(top) }

        val edit = EditText(this).apply {
            setText(Prefs.server); hint = "服务器地址"; textSize = 20f; setTextColor(INK); background = box(Color.WHITE)
            setPadding(px(18), px(16), px(18), px(16)); isSingleLine = true
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI; imeOptions = EditorInfo.IME_ACTION_DONE
        }
        col.addView(edit, lp(top = 0))
        val code = EditText(this).apply {
            setText(Prefs.access); hint = "访问码"; textSize = 20f; setTextColor(INK); background = box(Color.WHITE)
            setPadding(px(18), px(16), px(18), px(16)); isSingleLine = true
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD; imeOptions = EditorInfo.IME_ACTION_DONE
        }
        col.addView(code, lp())

        if (first && Prefs.server.isNotEmpty()) { edit.visibility = View.GONE; code.visibility = View.GONE }      // 出厂已填好，只剩授权

        class Row(val name: String, val ok: () -> Boolean, val go: () -> Unit)
        val pkg = Uri.parse("package:$packageName")
        fun open(i: Intent) = try { startActivity(i) } catch (_: Exception) { startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, pkg)) }
        val rows = mutableListOf(
            Row("麦克风", { has(Manifest.permission.RECORD_AUDIO) }) { askMic.launch(Manifest.permission.RECORD_AUDIO) },
            Row("后台不被关掉", { (getSystemService(POWER_SERVICE) as PowerManager).isIgnoringBatteryOptimizations(packageName) }) {
                open(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, pkg)) },
            Row("开机自动打开", { Settings.canDrawOverlays(this) }) { open(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, pkg)) })
        if (Build.VERSION.SDK_INT >= 26) rows.add(Row("以后自动更新", { packageManager.canRequestPackageInstalls() }) { open(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, pkg)) })
        if (Build.VERSION.SDK_INT >= 33) rows.add(1, Row("通知", { has(Manifest.permission.POST_NOTIFICATIONS) }) { askNote.launch(Manifest.permission.POST_NOTIFICATIONS) })
        val btns = rows.map { r ->
            Button(this).apply {
                textSize = 19f; isAllCaps = false; stateListAnimator = null; setOnClickListener { if (!r.ok()) r.go() }
                col.addView(this, lp(px(60)))
            }
        }
        refreshRows = {
            rows.forEachIndexed { i, r ->
                btns[i].text = if (r.ok()) "${r.name}  ✓" else r.name
                btns[i].setTextColor(if (r.ok()) OK else BLUE); btns[i].background = box(if (r.ok()) 0xFFE4F6EE.toInt() else Color.WHITE)
            }
        }
        refreshRows!!()

        val msg = TextView(this).apply { textSize = 17f; setTextColor(0xFFD8452E.toInt()); gravity = Gravity.CENTER }
        val done = Button(this).apply { text = "完成"; textSize = 22f; isAllCaps = false; stateListAnimator = null; setTextColor(Color.WHITE); background = box(BLUE, 32) }
        done.setOnClickListener {
            val s = Prefs.normalize(edit.text.toString())
            if (s == null) { msg.text = "地址不对"; return@setOnClickListener }
            done.isEnabled = false; done.text = "正在连接…"; msg.text = ""
            App.io {
                val pass = code.text.toString().trim()
                val got = Sync.check(s, pass)
                App.ui {
                    done.isEnabled = true; done.text = "完成"
                    if (got == 200) { Prefs.server = s; Prefs.access = pass; Prefs.setupDone = true; ui?.forgetBad(); openUi(); App.io { Sync.run() } } else msg.text = if (got == 401) "访问码不对" else "连不上这个地址"
                }
            }
        }
        col.addView(done, lp(px(64), 20)); col.addView(msg, lp())
        val scroll = ScrollView(this).apply { isFillViewport = true; addView(LinearLayout(this@MainActivity).apply {
            gravity = Gravity.CENTER; addView(col, LinearLayout.LayoutParams(minOf(resources.displayMetrics.widthPixels, px(520)), WRAP_CONTENT)) }) }
        root.addView(scroll, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        onWindowFocusChanged(true)
    }

    companion object {
        @SuppressLint("StaticFieldLeak") var current: MainActivity? = null; private set
        @SuppressLint("StaticFieldLeak") var ui: UiFiles? = null; private set
        @Volatile var visible = false; private set
        private val SKY = Color.parseColor("#D9ECFF"); private val INK = Color.parseColor("#0E2A4D")
        private val BLUE = Color.parseColor("#1E7BF0"); private val OK = Color.parseColor("#17A673")
    }
}
