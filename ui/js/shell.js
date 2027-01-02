/* 能力适配层：界面只通过 window.RadioShell 使用"硬功能"（播放、播报、录音、震动…）。
 *
 * - 在普通浏览器里：用下面的网页实现（createWebShell），所以在电脑浏览器里就能开发和预览。
 * - 在安卓壳（APK）里：壳注入 window.RadioBridge.call(方法名, JSON)，事件从 window.__radioEvent(名字, 数据) 进来，
 *   由下面的 createNativeShell 包成同样的接口。APK 里只有通用积木，这层包装也在服务器上，可以在线改。
 *
 * 接口一览（壳要实现同样的东西）：
 *   kind, caps                                  我是谁、我有哪些能力
 *   on(事件名, 回调)                             事件：player / level / speech
 *   player.load(item, {next, progress}) play() pause() stop() seekBy(秒) setRate(倍速) setVolume(0~1) getVolume() duck(真假)
 *   say(地址) → Promise   stopSay()             播一段确认语（和节目是两路声音）
 *   recorder.start({mode, silenceMs, waitMs}) → Promise<{reason, pcm}>
 *            stop() setAuto({silenceMs, waitMs}) cancel() keepOpen(真假)
 *   beep(kind) vibrate(毫秒) keepAwake(真假) store.get/set
 */
