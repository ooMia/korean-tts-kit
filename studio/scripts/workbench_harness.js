/* 심화 워크벤치의 ③ 체크포인트·④ GPU 프로브 화면을 브라우저 없이 확인한다. test_studio.py 가 Node.js 로 실행한다.
   workbench.html 의 id 로 만든 아주 작은 가짜 DOM 위에서 실제 스크립트를 그대로 돌린다. 배치·색·접근성은 확인하지 못한다. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STUDIO = process.argv[2];
const html = fs.readFileSync(path.join(STUDIO, 'workbench.html'), 'utf8');

class Node_ {
  constructor(tag) {
    this.tag = tag; this.children = []; this.attributes = {}; this.dataset = {}; this.listeners = {};
    this.className = ''; this.value = ''; this.hidden = false; this.disabled = false; this.own = '';
  }
  get textContent() { return this.own + this.children.map(function (c) { return c.textContent; }).join(''); }
  set textContent(value) { this.children = []; this.own = String(value); }
  get id() { return this.attributes.id || ''; }
  get href() { return this.attributes.href; }
  set href(value) { this.attributes.href = value; }
  get title() { return this.attributes.title || ''; }
  set title(value) { this.attributes.title = value; }
  setAttribute(key, value) { this.attributes[key] = value; }
  getAttribute(key) { return key in this.attributes ? this.attributes[key] : null; }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren(...children) { this.children = children; this.own = ''; }
  addEventListener(type, listener) { (this.listeners[type] = this.listeners[type] || []).push(listener); }
  focus() {}
  all() { return this.children.flatMap(function (c) { return [c].concat(c.all()); }); }
  querySelectorAll(tag) { return this.all().filter(function (c) { return c.tag === tag; }); }
  click() {
    const event = { defaultPrevented: false, preventDefault: function () { this.defaultPrevented = true; }, target: this };
    if (!this.disabled) (this.listeners.click || []).forEach(function (listener) { listener(event); });
    return event;
  }
}

function browser(search, respond) {
  const fixed = {};
  const bodies = {};
  for (const found of html.matchAll(/<(\w+)[^>]*\sid="([\w-]+)"[^>]*>/g)) {
    fixed[found[2]] = new Node_(found[1]);
    fixed[found[2]].attributes.id = found[2];
    const tab = /data-tab="(\w+)"/.exec(found[0]);
    if (tab) fixed[found[2]].dataset.tab = tab[1];
  }
  const calls = [];
  const document = {
    visibilityState: 'visible',
    createElement: function (tag) { return new Node_(tag); },
    createTextNode: function (text) { const node = new Node_('#text'); node.textContent = text; return node; },
    getElementById: function (id) {
      if (fixed[id]) return fixed[id];
      for (const root of Object.values(fixed).concat(Object.values(bodies))) {
        const found = root.all().find(function (node) { return node.id === id; });
        if (found) return found;
      }
      return null;
    },
    querySelector: function (selector) {
      const id = /^#([\w-]+) tbody$/.exec(selector)[1];
      assert.ok(fixed[id], id + ' 표가 workbench.html 에 없다');
      return (bodies[id] = bodies[id] || new Node_('tbody'));
    },
    addEventListener: function () {}
  };
  const store = {};
  const location = { search: search, hash: '', href: 'http://localhost/workbench/' + search, pathname: '/workbench/' };
  const context = {
    console, URL, URLSearchParams, document, location, confirmed: [],
    localStorage: { getItem: function (k) { return k in store ? store[k] : null; }, setItem: function (k, v) { store[k] = String(v); } },
    history: { replaceState: function () {} }, setInterval: function () {}, setTimeout: function () {},
    confirm: function (text) { context.confirmed.push(text); return context.answer !== false; },
    fetch: async function (url, options) {
      const method = (options && options.method) || 'GET';
      const body = options && options.body ? JSON.parse(options.body) : undefined;
      calls.push({ method: method, url: url, body: body });
      const reply = respond(method, url.split('?')[0], body);
      const failed = reply instanceof Error;
      return { ok: !failed, status: failed ? 409 : 200, json: async function () { return failed ? { error: { message: reply.message } } : reply; } };
    }
  };
  context.window = context;
  vm.createContext(context);
  for (const name of ['session.js', 'ui-state.js', 'run-checkpoints.js', 'dataset-recorder.js', 'workbench.js']) {
    vm.runInContext(fs.readFileSync(path.join(STUDIO, name), 'utf8'), context, { filename: name });
  }
  return { $: document.getElementById, calls: calls, context: context, posts: function () { return calls.filter(function (c) { return c.method === 'POST'; }); } };
}

async function settle() { for (let i = 0; i < 50; i += 1) await new Promise(setImmediate); }

const RUN = 'ft-20260101-000000';
const base = { '/api/studio': { models: [{ id: RUN, status: 'staging' }], serving: { prod: 'base' }, missing: [] }, '/healthz': { status: 'ok' },
  '/api/serving': { serving: { prod: 'base' } }, '/api/runs/config': {} };

function routing(change) {
  return Object.assign({
    model_id: RUN, status: 'routed', headline: '무음 3/30', gate_baseline: 'base', sentences: ['s03'], secondary: [], probes: [],
    primary: { code: 'SILENT_OUTPUT', severity: 'fail', target_node: 'N3_CKPT' }, effective: { target_node: 'N3_TRAIN', branch: 'base_normal' },
    probe: { id: 'P0_SAVED_WAV', result: 'base_normal', sentences: ['s03'], measured: { s03: { rms_dbfs: -20 } }, thresholds: { silent_below_dbfs: -45 }, cost: { gpu: false } },
    checkpoints: { available: false, pairs: [], suggested: null, run_id: RUN },
    manual_probe: { probe_id: 'P1_BASE_REPRO', gate_folder: 'data/gates/g', sentences: ['s03'], last_error: null },
    retrain: { allowed: false, reason: '프로브 결과를 확인한 뒤 활성화' },
    links: [{ tab: 'training', node: 'N3_TRAIN', label: '③ Training 설정 보기', href: '/workbench/?tab=training', disabled: true, disabled_reason: '프로브 결과를 확인한 뒤 활성화' }]
  }, change);
}

async function evalTab() {
  let fail = true;
  const after = routing({
    manual_probe: null, retrain: { allowed: true, reason: null },
    probe: { id: 'P1_BASE_REPRO', result: 'base_normal', sentences: ['s03'], measured: { s03: { rms_dbfs: -21.5 } }, thresholds: { silent_below_dbfs: -45 }, cost: { gpu: true } },
    checkpoints: { available: true, run_id: RUN, suggested: 'p-s2e2_gpte4', pairs: [] },
    links: [{ tab: 'training', node: 'N3_TRAIN', label: '③ Training 설정 보기', href: '/workbench/?tab=training' }]
  });
  const page = browser('?tab=eval&model=' + RUN, function (method, url) {
    if (url === '/api/models/' + RUN + '/gate') return { model_id: RUN, status: 'staging', gate: null };
    if (url === '/api/models/' + RUN + '/regression') return { rows: [], reason: '' };
    if (url === '/api/models/' + RUN + '/routing') return routing();
    if (url === '/api/routing/probe') {
      if (fail) { fail = false; return new Error('학습이나 평가가 돌고 있다. 끝난 뒤에 다시 한다.'); }
      return { probe: after.probe, cached: true, routing: after };
    }
    return base[url] || {};
  });
  await settle();
  const link = function () { return page.$('routingLinks').querySelectorAll('a')[0]; };
  const button = page.$('probeRunBtn');
  assert.equal(button.textContent, 'base로 s03 재합성 (GPU ~10초 · 게이트웨이 잠시 정지)');
  assert.equal(link().getAttribute('aria-disabled'), 'true');
  assert.equal(link().title, '프로브 결과를 확인한 뒤 활성화');
  assert.equal(link().click().defaultPrevented, true, '막힌 링크가 열린다');
  assert.equal(page.$('routingCheckpoint'), null);
  assert.equal(page.posts().length, 0, '누르지 않았는데 GPU 프로브를 돌렸다');
  button.click();
  await settle();
  assert.match(page.$('probeRunStatus').textContent, /끝난 뒤에/);
  assert.equal(page.$('probeRunBtn').disabled, false, '실패한 뒤 다시 누를 수 없다');
  page.$('probeRunBtn').click();
  await settle();
  assert.deepEqual(page.posts()[1].body, { model: RUN, gate_folder: 'data/gates/g', probe_id: 'P1_BASE_REPRO', sentences: ['s03'] });
  assert.equal(page.$('probeRunBtn'), null);
  assert.match(page.$('routingProbeLine').textContent, /프로브 P1_BASE_REPRO: base_normal .*-21\.5.*캐시/);
  assert.equal(link().getAttribute('aria-disabled'), null);
  assert.equal(link().click().defaultPrevented, false);
  assert.match(page.$('routingCheckpoint').textContent, /이전 체크포인트 되감기 가능: p-s2e2_gpte4/);
  assert.equal(page.$('routingCheckpoint').querySelectorAll('a')[0].href, '/workbench/?tab=training&run=' + RUN);
}

async function versionSelect() {
  const v2 = { id: 'v2ProPlus', label: 'v2ProPlus', note: '32kHz.', installed: true, missing: [], base_model_id: 'base', base_registered: true };
  const v5 = { id: 'v5turbo', label: 'V5 (v5turbo)', note: '48kHz.', installed: false, missing: ['s2Gv5turbo.pth'], base_model_id: 'base-v5turbo', base_registered: false };
  let work = null;
  const page = browser('?tab=training', function (method, url) {
    if (url === '/api/model-versions') return { default: 'v2ProPlus', versions: [v2, v5] };
    if (url === '/api/model-versions/v5turbo/register') { v5.base_registered = true; return { model_id: 'base-v5turbo', version: 'v5turbo' }; }
    if (url === '/api/studio') return Object.assign({ work: work }, base['/api/studio']);
    if (url === '/api/runs') return { runs: [{ id: RUN, model_id: RUN, version: 'v5turbo', status: 'registered', started_at: '' }] };
    return base[url] || {};
  });
  const choose = function (id) { page.$('modelVersion').value = id; page.$('modelVersion').listeners.change.forEach(function (listener) { listener({}); }); };
  await settle();
  // 처음에는 기본 버전이 골라져 있고 바로 학습할 수 있다
  assert.equal(page.$('modelVersionBox').hidden, false);
  assert.equal(page.$('modelVersion').value, 'v2ProPlus');
  assert.match(page.$('modelVersion').textContent, /v2ProPlus \(기본\).*V5 \(v5turbo\) \(설치 안 됨\)/);
  assert.deepEqual([page.$('trainStartBtn').disabled, page.$('modelVersionRegisterBtn').hidden], [false, true]);
  // 설치되지 않은 버전은 까닭을 보여 주고, 폴링이 상태를 다시 그려도 막아 둔다
  choose('v5turbo');
  assert.match(page.$('modelVersionNote').textContent, /없는 파일: s2Gv5turbo\.pth/);
  assert.equal(page.$('trainStartBtn').disabled, true);
  page.$('tab-training').click();
  await settle();
  assert.equal(page.$('trainStartBtn').disabled, true, '폴링이 설치되지 않은 버전의 학습을 열어 준다');
  assert.equal(page.$('modelVersionRegisterBtn').hidden, true);
  // 설치되면 새로고침만으로 쓸 수 있고, 골라 둔 것은 바뀌지 않는다
  Object.assign(v5, { installed: true, missing: [] });
  page.$('trainingRefreshBtn').click();
  await settle();
  assert.equal(page.$('modelVersion').value, 'v5turbo');
  assert.deepEqual([page.$('trainStartBtn').disabled, page.$('modelVersionRegisterBtn').hidden], [false, false]);
  page.$('modelVersionRegisterBtn').click();
  await settle();
  assert.equal(page.posts()[0].url, '/api/model-versions/v5turbo/register');
  assert.equal(page.$('modelVersionStatus').querySelectorAll('a')[0].href, '/workbench/?tab=eval&model=base-v5turbo');
  assert.equal(page.$('modelVersionRegisterBtn').hidden, true, '이미 등록한 모델을 또 등록할 수 있다');
  // 학습은 고른 버전으로 한다
  page.$('trainStartBtn').click();
  await settle();
  assert.deepEqual([page.posts()[1].url, page.posts()[1].body], ['/api/train', { model_version: 'v5turbo' }]);
  assert.match(page.context.document.querySelector('#runTable tbody').textContent, new RegExp(RUN + ' · v5turbo'));
  // 다른 작업이 도는 동안에는 등록하지 않는다
  v5.base_registered = false;
  work = { kind: 'train', running: true, lines: [] };
  page.$('trainingRefreshBtn').click();
  await settle();
  assert.deepEqual([page.$('trainStartBtn').disabled, page.$('modelVersionRegisterBtn').disabled], [true, true]);
}

async function trainingTab() {
  const pair = function (id, ok) { return { pair_id: id, sovits: 'a.pth', gpt: 'b.ckpt', progress: 0.25, files_present: true, sha_ok: ok }; };
  const run = { id: RUN, model_id: RUN, status: 'registered', started_at: '' };
  let listed = { checkpoint_every: 2, pairs: [pair('p-s2e2_gpte4', true), pair('p-s2e4_gpte8', false)] };
  const page = browser('?tab=training&run=' + RUN, function (method, url) {
    if (url === '/api/runs') return { runs: [run] };
    if (url === '/api/runs/' + RUN) return { job: { status: 'registered' }, summary: {}, log_tail: [] };
    if (url === '/api/runs/' + RUN + '/checkpoints') return listed;
    if (url.endsWith('/preview')) {
      return { cached: false, probe: { result: 'checkpoint_ok', preview: [
        { sentence: 's03', result: 'checkpoint_ok', measured: { rms_dbfs: -20, audio_sec: 1.5, high_ratio_db: -18, base_high_ratio_db: -17 }, audio_wav_base64: 'UklGRg==' }
      ] } };
    }
    if (url.endsWith('/rewind')) return { model_id: RUN + '-p-s2e2-gpte4', parent_model_id: RUN, dataset_version: 'dataset-v20260101' };
    return base[url] || {};
  });
  await settle();
  assert.equal(page.$('checkpointWrap').hidden, false);
  assert.equal(page.$('rewindBtn-p-s2e4_gpte8').disabled, true, '파일이 바뀐 쌍을 쓸 수 있다');
  page.$('previewBtn-p-s2e2_gpte4').click();
  assert.equal(page.$('rewindBtn-p-s2e2_gpte4').disabled, true, '듣는 동안 다른 작업을 누를 수 있다');
  await settle();
  const box = page.$('checkpointPreview');
  assert.match(box.textContent, /checkpoint_ok.*s03.*RMS -20\.0 dBFS · 1\.5초 · 고역 -18\.0 dB \(기준 -17\.0\)/);
  assert.equal(box.querySelectorAll('audio')[0].getAttribute('src'), 'data:audio/wav;base64,UklGRg==');
  assert.deepEqual([page.$('rewindBtn-p-s2e2_gpte4').disabled, page.$('rewindBtn-p-s2e4_gpte8').disabled], [false, true]);
  // 폴링은 듣던 소리를 지우지 않는다
  page.$('tab-training').click();
  await settle();
  assert.equal(box.querySelectorAll('audio').length, 1);
  // 확인을 물어 아니라고 하면 등록하지 않는다
  page.context.answer = false;
  page.$('rewindBtn-p-s2e2_gpte4').click();
  await settle();
  assert.equal(page.posts().length, 1);
  page.context.answer = true;
  page.$('rewindBtn-p-s2e2_gpte4').click();
  await settle();
  assert.equal(page.context.confirmed.length, 2);
  assert.equal(page.posts()[1].url, '/api/runs/' + RUN + '/checkpoints/p-s2e2_gpte4/rewind');
  assert.equal(page.$('rewindResult').querySelectorAll('a')[0].href, '/workbench/?tab=eval&model=' + RUN + '-p-s2e2-gpte4');
  // 남긴 것이 없으면 켜는 법을 알려 준다
  listed = { checkpoint_every: 0, pairs: [], note: '체크포인트 없음 — 다음 학습은 --checkpoint-every 2로 켤 수 있다' };
  page.$('trainingRefreshBtn').click();
  await settle();
  assert.equal(page.$('checkpointWrap').hidden, true);
  assert.match(page.$('checkpointNote').textContent, /--checkpoint-every 2로 켤 수 있다 \(이 실행의 checkpoint_every: 0\)/);
}

evalTab().then(trainingTab).then(versionSelect).then(function () { console.log('WORKBENCH_OK'); }, function (error) { console.error(error); process.exit(1); });
