/* 두 모드(간편 · 심화 워크벤치)와 녹음기·평가 화면이 함께 쓰는 UI 상태.
   localStorage["korean-tts-kit-ui-v1"] 한 곳에 남긴다. 계약: studio/schema/ui-state.schema.json
   - 우선순위: URL 질의(?tab=, ?set=, ?model=) > 저장값 > 기본값
   - 예전 키 korean-tts-kit-recorder-v1-<kind> 도 계속 읽어 이전에 보던 문장을 잃지 않는다.
   - 토큰은 여기 넣지 않는다(studio/session.js 의 korean-tts-kit-token). */
'use strict';
var uiState = (function () {
  var KEY = 'korean-tts-kit-ui-v1';
  var OLD_KEY = 'korean-tts-kit-recorder-v1-';
  var KINDS = ['ref', 'eval', 'train'];
  var TABS = ['engine', 'dataset', 'training', 'eval'];

  function defaults() {
    return {
      version: 1,
      mode: 'quick',
      tab: 'engine',
      sentence: {
        ref: { prompt_id: '', filter: false },
        eval: { prompt_id: '', filter: false },
        train: { prompt_id: '', filter: false }
      },
      model: '',
      baseline: '',
      engine: { id: '', style: '', options: {} },
      eval: { model: '', baseline: '', filter: 'all' }
    };
  }

  function isObject(value) { return !!value && typeof value === 'object' && !Array.isArray(value); }
  function text(value) { return typeof value === 'string' ? value : ''; }
  function bool(value) { return value === true; }

  function readOld(kind) {
    try {
      var raw = JSON.parse(localStorage.getItem(OLD_KEY + kind) || 'null');
      return isObject(raw) ? raw : null;
    } catch (error) { return null; }
  }

  function normalize(raw) {
    var state = defaults();
    if (!isObject(raw)) raw = {};
    if (raw.mode === 'quick' || raw.mode === 'workbench') state.mode = raw.mode;
    if (TABS.indexOf(raw.tab) >= 0) state.tab = raw.tab;
    state.model = text(raw.model);
    state.baseline = text(raw.baseline);
    if (isObject(raw.sentence)) {
      KINDS.forEach(function (kind) {
        var item = raw.sentence[kind];
        if (!isObject(item)) return;
        state.sentence[kind].prompt_id = text(item.prompt_id);
        state.sentence[kind].filter = bool(item.filter);
      });
    }
    if (isObject(raw.engine)) {
      state.engine.id = text(raw.engine.id);
      state.engine.style = text(raw.engine.style);
      if (isObject(raw.engine.options)) state.engine.options = raw.engine.options;
    }
    if (isObject(raw.eval)) {
      state.eval.model = text(raw.eval.model);
      state.eval.baseline = text(raw.eval.baseline);
      state.eval.filter = text(raw.eval.filter) || 'all';
    }
    return state;
  }

  function readSaved() {
    try { return JSON.parse(localStorage.getItem(KEY) || 'null'); } catch (error) { return null; }
  }

  function write(state) {
    try { localStorage.setItem(KEY, JSON.stringify(state)); } catch (error) { /* 저장소를 못 쓰면 이 화면에서만 기억한다 */ }
    return state;
  }

  function load() {
    var state = normalize(readSaved());
    // 예전 키 호환: 새 상태에 문장이 비어 있을 때만 옛 키에서 옮겨 읽는다
    KINDS.forEach(function (kind) {
      var old = readOld(kind);
      if (!old) return;
      if (!state.sentence[kind].prompt_id && typeof old.prompt_id === 'string') state.sentence[kind].prompt_id = old.prompt_id;
      if (!state.sentence[kind].filter && old.filter === true) state.sentence[kind].filter = true;
    });
    return state;
  }

  function get() { return load(); }

  function patch(changes) {
    var state = load();
    if (!isObject(changes)) return write(state);
    if (changes.mode === 'quick' || changes.mode === 'workbench') state.mode = changes.mode;
    if (TABS.indexOf(changes.tab) >= 0) state.tab = changes.tab;
    if (typeof changes.model === 'string') state.model = changes.model;
    if (typeof changes.baseline === 'string') state.baseline = changes.baseline;
    if (isObject(changes.sentence)) {
      KINDS.forEach(function (kind) {
        var item = changes.sentence[kind];
        if (!isObject(item)) return;
        if (typeof item.prompt_id === 'string') state.sentence[kind].prompt_id = item.prompt_id;
        if (typeof item.filter === 'boolean') state.sentence[kind].filter = item.filter;
      });
    }
    if (isObject(changes.engine)) {
      if (typeof changes.engine.id === 'string') state.engine.id = changes.engine.id;
      if (typeof changes.engine.style === 'string') state.engine.style = changes.engine.style;
      if (isObject(changes.engine.options)) state.engine.options = changes.engine.options;
    }
    if (isObject(changes.eval)) {
      if (typeof changes.eval.model === 'string') state.eval.model = changes.eval.model;
      if (typeof changes.eval.baseline === 'string') state.eval.baseline = changes.eval.baseline;
      if (typeof changes.eval.filter === 'string') state.eval.filter = changes.eval.filter;
    }
    return write(state);
  }

  function sentence(kind) {
    if (KINDS.indexOf(kind) < 0) return { prompt_id: '', filter: false };
    return load().sentence[kind];
  }

  function rememberSentence(kind, promptId, filter) {
    if (KINDS.indexOf(kind) < 0) return null;
    var change = { sentence: {} };
    change.sentence[kind] = { prompt_id: text(promptId), filter: !!filter };
    var state = patch(change);
    // 롤백 안전: 옛 키도 함께 기록한다(connect-recorder.js 가 읽던 자리)
    try {
      localStorage.setItem(OLD_KEY + kind, JSON.stringify({ prompt_id: text(promptId), filter: !!filter }));
    } catch (error) { /* ignore */ }
    return state;
  }

  function query(name) {
    try { return new URLSearchParams(location.search).get(name); } catch (error) { return null; }
  }

  // URL 질의 > 저장값 > 기본값
  function tab() {
    var asked = query('tab');
    if (TABS.indexOf(asked) >= 0) return asked;
    return load().tab;
  }

  function kind(fallback) {
    var asked = query('set');
    if (asked === 'ref' || asked === 'eval' || asked === 'train') return asked;
    return fallback || 'train';
  }

  function model() {
    var asked = query('model');
    return asked || load().model;
  }

  return {
    KEY: KEY,
    OLD_KEY: OLD_KEY,
    KINDS: KINDS,
    TABS: TABS,
    defaults: defaults,
    load: load,
    get: get,
    patch: patch,
    sentence: sentence,
    rememberSentence: rememberSentence,
    query: query,
    tab: tab,
    kind: kind,
    model: model
  };
})();
