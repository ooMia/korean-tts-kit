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
  set id(value) { this.attributes.id = value; }
  get href() { return this.attributes.href; }
  set href(value) { this.attributes.href = value; }
  get title() { return this.attributes.title || ''; }
  set title(value) { this.attributes.title = value; }
  setAttribute(key, value) { this.attributes[key] = value; }
  getAttribute(key) { return key in this.attributes ? this.attributes[key] : null; }
  appendChild(child) { this.children.push(child); child.parentNode = this; return child; }
  append(...children) { children.forEach((child) => this.appendChild(child)); }
  querySelector() { return null; }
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

function browser(search, respond, seeded) {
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
    head: new Node_('head'),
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
  const store = seeded ? Object.assign({}, seeded) : {};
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
  for (const name of ['session.js', 'ui-state.js', 'guide.js', 'run-checkpoints.js', 'dataset-recorder.js', 'workbench.js']) {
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
  listed = { checkpoint_every: 0, pairs: [], note: '체크포인트 없음. 다시 학습하면 모두 남는다' };
  page.$('trainingRefreshBtn').click();
  await settle();
  assert.equal(page.$('checkpointWrap').hidden, true);
  assert.match(page.$('checkpointNote').textContent, /체크포인트 없음\. 다시 학습하면/);
}

async function comparisonAndGuide() {
  const RUN_PATH = '/api/runs/' + RUN;
  const row = function (epoch, change) {
    return Object.assign({ epoch: epoch, pair_id: 'p-s2e8_gpte' + epoch, cer: 3, flagged: [], length_ratio: 1, token_loss: null, excluded: null, confirm: null, suggested: false }, change);
  };
  let state = { comparison: null, work: null };
  let refuse = true;
  const guide = {
    step: 'evaluate', state: 'problem', title: '자동 평가를 끝내지 못했습니다', detail: '받아쓰기 모델을 준비하지 못했다', progress: null, more: null,
    steps: [{ id: 'train', label: '학습', state: 'done' }, { id: 'evaluate', label: '자동 평가', state: 'problem' }],
    action: { label: '자동 평가 다시', post: '/api/models/' + RUN + '/evaluate' }
  };
  const page = browser('?tab=training&run=' + RUN, function (method, url) {
    if (url === '/api/studio') return Object.assign({ guide: guide }, base[url]);
    if (url === '/api/runs') return { runs: [{ id: RUN, model_id: RUN, status: 'registered', started_at: '' }] };
    if (url === RUN_PATH) return { job: { status: 'registered' }, summary: {}, log_tail: [] };
    if (url === RUN_PATH + '/checkpoints') return { checkpoint_every: 0, style_checkpoint_every: 1, comparable: true, pairs: [] };
    if (url === RUN_PATH + '/comparison') return state;
    if (url === RUN_PATH + '/compare') { state = { comparison: null, work: { running: true, code: null, lines: ['받아쓰기 1/9: 학습 전 모델'] } }; return {}; }
    if (url.endsWith('/evaluate') && refuse) { refuse = false; return new Error('다른 작업이 돌고 있다.'); }
    return base[url] || {};
  });
  await settle();
  // 안내: 상태, 이유, 할 일 하나. 거절되면 이유를 보이고 다시 누를 수 있다
  const box = page.$('guide');
  assert.equal(box.hidden, false);
  assert.match(box.textContent, /✓ 학습! 자동 평가자동 평가를 끝내지 못했습니다받아쓰기 모델을 준비하지 못했다자동 평가 다시/);
  const again = box.querySelectorAll('button')[0];
  again.click();
  await settle();
  assert.match(box.textContent, /다른 작업이 돌고 있다/);
  assert.equal(again.disabled, false);
  // 비교: 하기 전, 하는 중, 실패, 결과
  assert.equal(page.$('comparison').hidden, false);
  assert.match(page.$('compareStatus').textContent, /아직 비교하지 않았다/);
  page.$('compareBtn').click();
  await settle();
  assert.match(page.$('compareStatus').textContent, /비교하는 중: 받아쓰기 1\/9/);
  assert.equal(page.$('compareBtn').disabled, true);
  state = { comparison: null, work: { running: false, code: 1, lines: ['받아쓰기 모델을 준비하지 못했다'] } };
  page.$('tab-training').click();
  await settle();
  assert.match(page.$('compareStatus').textContent, /비교하지 못했다: 받아쓰기 모델/);
  assert.equal(page.$('compareBtn').disabled, false);
  state = { work: null, comparison: { base_model: 'base', suggested: ['p-s2e8_gpte5'], loss_note: null, rows: [
    row(null, { pair_id: null }), row(5, { suggested: true, confirm: { cer: 2.5 } }), row(15, { excluded: '길이가 이상한 소리가 많다', flagged: [{ why: '반복 의심' }, { why: '반복 의심' }] })
  ] } };
  page.$('tab-training').click();
  await settle();
  const table = page.context.document.querySelector('#compareTable tbody');
  assert.deepEqual(table.children.map(function (item) { return item.querySelectorAll('button').length; }), [0, 2, 2]);
  assert.match(table.textContent, /학습 전 \(base\).*비교 기준.*들어 볼 것.*2 \(반복 의심 2\).*제외길이가 이상한/);
  assert.match(page.$('compareNote').textContent, /말투 5 에포크/);
}

async function profileTab() {
  const notice = 'Zero-Shot 전용 · 업스트림 파인튜닝 미지원';
  const v2 = {
    id: 'v2ProPlus', label: 'v2ProPlus (기본)', architecture: 'vits', version: 'v2ProPlus', finetune_maturity: 'stable',
    supports_zero_shot: true, supports_finetune: true, zero_shot_ready: true, finetune_ready: true, experimental_finetune: false,
    zero_shot_only: false, zero_shot_only_notice_ko: null, notes_ko: '기본값', inference_steps: null, inference_cfg_rate: null,
    resolved_dir: '/models', pretrained_dir: '', doc_root_windows: 'F:\\x', v5_doc_dir_windows: 'F:\\x\\gsv-v5-pretrained',
    check_command: 'ls /models', check_command_windows: 'powershell', missing_zero_shot: [], missing_finetune: [],
    zero_shot_plan: { summary_ko: 'Zero-Shot 추론: v2ProPlus', command_line: 'python scripts/promote.py register base' },
    finetune_plan: { summary_ko: '소수 데이터셋 파인튜닝: v2ProPlus', command_line: 'python scripts/retrain_job.py' }
  };
  const v5 = {
    id: 'v5-turbo', label: 'v5-turbo (고속 Zero-Shot 권장)', architecture: 'diffusion', version: 'v5turbo', finetune_maturity: 'unsupported',
    supports_zero_shot: true, supports_finetune: false, zero_shot_ready: true, finetune_ready: false, experimental_finetune: false,
    zero_shot_only: true, zero_shot_only_notice_ko: notice, notes_ko: 'v5 diffusion · Zero-Shot 전용', inference_steps: 4, inference_cfg_rate: 0,
    resolved_dir: '/models/gsv-v5-pretrained', pretrained_dir: 'gsv-v5-pretrained', doc_root_windows: 'F:\\x', v5_doc_dir_windows: 'F:\\x\\gsv-v5-pretrained',
    check_command: 'ls /models/gsv-v5-pretrained', check_command_windows: 'powershell', missing_zero_shot: [], missing_finetune: [],
    zero_shot_plan: { summary_ko: 'Zero-Shot 추론: v5-turbo', command_line: 'python scripts/promote.py register base-v5turbo' },
    finetune_plan: null
  };
  const profiles = {
    default: 'v2ProPlus', zero_shot_only_notice_ko: notice,
    modes: [{ id: 'zero-shot', label: 'Zero-Shot 추론' }, { id: 'finetune', label: '소수 데이터셋 파인튜닝' }],
    profiles: [v2, v5]
  };
  const respond = function (method, url) {
    if (url === '/api/models/profiles') return profiles;
    if (url === '/api/studio') return { models: [], serving: { prod: 'base' }, missing: [] };
    if (url === '/api/runs') return { runs: [] };
    if (url === '/api/runs/config') return {};
    return base[url] || {};
  };
  const page = browser('?tab=training', respond);
  await settle();
  const fineOption = function (target, suffix) {
    return target.$('profileMode' + suffix).children.find(function (option) { return option.value === 'finetune'; });
  };
  // 기본 선택은 v2ProPlus + 소수 데이터셋 파인튜닝: 옵션이 살아 있고 배지가 숨는다
  assert.equal(page.$('profileSelectTraining').value, 'v2ProPlus');
  assert.equal(page.$('profileModeTraining').value, 'finetune');
  assert.equal(fineOption(page, 'Training').disabled, false);
  assert.equal(fineOption(page, 'Eval').disabled, false);
  assert.equal(page.$('experimentalBadgeTraining').hidden, true);
  assert.equal(page.$('trainStartBtn').textContent, '학습 시작');

  // v5-turbo 를 고르면: 소수 데이터셋 파인튜닝 옵션 disabled + Zero-Shot 자동 전환 + 안내 배지 + 저장
  const select = page.$('profileSelectTraining');
  select.value = 'v5-turbo';
  select.listeners.change.forEach(function (listener) { listener({ target: select }); });
  await settle();
  assert.equal(page.$('profileModeTraining').value, 'zero-shot');
  assert.equal(page.$('profileModeEval').value, 'zero-shot');
  assert.equal(fineOption(page, 'Training').disabled, true, 'v5 에서 파인튜닝 옵션이 살아 있다');
  assert.equal(fineOption(page, 'Eval').disabled, true);
  assert.equal(page.$('experimentalBadgeTraining').hidden, false);
  assert.equal(page.$('experimentalBadgeTraining').textContent, notice);
  assert.equal(page.$('experimentalBadgeEval').textContent, notice);
  assert.deepEqual(JSON.parse(page.context.localStorage.getItem('korean-tts-kit-model-selection-v1')), { profile: 'v5-turbo', mode: 'zero-shot' });
  assert.equal(page.$('trainStartBtn').textContent, 'Zero-Shot 모델 등록');
  assert.equal(page.$('trainStartBtn').disabled, false);
  assert.match(page.$('profileStatusTraining').textContent, /파인튜닝 미지원 · Zero-Shot 전용/);

  // 저장값이 v5 + finetune 이어도 불러올 때 Zero-Shot 으로 전환된다
  const restored = browser('?tab=training', respond, {
    'korean-tts-kit-model-selection-v1': JSON.stringify({ profile: 'v5-turbo', mode: 'finetune' })
  });
  await settle();
  assert.equal(restored.$('profileModeTraining').value, 'zero-shot');
  assert.equal(restored.$('profileModeTraining').children.find(function (option) { return option.value === 'zero-shot'; }).disabled, false);
  assert.equal(fineOption(restored, 'Training').disabled, true);
  assert.equal(restored.$('experimentalBadgeTraining').hidden, false);
  assert.equal(restored.$('experimentalBadgeTraining').textContent, notice);

  // v2ProPlus 로 되돌리면 파인튜닝 옵션이 다시 열리고 배지가 숨는다
  select.value = 'v2ProPlus';
  select.listeners.change.forEach(function (listener) { listener({ target: select }); });
  await settle();
  assert.equal(fineOption(page, 'Training').disabled, false);
  assert.equal(page.$('experimentalBadgeTraining').hidden, true);
}

evalTab().then(trainingTab).then(comparisonAndGuide).then(profileTab).then(function () { console.log('WORKBENCH_OK'); }, function (error) { console.error(error); process.exit(1); });
