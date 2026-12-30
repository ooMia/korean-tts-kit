/* 녹음 점검, 학습 설정, 작업 기록, 실험 비교, 평가·배포를 한 화면에서 하는 통합 워크벤치.
   session.js, run-checkpoints.js, training-data.js, vendor/zod.js, settings-schema.js, epochs.js 다음에 읽는다.
   - 실행의 상태와 실패 이유는 GET /api/runs 의 공통 항목(engines/run_contract.py)만 읽는다. 여기서 원인을 추측하지 않는다.
   - 학습 옵션 폼은 GET /api/training/schema 의 json_schema 만 보고 그린다. 엔진이 바뀌면 폼도 바뀐다.
   - 주소에 화면과 실행이 남는다: /lab/?view=experiments&run=<run_id>. 뒤로 가기와 링크 공유가 된다. */
'use strict';
(function () {
  const $ = function (id) { return document.getElementById(id); };
  const VIEWS = ['check', 'settings', 'history', 'experiments', 'release', 'synth'];
  const NONE = '확인 안 함';
  let runs = [], home = null, schema = null, snapshots = null, selected = '', drawn = '', changes = {}, polling = false, pane = 'log', dataFor = '', sound = null;
  let rules = null, pending = false, previous = null, picked = '', refused = [], summarized = '';
  const PANES = { log: 'log', epochs: 'epochs', verdict: 'judged' };
  const RECORDINGS = { ref: '참조 음성', eval: '평가 문장', train: '학습 문장' };
  const WORK = { train: '학습', evaluate: '자동 평가', compare: '에포크 비교', scripts: '대본 대조', 'zero-shot': '사전 학습 모델 등록' };
  const player = make('audio');

  function make(tag, props, ...children) {
    const node = document.createElement(tag);
    Object.entries(props || {}).forEach(function ([key, value]) {
      if (key in node) node[key] = value; else node.setAttribute(key, value);
    });
    node.append(...children.filter(function (child) { return child !== null && child !== undefined; }));
    return node;
  }
  function fill(id, ...children) { $(id).replaceChildren(...children.filter(function (child) { return child !== null; })); }
  function post(path, body) {
    return studio.json(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
  }
  function say(text, bad) { $('notice').textContent = text; $('notice').className = bad ? 'bad' : 'good'; }
  function when(text) {
    const at = new Date(text);
    return text && !isNaN(at) ? at.toLocaleString('ko-KR', { month: 'long', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '시각 ' + NONE;
  }

  // --- 주소와 화면 ---

  function asked() {
    const query = new URLSearchParams(location.search);
    return { view: VIEWS.includes(query.get('view')) ? query.get('view') : 'check', run: query.get('run') || '', model: query.get('model') || '' };
  }
  function go(view, more, focus) {
    history.pushState(null, '', '/lab/?' + new URLSearchParams(Object.assign({ view: view }, more)));
    show();
    window.scrollTo(0, 0);
    if (focus) $('tab-' + view).focus();
  }
  function show() {
    const now = asked().view;
    VIEWS.forEach(function (view) {
      const tab = $('tab-' + view);
      tab.setAttribute('aria-selected', view === now);
      tab.tabIndex = view === now ? 0 : -1;
      $(view).hidden = view !== now;
      if (view === now) document.title = tab.textContent + ' · 통합 워크벤치';
    });
    if (now !== 'experiments') { toggleDrawer(false); player.pause(); }
    if (now !== 'history') { selected = ''; $('sheet').hidden = true; }
    render();
  }
  /** 지금 보이는 것 가운데 가장 위에 있는 하나만 강조한다. 창 > 옆 판 > 화면 순서다. */
  function emphasize() {
    const seen = [...document.querySelectorAll('[data-cta]')].filter(function (node) { return node.getClientRects().length; });
    const top = Math.max(...seen.map(function (node) { return +node.dataset.cta; }));
    document.querySelectorAll('[data-cta]').forEach(function (node) { node.classList.toggle('primary', seen.includes(node) && +node.dataset.cta === top); });
  }

  // --- 실행 하나를 읽는 곳. 배지와 상세가 같은 판정을 쓴다 ---

  function reading(run) {
    const failed = run.failure_reason, judged = run.evaluation;
    const compare = { label: '학습 조건 비교', view: 'experiments', more: { run: run.run_id } };
    const release = { label: '평가·배포에서 확인', view: 'release', more: { model: run.run_id } };
    if (failed) return { name: failed.stage || '학습', badge: ['실패', 'bad'], title: failed.title, text: failed.message, action: failed.action, next: compare };
    if (run.status === 'running') return { name: '학습', badge: ['진행 중', ''], title: '학습하고 있습니다', text: '끝나면 자동 평가까지 이어서 합니다.', action: '끝날 때까지 기다리세요. 그동안 합성은 쉽니다.', next: compare };
    if (!run.registered) return { name: '학습', badge: [NONE, ''], title: '등록된 모델이 없습니다', text: '실행 기록은 있지만 등록된 모델을 찾지 못했습니다.', action: '학습 조건을 확인하고 다시 학습하세요.', next: compare };
    if (!judged) return { name: '모델 등록', badge: ['평가 전', ''], title: '자동 평가 결과가 없습니다', text: '모델은 등록됐지만 아직 판정이 없습니다.', action: '자동 평가를 실행하세요.', next: release };
    if (!judged.passed) return { name: '자동 평가', badge: ['탈락', 'bad'], title: '자동 평가에서 탈락했습니다', text: (judged.reasons || []).join(' / ') || '이유가 기록되지 않았습니다.', action: '기준 모델과 학습 조건의 차이를 확인하세요.', next: compare };
    return { name: '자동 평가', badge: ['통과', 'good'], title: '자동 평가를 통과했습니다', text: '기준 모델 ' + judged.baseline + '와 비교해 허용 범위 안입니다.', action: '직접 듣고 승인하면 배포할 수 있습니다.', next: release };
  }
  function badge(found) { return make('span', { className: 'badge ' + found.badge[1] }, found.badge[0]); }

  // --- 작업 기록 ---

  function renderHistory() {
    const latest = snapshots && snapshots.length ? snapshots[snapshots.length - 1] : null;
    if (latest) {
      const total = latest.train + latest.val, share = total ? latest.train / total * 100 : 0;
      const bar = make('div', { className: 'bar', 'aria-hidden': 'true' }, make('i'));
      bar.firstChild.style.width = share + '%';
      fill('dataset', make('small', {}, '데이터셋'), make('h2', {}, latest.name), bar,
        make('div', { className: 'spread' }, make('b', {}, '학습 ' + latest.train + '개'), make('b', {}, '검증 ' + latest.val + '개')));
    } else {
      fill('dataset', make('small', {}, '데이터셋'), make('p', {}, snapshots ? '아직 없습니다. 첫 학습을 시작하면 녹음을 검사해 만듭니다.' : '데이터셋을 읽지 못했습니다.'));
    }
    fill('records', ...(runs.length ? runs.map(function (run) {
      const found = reading(run);
      const row = make('button', { type: 'button', className: 'record', 'aria-pressed': String(run.run_id === selected) },
        make('span', {}, found.name, make('small', {}, (run.failure_reason ? found.title : run.run_id) + ' · ' + when(run.started_at))), badge(found));
      row.dataset.run = run.run_id;
      row.addEventListener('click', function () { openSheet(run.run_id); });
      return row;
    }) : [make('p', { className: 'muted' }, '아직 학습한 기록이 없습니다.')]));
    const run = runs.find(function (item) { return item.run_id === selected; });
    $('sheet').hidden = !run;
    const work = home.work;
    $('work').hidden = !work;
    if (work) {
      $('workTitle').textContent = (WORK[work.kind] || '작업') + ' ' + (work.running ? '진행 중' : work.stopped ? '멈춤' : work.code === 0 ? '끝남' : '끝까지 하지 못함');
      $('stop').hidden = !work.running;
      $('workLog').textContent = work.lines.join('\n') || '아직 출력이 없습니다.';
    }
    if (!run) return;
    const found = reading(run);
    fill('sheetBody', make('h2', { id: 'sheetTitle' }, found.name + ' ', badge(found)), make('p', { className: 'muted' }, run.run_id + ' · ' + when(run.started_at)),
      make('h3', {}, found.title), make('p', { className: 'muted' }, found.text), make('h3', {}, '다음 할 일'), make('p', { className: 'muted' }, found.action));
    $('next').textContent = found.next.label;
    $('next').onclick = function () { go(found.next.view, found.next.more, true); };
  }
  function openSheet(id) {
    selected = id;
    render();
    $('sheet').scrollTop = 0;
    $('closeSheet').focus({ preventScroll: true });
  }
  function closeSheet() {
    const row = [...document.querySelectorAll('.record')].findIndex(function (node) { return node.dataset.run === selected; });
    selected = '';
    render();
    const back = document.querySelectorAll('.record')[row];
    if (back) back.focus();
  }

  // --- 실험 ---

  function current() {
    const id = asked().run;
    return id ? runs.find(function (run) { return run.run_id === id; }) : runs[0];
  }
  function amount(value) {
    if (value === undefined || value === null || Number.isNaN(value)) return NONE;
    return typeof value === 'boolean' ? (value ? '켬' : '끔') : String(value);
  }
  function minutes(seconds) { return seconds >= 60 ? (seconds / 60).toFixed(1) + '분' : Math.round(seconds) + '초'; }

  function renderExperiment() {
    const run = current(), wanted = asked().run;
    $('noRuns').hidden = !!run;
    $('noRuns').textContent = wanted ? '없는 실행입니다: ' + wanted : '아직 학습한 기록이 없습니다. 조건을 정해 첫 학습을 시작할 수 있습니다.';
    $('compare').hidden = !run;
    renderRuns(run);
    renderDrawer(run);
    const found = run && reading(run), bad = !!run && found.badge[1] === 'bad';
    $('failure').hidden = !bad;
    if (bad) fill('failureText', make('h2', {}, run.run_id + ' ' + found.name + ' ' + found.badge[0]), make('p', {}, make('b', {}, found.title + '. '), found.text), make('p', {}, make('b', {}, '다음 할 일 '), found.action));
    if (!run) return;
    fill('runSelect', ...runs.map(function (item) { return new Option(item.run_id, item.run_id, false, item === run); }));

    // 자기 자신은 목록에서 뺀다. 기본은 지금 운영 중인 모델이고, 이 실행이 운영 중이면 다른 모델이다
    const others = home.models.filter(function (model) { return model.id !== run.run_id; });
    const has = function (id) { return others.some(function (model) { return model.id === id; }); };
    const prod = home.serving.prod;
    const chosen = [$('baseline').value, prod, 'base'].find(has) || (others[0] || {}).id || '';
    fill('baseline', ...(others.length ? others.map(function (model) { return new Option(model.id + (model.id === prod ? ' (prod)' : ''), model.id, false, model.id === chosen); }) : [new Option('비교할 모델이 없습니다', '')]));
    $('baseline').disabled = !others.length;
    compare(run);
    renderActions(run);
  }
  /** 실행 한 줄에 학습 조건을 나란히 놓는다. 열은 학습 옵션을 선언한 순서대로다. 기본값과 다른 값만 강조한다. */
  function renderRuns(chosen) {
    const cell = function (label, ...inside) { return make('td', { 'data-label': label }, make('span', {}, ...inside)); };
    const states = { prod: ['prod', 'good'], staging: ['staging', ''], archived: ['archived', 'off'] };
    const state = function (id) {
      const model = home.models.find(function (item) { return item.id === id; });
      const [text, look] = !model ? ['등록 안 됨', 'off'] : id === home.serving.prod ? states.prod : id === home.serving.canary ? ['canary', ''] : states[model.status] || [model.status, 'off'];
      return make('span', { className: 'badge ' + look }, text);
    };
    fill('runsHead', ...['실행', '데이터셋', ...rules.fields.map(function (field) { return field.title; }), '결과', '상태'].map(function (text) { return make('th', { scope: 'col' }, text); }));
    const rows = runs.map(function (run) {
      const found = reading(run), on = run === chosen;
      const pick = make('button', { type: 'button', 'aria-pressed': String(on) }, run.run_id);
      const row = make('tr', { className: 'pick' + (on ? ' on' : '') }, cell('실행', pick, make('small', { className: 'under' }, run.dataset_id || NONE)), cell('데이터셋', run.dataset_id || NONE),
        ...rules.fields.map(function (field) {
          const value = run.options_snapshot ? run.options_snapshot[field.name] : undefined;
          const text = amount(value);
          return cell(field.title, value !== undefined && value !== field.default ? make('b', { title: '기본값 ' + amount(field.default) }, text) : text);
        }),
        cell('결과', make('span', { className: 'badge ' + found.badge[1] }, found.badge[0]), run.failure_reason ? make('small', {}, found.title) : null), cell('상태', state(run.run_id)));
      row.addEventListener('click', function () { choose(run.run_id, true); });
      return row;
    });
    // 학습하지 않은 모델(base 등)은 비교 기준으로만 보여 준다
    const plain = home.models.filter(function (model) { return !runs.some(function (run) { return run.run_id === model.id; }); }).map(function (model) {
      return make('tr', {}, cell('실행', model.id), cell('데이터셋', model.dataset_version || '없음'),
        ...rules.fields.map(function (field) { return cell(field.title, model.trained ? NONE : '–'); }), cell('결과', model.trained ? NONE : '사전 학습'), cell('상태', state(model.id)));
    });
    fill('runsBody', ...rows, ...plain);
  }
  function choose(id, open) {
    player.pause();
    if (id !== (current() || {}).run_id) {
      history.pushState(null, '', '/lab/?' + new URLSearchParams({ view: 'experiments', run: id }));
      changes = {};
      render();
    }
    if (open) {
      const row = [...document.querySelectorAll('#runsBody button')].find(function (node) { return node.textContent === id; });
      if (row) row.focus({ preventScroll: true });
      toggleDrawer(true);
    }
  }
  const METRICS = { CER: '받아쓰기 오류율', RTF: '소리 1초를 만드는 시간', p95: '느린 응답(p95)' };
  function measured(row, number) { return number === null ? NONE : number + (row.unit || '초'); }
  async function compare(run) {
    const against = $('baseline').value, id = run.run_id;
    const still = function () { const now = current(); return now && now.run_id === id && $('baseline').value === against; };
    const deaf = function (reason) {
      sound = null;
      [['playBaseline', against || '기준'], ['playRun', '선택한 실행']].forEach(function ([button, name]) { $(button).disabled = true; $(button).textContent = '▶ ' + name + ' 듣기'; $(button).title = reason; });
    };
    deaf('들을 평가 음성이 없습니다.');
    if (!run.registered || !against) {
      const reason = against ? '등록되지 않은 실행이라 비교할 평가 결과와 음성이 없습니다. 위 표에서 학습 조건만 비교합니다.' : '비교할 다른 모델이 없습니다.';
      fill('regression', make('p', { className: 'muted' }, reason));
      fill('judged', make('p', { className: 'muted' }, run.failure_reason ? '학습이 끝나지 않아 평가하지 않았습니다.' : reason));
      return;
    }
    const path = '/api/models/' + encodeURIComponent(id) + '/regression?baseline=' + encodeURIComponent(against);
    const [reply, files] = await Promise.all([
      studio.json(path).catch(function (error) { return { reason: error.message }; }),
      run.evaluation ? studio.json('/api/listening/' + encodeURIComponent(id)).then(function (data) { return data.files; }, function () { return []; }) : []]);
    if (!still()) return;  // 기다리는 동안 다른 것을 골랐다
    const of = function (name) { return files.filter(function (file) { return file.startsWith(name + '/'); }).map(function (file) { return file.slice(name.length + 1); }); };
    const both = of(id).filter(function (file) { return of(against).includes(file); })[0];
    if (both) {
      sound = { playBaseline: against + '/' + both, playRun: id + '/' + both, model: id };
      ['playBaseline', 'playRun'].forEach(function (button) { $(button).disabled = false; $(button).title = '같은 평가 문장(' + both.replace('.wav', '') + '번)을 읽은 소리입니다.'; });
    }
    if (!reply.comparable) {
      fill('regression', make('p', { className: 'muted' }, reply.reason));
      fill('judged', make('p', { className: 'muted' }, reply.reason));
      return;
    }
    const verdict = { pass: ['통과', 'good'], fail: ['탈락', 'bad'] };
    fill('regression', make('div', { className: 'metrics' }, ...reply.rows.map(function (row) {
      return make('div', {}, make('small', {}, METRICS[row.metric] || row.metric),
        make('b', { className: row.status === 'fail' ? 'bad' : '' }, (row.baseline === null ? '' : measured(row, row.baseline) + ' → ') + measured(row, row.candidate)));
    })));
    fill('judged', make('p', { className: 'muted' }, '기준 모델 ' + against + '와 비교한 자동 평가입니다.'), ...reply.rows.map(function (row) {
      const [text, look] = verdict[row.status] || ['재지 않음', 'off'];
      return make('div', { className: 'option' }, make('div', { className: 'spread' }, make('b', {}, METRICS[row.metric] || row.metric), make('span', { className: 'badge ' + look }, text)),
        make('small', {}, '이 실행 ' + measured(row, row.candidate) + (row.baseline === null ? '' : ' · 기준 ' + measured(row, row.baseline)) + (row.limit_label ? ' · 허용 ' + row.limit_label : '')));
    }), ...(reply.failures || []).map(function (text) { return make('p', { className: 'bad' }, text); }));
  }
  async function play(button) {
    const other = button.id === 'playRun' ? 'playBaseline' : 'playRun';
    if (!player.paused && player.dataset.from === button.id) return player.pause();
    try {
      const file = sound[button.id], reply = await studio.call('/api/listening/' + encodeURIComponent(sound.model) + '/' + file);
      URL.revokeObjectURL(player.src);
      player.src = URL.createObjectURL(await reply.blob());
      player.dataset.from = button.id;
      $(other).textContent = $(other).textContent.replace('■', '▶');
      await player.play();
      button.textContent = button.textContent.replace('▶', '■');
    } catch (error) { if (error.name !== 'AbortError') say(error.message, true); }
  }
  /** 배포 버튼은 숨기지 않고, 못 누르는 이유를 서버의 판정으로 적는다. */
  async function renderActions(run) {
    const buttons = ['again', 'canary', 'use'];
    buttons.forEach(function (id) { $(id).disabled = true; });
    if (!run.registered) { $('useReason').textContent = '등록된 모델이 없어 평가하거나 배포할 수 없습니다.'; return; }
    let gate;
    try { gate = await studio.json('/api/models/' + encodeURIComponent(run.run_id) + '/gate'); }
    catch (error) { $('useReason').textContent = error.message; return; }
    if ((current() || {}).run_id !== run.run_id) return;
    const model = home.models.find(function (item) { return item.id === run.run_id; }), busy = !!home.work && home.work.running;
    const live = run.run_id === home.serving.prod;
    $('again').disabled = busy || live;
    $('canary').disabled = busy || !gate.canary_ready || gate.next_canary_weight !== 10;
    $('use').disabled = busy || !gate.deploy_ready;
    $('useReason').textContent = why(model, gate, busy);
  }

  // --- 녹음 점검 ---

  /** 지금 할 일 하나. 버튼이 가리키는 곳과 문구를 함께 정한다. */
  function checkNext() {
    const short = ['ref', 'eval', 'train'].find(function (kind) { return home.recordings[kind].done < (kind === 'train' ? home.minimum : home.recordings[kind].total); });
    if (short) return ['/recorder/?set=' + short, RECORDINGS[short] + ' 녹음하기'];
    return home.reference_problem ? ['/recorder/?set=ref', '참조 음성 다시 녹음'] : ['/lab/?view=settings', '학습 설정으로'];
  }
  function entry(title, note, link) {
    return make('div', { className: 'line' }, make('div', {}, make('strong', {}, title), note ? make('div', { className: 'muted' }, note) : null), link ? make('div', { className: 'actions' }, link) : null);
  }
  function word(kind, count) { return count.done < count.total ? count.done ? '이어서 하기' : '녹음하기' : kind === 'ref' ? '다시 녹음' : '녹음 보기'; }
  async function renderCheck() {
    const [href, label] = checkNext(), running = !!home.work && home.work.running;
    $('checkNext').href = href;
    $('checkNext').textContent = label;
    fill('counts', ...Object.entries(RECORDINGS).map(function ([kind, name]) {
      const count = home.recordings[kind];
      return entry(name + ' ' + count.done + ' / ' + count.total, { ref: '합성할 때 목소리의 기준이 됩니다.', eval: '학습에 넣지 않고 자동 평가와 청취 비교에 씁니다.', train: '학습에 씁니다. ' + home.minimum + '개부터 학습할 수 있습니다.' }[kind],
        make('a', { className: 'button', href: '/recorder/?set=' + kind, 'aria-label': name + ' ' + word(kind, count) }, word(kind, count)));
    }));
    const key = JSON.stringify([home.recordings, home.reference_problem, running, home.work && home.work.started_at]);
    if (key === summarized) return;
    try {
      const [spec, data] = await Promise.all([studio.json('/api/voice-spec'), studio.json('/api/training/data')]);
      const ref = spec.ref, limits = spec.limits;
      fill('reference', !ref.exists ? entry('참조 음성이 아직 없습니다', '')
        : entry(home.reference_problem ? '참조 음성' : '참조 음성을 써도 됩니다', (ref.duration_sec === null ? '길이를 읽지 못했습니다' : ref.duration_sec + '초') + ' · ' + (ref.sample_rate || '?') + 'Hz · ' + (ref.bit_depth || '?') + '비트. 기준은 ' + limits.min_sec + '~' + limits.max_sec + '초입니다.',
          make('a', { className: 'button', href: '/workbench/?tab=dataset' }, '검사 기준 보기')));
      trainingData.render($('trainingData'), data, {
        running: running,
        check: function () { act('/api/scripts/check', '대본 대조를 시작했습니다.'); },
        settle: function (button, id, text) {
          button.disabled = true;
          act('/api/scripts/' + id + (text === null ? '/confirm' : '/text'), text === null ? '확인했습니다.' : '대본을 고쳤습니다. 다음 학습부터 반영됩니다.', text === null ? undefined : { text: text });
        }
      });
      summarized = key;
    } catch (error) { fill('reference', make('p', { className: 'bad' }, '참조 음성과 대본을 읽지 못했습니다. ' + error.message)); }
  }

  // --- 학습 설정. changes 에는 기본값과 다른 것만 둔다. 검사는 폼과 JSON 이 모두 settingsSchema 한 곳에서 한다 ---

  function same(a, b) { return JSON.stringify(Object.entries(a).sort()) === JSON.stringify(Object.entries(b).sort()); }
  function differing(options) {
    return Object.fromEntries(rules.fields.filter(function (field) { return field.name in options && options[field.name] !== field.default; })
      .map(function (field) { return [field.name, options[field.name]]; }));
  }
  function source(text) {
    const upstream = /^([\w.-]+\/[\w.-]+)@([0-9a-f]{40}):(.+)$/.exec(text), own = /^https:\/\/github\.com\/[\w./-]+\/(issues|pull)\/(\d+)$/.exec(text);
    const link = function (href, label) { return make('a', { href: href, target: '_blank', rel: 'noreferrer' }, label); };
    if (upstream) return link('https://github.com/' + upstream[1] + '/blob/' + upstream[2] + '/' + upstream[3], upstream[3]);
    return own ? link(text, (own[1] === 'pull' ? 'PR ' : '이슈 ') + own[2]) : make('span', {}, text.split(':').pop());
  }
  /** 하한과 상한 하나씩: 값과 근거, 확인하지 못했으면 이유. */
  function ending(name, value, found) {
    return make('small', { style: 'display:block' }, name + ' ' + (value === undefined || value === null ? '' : value + ' '), found.verified ? source(found.source) : make('span', { className: 'badge changed' }, NONE), found.verified ? null : ' ' + found.reason);
  }
  function field(item) {
    const id = 'option-' + item.name, step = item['x-step'], known = item.minimum !== undefined && item.maximum !== undefined;
    let input, slider = null;
    if (item.type === 'boolean') input = make('input', { id: id, type: 'checkbox' });
    else if (item.enum) input = make('select', { id: id }, ...item.enum.map(function (choice, index) { return new Option(choice, index); }));
    else {
      const limits = Object.fromEntries([['min', item.minimum], ['max', item.maximum], ['step', step ? step.by : 'any']].filter(function (pair) { return pair[1] !== undefined; }));
      input = make('input', Object.assign({ id: id, type: 'number', inputMode: item.type === 'integer' ? 'numeric' : 'decimal' }, limits));
      // 양 끝을 아는 옵션만 막대로도 고른다. 모르는 끝을 지어내지 않는다
      if (known) {
        slider = make('input', Object.assign({ id: id + '-slider', type: 'range', 'aria-label': item.title + ' 막대' }, limits));
        slider.addEventListener('input', function () { put(Number(slider.value)); write(); });
      }
    }
    const put = function (value) { if (value === item.default) delete changes[item.name]; else changes[item.name] = value; picked = ''; };
    input.setAttribute('aria-describedby', id + '-help ' + id + '-error');
    input.addEventListener('input', function () {
      put(item.type === 'boolean' ? input.checked : item.enum ? item.enum[+input.value] : input.value.trim() === '' ? NaN : Number(input.value));
      if (slider && Number.isFinite(input.valueAsNumber)) slider.value = input.value;
      refused = [];
      review();
    });
    const reset = make('button', { type: 'button', id: id + '-reset', 'aria-label': item.title + ' 기본값으로' }, '기본값으로');
    reset.addEventListener('click', function () { delete changes[item.name]; refused = []; write(); input.focus(); });
    const proof = item['x-evidence'];
    return make('div', { className: 'option' }, make('label', { htmlFor: id }, item.title), make('div', { className: 'control' }, slider, input),
      make('div', { className: 'spread' }, make('span', { id: id + '-state' }), reset), make('p', { id: id + '-error', className: 'bad' }),
      make('div', { id: id + '-help' }, make('small', {}, item.description),
        ...(proof.minimum ? [ending('하한', item.minimum, proof.minimum), ending('상한', item.maximum, proof.maximum)] : [])));
  }
  /** changes 를 입력 칸에 옮긴다. 칸을 다시 만들지 않아 쓰던 자리를 잃지 않는다. */
  function write() {
    rules.fields.forEach(function (item) {
      const input = $('option-' + item.name), slider = $('option-' + item.name + '-slider'), value = item.name in changes ? changes[item.name] : item.default;
      if (item.type === 'boolean') input.checked = value;
      else input.value = item.enum ? item.enum.indexOf(value) : value;
      if (slider) slider.value = value;
    });
    review();
  }
  function swap(next, id) {
    previous = { changes: changes, picked: picked };
    changes = Object.assign({}, next);
    picked = id || '';
    refused = [];
    write();
  }
  function presets(run) {
    const own = run && run.options_snapshot ? [{ id: 'same-run', label: '출발한 실행과 같은 조건', help: run.run_id + '에서 쓴 값입니다.', options: differing(run.options_snapshot), prevents: [], bounds: {} }] : [];
    return schema.presets.concat(own);
  }
  /** 고른 프리셋의 설명. 막으려는 실패 사례와 값의 근거를 보여 준다. */
  function describe(preset) {
    if (!preset) return [make('p', { className: 'muted' }, Object.keys(changes).length ? '프리셋과 다른 값입니다.' : '이 PC의 기본값입니다.')];
    const names = Object.keys(preset.bounds);
    return [make('p', { className: 'muted' }, preset.help),
      ...(preset.prevents.length ? [make('h3', {}, '막으려는 실패 사례'), make('ul', { className: 'basis' }, ...preset.prevents.map(function (item) { return make('li', {}, make('b', {}, item.case), make('small', { style: 'display:block' }, item.detail + ' ', source(item.source))); }))] : []),
      ...(names.length ? [make('h3', {}, '이 프리셋에서 지킬 범위'), make('ul', { className: 'basis' }, ...names.map(function (name) {
        const low = preset.bounds[name].min, high = preset.bounds[name].max;
        if (low.verified && high.verified && low.value === high.value) return make('li', {}, rules.byName[name].title, ending('고정', low.value, low));
        return make('li', {}, rules.byName[name].title, ending('하한', low.value, low), ending('상한', high.value, high));
      }))] : [])];
  }
  function changeList(items) {
    return make('ul', { className: 'changes' }, ...items.map(function (item) { return make('li', {}, item.label, make('b', {}, amount(item.from) + ' → ' + amount(item.to))); }));
  }
  function review() {
    const run = current(), found = settingsSchema.check(rules, changes).concat(refused), wrong = [];
    rules.fields.forEach(function (item) {
      const issue = found.find(function (one) { return one.field === item.name; }), text = issue ? issue.message : '', id = 'option-' + item.name;
      if (issue) wrong.push(item.title);
      $(id + '-error').textContent = text;
      $(id).setAttribute('aria-invalid', String(!!text));
      const changed = item.name in changes, own = run && run.options_snapshot ? run.options_snapshot[item.name] : undefined;
      $(id + '-reset').hidden = !changed;
      const chip = changed ? make('span', { className: 'badge changed' }, '변경됨: ' + amount(item.default) + ' → ' + (text ? '확인 필요' : amount(changes[item.name]))) : make('small', {}, '기본값과 같음');
      fill(id + '-state', chip, own !== undefined && own !== item.default ? make('small', {}, ' · 출발한 실행은 ' + amount(own)) : null);
    });
    const all = presets(run), equal = all.filter(function (preset) { return same(changes, differing(preset.options)); });
    const matched = equal.find(function (preset) { return preset.id === picked; }) || (Object.keys(changes).length ? equal[0] : undefined);
    const focused = document.activeElement && document.activeElement.dataset.preset;
    fill('presets', ...all.map(function (preset) {
      const button = make('button', { type: 'button', 'aria-pressed': String(preset === matched) }, preset.label);
      button.dataset.preset = preset.id;
      button.addEventListener('click', function () { swap(differing(preset.options), preset.id); });
      return button;
    }), make('span', { className: 'badge ' + (matched || !Object.keys(changes).length ? 'off' : 'changed'), style: 'align-self:center' }, matched ? '프리셋' : Object.keys(changes).length ? '사용자 지정' : '기본값'));
    if (focused) document.querySelector('[data-preset="' + focused + '"]').focus();
    fill('presetDetail', ...describe(matched));
    const items = settingsSchema.diff(rules, {}, changes), hidden = rules.fields.filter(function (item) { return item['x-advanced'] && item.name in changes; }).length;
    $('advanced').textContent = '고급 파라미터 조정' + (hidden ? ' (' + hidden + '개 바꿈)' : '');
    $('diff').textContent = items.length ? '기본값에서 ' + items.length + '개를 바꿨습니다. ' + items.map(function (item) { return item.label + ' ' + amount(item.from) + ' → ' + amount(item.to); }).join(', ') : '이 PC의 기본값과 같습니다.';
    if (!pending) { $('json').value = settingsSchema.write(rules, changes); reviewJson(); }
    $('form').disabled = pending;
    $('formLock').hidden = !pending;
    $('resetAll').disabled = pending || !items.length;
    $('undo').disabled = pending || !previous;
    const reason = !schema.trains ? '지금 엔진으로는 학습할 수 없습니다.' : pending ? 'JSON에서 고친 내용을 적용하거나 버린 뒤에 시작할 수 있습니다.' : home.work && home.work.running ? '다른 작업이 끝난 뒤에 시작할 수 있습니다.'
      : home.reference_problem ? '참조 음성을 바꿔야 학습할 수 있습니다. 녹음 점검에서 확인하세요.'
        : home.missing.length && !sameData(run) ? '먼저 녹음하세요: ' + home.missing.join(', ') : wrong.length ? '값을 확인하세요: ' + wrong.join(', ') : '';
    $('start').disabled = !!reason;
    $('startReason').textContent = reason;
    $('startReason').className = 'muted';
    emphasize();
  }
  /** JSON 칸을 다시 읽는다. 폼과 다르면 pending 이고, 적용할 때까지 폼을 잠근다. */
  function reviewJson() {
    const text = $('json').value, found = settingsSchema.read(rules, text), items = found.values && !found.issues.length ? settingsSchema.diff(rules, changes, found.values) : [];
    const lines = text.split('\n'), bad = new Set(found.issues.map(function (issue) { return issue.line; }));
    fill('gutter', ...lines.flatMap(function (_, index) { return [index ? '\n' : '', bad.has(index + 1) ? make('b', {}, index + 1) : String(index + 1)]; }));
    $('json').style.height = Math.max(8, lines.length) * 21 + 22 + 'px';
    $('json').setAttribute('aria-invalid', String(pending && !!found.issues.length));
    $('jsonStatus').className = !pending ? 'muted' : found.issues.length ? 'bad' : '';
    $('jsonStatus').textContent = !pending ? found.issues.length ? '입력 칸에 고칠 값이 있습니다.' : '입력 칸과 같습니다.'
      : found.issues.length ? '고칠 곳이 ' + found.issues.length + '군데 있습니다. 고쳐야 적용할 수 있습니다.' : items.length ? '적용하면 ' + items.length + '개가 바뀝니다. 적지 않은 항목은 기본값이 됩니다.' : '글만 다르고 값은 같습니다.';
    fill('jsonIssues', ...found.issues.map(function (issue) {
      const button = make('button', { type: 'button' }, make('b', {}, issue.line + '번째 줄' + (issue.field === null ? '' : ' · ' + (rules.byName[issue.field] ? rules.byName[issue.field].title : '"' + issue.field + '"'))), ' ' + issue.message);
      button.addEventListener('click', function () { $('json').focus(); $('json').setSelectionRange(issue.start, issue.end); });
      return make('li', {}, button);
    }));
    fill('jsonDiff', pending && items.length ? changeList(items) : null);
    $('jsonActions').hidden = !pending;
    $('applyJson').disabled = !!found.issues.length;
    return found;
  }
  /** 조건만 바꿔 비교하려면 데이터가 같아야 한다. 스냅샷이 남아 있을 때만 고를 수 있다. */
  function sameData(run) { return !!run && run.dataset_ready && $('sameData').checked; }
  function renderData(run) {
    $('dataRow').hidden = !run;
    if (!run) return;
    if (dataFor !== run.run_id) { dataFor = run.run_id; $('sameData').checked = run.dataset_ready; }
    $('sameData').disabled = !run.dataset_ready;
    $('sameDataHelp').textContent = !run.dataset_ready ? '이 실행의 데이터가 남아 있지 않아 지금 녹음으로 학습합니다.'
      : $('sameData').checked ? run.dataset_id + '을 그대로 씁니다. 그 뒤에 한 녹음은 들어가지 않습니다.' : '지금까지 한 녹음을 검사해 새 데이터로 학습합니다.';
  }
  function renderSettings() {
    const run = current();
    $('origin').textContent = run ? run.run_id + '에서 출발해 새로 학습합니다. 원래 기록은 바뀌지 않습니다.' : '첫 학습의 조건입니다.';
    if (!$('mainFields').children.length && !$('fields').children.length) {
      fill('mainFields', ...rules.fields.filter(function (item) { return !item['x-advanced']; }).map(field));
      fill('fields', ...rules.fields.filter(function (item) { return item['x-advanced']; }).map(field));
      $('advanced').hidden = !$('fields').children.length;
    }
    renderData(run);
    if ($('settings').contains(document.activeElement)) review(); else write();
  }
  async function start() {
    const run = current(), body = { engine: schema.engine_id, options: changes }, items = settingsSchema.diff(rules, {}, changes);
    if (run) body.parent_run_id = run.run_id;
    if (sameData(run)) body.dataset_id = run.dataset_id;
    if (!await confirmed('학습하는 동안 합성은 쉽니다. ' + (sameData(run) ? run.dataset_id + '을 그대로 씁니다. ' : '지금까지 한 녹음으로 학습합니다. ') + (items.length ? '기본값에서 바꾼 조건은 아래와 같습니다.' : '조건은 모두 기본값입니다.'), '새 학습을 시작할까요?', '학습 시작', items)) return;
    $('start').disabled = true;
    try {
      await post('/api/train', body);
      go('history', {}, true);
      say('학습을 시작했습니다. 준비가 끝나면 아래 기록에 나타납니다.');
      await refresh();
    } catch (error) {
      refused = (error.issues || []).filter(function (issue) { return rules.byName[issue.field]; });
      review();
      $('startReason').textContent = error.message;
      $('startReason').className = 'bad';
    }
  }

  // --- 실행 상세 ---

  function renderDrawer(run) {
    fill('drawerTitle', run ? run.run_id + ' ' : '실행 상세', run ? badge(reading(run)) : null);
    renderPane();
  }
  function renderPane() {
    Object.entries(PANES).forEach(function ([name, panel]) {
      $('pane-' + name).setAttribute('aria-selected', String(name === pane));
      $('pane-' + name).tabIndex = name === pane ? 0 : -1;
      $(panel).hidden = name !== pane;
    });
    if (pane === 'log') renderLog();
    if (pane === 'epochs') renderEpochs();
    emphasize();
  }
  function renderEpochs() {
    const run = current();
    if (!run) { fill('epochs', make('p', { className: 'muted' }, '아직 실행이 없습니다.')); return; }
    epochs.render($('epochs'), {
      make: make, run: run.run_id, working: !!home.work && home.work.running, confirmed: confirmed, changed: refresh,
      current: function () { return pane === 'epochs' && asked().view === 'experiments' && (current() || {}).run_id === run.run_id; },
      evaluate: function (model) { go('release', { model: model }, true); }
    });
  }
  async function renderLog() {
    const run = current();
    if (!run) { fill('facts'); $('logText').textContent = '아직 실행이 없습니다.'; return; }
    fill('facts', ...[['데이터셋', run.dataset_id || NONE], ['출발한 실행', run.parent_run_id || '없음'],
      ['걸린 시간', run.steps.length ? minutes(run.total_seconds) : NONE], ['GPU 메모리 최고', run.peak_mib ? run.peak_mib.toLocaleString() + ' MiB' : NONE]]
      .map(function ([name, value]) { return make('div', {}, make('dt', {}, name), make('dd', {}, value)); }));
    let text;
    try { text = (await studio.json('/api/runs/' + encodeURIComponent(run.run_id))).log_tail; } catch (error) { text = error.message; }
    if ((current() || {}).run_id === run.run_id) $('logText').textContent = (Array.isArray(text) ? text.join('\n') : text) || '남은 로그가 없습니다.';
  }
  function openPane(name) { pane = name; renderPane(); toggleDrawer(true); $('pane-' + name).focus({ preventScroll: true }); }
  /** 넓은 화면에서는 늘 보이고(CSS), 좁은 화면에서만 여닫는다. */
  function toggleDrawer(open) {
    document.body.classList.toggle('drawer-open', open);
    $('openDrawer').setAttribute('aria-expanded', String(open));
    emphasize();
  }

  // --- 평가·배포 ---

  /** 지금 배포할 수 없는 가장 앞선 이유 하나. 화면이 모르는 이유는 서버의 말을 그대로 옮긴다. */
  function why(model, gate, busy) {
    if (busy) return '다른 작업이 끝난 뒤에 배포할 수 있습니다.';
    if (gate.deploy_ready) return '평가와 승인이 끝나 배포할 수 있습니다.';
    if (model.id === home.serving.prod) return '이미 운영 중인 모델입니다.';
    if (!model.gate) return '자동 평가를 통과해야 배포할 수 있습니다.';
    if (!model.gate.passed) return '자동 평가에서 탈락해 배포할 수 없습니다.';
    return /청취 승인 기록이 없다/.test(gate.deploy_reasons[0]) ? '직접 듣고 승인해야 배포할 수 있습니다. 평가·배포 화면에서 승인합니다.' : gate.deploy_reasons.join(' ');
  }
  async function deploy(model) {
    if (await confirmed((home.serving.prod || '없음') + ' → ' + model + '. 모든 요청을 새 모델이 읽습니다. 나중에 되돌릴 수 있습니다.')) act('/api/models/' + encodeURIComponent(model) + '/promote', model + ' 모델로 바꿨습니다.');
  }
  async function renderRelease() {
    const wanted = asked().model, models = home.models;
    const chosen = models.find(function (model) { return model.id === wanted; }) || models.find(function (model) { return model.id !== home.serving.prod; }) || models[0];
    fill('target', ...models.map(function (model) { return new Option(model.id + (model.id === home.serving.prod ? ' (prod)' : ''), model.id, false, model === chosen); }));
    const back = home.serving.canary ? '일부 배포 멈추기' : home.serving.previous_prod ? home.serving.previous_prod + '로 되돌리기' : '';
    $('rollback').hidden = !back;
    $('rollback').textContent = back;
    $('deploy').disabled = true;
    $('listen').hidden = true;
    $('evaluate').hidden = true;
    if (!chosen) return fill('verdict', '등록된 모델이 없습니다.');
    let gate;
    try { gate = await studio.json('/api/models/' + encodeURIComponent(chosen.id) + '/gate'); }
    catch (error) { $('deployReason').textContent = error.message; return; }
    if (asked().view !== 'release' || $('target').value !== chosen.id) return;
    const live = chosen.id === home.serving.prod, busy = !!home.work && home.work.running;
    const judged = !chosen.gate ? ['평가 전', ''] : chosen.gate.passed ? ['통과', 'good'] : ['탈락', 'bad'];
    fill('verdict', make('p', {}, '자동 평가 ', make('span', { className: 'badge ' + judged[1] }, judged[0]), ' 청취 승인 ',
      make('span', { className: 'badge ' + (chosen.approved ? 'good' : '') }, chosen.approved ? '완료' : '아직')),
      chosen.gate && !chosen.gate.passed ? make('p', { className: 'muted' }, (chosen.gate.reasons || []).join(' / ')) : null);
    $('listen').hidden = live || chosen.approved || !chosen.gate || !chosen.gate.passed || !chosen.current;
    $('listen').href = '/eval/?model=' + encodeURIComponent(chosen.id);
    $('evaluate').hidden = live || !chosen.trained;
    $('evaluate').disabled = busy;
    $('deploy').disabled = !gate.deploy_ready || busy;
    $('deployReason').textContent = why(chosen, gate, busy);
    emphasize();
  }
  function confirmed(text, title, action, items) {
    return new Promise(function (resolve) {
      const box = $('confirm');
      $('confirmTitle').textContent = title || '바꾸기 전에 확인하세요';
      $('confirmOk').textContent = action || '바꾸기';
      fill('confirmText', text, items && items.length ? changeList(items) : null);
      box.returnValue = '';
      box.onclose = function () { emphasize(); resolve(box.returnValue === 'ok'); };
      box.showModal();
      emphasize();
    });
  }
  async function act(path, done, body) {
    try { await post(path, body); say(done); } catch (error) { say(error.message, true); }
    drawn = summarized = '';  // 대본처럼 상태 요약에 나오지 않는 것이 바뀌었을 수 있다
    await refresh();
  }

  // --- 불러오기 ---

  function render() {
    if (!home || !schema) return;
    const prod = home.models.find(function (model) { return model.id === home.serving.prod; });
    $('live').hidden = !prod;
    $('live').textContent = prod ? 'prod: ' + prod.id + ' · ' + prod.model_profile : '';
    const busy = home.work && home.work.running;
    fill('place', make('b', { className: busy || home.missing.length ? '' : 'good' }, busy ? '작업 중' : home.missing.length ? '녹음이 더 필요함' : '학습할 수 있음'), make('br'), location.host);
    const view = asked().view;
    if (view === 'check') renderCheck();
    if (view === 'settings') renderSettings();
    if (view === 'history') renderHistory();
    if (view === 'experiments') renderExperiment();
    if (view === 'release') renderRelease();
    emphasize();
  }
  async function refresh() {
    if (polling) return;
    polling = true;
    try {
      const found = await Promise.all([studio.json('/api/runs'), studio.json('/api/studio'), schema || studio.json('/api/training/schema'),
        studio.json('/api/dataset').then(function (data) { return data.snapshots; }, function (error) { if (error.status === 401) throw error; return null; })]);
      $('tokenForm').hidden = true;
      if (/^컨테이너|^토큰/.test($('notice').textContent)) say('');
      const work = found[1].work;
      if (work && !work.running && work.code && home && home.work && home.work.running) say('작업이 끝까지 가지 못했습니다. ' + (work.lines[work.lines.length - 1] || ''), true);
      const key = JSON.stringify([found[0], Object.assign({}, found[1], { work: work && [work.running, work.code, asked().view === 'history' && work.lines] }), found[3]]);
      runs = found[0].runs; home = found[1]; schema = found[2]; snapshots = found[3];
      rules = rules || settingsSchema.compile(schema.json_schema, schema.engine_id);
      if (key !== drawn) { drawn = key; render(); }
    } catch (error) {
      $('tokenForm').hidden = error.status !== 401;
      say(error.status === 401 ? '토큰이 필요합니다.' : '컨테이너에서 기록을 읽지 못했습니다. ' + error.message, true);
    } finally { polling = false; }
  }

  document.querySelectorAll('.rail [role="tab"]').forEach(function (tab, index, tabs) {
    tab.addEventListener('click', function () { go(VIEWS[index]); });
    tab.addEventListener('keydown', function (event) {
      const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
      if (!step) return;
      event.preventDefault();
      go(VIEWS[(index + step + tabs.length) % tabs.length], {}, true);
    });
  });
  $('prepare').addEventListener('click', function () { go('settings', {}, true); });
  $('toSettings').addEventListener('click', function () {
    const run = current(), own = run && presets(run).find(function (preset) { return preset.id === 'same-run'; });
    if (own && !pending) { previous = { changes: changes, picked: picked }; changes = own.options; picked = 'same-run'; refused = []; }
    go('settings', run ? { run: run.run_id } : {}, true);
    if (run && !own) say('이 실행은 조건이 기록되지 않아 기본값에서 시작합니다.');
  });
  $('checkNext').addEventListener('click', function (event) {
    if (!$('checkNext').getAttribute('href').startsWith('/lab/')) return;
    event.preventDefault();
    go('settings', {}, true);
  });
  $('stop').addEventListener('click', async function () { if (await confirmed('하던 작업을 멈춥니다. 멈춘 학습은 이어서 할 수 없습니다.', '작업을 멈출까요?', '멈추기')) act('/api/stop', '작업을 멈췄습니다.'); });
  $('json').addEventListener('input', function () {
    pending = $('json').value !== settingsSchema.write(rules, changes);
    reviewJson();
    review();
  });
  $('json').addEventListener('scroll', function () { $('gutter').scrollTop = $('json').scrollTop; });
  $('applyJson').addEventListener('click', function () {
    const found = reviewJson();
    if (found.issues.length) return;
    pending = false;
    swap(differing(found.values));
    $('json').focus();
  });
  $('dropJson').addEventListener('click', function () { pending = false; review(); $('json').focus(); });
  $('undo').addEventListener('click', function () { const back = previous; previous = { changes: changes, picked: picked }; changes = back.changes; picked = back.picked; refused = []; write(); });
  $('closeSheet').addEventListener('click', closeSheet);
  $('openDrawer').addEventListener('click', function () { toggleDrawer(true); $('closeDrawer').focus({ preventScroll: true }); });
  $('closeDrawer').addEventListener('click', function () { toggleDrawer(false); $('openDrawer').focus(); });
  $('advanced').addEventListener('click', function () {
    $('fields').hidden = !$('fields').hidden;
    $('advanced').setAttribute('aria-expanded', String(!$('fields').hidden));
  });
  $('start').addEventListener('click', start);
  $('runSelect').addEventListener('change', function () { choose($('runSelect').value); });
  $('baseline').addEventListener('change', function () { player.pause(); compare(current()); });
  Object.keys(PANES).forEach(function (name, index, names) {
    $('pane-' + name).addEventListener('click', function () { pane = name; renderPane(); });
    $('pane-' + name).addEventListener('keydown', function (event) {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (step) openPane(names[(index + step + names.length) % names.length]);
    });
  });
  $('openLog').addEventListener('click', function () { openPane('log'); });
  $('sameData').addEventListener('change', function () { renderData(current()); review(); });
  $('resetAll').addEventListener('click', function () { swap({}); $('undo').focus(); });
  ['playBaseline', 'playRun'].forEach(function (id) { $(id).addEventListener('click', function () { play($(id)); }); });
  ['pause', 'ended'].forEach(function (kind) { player.addEventListener(kind, function () { ['playBaseline', 'playRun'].forEach(function (id) { $(id).textContent = $(id).textContent.replace('■', '▶'); }); }); });
  $('again').addEventListener('click', function () { act('/api/models/' + encodeURIComponent(current().run_id) + '/evaluate', '자동 평가를 시작했습니다.'); });
  $('canary').addEventListener('click', async function () {
    const model = current().run_id;
    if (await confirmed(model + '. 요청의 10%를 이 모델이 읽습니다. 평가·배포 화면에서 멈출 수 있습니다.')) act('/api/models/' + encodeURIComponent(model) + '/canary', model + ' 모델을 10%로 내보냈습니다.', { weight: 10 });
  });
  $('use').addEventListener('click', function () { deploy(current().run_id); });
  $('target').addEventListener('change', function () { history.replaceState(null, '', '/lab/?' + new URLSearchParams({ view: 'release', model: $('target').value })); render(); });
  $('evaluate').addEventListener('click', function () { act('/api/models/' + encodeURIComponent($('target').value) + '/evaluate', '자동 평가를 시작했습니다.'); });
  $('deploy').addEventListener('click', function () { deploy($('target').value); });
  $('rollback').addEventListener('click', async function () {
    if (await confirmed($('rollback').textContent + '. 서비스하는 모델이 바뀝니다.')) act('/api/rollback', '되돌렸습니다.');
  });
  async function speak(text) {
    const catalog = await studio.json('/api/engines');
    const real = catalog.engines.find(function (item) { return item.engine_id !== 'mock'; }) || catalog.engines[0];
    const reply = await studio.call('/v1/synthesize', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text: text, engine: real.engine_id, style: real.capabilities.default_style || '' }) });
    return URL.createObjectURL(await reply.blob());
  }
  $('synthForm').addEventListener('submit', async function (event) {
    event.preventDefault();
    $('speak').disabled = true;
    $('synthStatus').textContent = '읽는 중…';
    try {
      $('player').src = await speak($('text').value);
      $('player').hidden = false;
      $('synthStatus').textContent = '다 읽었습니다.';
    } catch (error) { $('synthStatus').textContent = error.message; }
    $('speak').disabled = false;
  });
  $('quick').addEventListener('submit', async function (event) {
    event.preventDefault();
    const button = $('quick').querySelector('button');
    button.disabled = true;
    say('읽는 중…');
    try { player.pause(); player.src = await speak($('quickText').value); await player.play(); say('지금 운영 중인 모델이 읽고 있습니다.'); } catch (error) { say(error.message, true); }
    button.disabled = false;
  });
  $('tokenForm').addEventListener('submit', function (event) { event.preventDefault(); studio.setToken($('tokenInput').value); refresh(); });
  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape' || $('confirm').open) return;
    if (document.body.classList.contains('drawer-open')) { if ($('closeDrawer').getClientRects().length) $('closeDrawer').click(); } else if (!$('sheet').hidden) closeSheet();
  });
  window.addEventListener('popstate', show);
  show();
  refresh();
  setInterval(function () { if (document.visibilityState === 'visible') refresh(); }, 3000);
})();
