/* 측면 재녹음 패널(dataset 탭) — 페이지를 떠나지 않고 그 자리에서 다시 녹음한다.

   - workbench.js 가 take 이력의 "재녹음" 버튼에서 datasetRecorder.open({...}) 를 부른다.
   - 녹음 시작/정지 → Mono 16-bit WAV 인코딩 → POST /api/dataset/quality-check 로 11항목 품질 게이트 즉시 판정
     → 불량이 없으면 POST /api/recordings/<kind>/<id> 로 저장 → 옵션 onSaved() 가 take 이력을 다시 그린다.
   - "다음 실패 문장" 은 workbench.js 의 getNext() 가 돌려주는 다음 실패 take 로 넘어간다.
   - 품질 배지·툴팁은 workbench.js 의 qualityTips 를 그대로 쓴다.
   - 기존 전용 녹음기(/recorder/?set=eval 등)는 건드리지 않는다. */
'use strict';
var datasetRecorder = (function () {
  const SAMPLE_RATE_TARGET = 48000;
  const $ = function (id) { return document.getElementById(id); };

  const WORKLET_SOURCE = [
    'class PcmCaptureProcessor extends AudioWorkletProcessor {',
    '  process(inputs) {',
    '    const input = inputs[0];',
    '    if (input && input[0] && input[0].length) {',
    '      const src = input[0];',
    '      const copy = new Float32Array(src.length);',
    '      copy.set(src);',
    '      this.port.postMessage(copy, [copy.buffer]);',
    '    }',
    '    return true;',
    '  }',
    '}',
    "registerProcessor('pcm-capture-processor', PcmCaptureProcessor);"
  ].join('\n');

  let options = null;
  let entry = null;
  let recording = false;
  let saving = false;
  let capture = null;
  let timer = null;
  let startedAt = 0;
  let lastWav = null;
  let gateReport = null;
  let audioUrl = null;

  function make(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        const value = attrs[key];
        if (value === undefined || value === null || value === false) return;
        if (key === 'text') node.textContent = value;
        else if (key === 'className') node.className = value;
        else if (key === 'dataset') Object.assign(node.dataset, value);
        else node.setAttribute(key, String(value));
      });
    }
    if (children !== undefined && children !== null) {
      (Array.isArray(children) ? children : [children]).forEach(function (child) {
        if (child === undefined || child === null) return;
        node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
      });
    }
    return node;
  }

  function msg(error) { return error && error.message ? error.message : String(error); }

  function setStatus(text, failed) {
    const el = $('drawerStatus');
    if (!el) return;
    el.textContent = text;
    el.className = 'hint' + (failed ? ' bad' : failed === false ? ' good' : '');
  }

  // --- 품질 안내(workbench.js 의 qualityTips 를 그대로 쓴다) ---

  function guideOf(id) {
    if (window.qualityTips && typeof qualityTips.guideOf === 'function') return qualityTips.guideOf(id);
    return null;
  }

  function guideName(id, fallback) {
    if (window.qualityTips && typeof qualityTips.nameOf === 'function') return qualityTips.nameOf(id, fallback);
    return fallback || id;
  }

  function guideFix(id) {
    const guide = guideOf(id);
    return guide && guide.fix ? guide.fix : '';
  }

  function guideBadge(check) {
    if (window.qualityTips && typeof qualityTips.badge === 'function') return qualityTips.badge(check);
    return make('span', { className: 'q-badge ' + (check.status === 'warn' ? 'warn' : 'fail'), text: guideName(check.id, check.label) });
  }

  function problemChecks(quality) {
    const checks = quality && Array.isArray(quality.checks) ? quality.checks : [];
    const bad = checks.filter(function (check) { return check.status !== 'pass'; });
    if (bad.length) return bad;
    const reasons = quality && Array.isArray(quality.reasons)
      ? quality.reasons.filter(function (reason) { return reason.status !== 'pass'; }) : [];
    if (reasons.length) return reasons;
    if (quality && quality.verdict && quality.verdict !== 'pass') {
      return [{ id: 'file', label: '확인 불가', status: 'fail', detail: '품질 결과를 읽지 못했어요.' }];
    }
    return [];
  }

  // --- 마이크 캡처 (녹음기 페이지와 같은 방식: AudioWorklet, 안 되면 ScriptProcessorNode) ---

  async function ensureMic() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      const err = new Error('이 브라우저는 마이크 녹음(getUserMedia)을 지원하지 않아요.');
      err.name = 'NotSupportedError';
      throw err;
    }
    return navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: { ideal: 1 },
        echoCancellation: false,
        noiseSuppression: false,
        autoGainControl: false,
        sampleRate: { ideal: SAMPLE_RATE_TARGET }
      },
      video: false
    });
  }

  function describeMicError(err) {
    const name = err && err.name ? err.name : '';
    if (name === 'NotAllowedError' || name === 'SecurityError') {
      return '마이크 권한이 거부됐어요. 주소창의 마이크 권한을 허용한 뒤 다시 시도해 주세요.';
    }
    if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
      return '마이크를 찾지 못했어요. 마이크 연결을 확인해 주세요.';
    }
    if (name === 'NotReadableError') {
      return '다른 프로그램이 마이크를 쓰고 있어요. 통화·녹음 앱을 닫고 다시 시도해 주세요.';
    }
    if (name === 'NotSupportedError') return err.message;
    return '마이크를 시작하지 못했어요: ' + msg(err);
  }

  function micNote(stream) {
    let settings = {};
    try {
      const track = stream && stream.getAudioTracks ? stream.getAudioTracks()[0] : null;
      if (track && typeof track.getSettings === 'function') settings = track.getSettings() || {};
    } catch (error) { settings = {}; }
    const names = { echoCancellation: '에코 제거', noiseSuppression: '노이즈 억제', autoGainControl: '자동 게인' };
    const on = ['echoCancellation', 'noiseSuppression', 'autoGainControl'].filter(function (key) { return settings[key] === true; });
    const bits = [];
    if (on.length) {
      bits.push('브라우저 마이크 보정이 켜져 있어요: ' + on.map(function (key) { return names[key]; }).join(' · ') +
        '. 소리가 왜곡될 수 있으니 브라우저·OS 마이크 설정에서 꺼 주세요.');
    }
    if (settings.sampleRate && Number(settings.sampleRate) !== SAMPLE_RATE_TARGET) {
      bits.push('마이크 샘플레이트는 ' + settings.sampleRate + 'Hz예요. 48kHz를 권장해요.');
    }
    return bits.join(' ');
  }

  async function startCapture(onLevel) {
    const stream = await ensureMic();
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) {
      stream.getTracks().forEach(function (track) { track.stop(); });
      const err = new Error('이 브라우저는 Web Audio API를 지원하지 않아요.');
      err.name = 'NotSupportedError';
      throw err;
    }
    let ctx;
    try { ctx = new AudioCtx({ sampleRate: SAMPLE_RATE_TARGET }); } catch (error) { ctx = new AudioCtx(); }
    if (ctx.state === 'suspended') {
      try { await ctx.resume(); } catch (error) { /* 사용자 클릭 안에서 재개된다 */ }
    }
    const source = ctx.createMediaStreamSource(stream);
    const chunks = [];

    function pushChunk(floatData) {
      const copy = new Float32Array(floatData.length);
      copy.set(floatData);
      chunks.push(copy);
      if (typeof onLevel === 'function' && copy.length) {
        let sum = 0;
        for (let i = 0; i < copy.length; i += 1) sum += copy[i] * copy[i];
        onLevel(Math.sqrt(sum / copy.length));
      }
    }

    let node = null;
    let usedWorklet = false;
    if (ctx.audioWorklet && typeof AudioWorkletNode !== 'undefined') {
      let moduleLoaded = false;
      try {
        const blobUrl = URL.createObjectURL(new Blob([WORKLET_SOURCE], { type: 'application/javascript' }));
        try { await ctx.audioWorklet.addModule(blobUrl); } finally { URL.revokeObjectURL(blobUrl); }
        moduleLoaded = true;
      } catch (blobError) {
        try {
          const dataUrl = 'data:application/javascript;charset=utf-8,' + encodeURIComponent(WORKLET_SOURCE);
          await ctx.audioWorklet.addModule(dataUrl);
          moduleLoaded = true;
        } catch (dataError) { moduleLoaded = false; }
      }
      if (moduleLoaded) {
        try {
          node = new AudioWorkletNode(ctx, 'pcm-capture-processor', {
            numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1, channelCountMode: 'explicit'
          });
          node.port.onmessage = function (event) { pushChunk(event.data); };
          source.connect(node);
          const mute = ctx.createGain();
          mute.gain.value = 0;
          node.connect(mute);
          mute.connect(ctx.destination);
          usedWorklet = true;
        } catch (error) {
          try { if (node) node.disconnect(); } catch (ignored) { /* ignore */ }
          node = null;
        }
      }
    }
    if (!usedWorklet) {
      node = ctx.createScriptProcessor(4096, 1, 1);
      node.onaudioprocess = function (event) { pushChunk(event.inputBuffer.getChannelData(0)); };
      source.connect(node);
      const mute = ctx.createGain();
      mute.gain.value = 0;
      node.connect(mute);
      mute.connect(ctx.destination);
    }

    const active = {
      ctx: ctx,
      stream: stream,
      source: source,
      node: node,
      chunks: chunks,
      sampleRate: ctx.sampleRate,
      stopped: false,
      collect: function () {
        let total = 0;
        chunks.forEach(function (chunk) { total += chunk.length; });
        const out = new Float32Array(total);
        let offset = 0;
        chunks.forEach(function (chunk) { out.set(chunk, offset); offset += chunk.length; });
        return { samples: out, sampleRate: active.sampleRate };
      },
      stop: async function () {
        if (active.stopped) return active.collect();
        active.stopped = true;
        try { source.disconnect(); } catch (error) { /* ignore */ }
        try { node.disconnect(); } catch (error) { /* ignore */ }
        if (node && node.port) node.port.onmessage = null;
        if (node && 'onaudioprocess' in node) node.onaudioprocess = null;
        stream.getTracks().forEach(function (track) { track.stop(); });
        try { await ctx.close(); } catch (error) { /* ignore */ }
        return active.collect();
      }
    };
    return active;
  }

  /** [-1, 1] float 샘플을 Mono 16-bit PCM WAV(Uint8Array)로 직접 인코딩한다. */
  function encodeMono16Wav(samples, sampleRate) {
    const sr = Math.round(Number(sampleRate));
    if (!Number.isFinite(sr) || sr <= 0) throw new Error('샘플레이트가 올바르지 않아요.');
    const n = samples.length;
    const dataSize = n * 2;
    const buffer = new ArrayBuffer(44 + dataSize);
    const view = new DataView(buffer);
    const bytes = new Uint8Array(buffer);
    function writeAscii(offset, str) {
      for (let i = 0; i < str.length; i += 1) bytes[offset + i] = str.charCodeAt(i);
    }
    writeAscii(0, 'RIFF');
    view.setUint32(4, 36 + dataSize, true);
    writeAscii(8, 'WAVE');
    writeAscii(12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, sr, true);
    view.setUint32(28, sr * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeAscii(36, 'data');
    view.setUint32(40, dataSize, true);
    let offset = 44;
    for (let i = 0; i < n; i += 1) {
      let s = Number(samples[i]);
      if (!Number.isFinite(s)) s = 0;
      if (s > 1) s = 1;
      else if (s < -1) s = -1;
      const v = s < 0 ? Math.round(s * 32768) : Math.round(s * 32767);
      view.setInt16(offset, Math.max(-32768, Math.min(32767, v)), true);
      offset += 2;
    }
    return bytes;
  }

  // --- 패널 그리기 ---

  function normalizeEntry(input) {
    const item = input.item || null;
    const quality = input.quality || (item && item.quality) || null;
    return {
      kind: input.kind || 'train',
      promptId: input.promptId || input.id || '',
      take: input.take !== undefined ? input.take : (item ? item.take : null),
      text: input.text || '',
      quality: quality
    };
  }

  function updateMeter(level) {
    const fill = $('drawerMeterFill');
    if (!fill) return;
    const pct = Math.max(0, Math.min(100, Math.round(Math.sqrt(Math.max(0, level)) * 140)));
    fill.style.width = pct + '%';
  }

  function resetTake() {
    lastWav = null;
    gateReport = null;
    const gate = $('drawerGate');
    if (gate) { gate.hidden = true; gate.replaceChildren(); }
    const fill = $('drawerMeterFill');
    if (fill) fill.style.width = '0%';
    if ($('drawerTimer')) $('drawerTimer').textContent = '0.0초 · 권장 3–10초';
    if ($('drawerMicNote')) $('drawerMicNote').textContent = '';
    if ($('drawerSaveBtn')) { $('drawerSaveBtn').disabled = true; $('drawerSaveBtn').textContent = '저장하고 반영'; }
    if ($('drawerDiscardBtn')) $('drawerDiscardBtn').disabled = true;
    const record = $('drawerRecordBtn');
    if (record) { record.disabled = false; record.textContent = '● 녹음 시작'; record.className = 'primary'; }
    const audio = $('drawerAudio');
    if (audio) { audio.pause(); audio.hidden = true; }
  }

  function renderPrevQuality() {
    const box = $('drawerPrevQuality');
    const cause = $('drawerPrevCause');
    if (!box || !cause) return;
    box.replaceChildren();
    cause.replaceChildren();
    const bad = problemChecks(entry.quality);
    if (!bad.length) {
      cause.textContent = entry.quality && entry.quality.verdict === 'pass'
        ? '직전 take는 11항목을 모두 통과했어요. 더 좋게 다시 녹음해 볼 수 있어요.'
        : '직전 take의 품질 정보를 읽지 못했어요.';
      return;
    }
    bad.forEach(function (check) { box.appendChild(guideBadge(check)); });
    const first = bad[0];
    cause.appendChild(make('strong', { text: guideName(first.id, first.label) }));
    cause.appendChild(document.createTextNode(' — ' + (first.detail || '기준을 벗어났어요.')));
    const fix = guideFix(first.id);
    if (fix) {
      cause.appendChild(make('br'));
      cause.appendChild(document.createTextNode('고치기: ' + fix));
    }
    if (bad.length > 1) {
      cause.appendChild(make('br'));
      cause.appendChild(make('span', { className: 'muted', text: '통과하지 못한 항목 ' + bad.length + '개 — 배지에 마우스를 올리면 항목마다 설명이 보여요.' }));
    }
  }

  function show(input) {
    if (recording || saving) return;
    entry = normalizeEntry(input || {});
    resetTake();
    const drawer = $('rerecordDrawer');
    if (!drawer) return;
    drawer.hidden = false;
    if (document.body && document.body.classList) document.body.classList.add('drawer-open');
    if ($('drawerTitle')) {
      $('drawerTitle').textContent = '문장 ' + entry.promptId +
        (entry.take !== null && entry.take !== undefined ? ' · take #' + entry.take : '');
    }
    if ($('drawerPromptText')) $('drawerPromptText').textContent = entry.text || '문장을 불러오지 못했어요.';
    renderPrevQuality();
    if ($('drawerPlayBtn')) $('drawerPlayBtn').disabled = entry.take === null || entry.take === undefined;
    setStatus('녹음 시작을 누르고 문장을 읽어 주세요.');
    updateNextButton();
    if ($('drawerRecordBtn') && typeof $('drawerRecordBtn').focus === 'function') $('drawerRecordBtn').focus();
  }

  function close() {
    if (recording && capture) {
      const active = capture;
      capture = null;
      recording = false;
      active.stop().catch(function () {});
    }
    if (timer) { clearInterval(timer); timer = null; }
    const audio = $('drawerAudio');
    if (audio) { audio.pause(); audio.hidden = true; }
    const drawer = $('rerecordDrawer');
    if (drawer) drawer.hidden = true;
    if (document.body && document.body.classList) document.body.classList.remove('drawer-open');
    if (options && typeof options.onClose === 'function') {
      try { options.onClose(); } catch (error) { /* 닫기 콜백 오류는 무시한다 */ }
    }
  }

  // --- 녹음 → 품질 게이트 즉시 판정 → 저장 ---

  async function toggleRecord() {
    if (saving) return;
    if (recording) { await stopRecording(); return; }
    await startRecording();
  }

  async function startRecording() {
    if (!entry) return;
    resetTake();
    setStatus('마이크를 준비하는 중…');
    $('drawerRecordBtn').disabled = true;
    try {
      capture = await startCapture(updateMeter);
      recording = true;
      startedAt = performance.now();
      $('drawerMicNote').textContent = micNote(capture.stream);
      $('drawerRecordBtn').disabled = false;
      $('drawerRecordBtn').textContent = '■ 정지';
      $('drawerRecordBtn').className = 'recording';
      setStatus('녹음 중… 문장을 다 읽으면 정지를 눌러 주세요.');
      timer = setInterval(function () {
        const seconds = (performance.now() - startedAt) / 1000;
        $('drawerTimer').textContent = seconds.toFixed(1) + '초 · 권장 3–10초';
      }, 100);
    } catch (error) {
      capture = null;
      recording = false;
      $('drawerRecordBtn').disabled = false;
      setStatus(describeMicError(error), true);
    }
  }

  async function stopRecording() {
    if (!capture) return;
    recording = false;
    if (timer) { clearInterval(timer); timer = null; }
    const active = capture;
    capture = null;
    $('drawerRecordBtn').disabled = true;
    $('drawerRecordBtn').className = '';
    $('drawerMeterFill').style.width = '0%';
    setStatus('녹음을 마치고 품질 게이트 11항목을 확인하는 중…');
    try {
      const result = await active.stop();
      const samples = result.samples || [];
      const seconds = result.sampleRate > 0 ? samples.length / result.sampleRate : 0;
      $('drawerTimer').textContent = seconds.toFixed(1) + '초';
      if (!samples.length) throw new Error('녹음된 소리가 없어요. 다시 시도해 주세요.');
      const wavBytes = encodeMono16Wav(samples, result.sampleRate);
      lastWav = new Blob([wavBytes], { type: 'audio/wav' });
      const report = await studio.json('/api/dataset/quality-check?kind=' + encodeURIComponent(entry.kind), {
        method: 'POST',
        headers: { 'Content-Type': 'audio/wav' },
        body: lastWav
      });
      gateReport = report;
      renderGate(report);
      const savable = !!(report && report.savable);
      $('drawerSaveBtn').disabled = !savable;
      $('drawerDiscardBtn').disabled = false;
      $('drawerRecordBtn').disabled = false;
      $('drawerRecordBtn').textContent = '● 다시 녹음';
      if (savable) {
        const verdict = report.quality && report.quality.verdict;
        setStatus(verdict === 'warn'
          ? '주의 항목이 있지만 저장할 수 있어요. “저장하고 반영”을 누르세요. 배지에 마우스를 올리면 이유가 보여요.'
          : '11항목 품질 게이트를 통과했어요. “저장하고 반영”을 누르세요.');
      } else {
        setStatus('불량 항목이 있어 저장할 수 없어요. 아래 안내를 보고 다시 녹음해 주세요.', true);
      }
    } catch (error) {
      $('drawerRecordBtn').disabled = false;
      $('drawerRecordBtn').textContent = '● 다시 녹음';
      setStatus('녹음을 마무리하지 못했어요: ' + msg(error), true);
    }
  }

  function renderGate(report) {
    const box = $('drawerGate');
    if (!box) return;
    const quality = (report && report.quality) || report || {};
    const checks = Array.isArray(quality.checks) ? quality.checks : [];
    const bad = checks.filter(function (check) { return check.status !== 'pass'; });
    const failCount = bad.filter(function (check) { return check.status === 'fail'; }).length;
    const warnCount = bad.filter(function (check) { return check.status === 'warn'; }).length;
    const passed = checks.filter(function (check) { return check.status === 'pass'; }).length;
    const tone = failCount ? 'bad' : warnCount ? 'warn' : checks.length ? 'ok' : 'neutral';
    const label = failCount ? '불량 ' + failCount + '항목' : warnCount ? '주의 ' + warnCount + '항목' : checks.length ? '11항목 통과' : '판정 불가';
    box.hidden = false;
    box.replaceChildren();
    box.appendChild(make('div', { className: 'gate-head' }, [
      make('span', { className: 'pill ' + tone, text: label }),
      make('span', { className: 'gate-summary', text: '11항목 기준 · 통과 ' + passed + ' · 주의 ' + warnCount + ' · 불량 ' + failCount })
    ]));
    const items = make('div', { className: 'gate-items' });
    bad.forEach(function (check) { items.appendChild(guideBadge(check)); });
    if (!bad.length && passed) items.appendChild(make('span', { className: 'q-pass-summary', text: '✓ 11항목 모두 기준 안에 있어요' }));
    box.appendChild(items);
    if (bad.length) {
      const dl = make('dl', { className: 'drawer-measures' });
      bad.forEach(function (check) {
        dl.appendChild(make('dt', { text: guideName(check.id, check.label) }));
        dl.appendChild(make('dd', { text: check.detail || '' }));
      });
      box.appendChild(dl);
      const ul = make('ul', { className: 'drawer-fixes' });
      bad.forEach(function (check) {
        const fix = guideFix(check.id);
        if (fix) ul.appendChild(make('li', { text: guideName(check.id, check.label) + ': ' + fix }));
      });
      if (ul.children.length) box.appendChild(ul);
    }
  }

  async function save() {
    if (saving || recording || !lastWav || !entry) return;
    saving = true;
    $('drawerSaveBtn').disabled = true;
    $('drawerRecordBtn').disabled = true;
    $('drawerDiscardBtn').disabled = true;
    setStatus('저장하는 중…');
    try {
      await studio.json('/api/recordings/' + encodeURIComponent(entry.kind) + '/' + encodeURIComponent(entry.promptId), {
        method: 'POST',
        headers: { 'Content-Type': 'audio/wav', 'X-Prompt-Text': encodeURIComponent(entry.text || '') },
        body: lastWav
      });
      saving = false;
      lastWav = null;
      $('drawerRecordBtn').disabled = false;
      $('drawerRecordBtn').textContent = '● 다시 녹음';
      $('drawerSaveBtn').disabled = true;
      $('drawerDiscardBtn').disabled = true;
      if (options && typeof options.onSaved === 'function') {
        try { await options.onSaved(); } catch (error) { /* 목록 갱신 실패는 상태 줄에만 남긴다 */ }
      }
      setStatus('저장했어요. take 이력에 반영했어요. “다음 실패 문장”으로 이어서 할 수 있어요.');
      updateNextButton();
    } catch (error) {
      saving = false;
      $('drawerSaveBtn').disabled = false;
      $('drawerRecordBtn').disabled = false;
      $('drawerDiscardBtn').disabled = false;
      setStatus('저장하지 못했어요: ' + msg(error), true);
    }
  }

  // --- 직전 take 듣기 · 다음 실패 문장 ---

  async function playPrevious() {
    if (!entry || entry.take === null || entry.take === undefined) return;
    try {
      const response = await studio.call('/api/takes/' + encodeURIComponent(entry.kind) + '/' +
        encodeURIComponent(entry.promptId) + '/' + entry.take + '.wav');
      const blob = await response.blob();
      const audio = $('drawerAudio');
      if (!audio) return;
      if (audioUrl) URL.revokeObjectURL(audioUrl);
      audioUrl = URL.createObjectURL(blob);
      audio.src = audioUrl;
      audio.hidden = false;
      audio.play().catch(function () {});
    } catch (error) {
      setStatus('직전 take 소리를 불러오지 못했어요: ' + msg(error), true);
    }
  }

  function nextEntry() {
    if (!options || typeof options.getNext !== 'function' || !entry) return null;
    try { return options.getNext({ kind: entry.kind, promptId: entry.promptId, take: entry.take }); } catch (error) { return null; }
  }

  function updateNextButton() {
    const button = $('drawerNextBtn');
    if (!button) return;
    const next = nextEntry();
    button.disabled = !next;
    button.title = next ? next.text : '이어서 손볼 실패 문장이 없어요.';
  }

  function goNext() {
    const next = nextEntry();
    if (!next) { setStatus('이어서 손볼 실패 문장이 없어요.'); updateNextButton(); return; }
    if (recording || saving) return;
    show(next);
  }

  function wire() {
    const bind = function (id, type, handler) {
      const el = $(id);
      if (el) el.addEventListener(type, handler);
    };
    bind('drawerCloseBtn', 'click', close);
    bind('drawerRecordBtn', 'click', toggleRecord);
    bind('drawerSaveBtn', 'click', save);
    bind('drawerDiscardBtn', 'click', function () {
      resetTake();
      setStatus('방금 녹음을 버렸어요. 다시 녹음할 수 있어요.');
    });
    bind('drawerPlayBtn', 'click', playPrevious);
    bind('drawerNextBtn', 'click', goNext);
    document.addEventListener('keydown', function (event) {
      const drawer = $('rerecordDrawer');
      if (event.key === 'Escape' && drawer && !drawer.hidden) close();
    });
  }

  wire();

  return {
    open: function (opts) { options = opts || {}; show(opts || {}); },
    close: close,
    isOpen: function () { const drawer = $('rerecordDrawer'); return !!drawer && !drawer.hidden; }
  };
})();
