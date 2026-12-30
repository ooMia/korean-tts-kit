/* 한 실행이 남긴 중간 결과를 비교하고, 들어 보고, 새 후보로 만든다. 통합 워크벤치의 실험 비교 화면이 쓴다.
   비교와 미리듣기는 GPU 를 써서 그동안 합성이 쉰다. 모두 사람이 누를 때만 한다. */
'use strict';
const epochs = (function () {
  const HEARD = { checkpoint_ok: ['쓸 만함', 'good'], checkpoint_bad: ['나쁨', 'bad'] };
  let shown = '', busy = '';

  function verdict(row) {
    return row.epoch === null ? ['비교 기준', 'off'] : row.suggested ? ['들어 볼 것', 'good'] : row.excluded ? ['제외', 'bad'] : ['순위 밖', 'off'];
  }
  function flags(row) {
    const why = {};
    row.flagged.forEach(function (item) { why[item.why] = (why[item.why] || 0) + 1; });
    return Object.entries(why).map(function ([name, count]) { return name + ' ' + count; }).join(', ');
  }
  function measured(found) {
    return [typeof found.rms_dbfs === 'number' ? '음량 ' + found.rms_dbfs.toFixed(1) + 'dBFS' : '', typeof found.audio_sec === 'number' ? found.audio_sec.toFixed(1) + '초' : '',
      typeof found.high_ratio_db === 'number' ? '고역 ' + found.high_ratio_db.toFixed(1) + 'dB' + (typeof found.base_high_ratio_db === 'number' ? '(기준 ' + found.base_high_ratio_db.toFixed(1) + ')' : '') : '']
      .filter(Boolean).join(' · ') || '측정값 없음';
  }

  /** hooks: make, run, working(다른 작업 중인지), current()(아직 이 실행을 보고 있는지), confirmed(text), evaluate(model), changed() */
  async function render(box, hooks) {
    const make = hooks.make, run = hooks.run;
    let list, found = null;
    try {
      list = await runCheckpoints.list(run);
      if (list.comparable) found = await runCheckpoints.comparison(run);
    } catch (error) {
      if (hooks.current()) { shown = ''; box.replaceChildren(make('p', { className: 'bad' }, '중간 결과를 읽지 못했습니다. ' + error.message)); }
      return;
    }
    const key = JSON.stringify([run, list, found, hooks.working]);
    if (!hooks.current() || busy || key === shown && box.children.length) return;
    shown = key;
    const result = make('div', { id: 'epochResult', role: 'status' });

    async function work(message, action) {
      busy = run;
      box.querySelectorAll('button').forEach(function (button) { button.disabled = true; });
      result.replaceChildren(make('p', { className: 'muted' }, message));
      result.scrollIntoView({ block: 'nearest' });
      let nodes;
      try { nodes = await action(); } catch (error) { nodes = [make('p', { className: 'bad' }, error.message)]; }
      busy = '';
      result.replaceChildren(...nodes);
      box.querySelectorAll('button').forEach(function (button) { button.disabled = button.dataset.unusable === 'true'; });
      result.scrollIntoView({ block: 'nearest' });
    }
    function preview(pair) {
      return work(pair.label + ' 결과로 읽는 중입니다. 그동안 합성은 쉽니다.', async function () {
        const probe = (await runCheckpoints.preview(run, pair.id)).probe || {};
        const nodes = [make('h3', {}, pair.label + ' 미리듣기')];
        if (probe.error) nodes.push(make('p', { className: 'bad' }, '읽지 못했습니다. 이 결과가 나쁘다는 뜻은 아닙니다. 다시 눌러 보세요. ' + probe.error));
        (probe.preview || []).forEach(function (item) {
          const [text, look] = HEARD[item.result] || ['판정 안 함', 'off'];
          nodes.push(make('p', {}, make('span', { className: 'badge ' + look }, text), make('small', {}, ' ' + item.sentence + ' · ' + measured(item.measured || {}))));
          if (item.audio_wav_base64) nodes.push(make('audio', { controls: true, src: 'data:audio/wav;base64,' + item.audio_wav_base64 }));
        });
        return nodes;
      });
    }
    async function adopt(pair) {
      if (!await hooks.confirmed(pair.label + ' 결과를 새 후보 모델로 등록합니다. 원래 모델과 서비스는 그대로이고, 새 후보는 자동 평가부터 거칩니다.')) return;
      await work('새 후보로 등록하는 중입니다.', async function () {
        const made = await runCheckpoints.rewind(run, pair.id);
        const next = make('button', { type: 'button' }, '이 후보를 평가·배포에서 열기');
        next.addEventListener('click', function () { hooks.evaluate(made.model_id); });
        hooks.changed();
        return [make('p', { className: 'good' }, '새 후보 ' + made.model_id + '를 만들었습니다.'), next];
      });
    }
    function buttons(pair) {
      return make('div', { className: 'actions' }, ...[['미리듣기', preview], ['후보로 만들기', adopt]].map(function ([label, action]) {
        const button = make('button', { type: 'button', 'aria-label': pair.label + ' ' + label, disabled: hooks.working || !pair.usable }, label);
        button.dataset.unusable = String(!pair.usable);
        button.addEventListener('click', function () { action(pair); });
        return button;
      }));
    }

    const pairs = Object.fromEntries((list.pairs || []).map(function (pair) {
      return [pair.pair_id, { id: pair.pair_id, usable: !!pair.sha_ok, label: '진행 ' + Math.round((pair.progress || 0) * 100) + '%', broken: pair.sha_ok ? '' : pair.files_present ? '파일이 처음 저장한 것과 다릅니다.' : '파일이 없습니다.' }];
    }));
    const nodes = [], rows = found && found.comparison ? found.comparison.rows : [];
    if (list.comparable) {
      const job = found.work, last = job && job.lines && job.lines.length ? job.lines[job.lines.length - 1] : '', running = !!job && job.running;
      const failed = !!job && !running && !job.stopped && job.code !== 0;
      const start = make('button', { type: 'button', id: 'compareEpochs', disabled: hooks.working || running }, rows.length ? '다시 비교하기' : '에포크 비교하기');
      start.dataset.unusable = 'false';
      start.addEventListener('click', function () {
        work('비교를 시작했습니다. 받아쓰기까지 오래 걸릴 수 있습니다.', async function () { await runCheckpoints.compare(run); shown = ''; hooks.changed(); return []; });
      });
      nodes.push(make('p', { className: 'muted' }, '평가 문장을 에포크마다 읽혀 받아쓰기 오류율과 이상한 소리를 셉니다. 숫자로 들을 것을 줄이고, 억양은 듣고 고릅니다.'),
        make('div', { className: 'actions' }, start),
        make('p', { className: failed ? 'bad' : 'muted' }, running ? '비교하는 중: ' + (last || '준비') : failed ? '비교하지 못했습니다. ' + last : rows.length ? '' : '아직 비교하지 않았습니다.'));
    }
    rows.forEach(function (row) {
      const [text, look] = verdict(row), pair = pairs[row.pair_id];
      const name = row.epoch === null ? '학습 전 모델' : '말투 ' + row.epoch + '회';
      nodes.push(make('div', { className: 'option' }, make('div', { className: 'spread' }, make('b', {}, name), make('span', { className: 'badge ' + look }, text)),
        make('small', {}, '오류율 ' + (row.cer === null ? '재지 않음' : row.cer + '%') + (row.confirm && row.confirm.cer !== null ? ' (확인 ' + row.confirm.cer + '%)' : '') +
          ' · 이상한 소리 ' + row.flagged.length + (row.flagged.length ? '(' + flags(row) + ')' : '') + ' · 길이 비율 ' + (row.length_ratio === null ? '재지 않음' : row.length_ratio) +
          (row.token_loss === null || row.token_loss === undefined ? '' : ' · 토큰 손실(참고) ' + row.token_loss)),
        row.excluded ? make('p', { className: 'muted' }, row.excluded) : null, pair ? buttons(Object.assign({}, pair, { label: name })) : null));
    });
    const rest = Object.values(pairs).filter(function (pair) { return !rows.some(function (row) { return row.pair_id === pair.id; }); });
    if (rest.length) nodes.push(make('h3', {}, '중간 결과'), ...rest.map(function (pair) {
      return make('div', { className: 'option' }, make('b', {}, pair.label), pair.broken ? make('p', { className: 'bad' }, pair.broken) : null, buttons(pair));
    }));
    if (!nodes.length) nodes.push(make('p', { className: 'muted' }, '이 실행은 중간 결과를 남기지 않았습니다. 저장 간격을 1로 두고 학습하면 비교할 수 있습니다.'));
    box.replaceChildren(...nodes, result);
  }
  return { render: render };
})();