(function (global) {
  'use strict';

  var AC = global.AudioContext || global.webkitAudioContext;

  // ───── 事件 ─────
  var listeners = {};
  function on(name, fn) { (listeners[name] = listeners[name] || []).push(fn); }
  var gate = null;           // 逐句朗读时，底层播放器的状态不算数
  function emit(name, data, own) {
    if (gate && !own && gate(name)) return;
    var ls = listeners[name] || [];
    for (var i = 0; i < ls.length; i++) { try { ls[i](data); } catch (e) { console.error(e); } }
  }

  // 录音逻辑，浏览器和安卓壳共用。mic 只需要会 open(收到一小块声音时的回调) 和 close()
  // floor：低于这个音量一定不算说话。浏览器会自动放大，安卓的识别通道不放大，正常说话只有千分之几
  function createRecorder(mic, floor) {
    // ───── 录音（16kHz 单声道 PCM）+ 自动判断"说完了" ─────
    var keep = false, rate = 48000;
    var cap = null;          // 当前这一次录音
    var pending = null;      // 麦克风还没打开时先记下的操作
    var startSeq = 0;
    var noise = floor / 2;   // 环境噪音估计

    function totalLen(chunks) { var n = 0; for (var i = 0; i < chunks.length; i++) n += chunks[i].length; return n; }

    function onFrame(chunk, srcRate) {
      if (!cap) return;
      rate = srcRate;
      var data = chunk, sum = 0, i;
      for (i = 0; i < data.length; i++) sum += data[i] * data[i];
      var rms = Math.sqrt(sum / data.length);
      var ms = data.length / rate * 1000;
      emit('level', Math.min(1, rms * (floor < 0.01 ? 60 : 9)));
      cap.ms += ms;

      if (cap.mode === 'hold') {                       // 按住说话：从按下录到松手
        cap.chunks.push(chunk);
        if (cap.ms > 30000) finish('ok');
        return;
      }
      // 自动模式：等到有人说话才开始算，停顿够久就结束
      var loud = rms > Math.max(floor, noise * 3.2);
      noise = loud ? noise * 0.995 + rms * 0.005 : noise * 0.9 + rms * 0.1;
      if (!cap.speech) {
        cap.pre.push(chunk);
        if (cap.pre.length > 10 && !cap.head) cap.pre.shift();      // 留住开口前约 0.4 秒，免得吃掉第一个字
        cap.run = loud ? cap.run + 1 : 0;
        if (cap.run >= (cap.head ? 6 : 3)) {             // 刚叫完名字的尾音不算
          cap.speech = true; cap.chunks = cap.pre; cap.pre = []; cap.quiet = 0; cap.speechMs = 0;
          emit('speech');
        } else if (cap.waitMs && cap.ms > cap.waitMs) {
          finish('nospeech');
        }
        return;
      }
      cap.chunks.push(chunk);
      cap.speechMs += ms;
      cap.quiet = loud ? 0 : cap.quiet + ms;
      if (cap.maxMs && cap.speechMs > cap.maxMs) { finish('toolong'); return; }      // 等人叫名字时，说个没完的多半是电视
      if (cap.quiet >= cap.silenceMs || cap.speechMs > 15000) finish('ok');
    }

    function toPcm16k(chunks, total, srcRate) {
      var all = new Float32Array(total), off = 0, i, j;
      for (i = 0; i < chunks.length; i++) { all.set(chunks[i], off); off += chunks[i].length; }
      // 声音太轻就放大到正常音量再送去识别（最多 30 倍）。
      // 不看最响的几小块（约 0.25 秒）：那多半是碰屏幕、震动、提示音，按它算就放大不够
      var peaks = chunks.map(function (c) { var m = 0; for (var k = 0; k < c.length; k++) { var b = Math.abs(c[k]); if (b > m) m = b; } return m; });
      peaks.sort(function (x, y) { return y - x; });
      toPcm16k.peak = peaks[0];
      var ref = peaks[Math.min(6, peaks.length >> 1)];
      var gain = ref > 0 && ref < 0.5 ? Math.min(30, 0.5 / ref) : 1;
      var ratio = srcRate / 16000, outLen = Math.floor(total / ratio), pcm = new Int16Array(outLen);
      for (i = 0; i < outLen; i++) {
        var s = Math.floor(i * ratio), en = Math.min(total, Math.floor((i + 1) * ratio)), acc = 0;
        for (j = s; j < en; j++) acc += all[j];
        var v = acc / Math.max(1, en - s) * gain, av = Math.abs(v);
        if (gain > 1 && av > 0.7) v = (v < 0 ? -1 : 1) * (0.7 + 0.3 * Math.tanh((av - 0.7) / 0.3));      // 放大后太响的地方压一压，不破音
        v = Math.max(-1, Math.min(1, v));
        pcm[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
      }
      return pcm.buffer;
    }

    function finish(reason) {
      var c = cap;
      if (!c) return;
      cap = null;
      emit('level', 0);
      var srcRate = rate;
      if (!keep) mic.close();
      var out = { reason: reason, pcm: null };
      if (reason === 'ok') {
        var total = totalLen(c.chunks);
        if (total / srcRate < 0.3) out.reason = 'short';
        else {
          out.pcm = toPcm16k(c.chunks, total, srcRate);
          out.peak = toPcm16k.peak;
          out.mic = mic.name ? mic.name() : 'web';
          if (out.peak < 0.0008) { out.reason = 'silent'; if (mic.bad) mic.bad(); }      // 一点声都没有：不是没说话，是这个通道录不到
        }
      }
      c.resolve(out);
    }

    function applyAuto(o) {
      if (!cap) return;
      cap.mode = 'auto';
      cap.speech = false;
      cap.pre = cap.chunks.slice(-10);
      cap.chunks = [];
      cap.run = 0; cap.ms = 0;
      cap.silenceMs = o.silenceMs || 1000;
      cap.waitMs = o.waitMs || 0;
    }

    return {
      // mode: 'hold'（录到 stop() 为止）| 'auto'（自动判断说完）
      // 结果 reason: ok | short（太短）| nospeech（等了 waitMs 没人说话）| cancel
      start: function (opts) {
        if (cap) finish('cancel');
        var seq = ++startSeq;
        var ops = pending = { stop: false, auto: null, cancel: false };
        return mic.open(onFrame).then(function () {
          return new Promise(function (resolve) {
            if (pending === ops) pending = null;
            if (seq !== startSeq || ops.cancel) { resolve({ reason: 'cancel', pcm: null }); return; }
            cap = { mode: opts.mode, chunks: [], pre: [], ms: 0, run: 0, speech: false, quiet: 0, speechMs: 0,
              silenceMs: opts.silenceMs || 1000, waitMs: opts.waitMs || 0, maxMs: opts.maxMs || 0, head: !!opts.head, resolve: resolve };
            if (opts.head) {                             // 叫名字时那 2 秒也带上；顺便用它估计现在有多吵
              cap.pre = opts.head.slice();
              var q = cap.pre.map(function (c) { var t = 0; for (var k = 0; k < c.length; k++) t += c[k] * c[k]; return Math.sqrt(t / c.length); }).sort(function (x, y) { return x - y; });
              noise = q[Math.floor(q.length / 4)] || floor / 2;
            }
            if (ops.auto) applyAuto(ops.auto);
            if (ops.stop) finish('ok');
          });
        });
      },
      stop: function () { if (cap) finish('ok'); else if (pending) pending.stop = true; },
      setAuto: function (o) { if (cap) applyAuto(o); else if (pending) pending.auto = o; },
      // 刚才那几声只是又叫了一遍名字，不算开口
      again: function () { if (cap && cap.head) { if (cap.speech) cap.pre = cap.chunks; cap.chunks = []; cap.speech = false; cap.run = 0; cap.ms = 0; } },
      cancel: function () { if (cap) finish('cancel'); else if (pending) pending.cancel = true; },
      keepOpen: function (flag) { keep = !!flag; if (!flag && !cap) mic.close(); }
    };
  }

  // ───── 提示音 ─────
  var beepCtx = null;
  function beep(kind) {
    try {
      if (!AC) return;
      beepCtx = beepCtx || new AC();
      if (beepCtx.state === 'suspended') beepCtx.resume();
      var o = beepCtx.createOscillator(), g = beepCtx.createGain(), t = beepCtx.currentTime;
      o.frequency.value = kind === 'end' ? 520 : 880;
      g.gain.setValueAtTime(0.07, t);
      g.gain.exponentialRampToValueAtTime(0.001, t + 0.14);
      o.connect(g); g.connect(beepCtx.destination);
      o.start(t); o.stop(t + 0.15);
    } catch (e) { /* 忽略 */ }
  }

  // ═════════ 安卓壳 ═════════
  function createNativeShell(bridge) {
    function call(m, a) { try { return JSON.parse(bridge.call(m, JSON.stringify(a || {}))); } catch (e) { console.error(m, e); return {}; } }
    function abs(u) { return u ? new URL(u, location.href).href : ''; }
    var info = call('info'), says = {}, sayId = 0, micWait = null, micFrame = null, voicesWait = null, nameWait = null;
    // 录音通道：录出来完全没声就自动换下一个，并记住能用的
    var MICS = [{ source: 'recognition' }, { source: 'mic', aec: false, ns: false }, { source: 'communication', aec: false, ns: false }, { source: 'recognition', aec: false, ns: false }];
    var micNo = (parseInt(call('store.get', { key: 'mic' }).value, 10) || 0) % MICS.length;

    function floats(d) {
      var bin = atob(d), n = bin.length >> 1, f = new Float32Array(n), v;
      for (var i = 0; i < n; i++) { v = bin.charCodeAt(2 * i) | (bin.charCodeAt(2 * i + 1) << 8); f[i] = (v > 32767 ? v - 65536 : v) / 32768; }
      return f;
    }
    global.__radioEvent = function (name, d) {
      if (name === 'pcm') {
        if (micFrame) micFrame(floats(d.d), 16000);
      } else if (name === 'wake') {
        if (d.again) { sh.recorder.again(); return; }
        var nw = nameWait; nameWait = null;
        if (!nw) return;
        if (d.error) { nw.no(new Error(d.error)); return; }
        var all = floats(d.d), head = [];
        for (var j = 0; j + 640 <= all.length; j += 640) head.push(all.subarray(j, j + 640));
        micFrame = function (f) { head.push(f); };     // 网页接手之前的也别丢
        nw.ok({ name: d.name, head: head });
      } else if (name === 'mic') {
        var w = micWait; micWait = null;
        if (!w && nameWait) {
          if (d.open) nameWait.opened = true;
          else { var nl = nameWait; nameWait = null; if (!nl.opened) { nl.no(new Error('mic')); return; } }      // 一上来就打不开；用着用着断了的走 miclost 重来
        }
        if (w) { if (d.open) w.ok(); else w.no(new Error(d.error)); } else if (!d.open) emit('miclost');
      } else if (name === 'tts') {
        if (voicesWait) voicesWait(d);
      } else if (name === 'said') {
        if (says[d.id]) { says[d.id](d.ok !== false); delete says[d.id]; }
      } else emit(name, d);
    };

    function stopSay() { call('say.stop'); for (var k in says) { var f = says[k]; delete says[k]; f('stop'); } }

    var sh = {
      kind: 'android', info: info,
      caps: { native: true, background: true, alarms: true, systemVolume: true },
      on: on,
      player: {
        load: function (item, o) {
          o = o || {};
          var it = {}, k;
          for (k in item) it[k] = item[k];
          it.url = abs(item.url);
          var next = o.next ? abs(o.next) : '';
          // 网址里的花括号会被转义，要还原成模板
          next = next.replace(/%7B/gi, '{').replace(/%7D/gi, '}');
          call('player.load', { item: it, progress_url: abs(o.progress), next_template: next,
            next_url: next.replace(/\{(\w+)\}/g, function (_, n) { return encodeURIComponent(item[n]); }) });
        },
        play: function () { call('player.play'); }, pause: function () { call('player.pause'); }, stop: function () { call('player.stop'); },
        seekBy: function (s) { call('player.seekBy', { sec: s }); }, setRate: function (r) { call('player.rate', { rate: r }); },
        duck: function (f) { call('player.duck', { on: !!f }); },
        getVolume: function () { return call('volume.get').value || 0; },
        setVolume: function (v) { return call('volume.set', { value: Math.max(0.1, Math.min(1, v)) }).value || 0; },
        sleep: function (ms) { call('player.sleep', { ms: ms }); },
        state: function () { return call('player.state'); }
      },
      // 服务器的语音合成不能用时，壳会用平板自带的朗读念 text
      say: function (url) {
        stopSay();
        return new Promise(function (resolve) {
          if (!url) { resolve(); return; }
          var id = ++sayId, m = /[?&]text=([^&]*)/.exec(url), text = '';
          try { text = m ? decodeURIComponent(m[1]) : ''; } catch (e) { /* 忽略 */ }
          says[id] = resolve;
          setTimeout(function () { if (says[id]) { delete says[id]; resolve(); } }, 90000);
          call('say', { id: id, url: abs(url), text: text });
        });
      },
      stopSay: stopSay,
      // 自带朗读有哪些音色。老外壳（1.0.3 及以前）没有这个接口，返回 null
      voices: function () {
        if ((info.methods || []).indexOf('tts.info') < 0) return Promise.resolve(null);
        return new Promise(function (resolve) {
          var t = setTimeout(function () { voicesWait = null; resolve(null); }, 8000);
          voicesWait = function (d) { clearTimeout(t); voicesWait = null; resolve(d); };
          call('tts.info');
        });
      },
      setVoice: function (o) { call('tts.set', o); },
      voiceSettings: (info.methods || []).indexOf('tts.info') < 0 ? null : function () { call('open', { action: 'com.android.settings.TTS_SETTINGS' }); },
      // 自带朗读：不给地址，壳就直接用系统的。结果 true 念完 | false 念不了 | 'stop' 被打断
      sysSay: function (text) {
        stopSay();
        return new Promise(function (resolve) {
          var id = ++sayId;
          says[id] = resolve;
          setTimeout(function () { if (says[id]) { delete says[id]; call('say.stop'); resolve(false); } }, 15000 + text.length * 500);
          call('say', { id: id, url: '', text: text });
        });
      },
      recorder: createRecorder({
        open: function (onFrame) {
          micFrame = onFrame;
          return new Promise(function (ok, no) { micWait = { ok: ok, no: no }; call('mic.open', MICS[micNo]); });
        },
        close: function () { micFrame = null; call('mic.close'); },
        name: function () { return micNo + ':' + MICS[micNo].source; },
        bad: function () { micNo = (micNo + 1) % MICS.length; call('store.set', { key: 'mic', value: String(micNo) }); call('mic.close'); }
      }, 0.0008),
      // 在手机上等人叫名字，声音不出手机。老外壳没有，是 null。playing：自己正在放节目，用能消掉自己声音的通道
      listenName: (info.methods || []).indexOf('wake.test') < 0 ? null : function (words, playing) {
        micFrame = null;
        return new Promise(function (ok, no) {
          nameWait = { ok: ok, no: no };
          var m = playing ? { source: 'communication' } : MICS[micNo], a = { wake: words };
          for (var k in m) a[k] = m[k];
          call('mic.open', a);
        });
      },
      alarms: { refresh: function () { call('alarms.refresh'); }, dismiss: function () { call('alarms.dismiss'); } },
      beep: beep, vibrate: function (ms) { call('vibrate', { ms: ms }); }, keepAwake: function (f) { call('awake', { on: !!f }); },
      store: { get: function (k) { return call('store.get', { key: k }).value; }, set: function (k, v) { call('store.set', { key: k, value: v }); } },
      ready: function () { call('ready'); }, reload: function () { call('reload', { force: true }); }, setup: function () { call('setup'); }
    };
    return sh;
  }

  // ═════════ 普通浏览器 ═════════
  function createWebShell() {
    var main = document.getElementById('aMain');
    var sayEl = document.getElementById('aSay');

    // ───── 节目播放 ─────
    var hls = null, volume = 1, ducked = false, item = null, status = 'idle', rate = 1;

    function applyVolume() { main.volume = ducked ? Math.min(volume, 0.12) : volume; }
    function emitPlayer() {
      emit('player', { status: status, position: main.currentTime || 0,
        duration: isFinite(main.duration) ? main.duration : 0, live: !!(item && item.live) });
    }
    function setStatus(s) { status = s; emitPlayer(); }
    function destroyHls() { if (hls) { try { hls.destroy(); } catch (e) { /* 忽略 */ } hls = null; } }

    var player = {
      load: function (it) {
        destroyHls();
        main.pause();
        item = it;
        setStatus('loading');
        var url = it.url;
        if (url.indexOf('.m3u8') >= 0 && global.Hls && global.Hls.isSupported()) {
          hls = new global.Hls({ liveSyncDurationCount: 3 });
          // 网页里电台流有跨域限制，经后端转发；安卓壳的原生播放器直接播原地址
          hls.loadSource(/^https?:/.test(url) ? '/api/hls?u=' + encodeURIComponent(url) : url);
          hls.attachMedia(main);
          hls.on(global.Hls.Events.ERROR, function (_, d) { if (d && d.fatal && item === it) setStatus('error'); });
        } else {
          main.src = url;
        }
        applyVolume();
        var onMeta = function () {
          main.removeEventListener('loadedmetadata', onMeta);
          if (item !== it) return;
          if (it.start_at > 0 && !it.live) { try { main.currentTime = it.start_at; } catch (e) { /* 忽略 */ } }
          main.playbackRate = it.live ? 1 : rate;
        };
        main.addEventListener('loadedmetadata', onMeta);
        var p = main.play();
        if (p && p.catch) {
          p.catch(function (e) {
            if (item !== it || !e) return;
            if (e.name === 'NotAllowedError') setStatus('paused');      // 浏览器不让自动出声，等用户点一下
            else if (e.name !== 'AbortError') setStatus('error');
          });
        }
      },
      play: function () { if (!item) return; var p = main.play(); if (p && p.catch) p.catch(function () {}); },
      pause: function () { main.pause(); },
      stop: function () {
        destroyHls(); main.pause(); item = null;
        main.removeAttribute('src');
        try { main.load(); } catch (e) { /* 忽略 */ }
        setStatus('idle');
      },
      seekBy: function (sec) {
        if (!item || item.live || !isFinite(main.duration)) return;
        main.currentTime = Math.max(0, Math.min(main.duration - 1, main.currentTime + sec));
        emitPlayer();
      },
      setRate: function (r) { rate = r; if (item && !item.live) main.playbackRate = r; },
      setVolume: function (v) { volume = Math.max(0.1, Math.min(1, v)); applyVolume(); return volume; },
      getVolume: function () { return volume; },
      duck: function (flag) { ducked = !!flag; applyVolume(); }
    };

    main.addEventListener('playing', function () { if (item) setStatus('playing'); });
    main.addEventListener('pause', function () {
      // 切换节目时也会触发 pause，那时已经在加载下一个了（main.paused 为假），不算暂停
      if (item && main.paused && !main.ended && status !== 'error') setStatus('paused');
    });
    main.addEventListener('waiting', function () { if (item && status !== 'error') setStatus('loading'); });
    main.addEventListener('ended', function () { if (item) setStatus('ended'); });
    main.addEventListener('error', function () { if (item && main.getAttribute('src')) setStatus('error'); });
    main.addEventListener('timeupdate', function () { if (item) emitPlayer(); });

    // ───── 确认语播报 ─────
    var sayDone = null;
    function stopSay() {
      if (!sayDone) return;
      var f = sayDone;
      try { sayEl.pause(); } catch (e) { /* 忽略 */ }
      f();
    }
    function say(url) {
      stopSay();
      return new Promise(function (resolve) {
        if (!url) { resolve(); return; }
        var finished = false, timer = null;
        function fin() {
          if (finished) return;
          finished = true;
          clearTimeout(timer);
          sayEl.onended = sayEl.onerror = null;
          if (sayDone === fin) sayDone = null;
          resolve();
        }
        sayDone = fin;
        timer = setTimeout(fin, 60000);            // 合成卡住时不要一直等
        sayEl.onended = fin;
        sayEl.onerror = fin;
        sayEl.src = url;
        sayEl.volume = Math.max(volume, 0.6);
        var p = sayEl.play();
        if (p && p.catch) p.catch(fin);
      });
    }

    // 浏览器自带的朗读
    function ttsSet() { var o = {}; try { o = JSON.parse(store.get('tts') || '{}'); } catch (e) { /* 忽略 */ } return { voice: o.voice || '', rate: o.rate || 0.9, pitch: o.pitch || 1 }; }
    function voices() {
      var o = ttsSet(), vs = global.speechSynthesis ? global.speechSynthesis.getVoices() : [];
      o.engines = []; o.voices = vs.filter(function (v) { return /^zh-CN/i.test(v.lang); }).map(function (v) { return { name: v.name }; });
      return Promise.resolve(o);
    }
    function setVoice(n) { var o = ttsSet(); for (var k in n) o[k] = n[k]; store.set('tts', JSON.stringify(o)); }
    var sysDone = null;
    function sysSay(text) {
      stopSys();
      return new Promise(function (resolve) {
        var syn = global.speechSynthesis, zh = null;
        var vs = syn ? syn.getVoices() : [];
        for (var i = 0; i < vs.length; i++) if (/^(zh|cmn)[-_]?(CN|Hans)?/i.test(vs[i].lang) && !/HK|TW/i.test(vs[i].lang)) { zh = vs[i]; break; }
        var set = ttsSet();
        for (i = 0; i < vs.length; i++) if (vs[i].name === set.voice) zh = vs[i];
        if (!zh) { resolve(false); return; }
        var u = new global.SpeechSynthesisUtterance(text), timer;
        function fin(ok) { if (sysDone !== fin) return; sysDone = null; clearTimeout(timer); resolve(ok); }
        sysDone = fin;
        u.voice = zh; u.lang = zh.lang; u.rate = set.rate; u.pitch = set.pitch; u.volume = Math.max(volume, 0.6);
        u.onend = function () { fin(true); };
        u.onerror = function () { fin(false); };
        timer = setTimeout(function () { fin(false); syn.cancel(); }, 15000 + text.length * 500);
        sysSay.keep = u;                           // 不留着会被回收，收不到念完的通知
        syn.speak(u);
      });
    }
    function stopSys() { if (sysDone) { sysDone('stop'); global.speechSynthesis.cancel(); } }
    if (global.speechSynthesis) global.speechSynthesis.getVoices();

    // ───── 麦克风（浏览器）─────
    var mic = { ctx: null, stream: null, src: null, proc: null, opening: null };
    var recorder = createRecorder({
      open: function (onFrame) {
        if (mic.proc) { if (mic.ctx.state === 'suspended') mic.ctx.resume(); return Promise.resolve(); }
        if (mic.opening) return mic.opening;
        if (!AC || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return Promise.reject(new Error('这个浏览器不支持录音'));
        mic.opening = navigator.mediaDevices.getUserMedia({
          audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
        }).then(function (stream) {
          mic.opening = null;
          mic.stream = stream;
          mic.ctx = new AC();
          mic.src = mic.ctx.createMediaStreamSource(stream);
          mic.proc = mic.ctx.createScriptProcessor(2048, 1, 1);
          mic.proc.onaudioprocess = function (e) { onFrame(new Float32Array(e.inputBuffer.getChannelData(0)), mic.ctx.sampleRate); };
          mic.src.connect(mic.proc);
          mic.proc.connect(mic.ctx.destination);
          if (mic.ctx.state === 'suspended') mic.ctx.resume();
        }, function (e) { mic.opening = null; throw e; });
        return mic.opening;
      },
      close: function () {
        if (!mic.proc) return;
        try { mic.proc.disconnect(); mic.src.disconnect(); } catch (e) { /* 忽略 */ }
        mic.stream.getTracks().forEach(function (t) { t.stop(); });
        try { mic.ctx.close(); } catch (e) { /* 忽略 */ }
        mic.proc = mic.src = mic.stream = mic.ctx = null;
      }
    }, 0.018);

    // ───── 小东西 ─────
    function vibrate(ms) { try { if (navigator.vibrate) navigator.vibrate(ms); } catch (e) { /* 忽略 */ } }

    var wake = null;
    function keepAwake(flag) {
      try {
        if (flag && navigator.wakeLock && !wake) {
          navigator.wakeLock.request('screen').then(function (w) { wake = w; }, function () {});
        } else if (!flag && wake) { wake.release(); wake = null; }
      } catch (e) { /* 忽略 */ }
    }

    var store = {
      get: function (k) { try { return global.localStorage.getItem('radio.' + k); } catch (e) { return null; } },
      set: function (k, v) { try { if (v === null) global.localStorage.removeItem('radio.' + k); else global.localStorage.setItem('radio.' + k, v); } catch (e) { /* 忽略 */ } }
    };

    return {
      kind: 'web', info: {},
      caps: { native: false, background: false, alarms: false, systemVolume: false },
      on: on, player: player, say: say, stopSay: function () { stopSys(); stopSay(); }, sysSay: sysSay, voices: voices, setVoice: setVoice, recorder: recorder,
      beep: beep, vibrate: vibrate, keepAwake: keepAwake, store: store
    };
  }

  // ═════════ 先用自带朗读，念不了才用服务器合成 ═════════
  // 短句直接念；新闻、讲堂只向服务器要稿子，一句一句念，对界面装得和普通节目一样（能暂停、快进、接着听）
  function withSystemVoice(sh) {
    var base = sh.player, baseSay = sh.say, baseStop = sh.stopSay, baseAwake = sh.keepAwake;
    var first = true, fails = 0, told = false;
    var R = null;                                  // 正在念的节目
    var talking = 0, sayNo = 0, ducked = false, alarm = false, awake = false;
    var CPS = 3.7;                                 // 估算每秒念几个字，用来显示时间

    function usable() { return first && fails < 2; }
    function report(ok, ms, n) {
      if (ok && told) return;
      told = ok;
      fetch('/api/ui/voice', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ device: sh.info.device_id || 'web', ok: ok, ms: ms, chars: n }) }).then(null, function () {});
    }
    function speak(text) {
      var t0 = Date.now();
      return sh.sysSay(text).then(function (r) {
        if (r === 'stop') return r;
        var ms = Date.now() - t0;
        if (r && text.length >= 6 && ms < 400) r = false;      // 一眨眼就"念完"了，其实没出声
        fails = r ? 0 : fails + 1;
        report(r, ms, text.length);
        return r;
      });
    }

    // ───── 短句 ─────
    sh.say = function (url) {
      var m = /[?&]text=([^&]*)/.exec(url || ''), text = '', my = talking = ++sayNo;
      try { text = m ? decodeURIComponent(m[1]) : ''; } catch (e) { /* 忽略 */ }
      sync();
      var p = text && usable() ? speak(text).then(function (r) { return r === false && my === talking ? baseSay(url) : null; }) : baseSay(url);
      return p.then(function () { if (my === talking) { talking = 0; sync(); } });
    };
    sh.stopSay = function () { if (talking) { talking = 0; baseStop(); sync(); } };

    // ───── 长稿子 ─────
    function split(script) {
      var out = [], buf = '', parts = script.replace(/\s*\n\s*/g, '\n').match(/[^。！？；\n]+[。！？；\n]*["”』」]?/g) || [];
      parts.forEach(function (s) {
        if (buf && buf.length + s.length > 70) { out.push(buf); buf = ''; }
        buf += s;
      });
      if (buf) out.push(buf);
      return out.map(function (s) { return s.replace(/\n/g, ' ').trim(); }).filter(function (s) { return /[\u4e00-\u9fa5A-Za-z0-9]/.test(s); });
    }
    function pos() {
      if (!R || !R.list) return R ? R.at : 0;
      if (R.i >= R.list.length) return R.total;
      var len = R.list[R.i].length / CPS;
      return R.starts[R.i] + (R.busy ? Math.min(len, (Date.now() - R.t0) / 1000) : 0);
    }
    function status() { return !R.list && R.status !== 'error' ? 'loading' : R.status; }
    function tell() { if (R) emit('player', { status: status(), position: pos(), duration: R.total || 0, live: false }, true); }
    function save(force) {
      if (!sh.caps.native || !R || !R.list || !R.o.progress) return;      // 网页版由界面自己上报
      if (!force && Date.now() - R.saved < 10000) return;
      R.saved = Date.now();
      fetch(R.o.progress, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ item: R.item, position: pos() }) }).then(null, function () {});
    }
    function light() { baseAwake(awake || !!(R && R.status === 'playing')); }      // 念的时候不熄屏，熄了系统可能让它停下
    function hush() { if (R && R.busy) { R.busy = false; R.seq++; if (!talking) baseStop(); } }
    // 该念就念，该停就停：暂停了、在跟人说话、在响提醒时都不念；停下再念从这一句开头念
    function sync() {
      if (!R || !R.list) return;
      var go = R.status === 'playing' && !talking && !ducked && !alarm;
      if (!go) { hush(); return; }
      if (R.busy) return;
      if (R.i >= R.list.length) { R.status = 'ended'; save(true); tell(); light(); return; }
      var me = R, seq = ++R.seq;
      R.busy = true; R.t0 = Date.now();
      speak(R.list[R.i]).then(function (r) {
        if (R !== me || seq !== me.seq) return;
        me.busy = false;
        if (r === true) me.i++;
        else if (r === false && fails >= 2) { toCloud(); return; }
        sync();
      });
    }
    function toCloud() {                           // 自带朗读念不了：改放服务器合成的
      var me = R, it = {}, k;
      for (k in me.item) it[k] = me.item[k];
      it.start_at = pos();
      drop();
      base.load(it, me.o);
      if (me.status !== 'playing') base.pause();
      if (ducked) base.duck(true);
    }
    function drop() { if (R) { hush(); clearInterval(R.timer); R = null; light(); } }
    gate = function (name) { return name === 'player' && !!R; };

    function load(item, o) {
      var left = sh.caps.native && base.state ? (base.state().sleep_at || 0) - Date.now() : 0;
      drop();
      if (!usable() || (item.kind !== 'news' && item.kind !== 'ai') || !/\/audio\?/.test(item.url)) { base.load(item, o); return; }
      var me = R = { item: item, o: o || {}, list: null, starts: [], total: 0, i: 0, at: item.start_at || 0, status: 'playing', busy: false, seq: 0, t0: 0, saved: 0 };
      base.stop();
      if (left > 0) base.sleep(left);              // 停掉上一个节目会把定时关闭也清掉，补回来
      me.timer = setInterval(function () { if (R === me && me.list && me.status === 'playing') { tell(); save(false); } }, 1000);
      light(); tell();
      fetch(item.url.replace('/audio?', '/script?')).then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }).then(function (j) {
        if (R !== me) return;
        var list = split(j.script || '');
        if (!list.length) throw new Error('空稿子');
        list.forEach(function (s) { me.starts.push(me.total); me.total += s.length / CPS; });
        me.list = list;
        jump(me.at < me.total - 5 ? me.at : 0);
      }).then(null, function (e) { console.error(e); if (R === me) { me.status = 'error'; tell(); light(); } });
    }
    function jump(sec) {
      hush();
      var i = 0;
      while (i < R.list.length - 1 && R.starts[i + 1] <= sec + 0.01) i++;
      R.i = i;
      sync(); tell();
    }

    var p = {}, k;
    for (k in base) p[k] = base[k];
    p.load = load;
    p.play = function () { if (!R) { base.play(); return; } if (R.status === 'error') { load(R.item, R.o); return; } R.status = 'playing'; light(); sync(); tell(); };
    p.pause = function () { if (!R) { base.pause(); return; } if (R.status !== 'playing') return; save(true); R.status = 'paused'; sync(); light(); tell(); };
    p.stop = function () { if (R) { save(true); drop(); } base.stop(); };
    p.seekBy = function (s) {
      if (!R) { base.seekBy(s); return; }
      if (!R.list) return;
      var i = R.i, to = Math.max(0, pos() + s);
      if (R.status === 'ended') return;
      jump(to);
      if (s > 0 && R.i === i && i < R.list.length - 1) jump(R.starts[i + 1]);      // 一句很长时，快进至少跳到下一句
    };
    p.duck = function (f) { ducked = !!f; base.duck(f); sync(); };
    p.reading = function () { return !!R; };
    if (base.state) p.state = function () {
      return R ? { status: status(), position: pos(), duration: R.total, live: false, item: R.item, sleep_at: base.state().sleep_at } : base.state();
    };
    sh.player = p;
    sh.keepAwake = function (f) { awake = !!f; light(); };
    sh.preferSystemVoice = function (f) { first = !!f; };
    sh.systemVoice = function () { return !first ? 'off' : fails >= 2 ? 'bad' : told ? 'ok' : 'unknown'; };
    sh.tryVoice = function (text) {
      var my = talking = ++sayNo;
      fails = 0; told = false; sync(); baseStop();
      return speak(text).then(function (r) { if (r === false) fails = 2; if (my === talking) { talking = 0; sync(); } return r; });
    };
    on('sleep', function () { p.pause(); });
    on('alarm', function (d) { alarm = !d.end; sync(); });
    sh.setVoiceSpeed = function (r) { CPS = 3.7 * r / 0.9; };      // 实测 0.9 倍速每秒约 3.7 个字
    return sh;
  }

  global.RadioShell = withSystemVoice(global.RadioBridge ? createNativeShell(global.RadioBridge) : createWebShell());
})(window);
