/* 爸爸的收音机 · 页面逻辑
 * 结构：状态 S → 各个 render 函数把状态画到页面上；硬功能全部走 window.RadioShell（见 shell.js）。
 * 写法保守（不用 ?. ?? 等新语法），为的是旧平板的浏览器内核也能跑。
 */
(function () {
  'use strict';

  var Shell = window.RadioShell;
  var $ = function (id) { return document.getElementById(id); };
  var WEEK = '日一二三四五六';
  var RATES = [{ v: 1, t: '正常' }, { v: 0.85, t: '慢一点' }, { v: 1.2, t: '快一点' }];
  var SLEEPS = [0, 15, 30, 60];
  var COLORS = ['', 'c2', 'c3', 'c4'];
  var WAVE = [0.5, 0.8, 1, 0.7, 0.9, 0.55];

  var S = {
    cfg: {                         // 服务器没连上时先用这份；连上后以 /api/ui/config 为准
      font_scale: 'standard', default_mode: 'hold', continuous_idle_sec: 180, silence_ms: 1000, voice: 'system', wake: true,
      tiles: [
        { label: '听新闻', icon: 'news', cmd: '听今天的新闻' }, { label: '接着听', icon: 'play', cmd: '接着听' },
        { label: '评书', icon: 'book', open: '评书' }, { label: '广播', icon: 'radio', open: '广播' }
      ],
      ui_version: '', asr: false, ai: false, city: ''
    },
    loadedVersion: null,           // 这个页面加载时的界面版本；服务器上的版本变了就自动刷新
    online: null,
    view: 'home', prevView: 'home',
    mode: 'hold',                  // hold 按住说话 | continuous 连续对话
    voice: 'idle',                 // idle | armed（连续对话里等人开口）| listening | thinking | speaking
    voiceSub: '',
    turn: 0,                       // 每开始一件新的事就加一，用来作废上一件事还没回来的结果
    current: null,                 // 正在播的条目
    p: { status: 'idle', position: 0, duration: 0, live: false },
    chat: [], chatOn: false, hideChatTimer: null,
    sleepAt: 0, sleepIdx: 0, rateIdx: 0,
    catalog: null, openCat: null,
    lastSaved: 0, emptyHeard: 0,
    waking: false,                 // 连续对话里正在等人叫名字
    talkUntil: 0,                  // 这个时间以前直接说就行，不用再叫名字；叫到名字、每次答完都重新算
    listenFrom: 0, wakeFails: 0,
    hist: [],                      // 刚才的几句对话，接着问时带给服务器
    voices: null,
    confirmFn: null
  };

  // ───────────── 小工具 ─────────────
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function icon(name) { return '<svg class="i"><use href="#i-' + name + '"/></svg>'; }
  function mmss(sec) { sec = Math.floor(sec || 0); var m = Math.floor(sec / 60), s = sec % 60; return m + ':' + (s < 10 ? '0' : '') + s; }
  function ttsUrl(text) { return '/api/tts?text=' + encodeURIComponent(text); }
  function api(path, opts) {
    return fetch(path, opts).then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); });
  }
  function post(path, body) {
    return api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
  }
  function isPlaying() { return S.p.status === 'playing' || S.p.status === 'loading'; }

  var toastTimer = null;
  function toast(text, ms) {
    var t = $('toast');
    t.textContent = text; t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.hidden = true; }, ms || 2600);
  }

  // ───────────── 页面切换 ─────────────
  function show(view) {
    if (view === 'player' && S.view !== 'player') S.prevView = S.view;
    S.view = view;
    ['home', 'catalog', 'reminders', 'settings', 'player'].forEach(function (v) { $('v-' + v).hidden = v !== view; });
    $('app').className = 'app' + (view === 'player' ? ' full' : '');
    var tabs = $('tabs').children;
    for (var i = 0; i < tabs.length; i++) tabs[i].className = tabs[i].getAttribute('data-view') === view ? 'on' : '';
    if (view === 'catalog') loadCatalog();
    if (view === 'reminders') loadReminders();
    if (view === 'settings') loadSettings();
    if (view !== 'home' && S.voice === 'armed') { takeOver(); setVoice('idle'); }   // 离开首页就先不听了
    if (view === 'home') { renderVoice(); arm(); }
  }

  // ───────────── 顶部：日期、时钟、连接状态 ─────────────
  function tick() {
    var n = new Date(), h = n.getHours(), m = n.getMinutes();
    $('date').textContent = (n.getMonth() + 1) + '月' + n.getDate() + '日 星期' + WEEK.charAt(n.getDay());
    $('clock').textContent = (h < 10 ? '0' : '') + h + ':' + (m < 10 ? '0' : '') + m;
  }
  function renderLink() {
    $('link').hidden = S.online !== false;          // 平时不显示，只有连不上服务器时才出现"没连上"
  }

  // ───────────── 设置（来自服务器）─────────────
  function applyConfig() {
    var fs = Shell.store.get('fs') || S.cfg.font_scale || 'standard';
    document.documentElement.className = 'fs-' + fs;
    Shell.preferSystemVoice((Shell.store.get('voice') || S.cfg.voice) !== 'cloud');
    renderTiles();
    renderLink();
  }
  function heartbeat() {
    api('/api/ui/config').then(function (cfg) {
      S.online = true;
      S.cfg = cfg;
      if (S.loadedVersion === null) S.loadedVersion = Shell.info.ui_version || cfg.ui_version;     // 壳里可能是存下来的旧界面，以实际打开的为准
      applyConfig();
      // 服务器上的界面更新了：没在说话、（网页里）没在播节目时自动刷新拿新版
      if (cfg.ui_version !== S.loadedVersion && cfg.ui_version !== Shell.info.bad_ui_version && (S.voice === 'idle' || S.waking) && ((Shell.caps.native && !Shell.player.reading()) || !isPlaying())) location.reload();
      if (!S.catalog) api('/api/ui/catalog').then(function (c) { S.catalog = c; renderCatalog(); renderNow(); }, function () {});
    }, function () {
      S.online = false; renderLink();
      clearTimeout(S.retryTimer);
      S.retryTimer = setTimeout(function () { if (!S.hidden) heartbeat(); }, 6000);      // 免费服务器睡着时要叫醒一会儿，别干等一分钟
    });
  }

  function renderTiles() {
    var h = '', tiles = (S.cfg.tiles || []).slice(0, 4);
    for (var i = 0; i < tiles.length; i++) {
      h += '<button class="tile" data-i="' + i + '"><span class="ico ' + COLORS[i % 4] + '">' + icon(esc(tiles[i].icon || 'play')) + '</span>' + esc(tiles[i].label) + '</button>';
    }
    $('tiles').innerHTML = h;
  }

  // ───────────── 正在播放（首页小卡片 + 播放页）─────────────
  function statusText() {
    var c = S.current, p = S.p;
    if (!c) return '';
    if (p.status === 'error') return '这个节目暂时播不了';
    if (p.status === 'loading') return (c.kind === 'news' || c.kind === 'ai') && !p.position ? '正在准备，要等半分钟…' : '正在连接…';
    if (c.live) return p.status === 'playing' ? '直播中' : '已暂停';
    var t = mmss(p.position) + (p.duration ? ' / ' + mmss(p.duration) : '');
    if (p.status === 'playing') return t;
    if (p.status === 'ended') return '播完了';
    return '已暂停';
  }
  function renderNow() {
    var c = S.current, p = S.p, playing = isPlaying();
    var pct = c && c.live ? (playing ? 100 : 0) : (p.duration ? Math.min(100, 100 * p.position / p.duration) : 0);
    var playIcon = '<svg class="i"><use href="#i-' + (playing ? 'pause' : 'play') + '"/></svg>';
    var last = S.catalog && S.catalog['continue'];

    $('npTitle').textContent = c ? c.title : (last ? last.title : '还没有播放');
    $('npSt').textContent = statusText();
    $('np').querySelector('.np-label').textContent = c ? '正在播放' : (last ? '上次听到' : '');
    $('npBar').style.width = pct + '%';
    $('npBtn').innerHTML = playIcon;

    $('v-player').className = 'view page player' + (p.status === 'playing' ? ' playing' : '');
    $('plTitle').textContent = c ? c.title : (last ? last.title : '还没有播放');
    $('plSub').textContent = c && p.status === 'playing' && !c.live ? '' : statusText();      // 正常播放时下面已有时间，不重复
    $('plBar').style.width = pct + '%';
    $('plPos').textContent = c && !c.live ? mmss(p.position) : '';
    $('plDur').textContent = c && !c.live && p.duration ? mmss(p.duration) : '';
    $('plPlay').innerHTML = playIcon;
    $('plArtIco').setAttribute('href', '#i-' + (!c ? 'book' : c.kind === 'radio' ? 'radio' : c.kind === 'news' ? 'news' : c.kind === 'ai' ? 'hist' : 'book'));
    var seekable = !!(c && !c.live), skippable = !!(c && (c.kind === 'library' || c.kind === 'radio'));
    $('plBack15').disabled = $('plFwd30').disabled = $('plRate').disabled = !seekable;
    if (Shell.player.reading()) $('plRate').disabled = true;      // 自带朗读的语速、音色在手机的系统设置里调
    $('plPrev').disabled = $('plNext').disabled = !skippable;
    $('plRate').textContent = S.rateIdx ? RATES[S.rateIdx].t : '语速';
    $('plRate').className = 'tool' + (S.rateIdx ? ' on' : '');
    var left = S.sleepAt ? Math.max(1, Math.ceil((S.sleepAt - Date.now()) / 60000)) : 0;
    $('plSleep').textContent = left ? left + '分钟' : '定时关';
    $('plSleep').className = 'tool' + (left ? ' on' : '');
  }

  function saveProgress(force) {
    if (!S.current || Shell.caps.native) return;       // 壳自己会上报，锁屏时也不断
    var now = Date.now();
    if (!force && now - S.lastSaved < 10000) return;
    S.lastSaved = now;
    post('/api/progress', { item: S.current, position: S.current.live ? 0 : (S.p.position || 0) }).then(null, function () {});
  }

  function loadItem(item) {
    S.current = item;
    S.lastSaved = 0;
    S.p = { status: 'loading', position: 0, duration: 0, live: !!item.live };
    Shell.player.duck(false);
    Shell.player.load(item, { progress: '/api/progress',
      next: item.kind === 'library' ? '/api/next_episode?work_id={work_id}&episode={episode}' + (Shell.systemVoice() === 'ok' ? '&voice=system' : '') : '' });
    renderNow();
  }

  function onPlayer(p) {
    var prev = S.p.status;
    S.p = p;
    renderNow();
    if (p.status === 'playing') saveProgress(false);
    if (p.status === prev) return;
    if (p.status === 'paused') saveProgress(true);
    if (p.status === 'ended') onEnded();
    if (p.status === 'error') failTurn(takeOver(), '这个节目暂时播不了，换一个试试。', true);
    // 连续对话：节目一响就先不听（免得把节目声当成人说话），节目停了接着听
    if (S.mode === 'continuous') {
      if (S.waking && local() && S.wakePlaying !== isPlaying()) { takeOver(); setVoice('idle'); arm(); }      // 换一个适合的录音通道接着等
      else if (isPlaying() && S.voice === 'armed' && !(S.waking && local())) { takeOver(); setVoice('idle'); arm(); }
      else if (!isPlaying() && S.voice === 'idle') arm();
    }
    renderVoice();
  }

  function onEnded() {
    saveProgress(true);
    var c = S.current;
    if (!c || c.kind !== 'library' || Shell.caps.native) return;       // 壳自己会接着播下一回，锁屏时也行
    var turn = takeOver();
    api('/api/next_episode?work_id=' + encodeURIComponent(c.work_id) + '&episode=' + encodeURIComponent(c.episode)).then(function (resp) {
      if (turn === S.turn) runResponse(resp, turn);
    }, function () {});
  }

  function togglePlay() {
    if (!S.current || S.p.status === 'ended' || S.p.status === 'error') { tapPlay('resume', ''); return; }
    if (isPlaying()) Shell.player.pause(); else Shell.player.play();
  }

  function setSleep(minutes) {
    S.sleepAt = minutes ? Date.now() + minutes * 60000 : 0;
    S.sleepIdx = Math.max(0, SLEEPS.indexOf(minutes));
    if (Shell.player.sleep) Shell.player.sleep(minutes * 60000);
    renderNow();
  }

  function doControl(a) {
    var pl = Shell.player;
    switch (a.action) {
      case 'pause': pl.pause(); break;
      case 'resume': if (S.current) pl.play(); break;
      case 'stop': pl.stop(); S.current = null; S.p = { status: 'idle', position: 0, duration: 0, live: false }; renderNow(); break;
      case 'volume_up': pl.setVolume(pl.getVolume() + 0.25); break;
      case 'volume_down': pl.setVolume(pl.getVolume() - 0.25); break;
      case 'sleep_timer': setSleep(a.minutes || 30); break;
      case 'cancel_timer': setSleep(0); break;
    }
  }

  // ───────────── 说话区：状态显示 ─────────────
  function setVoice(v, sub) { S.voice = v; S.voiceSub = sub || ''; renderVoice(); }

  function renderVoice() {
    var v = S.voice, label;
    $('mic').className = 'mic' + (v === 'listening' ? ' rec' : v === 'armed' ? ' armed' : v === 'thinking' ? ' busy' : v === 'speaking' ? ' speak' : '');
    // 界面上文字尽量少：大按钮下面只留一个词说明现在的状态
    if (v === 'listening') label = '正在听…';
    else if (v === 'armed') label = S.waking ? '叫“' + wakeNames()[0] + '”' : wakeOn() ? '您接着说' : '我在听';
    else if (v === 'thinking') label = '正在想…';
    else if (v === 'speaking') label = '正在回答';
    else label = S.mode === 'continuous' ? '点一下说话' : '按住说话';      // 连续对话里节目在播时不自动听，要先点一下
    $('micLabel').textContent = label;
    $('np').className = 'np' + (v === 'listening' && S.current ? ' duck' : '');
    var seg = $('seg').children;
    for (var i = 0; i < seg.length; i++) seg[i].className = seg[i].getAttribute('data-mode') === S.mode ? 'on' : '';
  }

  function onLevel(l) {
    var bars = $('wave').children;
    for (var i = 0; i < bars.length; i++) bars[i].style.height = (1.1 + l * 3.2 * WAVE[i]) + 'rem';
  }

  // ───────────── 对话气泡 ─────────────
  function showChat(flag) {
    S.chatOn = flag;
    $('v-home').className = 'view home' + (flag ? ' talking' : '');
    if (!flag) { S.chat = []; renderChat(); }
  }
  function addChat(who, text, warn) {
    S.chat.push({ who: who, text: text, warn: !!warn });
    if (S.chat.length > 3) S.chat = S.chat.slice(-3);
    renderChat();
  }
  function renderChat() {
    var h = '';
    for (var i = 0; i < S.chat.length; i++) {
      var c = S.chat[i];
      h += '<div class="bub ' + (c.who === 'me' ? 'me' : 'it') + (c.warn ? ' warn' : '') + '">' + esc(c.text) + '</div>';
    }
    $('chat').innerHTML = h;
    var home = $('v-home');
    home.scrollTop = S.chatOn && S.chat.length ? home.scrollHeight : 0;     // 小屏上保证最新一句看得见
  }

  // ───────────── 一轮对话的流程 ─────────────
  // 开始一件新的事：作废上一件事、停掉录音和播报
  function takeOver() {
    var t = ++S.turn;
    S.waking = false;
    clearTimeout(S.wakeTimer);
    Shell.recorder.cancel();
    Shell.stopSay();
    clearTimeout(S.hideChatTimer);
    return t;
  }

  function afterTurn() {
    if (S.mode === 'continuous') { arm(); return; }
    clearTimeout(S.hideChatTimer);
    S.hideChatTimer = setTimeout(function () { if (S.voice === 'idle' && S.mode !== 'continuous') showChat(false); }, 9000);
  }

  function endQuietly(msg) {
    Shell.player.duck(false);
    setVoice('idle');
    if (msg) toast(msg);
    afterTurn();
  }

  function failTurn(turn, text, speakIt) {
    addChat('it', text, true);
    if (S.view === 'home') showChat(true); else toast(text, 4000);
    if (!speakIt) { endQuietly(''); return; }
    setVoice('speaking');
    Shell.player.duck(true);
    Shell.say(ttsUrl(text)).then(function () { if (turn === S.turn) endQuietly(''); });
  }

  // 录一段话。opts.quiet：连续对话里安静地等人开口（不响提示音）
  function beginCapture(mode, opts) {
    opts = opts || {};
    var turn = takeOver();
    if (!opts.quiet) { Shell.player.duck(true); Shell.beep('start'); Shell.vibrate(30); showChat(true); }
    setVoice(opts.quiet ? 'armed' : 'listening', mode);
    Shell.recorder.start({ mode: mode, silenceMs: S.cfg.silence_ms, waitMs: opts.waitMs || 0 }).then(function (res) {
      if (turn === S.turn) onCaptured(res, turn, opts.quiet);
    }, function () {
      if (turn !== S.turn) return;
      if (S.mode === 'continuous') setMode('hold');
      failTurn(turn, '麦克风用不了，请检查一下权限。', false);
    });
  }

  function onCaptured(res, turn, quiet) {
    var wasArmed = S.voice === 'armed';
    if (res.reason === 'cancel') return;
    if (res.reason === 'nospeech') {
      if (wasArmed && wakeOn()) { endQuietly(''); return; }      // 没接着说，回去等人叫名字
      if (wasArmed) { setVoice('idle'); setMode('hold'); toast('好一会儿没说话，连续对话先关了', 4000); return; }
      endQuietly('没听到声音'); return;
    }
    if (res.reason === 'short') { endQuietly(S.mode === 'continuous' ? '' : '按住大按钮再说话，说完再松手'); return; }
    if (res.reason === 'silent') {
      fetch('/api/asr?mic=' + encodeURIComponent(res.mic) + '&peak=' + res.peak.toFixed(5), { method: 'POST', body: '' });      // 只上报，方便远程看
      if (quiet && wakeOn()) { S.talkUntil = 0; endQuietly(''); return; }      // 不是人在说话，回去等人叫名字
      if (S.mode === 'continuous') { setVoice('idle'); setMode('hold'); }
      failTurn(turn, '没录到声音，您再说一遍。', true); return;
    }
    Shell.beep('end');
    setVoice('thinking');
    fetch('/api/asr?mic=' + encodeURIComponent(res.mic) + '&peak=' + res.peak.toFixed(5), { method: 'POST', body: res.pcm }).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok, j: j }; });
    }).then(function (x) {
      if (turn !== S.turn) return;
      if (!x.ok) {
        if (S.mode === 'continuous') setMode('hold');
        failTurn(turn, '语音识别还没接通，先用手点着听吧。', false); return;
      }
      if (!x.j.text) {
        if (S.mode === 'continuous') {                 // 连续对话里多半是杂音，别一遍遍说"没听清"
          S.emptyHeard++;
          if (S.emptyHeard >= 5 && wakeOn()) { S.emptyHeard = 0; S.talkUntil = 0; }      // 太吵：不关，改成要叫名字
          if (S.emptyHeard >= 5) { setVoice('idle'); setMode('hold'); toast('周围有点吵，连续对话先关了', 4000); return; }
          endQuietly(''); return;
        }
        failTurn(turn, '没听清，您再说一遍。', true); return;
      }
      S.emptyHeard = 0;
      sendText(x.j.text);
    }, function () { if (turn === S.turn) failTurn(turn, '网络不太好，您等一下再说。', false); });
  }

  // 连续对话：安静地等人开口
  function arm() {
    if (S.mode !== 'continuous' || S.voice !== 'idle' || S.view !== 'home') return;
    if (isPlaying() && !(wakeOn() && local())) { renderVoice(); return; }
    if (wakeOn()) {
      if (isPlaying()) { waitForName(); return; }      // 节目里的人声会被当成人在说话，所以还是要叫
      var left = S.talkUntil - Date.now();
      if (left > 0) beginCapture('auto', { quiet: true, waitMs: left }); else waitForName();
      return;
    }
    beginCapture('auto', { quiet: true, waitMs: (S.cfg.continuous_idle_sec || 180) * 1000 });
  }

  // ───── 叫名字才算数 ─────
  // 新外壳（1.0.5 起）在手机上认名字，叫到了才把声音发出去，放着节目也能叫。
  // 老外壳做不到：有人说话就截一小段请服务器认，没叫到的不返回内容、不交给 AI
  // 名字 → 读音。用合成的声音试过：前三个 20 分钟闲聊、评书没误会过；后三个太像平常说的话，要连叫两遍才算；"小福、小安"认得差，不给选
  var NAMES = {
    '小白': 'x iǎo b ái', '小美': 'x iǎo m ěi', '老朋友': 'l ǎo p éng y ǒu',
    '小宝小宝': 'x iǎo b ǎo x iǎo b ǎo', '小明小明': 'x iǎo m íng x iǎo m íng', '小雨小雨': 'x iǎo y ǔ x iǎo y ǔ'
  };
  function nick() { return wakeNames()[0].replace(/^(.+)\1$/, '$1'); }
  function local() { return !!Shell.listenName && !S.wakeBroken; }
  function wakeOn() { var w = Shell.store.get('wake'); return w ? w !== 'off' : S.cfg.wake !== false; }
  function wakeNames() {
    var l = (Shell.store.get('wakeNames') || '').split(',').filter(function (n) { return NAMES[n]; });
    return l.length ? l : ['小白'];
  }
  function wakeHours() { return parseFloat(Shell.store.get('wakeHours')) || 2; }
  function talkSec() { return parseFloat(Shell.store.get('talkSec')) || S.cfg.continuous_idle_sec || 180; }
  function keepTalking() { S.listenFrom = Date.now(); S.talkUntil = S.listenFrom + talkSec() * 1000; }
  function waitForName() {
    var left = S.listenFrom + wakeHours() * 3600000 - Date.now();
    if (left <= 0) { setMode('hold'); toast('听了很久了，连续对话先关了', 4000); return; }
    var turn = takeOver();
    S.waking = true;
    setVoice('armed');
    if (local()) {
      S.wakePlaying = isPlaying();
      S.wakeTimer = setTimeout(function () { if (turn === S.turn) { takeOver(); setVoice('idle'); arm(); } }, left);
      Shell.listenName(wakeNames().map(function (n) { return NAMES[n] + ' :1.5 #' + (S.cfg.wake_level || 0.2) + ' @' + n; }).join('\n'), S.wakePlaying).then(function (res) {
        if (turn === S.turn) heardName(res);
      }, function (e) {
        if (turn !== S.turn) return;
        setVoice('idle');
        if (e.message === 'mic') { setMode('hold'); failTurn(turn, '麦克风用不了，请检查一下权限。', false); return; }
        console.error(e); S.wakeBroken = true; arm();      // 这台手机跑不了，用老办法
      });
      return;
    }
    Shell.recorder.start({ mode: 'auto', silenceMs: 600, waitMs: left, maxMs: 8000 }).then(function (res) {
      if (turn !== S.turn || res.reason === 'cancel') return;
      if (res.reason === 'ok') checkName(res);
      setVoice('idle'); arm();                     // 马上接着听，不等识别结果
    }, function () { if (turn === S.turn) { setVoice('idle'); setMode('hold'); failTurn(turn, '麦克风用不了，请检查一下权限。', false); } });
  }
  function checkName(res) {
    fetch('/api/asr?wake=' + encodeURIComponent(wakeNames().join(',')) + '&mic=' + encodeURIComponent(res.mic) + '&peak=' + res.peak.toFixed(5), { method: 'POST', body: res.pcm }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (j) {
      S.wakeFails = 0;
      if (j.wake && S.waking) calledMe(j.text);    // 这会儿已经在忙别的就不理
    }).then(null, function () {
      if (++S.wakeFails < 3 || !S.waking) return;
      S.wakeFails = 0;
      setMode('hold'); toast('语音识别连不上，连续对话先关了', 4000);
    });
  }
  // 手机上听到名字了：后面紧跟着有话就一起送去识别，没有就应一声
  function heardName(res) {
    keepTalking();
    var turn = takeOver();
    if (S.view !== 'home') show('home');
    Shell.player.duck(true); Shell.vibrate(30); showChat(true);
    setVoice('listening', 'auto');
    Shell.recorder.start({ mode: 'auto', head: res.head, silenceMs: S.cfg.silence_ms, waitMs: 700 }).then(function (r) {
      if (turn !== S.turn || r.reason === 'cancel') return;
      if (r.reason !== 'ok') { answerCall(); return; }
      setVoice('thinking');
      fetch('/api/asr?called=1&wake=' + encodeURIComponent(res.name) + '&mic=' + encodeURIComponent(r.mic) + '&peak=' + r.peak.toFixed(5), { method: 'POST', body: r.pcm }).then(function (x) {
        if (!x.ok) throw new Error('HTTP ' + x.status);
        return x.json();
      }).then(function (j) {
        if (turn !== S.turn) return;
        if ((j.text || '').length >= 2) sendText(j.text); else answerCall();
      }, function () { if (turn === S.turn) failTurn(turn, '网络不太好，您等一下再说。', false); });
    }, function () { if (turn === S.turn) endQuietly(''); });
  }
  function calledMe(rest) {
    keepTalking();
    if (rest.length >= 2) { Shell.beep('start'); sendText(rest); return; }      // "小白，放评书"一口气说完的
    answerCall();
  }
  function answerCall() {
    var turn = takeOver();
    Shell.player.duck(true);
    showChat(true);
    setVoice('speaking');
    Shell.say(ttsUrl('我在，您说。')).then(function () { if (turn === S.turn) beginCapture('auto', { waitMs: 8000 }); });
  }

  function onSpeech() {
    if (S.voice !== 'armed' || S.waking) return;
    showChat(true);
    setVoice('listening', 'auto');
  }

  // 把一句话交给服务器去办
  function sendText(text, opts) {
    opts = opts || {};
    text = (text || '').replace(/^\s+|\s+$/g, '');
    if (!text) return;
    var turn = takeOver();
    if (!opts.silent) addChat('me', text);
    if (S.view === 'home') showChat(true);
    setVoice('thinking');
    post('/api/command', { text: text, current: S.current, history: S.hist, name: nick() }).then(function (resp) {
      if (resp.say) S.hist = S.hist.concat({ q: text, a: resp.say }).slice(-6);
      if (Shell.alarms && resp.intent && resp.intent.name === 'reminder') Shell.alarms.refresh();
      if (turn === S.turn) runResponse(resp, turn, !opts.silent);
    }, function () {
      if (turn === S.turn) failTurn(turn, '网络不太好，您等一下再试。', false);
    });
  }

  // 点着听（节目页、接着听按钮）
  function tapPlay(type, id) {
    if (S.voice === 'thinking') return;
    var turn = takeOver();
    setVoice('thinking');
    post('/api/ui/play', { type: type, id: id, current: S.current }).then(function (resp) {
      if (turn !== S.turn) return;
      if (resp.action && resp.action.type === 'play' && S.view !== 'home') show('player');
      runResponse(resp, turn);
    }, function () {
      if (turn === S.turn) failTurn(turn, '网络不太好，您等一下再试。', false);
    });
  }

  // 执行服务器的回答：先播确认语，再做动作
  function runResponse(resp, turn, talked) {
    var a = resp && resp.action, p;
    if (resp && resp.say) addChat('it', resp.say);
    if (S.view === 'home' && resp && resp.say) showChat(true);
    setVoice('speaking');
    if (a && a.type === 'play' && a.item) {
      Shell.player.pause();
      p = Shell.say(resp.say_url).then(function () { if (turn === S.turn) loadItem(a.item); });
    } else {
      if (a && a.type === 'control') doControl(a);
      Shell.player.duck(true);
      p = Shell.say(resp && resp.say_url);
    }
    p.then(function () {
      if (turn !== S.turn) return;
      Shell.player.duck(false);
      setVoice('idle');
      if (talked) keepTalking();
      afterTurn();
    });
  }

  function setMode(mode) {
    S.mode = mode;
    S.listenFrom = Date.now(); S.talkUntil = 0;
    Shell.store.set('mode', mode);
    S.emptyHeard = 0;
    if (mode === 'continuous') {
      Shell.recorder.keepOpen(true);
      Shell.keepAwake(true);
      showChat(true);
      renderVoice();
      if (S.voice === 'idle') arm();
    } else {
      if (S.voice === 'armed') { takeOver(); S.voice = 'idle'; }
      Shell.recorder.keepOpen(false);
      Shell.keepAwake(false);
      renderVoice();
      if (S.voice === 'idle') afterTurn();
    }
  }

  // ───────────── 大麦克风按钮 ─────────────
  var press = null;
  function micDown(e) {
    e.preventDefault();
    try { $('mic').setPointerCapture(e.pointerId); } catch (err) { /* 忽略 */ }
    press = null;
    if (S.voice === 'thinking') return;
    if (S.voice === 'speaking') { Shell.stopSay(); return; }                 // 点一下跳过播报
    if (S.voice === 'listening') { Shell.recorder.stop(); return; }          // 再点一下 = 我说完了
    if (S.mode === 'continuous') {
      if (S.voice === 'idle' || S.voice === 'armed') beginCapture('auto', { waitMs: 7000 });        // 点一下就说，不用叫名字
      return;
    }
    press = { at: Date.now() };
    beginCapture('hold');
  }
  function micUp() {
    if (!press) return;
    var held = Date.now() - press.at;
    press = null;
    if (S.voice !== 'listening') return;
    if (held < 350) {                                                        // 轻点一下 = 点一下说话，说完自动结束
      Shell.recorder.setAuto({ silenceMs: S.cfg.silence_ms, waitMs: 7000 });
      setVoice('listening', 'auto');
    } else {
      Shell.recorder.stop();
    }
  }
  function talkFromAnywhere() {
    show('home');
    if (S.voice === 'speaking') { Shell.stopSay(); return; }
    if (S.voice === 'idle' || S.voice === 'armed') beginCapture('auto', { waitMs: 7000 });
  }

  // ───────────── 节目页 ─────────────
  function loadCatalog() {
    api('/api/ui/catalog').then(function (c) { S.catalog = c; renderCatalog(); renderNow(); }, function () {
      if (!S.catalog) $('catBody').innerHTML = '<div class="empty">节目单暂时打不开<br>网络好了再试试</div>';
    });
    renderCatalog();
  }
  function rowHtml(it) {        // 列表里一行：只有名字和播放按钮，名字尽量显示全
    return '<button class="rowcard" data-type="' + esc(it.type) + '" data-id="' + esc(it.id) + '">' +
      '<span class="t"><b>' + esc(it.title) + '</b>' + (it.sub ? '<small>' + esc(it.sub) + '</small>' : '') + '</span>' +
      '<span class="go blue">' + icon('play') + '</span></button>';
  }
  function renderCatalog() {
    var c = S.catalog, h = '', i, cat = null;
    if (!c) { $('catBody').innerHTML = '<div class="empty">正在打开节目单…</div>'; return; }
    if (S.openCat) for (i = 0; i < c.categories.length; i++) if (c.categories[i].id === S.openCat) cat = c.categories[i];
    if (cat) {
      $('catHd').innerHTML = '<button class="backbtn" data-act="catback">' + icon('back') + '返回</button><h2>' + esc(cat.id) + '</h2>';
      for (i = 0; i < cat.items.length; i++) h += rowHtml(cat.items[i], i);
      $('catBody').innerHTML = h || '<div class="empty">这里还没有节目</div>';
      return;
    }
    S.openCat = null;
    $('catHd').innerHTML = '<h2>听点什么</h2>';
    if (c['continue']) {
      h += '<button class="rowcard hero" data-type="resume" data-id=""><span class="t"><small>接着听</small><b>' +
        esc(c['continue'].title) + '</b></span><span class="go">' + icon('play') + '</span></button>';
    }
    h += '<button class="rowcard" data-type="news" data-id=""><span class="ico">' + icon('news') + '</span><span class="t"><b>' + esc(c.news.title) +
      '</b></span><span class="go blue">' + icon('play') + '</span></button>';
    h += '<div class="cats">';
    for (i = 0; i < c.categories.length; i++) {
      cat = c.categories[i];
      h += '<button class="cat" data-cat="' + esc(cat.id) + '"><span class="ico ' + COLORS[(i + 2) % 4] + '">' + icon(esc(cat.icon)) + '</span><b>' +
        esc(cat.id) + '</b></button>';
    }
    h += '</div>';
    if (c.recent && c.recent.length) {
      h += '<div class="sect">最近听过</div>';
      for (i = 0; i < c.recent.length; i++) h += rowHtml(c.recent[i], i + 2);
    }
    $('catBody').innerHTML = h;
  }
  function onCatalogClick(e) {
    var el = e.target.closest('[data-type],[data-cat]');
    if (!el) return;
    if (el.hasAttribute('data-cat')) { S.openCat = el.getAttribute('data-cat'); renderCatalog(); $('catBody').scrollTop = 0; return; }
    var type = el.getAttribute('data-type'), id = el.getAttribute('data-id');
    if (type === 'cmd') { show('home'); sendText(id); } else tapPlay(type, id);
  }

  // ───────────── 提醒页 ─────────────
  function loadReminders() {
    api('/api/ui/reminders').then(renderReminders, function () {
      $('remBody').innerHTML = '<div class="empty">提醒暂时打不开<br>网络好了再试试</div>';
    });
  }
  function remindersChanged() { if (Shell.alarms) Shell.alarms.refresh(); loadReminders(); }
  function renderReminders(list) {
    var h = '';
    for (var i = 0; i < list.length; i++) {
      var r = list[i];
      h += '<div class="rowcard rem' + (r.enabled ? '' : ' off') + '" data-del="' + esc(r.id) + '" data-text="' + esc(r.time + ' ' + r.text) + '"><span class="time">' + esc(r.time) +
        '</span><span class="t"><b>' + esc(r.text) + '</b><small>' + esc(r.when) + '</small></span><button class="sw' + (r.enabled ? '' : ' off') +
        '" data-toggle="' + esc(r.id) + '" aria-label="开关"></button></div>';
    }
    if (!list.length) h = '<div class="empty">还没有提醒</div>';
    h += '<button class="addbtn" data-act="talk"><span class="ico">' + icon('plus') + '</span><span>说一句"八点提醒我吃药"</span></button>';
    $('remBody').innerHTML = h;
  }
  function onRemindersClick(e) {
    var el = e.target.closest('[data-toggle],[data-del]');
    if (!el) return;
    if (el.hasAttribute('data-toggle')) {
      post('/api/ui/reminders/' + encodeURIComponent(el.getAttribute('data-toggle')) + '/toggle').then(remindersChanged, function () { toast('没改成，网络不太好'); });
      return;
    }
    var id = el.getAttribute('data-del');
    askConfirm('删除这个提醒？\n' + el.getAttribute('data-text'), function () {
      api('/api/ui/reminders/' + encodeURIComponent(id), { method: 'DELETE' }).then(remindersChanged, function () { toast('没删成，网络不太好'); });
    });
  }
  function askConfirm(text, fn) {
    $('confirmTxt').innerHTML = esc(text).replace(/\n/g, '<br>');
    S.confirmFn = fn;
    $('confirm').hidden = false;
  }

  // 到点的提醒：压低节目声，念两遍（安卓壳里会改用系统闹钟，锁屏也能响）
  function pollReminders() {
    if (Shell.alarms) return;
    api('/api/reminders/due').then(function (due) {
      if (!due || !due.length) return;
      var d = due[0], turn = takeOver();
      $('alarmTxt').textContent = d.say;
      $('alarm').hidden = false;
      setVoice('speaking');
      Shell.player.duck(true);
      Shell.say(d.say_url).then(function () { return turn === S.turn ? Shell.say(d.say_url) : null; }).then(function () {
        if (turn === S.turn) endQuietly('');
      });
      if (S.view === 'reminders') loadReminders();
    }, function () {});
  }

  // ───────────── 设置页 ─────────────
  var RATE = [['0.75', '慢'], ['0.9', '正常'], ['1.1', '快']], PITCH = [['0.8', '低沉'], ['1', '正常'], ['1.2', '清亮']];
  function segHtml(key, list, now) {
    return '<div class="seg small">' + list.map(function (x) {
      return '<button data-set="' + key + '" data-v="' + esc(x[0]) + '"' + (String(now) === x[0] ? ' class="on"' : '') + '>' + esc(x[1]) + '</button>';
    }).join('') + '</div>';
  }
  function setRow(title, body) { return '<div class="setrow"><b>' + title + '</b>' + body + '</div>'; }
  function loadSettings() {
    renderSettings();
    Shell.voices().then(function (v) { S.voices = v; if (v) Shell.setVoiceSpeed(v.rate); if (S.view === 'settings') renderSettings(); });
  }
  function renderSettings() {
    var v = S.voices, sys = (Shell.store.get('voice') || S.cfg.voice) !== 'cloud', h = '', list;
    h += '<div class="sect">声音</div><div class="setcard">';
    h += setRow('谁来念', segHtml('voice', [['system', '手机自带'], ['cloud', '阿里云（收费）']], sys ? 'system' : 'cloud'));
    if (sys && v) {
      h += setRow('语速', segHtml('rate', RATE, v.rate)) + setRow('音调', segHtml('pitch', PITCH, v.pitch));
      if (v.engines.length > 1) h += setRow('朗读引擎', v.engines.map(function (e) { return pick('engine', e.name, e.label, e.name === v.engine); }).join(''));
      list = v.voices;
      if (list.length > 1) h += setRow('音色', list.map(function (x, i) { return pick('tone', x.name, '声音 ' + (i + 1) + (x.net ? '（要联网）' : ''), x.name === v.voice); }).join(''));
    } else if (sys) h += '<p class="setnote">要调语速、音色，请先装 1.0.4 版外壳</p>';
    h += '<button class="bigbtn" data-set="try">试听</button>';
    if (sys && Shell.voiceSettings) h += '<button class="bigbtn ghost" data-set="ttsset">手机的朗读设置</button>';
    h += '</div><div class="sect">连续对话</div><div class="setcard">';
    h += setRow('怎么开始', segHtml('wake', [['on', '先叫名字'], ['off', '直接说']], wakeOn() ? 'on' : 'off'));
    if (wakeOn()) h += setRow('叫它什么（可以多选）', Object.keys(NAMES).map(function (n) { return pick('wakeNames', n, n, wakeNames().indexOf(n) >= 0); }).join('')) +
      setRow('多久不说话要重新叫', segHtml('talkSec', [['10', '10秒'], ['60', '1分钟'], ['180', '3分钟']], talkSec())) +
      setRow('没人叫多久关', segHtml('wakeHours', [['0.5', '半小时'], ['1', '1小时'], ['2', '2小时']], wakeHours()));
    h += '</div><div class="sect">显示</div><div class="setcard">' + setRow('字号', segHtml('fs', [['standard', '标准'], ['large', '大'], ['xlarge', '特大']], Shell.store.get('fs') || S.cfg.font_scale)) + '</div>';
    h += '<div class="sect">其他</div><div class="setcard"><button class="bigbtn ghost" data-set="reload">检查更新</button>' +
      (Shell.setup ? '<button class="bigbtn ghost" data-set="setup">服务器地址和权限</button>' : '') + '<button class="bigbtn ghost" data-set="info">设备信息</button></div>';
    $('setBody').innerHTML = h;
  }
  function pick(key, val, label, on) { return '<button class="pick' + (on ? ' on' : '') + '" data-set="' + key + '" data-v="' + esc(val) + '">' + esc(label) + '</button>'; }
  function tryVoice() {
    var words = '您好，我是' + nick() + '，您听得清楚吗？';
    if ((Shell.store.get('voice') || S.cfg.voice) === 'cloud') { Shell.say(ttsUrl(words)); return; }
    Shell.tryVoice(words).then(function (r) { if (r === false) toast('手机自带的朗读念不了中文', 4000); });
  }
  function onSettings(e) {
    var b = e.target.closest('[data-set]');
    if (!b) return;
    var k = b.getAttribute('data-set'), v = b.getAttribute('data-v'), o = {};
    if (k === 'try') { tryVoice(); return; }
    if (k === 'ttsset') { Shell.voiceSettings(); return; }
    if (k === 'info') { openInfo(); return; }
    if (k === 'setup') { Shell.setup(); return; }
    if (k === 'reload') { if (Shell.reload) Shell.reload(); else location.reload(); return; }
    if (k === 'rate' || k === 'pitch' || k === 'tone' || k === 'engine') {
      if (k === 'rate' || k === 'pitch') o[k] = parseFloat(v); else o[k === 'tone' ? 'voice' : k] = v;
      if (k === 'engine') o.voice = '';
      Shell.setVoice(o);
      tryVoice();
      loadSettings();
      return;
    }
    if (k === 'wakeNames') {
      var had = wakeNames(), left = had.filter(function (n) { return n !== v; });
      if (left.length === had.length) left.push(v);
      if (!left.length) { toast('至少留一个名字'); return; }
      v = left.join(',');
    }
    Shell.store.set(k, v);
    if (k === 'talkSec') S.talkUntil = Math.min(S.talkUntil, Date.now() + talkSec() * 1000);
    applyConfig();
    renderSettings();
    if (k === 'voice') tryVoice();
  }

  // ───────────── 设备信息（长按日期）─────────────
  function openInfo() {
    var ua = navigator.userAgent, m = /Chrome\/(\d+)/.exec(ua), fs = Shell.store.get('fs') || S.cfg.font_scale;
    $('infoKv').innerHTML =
      '服务器地址：<b>' + esc(location.origin) + '</b><br>' +
      '界面版本：<b>' + esc(S.loadedVersion || '未知') + '</b>' + (S.cfg.ui_version && S.cfg.ui_version !== S.loadedVersion ? '（服务器上有新版 ' + esc(S.cfg.ui_version) + '）' : '') + '<br>' +
      '外壳：<b>' + (Shell.caps.native ? '安卓壳 ' + esc(Shell.info.shell_version) + '，设备 ' + esc(Shell.info.device_id) : '普通浏览器（没有后台播放和系统闹钟）') + '</b><br>' +
      '语音识别：<b>' + (S.cfg.asr ? '已接通' : '服务器还没配置，只能打字和点按钮') + '</b><br>' +
      '朗读：<b>' + ({ ok: '手机自带（不花钱）', bad: '手机自带的念不了，用阿里云', off: '阿里云', unknown: '还没试过' })[Shell.systemVoice()] + '</b><br>' +
      'AI：<b>' + (S.cfg.ai ? '已接通' : '没配置，只认固定说法') + '</b><br>' +
      '屏幕：<b>' + window.innerWidth + '×' + window.innerHeight + '</b>　浏览器内核：<b>' + (m ? 'Chrome ' + m[1] : '未知') + '</b>';
    var b = $('infoFs').children;
    for (var i = 0; i < b.length; i++) b[i].className = b[i].getAttribute('data-fs') === fs ? 'on' : '';
    $('infoSetup').hidden = !Shell.setup;
    $('info').hidden = false;
  }

  // ───────────── 绑定事件 ─────────────
  function bind() {
    var mic = $('mic');
    mic.addEventListener('pointerdown', micDown);
    mic.addEventListener('pointerup', micUp);
    mic.addEventListener('pointercancel', micUp);
    mic.addEventListener('contextmenu', function (e) { e.preventDefault(); });

    $('tabs').addEventListener('click', function (e) {
      var b = e.target.closest('[data-view]');
      if (!b) return;
      if (b.getAttribute('data-view') === 'catalog') S.openCat = null;
      show(b.getAttribute('data-view'));
    });
    $('seg').addEventListener('click', function (e) {
      var b = e.target.closest('[data-mode]');
      if (b && b.getAttribute('data-mode') !== S.mode) setMode(b.getAttribute('data-mode'));
    });
    $('tiles').addEventListener('click', function (e) {
      var b = e.target.closest('[data-i]');
      if (!b) return;
      var t = S.cfg.tiles[+b.getAttribute('data-i')];
      if (t.open) { S.openCat = t.open; show('catalog'); } else if (t.cmd) sendText(t.cmd);
    });

    $('np').addEventListener('click', function () { show('player'); });
    $('npBtn').addEventListener('click', function (e) { e.stopPropagation(); togglePlay(); });
    $('plBack').addEventListener('click', function () { show(S.prevView || 'home'); });
    $('plPlay').addEventListener('click', togglePlay);
    $('plPrev').addEventListener('click', function () { sendText('上一集', { silent: true }); });
    $('plNext').addEventListener('click', function () { sendText('下一个', { silent: true }); });
    $('plBack15').addEventListener('click', function () { Shell.player.seekBy(-15); });
    $('plFwd30').addEventListener('click', function () { Shell.player.seekBy(30); });
    $('plSleep').addEventListener('click', function () {
      var next = SLEEPS[(S.sleepIdx + 1) % SLEEPS.length];
      setSleep(next);
      toast(next ? next + ' 分钟后自动关闭' : '定时关闭取消了');
    });
    $('plRate').addEventListener('click', function () {
      S.rateIdx = (S.rateIdx + 1) % RATES.length;
      Shell.player.setRate(RATES[S.rateIdx].v);
      renderNow();
      toast('语速：' + RATES[S.rateIdx].t);
    });
    $('plVolM').addEventListener('click', function () { toast('音量 ' + Math.round(Shell.player.setVolume(Shell.player.getVolume() - 0.15) * 100) + '%', 1200); });
    $('plVolP').addEventListener('click', function () { toast('音量 ' + Math.round(Shell.player.setVolume(Shell.player.getVolume() + 0.15) * 100) + '%', 1200); });

    $('catBody').addEventListener('click', onCatalogClick);
    $('catHd').addEventListener('click', function (e) {
      if (e.target.closest('[data-act="catback"]')) { S.openCat = null; renderCatalog(); }
    });
    $('remBody').addEventListener('click', onRemindersClick);
    $('setBody').addEventListener('click', onSettings);
    document.addEventListener('click', function (e) {
      if (e.target.closest('[data-act="talk"]')) talkFromAnywhere();
    });

    $('alarmOk').addEventListener('click', function () { $('alarm').hidden = true; if (Shell.alarms) Shell.alarms.dismiss(); else Shell.stopSay(); });
    $('confirmYes').addEventListener('click', function () { $('confirm').hidden = true; if (S.confirmFn) S.confirmFn(); S.confirmFn = null; });
    $('confirmNo').addEventListener('click', function () { $('confirm').hidden = true; S.confirmFn = null; });

    // 长按日期 1.2 秒：设备信息
    var lp = null, hd = $('hdDate');
    hd.addEventListener('pointerdown', function () { lp = setTimeout(openInfo, 1200); });
    ['pointerup', 'pointerleave', 'pointercancel'].forEach(function (n) { hd.addEventListener(n, function () { clearTimeout(lp); }); });
    $('infoClose').addEventListener('click', function () { $('info').hidden = true; });
    $('infoReload').addEventListener('click', function () { if (Shell.reload) Shell.reload(); else location.reload(); });
    $('infoVoice').addEventListener('click', function () {
      Shell.tryVoice('您好，这是手机自带的声音，您听得清楚吗？').then(function (r) {
        openInfo();
        if (r === false) toast('手机自带的朗读念不了中文', 4000);
      });
    });
    $('infoSetup').addEventListener('click', function () { Shell.setup(); });
    $('infoFs').addEventListener('click', function (e) {
      var b = e.target.closest('[data-fs]');
      if (!b) return;
      Shell.store.set('fs', b.getAttribute('data-fs'));
      applyConfig(); openInfo();
    });
    function typed() {
      var v = $('infoTxt').value;
      if (!v) return;
      $('infoTxt').value = ''; $('info').hidden = true;
      show('home'); sendText(v);
    }
    $('infoSend').addEventListener('click', typed);
    $('infoTxt').addEventListener('keydown', function (e) { if (e.key === 'Enter') typed(); });

    window.addEventListener('online', heartbeat);
    window.addEventListener('offline', function () { S.online = false; renderLink(); });

    Shell.on('player', onPlayer);
    Shell.on('level', onLevel);
    Shell.on('speech', onSpeech);

    // 下面这些只有安卓壳会发
    Shell.on('item', function (d) { S.current = d.item; S.catalog = null; renderNow(); });           // 壳自己接着播了下一回
    Shell.on('sleep', function () { S.sleepAt = 0; S.sleepIdx = 0; renderNow(); });
    Shell.on('remote', function (d) { if (S.current) sendText(d.action === 'next' ? '下一个' : '上一集', { silent: true }); });   // 锁屏、耳机按键
    Shell.on('back', onBack);
    Shell.on('synced', function () { S.catalog = null; loadCatalog(); if (S.view === 'reminders') loadReminders(); });     // 服务器刚恢复了数据
    Shell.on('miclost', function () { if (S.voice === 'armed' || S.voice === 'listening') { takeOver(); endQuietly(''); } });
    Shell.on('visible', function (d) {
      S.hidden = !d.on;
      if (d.on) { heartbeat(); arm(); }
      else if (S.voice === 'armed' || S.voice === 'listening') { takeOver(); Shell.player.duck(false); setVoice('idle'); }   // 退到后台系统不让录音
    });
    Shell.on('alarm', function (d) {
      if (d.end) { if (S.voice === 'speaking') endQuietly(''); return; }
      takeOver();
      $('alarmTxt').textContent = d.text;
      $('alarm').hidden = false;
      setVoice('speaking');
      if (S.view === 'reminders') loadReminders();
    });
  }

  function onBack() {
    var layers = ['alarm', 'confirm', 'info'];
    for (var i = 0; i < layers.length; i++) if (!$(layers[i]).hidden) { $(layers[i] === 'alarm' ? 'alarmOk' : layers[i] === 'confirm' ? 'confirmNo' : 'infoClose').click(); return; }
    if (S.view === 'player') show(S.prevView || 'home');
    else if (S.view === 'catalog' && S.openCat) { S.openCat = null; renderCatalog(); }
    else if (S.view !== 'home') show('home');
  }

  // 界面刷新时节目还在壳里播着，把状态接回来
  function restore() {
    if (!Shell.player.state) return;
    var st = Shell.player.state();
    if (!st.item) return;
    S.current = st.item;
    S.p = { status: st.status, position: st.position, duration: st.duration, live: st.live };
    S.sleepAt = st.sleep_at || 0;
  }

  // ───────────── 启动 ─────────────
  function init() {
    bind();
    restore();
    tick();
    applyConfig();
    renderNow();
    renderVoice();
    heartbeat();
    Shell.voices().then(function (v) { S.voices = v; if (v) Shell.setVoiceSpeed(v.rate); });
    api('/api/ui/catalog').then(function (c) { S.catalog = c; renderNow(); }, function () {});
    setInterval(tick, 10000);
    if (Shell.store.get('mode') === 'continuous' && wakeOn() && local()) setMode('continuous');      // 上次开着连续对话：接着等人叫（只在手机上听）
    setInterval(function () { if (!S.hidden) heartbeat(); }, 60000);      // 熄屏、退到后台时不问，让免费服务器能休眠
    setInterval(pollReminders, 15000);
    setInterval(function () {                       // 定时关闭
      if (!S.sleepAt) return;
      if (Date.now() >= S.sleepAt && !Shell.caps.native) { setSleep(0); Shell.player.pause(); toast('定时到了，已经关了', 4000); }
      else if (S.view === 'player') renderNow();
    }, 5000);
  }

  init();
  if (Shell.ready) Shell.ready();       // 告诉壳：这版界面能用。没走到这一步，壳会退回上一版
  window.RadioApp = { state: S, sendText: sendText, show: show };   // 调试用
})();
