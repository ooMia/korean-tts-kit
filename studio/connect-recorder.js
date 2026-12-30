/* 녹음기를 통합 화면에 잇는다. 대본을 서버에서 받고, 저장을 누른 녹음을 서버로 보낸다.

   실제로 한 문장씩 계속 녹음하는 동선에 맞춰 배치와 상태를 정리한다.
   - 지금 읽을 대본을 녹음 버튼 바로 위에 크게 보여 준다.
   - 다 읽고 멈추면 방금 녹음을 바로 들려주고, 저장 버튼은 "저장하고 다음 문장"으로 동작한다.
   - 대본 목록에 미녹음 / 초안 있음 / 반영 완료 배지를 붙이고, 위에 "N / M 반영 완료" 와 진행 막대를 둔다.
     "미완료 문장만 보기" 와 "다음 미완료로" 로 빠진 문장을 바로 찾아간다.
   - 문장마다 저장한 take 를 모아 보여 주고, 그중 어느 한 개가 데이터에 반영됐는지(★ 반영됨)를 표시한다.
     다른 take 를 반영으로 바꾸거나 그 take 를 들을 수 있다.
   - 마지막으로 보던 문장과 필터는 브라우저 저장소에 남겨, 다른 탭을 다녀오거나 새로 고쳐도 그 자리에서 이어 간다.
   - 키보드: Space 녹음 시작·중지, Enter 저장하고 다음 문장.
   - 통합 화면에서 쓰지 않는 방 체크·합성 비교 패널·목적/화자/라이선스 칸은 숨긴다.
   파일로 혼자 여는 방식에는 이 스크립트가 붙지 않으므로 그대로 남는다. */
'use strict';
(function () {
  const KINDS = { ref: '참조 음성', eval: '평가 문장', train: '학습 문장' };
  const STATUS = {
    done: { label: '반영 완료', className: 'st-done' },
    draft: { label: '초안 있음', className: 'st-draft' },
    none: { label: '미녹음', className: 'st-none' },
  };
  const asked = new URLSearchParams(location.search).get('set');
  const kind = KINDS[asked] ? asked : 'train';
  const STORE = 'korean-tts-kit-recorder-v1-' + kind;
  const $ = function (id) { return document.getElementById(id); };
  const notice = $('envNotice');
  const status = document.createElement('div');
  let prompts = [];
  let recorded = [];
  let takes = {}; // 서버가 준 문장별 take 목록
  let reference = null; // 지금 쓰는 참조 음성 {file, text, duration_sec, source}. 참조 화면에서만 받는다
  let current = null; // 지금 화면에 있는 문장
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(STORE) || '{}') || {}; } catch (error) { saved = {}; }
  if (typeof uiState !== 'undefined') { // Phase 1: korean-tts-kit-ui-v1 에서도 읽는다(예전 키 호환 포함)
    const shared = uiState.sentence(kind);
    if (shared && shared.prompt_id) saved = { prompt_id: shared.prompt_id, filter: !!shared.filter };
    else if (shared && shared.filter) saved.filter = true;
  }
  let filter = !!saved.filter; // 미완료 문장만 보기

  function say(message, failed) {
    status.textContent = message;
    status.style.color = failed ? '#b42318' : '';
    $('recordStatus').textContent = message;
  }

  function remember(promptId) {
    saved = { prompt_id: promptId || saved.prompt_id || '', filter: filter };
    try { localStorage.setItem(STORE, JSON.stringify(saved)); } catch (error) { /* 저장소를 못 쓰면 이 화면에서만 기억한다 */ }
    if (typeof uiState !== 'undefined') uiState.rememberSentence(kind, saved.prompt_id, filter);
  }

  function doneCount() {
    return prompts.filter(function (p) { return recorded.includes(p.prompt_id); }).length;
  }

  function progress() {
    return KINDS[kind] + ' ' + doneCount() + ' / ' + prompts.length + ' 반영 완료';
  }

  function stateOf(prompt) {
    if (recorded.includes(prompt.prompt_id)) return 'done';
    if ((takes[prompt.prompt_id] || []).length) return 'draft';
    return 'none';
  }

  // --- 배치: 읽고 → 녹음하고 → 듣고 → 저장하고 다음 문장 ---
  const style = document.createElement('style');
  style.textContent = [
    '.studio-prompt { margin: 2px 0 12px; padding: 14px 16px; border-radius: 10px; background: #eef3ff; border: 1px solid #c7d6fb; }',
    '.studio-prompt .meta { display: flex; justify-content: space-between; gap: 8px; font-size: 0.8rem; color: #3c5a9a; margin-bottom: 6px; flex-wrap: wrap; }',
    '.studio-prompt .text { font-size: 1.5rem; font-weight: 700; line-height: 1.5; }',
    '.studio-keys { color: #5d6b7a; font-size: 0.84rem; margin: 6px 0 0; }',
    '.studio-progress { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin: 6px 0 3px; }',
    '.studio-bar { flex: 1 1 140px; min-width: 110px; height: 8px; background: #dfe6f5; border-radius: 999px; overflow: hidden; }',
    '.studio-bar-fill { height: 100%; background: #2457d6; border-radius: 999px; transition: width 0.2s; }',
    '.studio-toggle { display: inline-flex; align-items: center; gap: 4px; font-size: 0.86rem; cursor: pointer; }',
    '.studio-list { max-height: 320px; }',
    '.studio-badge { font-size: 0.72rem; padding: 2px 8px; border-radius: 999px; font-weight: 700; white-space: nowrap; flex: 0 0 auto; }',
    '.st-done { background: #dcfce7; color: #157347; }',
    '.st-draft { background: #fef3c7; color: #92400e; }',
    '.st-none { background: #eceff3; color: #5d6b7a; }',
    '.studio-take { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; padding: 8px 10px; border: 1px solid var(--line); border-radius: 10px; margin-top: 8px; }',
    '.studio-take.adopted { border-color: #86efac; background: #f0fdf4; }',
    '.studio-take .take-name { font-weight: 700; }',
    '.studio-take .take-meta { color: #5d6b7a; font-size: 0.84rem; }',
    '.studio-takes-empty { color: #5d6b7a; font-size: 0.88rem; margin: 8px 0 0; }',
  ].join('\n');
  document.head.appendChild(style);

  const recordCard = $('recordBtn').closest('section');
  recordCard.style.order = '-1'; // 녹음 카드를 맨 앞에 둔다
  $('roomTitle').closest('section').style.display = 'none';
  $('exampleTitle').closest('section').style.display = 'none';
  // 목적·화자·라이선스는 서버가 정한다. .row 가 display:flex 라 hidden 속성만으로는 숨겨지지 않는다
  $('speakerInput').closest('.row').style.display = 'none';
  $('promptFileBtn').closest('.row').style.display = 'none';
  $('downloadManifestBtn').closest('.row').style.display = 'none';
  // 화면에 남긴 세 카드의 번호를 순서대로 다시 매기고, 대본 카드 안내를 통합 화면에 맞춘다
  [['recordTitle', '1'], ['promptTitle', '2'], ['historyTitle', '3']].forEach(function (pair) {
    const step = $(pair[0]).querySelector('.step');
    if (step) step.textContent = pair[1];
  });
  const promptSub = $('promptTitle').closest('section').querySelector('.sub');
  if (promptSub) promptSub.textContent = '서버에서 받은 대본 목록입니다. 문장을 누르면 그 문장으로 넘어갑니다.';
  const historySub = $('historyTitle').closest('section').querySelector('.sub');
  if (historySub) historySub.textContent = '이 문장에 저장된 녹음(take)입니다. ★ 반영됨 한 개가 지금 데이터에 반영되고, 다른 take 를 반영으로 바꿀 수 있습니다.';

  // --- 읽을 대본 상자 (녹음 버튼 위) ---
  const promptBox = document.createElement('div');
  promptBox.className = 'studio-prompt';
  promptBox.id = 'studioPrompt';
  const promptMeta = document.createElement('div');
  promptMeta.className = 'meta';
  const promptText = document.createElement('div');
  promptText.className = 'text';
  promptText.textContent = '대본을 불러오는 중…';
  promptBox.appendChild(promptMeta);
  promptBox.appendChild(promptText);
  const meter = recordCard.querySelector('.meter-wrap');
  recordCard.insertBefore(promptBox, meter || recordCard.querySelector('.record-row'));

  const keys = document.createElement('p');
  keys.className = 'studio-keys';
  keys.textContent = '키보드: Space 녹음 시작·중지 · Enter 저장하고 다음 문장';
  $('recordTimer').closest('.record-row').after(keys);

  // --- 결과 패널: 듣기 → 저장 순으로 먼저 ---
  const resultPanel = $('resultPanel');
  const actionRow = $('saveWavBtn').closest('.row');
  resultPanel.insertBefore($('resultAudio'), $('resultAcceptedNote'));
  resultPanel.insertBefore(actionRow, $('resultAcceptedNote'));
  $('saveWavBtn').textContent = kind === 'ref' ? '저장' : '저장하고 다음 문장';
  $('nextAfterBtn').textContent = '건너뛰기 →';

  const resultAudio = $('resultAudio');
  new MutationObserver(function () {
    if (resultAudio.getAttribute('src')) resultAudio.play().catch(function () {});
  }).observe(resultAudio, { attributes: true, attributeFilter: ['src'] });

  // --- 상단: 진행률 · 미완료 필터 · 다음 미완료 ---
  notice.replaceChildren(status);
  const progressBox = document.createElement('div');
  progressBox.className = 'studio-progress';
  const progressText = document.createElement('strong');
  const progressBar = document.createElement('div');
  progressBar.className = 'studio-bar';
  const progressFill = document.createElement('div');
  progressFill.className = 'studio-bar-fill';
  progressBar.appendChild(progressFill);
  progressBox.append(progressText, progressBar);
  let filterBox = null;
  let nextMissingBtn = null;
  if (kind !== 'ref') {
    const filterLabel = document.createElement('label');
    filterLabel.className = 'studio-toggle';
    filterBox = document.createElement('input');
    filterBox.type = 'checkbox';
    filterBox.id = 'studioUnfinishedOnly';
    filterBox.checked = filter;
    filterBox.addEventListener('change', function () { filter = filterBox.checked; remember(); renderList(); });
    filterLabel.appendChild(filterBox);
    filterLabel.appendChild(document.createTextNode(' 미완료 문장만 보기'));
    nextMissingBtn = document.createElement('button');
    nextMissingBtn.type = 'button';
    nextMissingBtn.className = 'small';
    nextMissingBtn.textContent = '다음 미완료로 →';
    nextMissingBtn.addEventListener('click', nextUnfinished);
    progressBox.append(filterLabel, nextMissingBtn);
  }
  notice.appendChild(progressBox);
  const back = document.createElement('a');
  back.href = '/';
  back.textContent = '← 통합 화면으로';
  notice.appendChild(back);
  if (kind === 'eval') {
    const hint = document.createElement('div');
    hint.textContent = '긴 문장은 10초를 넘어도 저장됩니다. 숫자와 영어는 평소 읽는 대로 읽습니다.';
    notice.appendChild(hint);
  }

  // --- 대본 목록 (서버 상태 기준) ---
  $('promptList').style.display = 'none';
  const studioList = document.createElement('div');
  studioList.className = 'prompt-list studio-list';
  studioList.id = 'studioPromptList';
  $('promptList').after(studioList);

  // --- take 목록 (문장마다) ---
  const historySection = $('historyTitle').closest('section');
  $('takeSummary').closest('.row').style.display = 'none';
  $('takeHistory').style.display = 'none';
  const takesBox = document.createElement('div');
  takesBox.id = 'studioTakes';
  historySection.appendChild(takesBox);
  const player = new Audio();
  let playingUrl = null;
  // 스피커로 나오는 앞선 take 가 새 녹음에 섞이지 않게 한다
  const recording = function () { return $('recordBtn').classList.contains('recording'); };
  ['recordBtn', 'rerecordBtn'].forEach(function (id) {
    $(id).addEventListener('click', function () { player.pause(); }, true);
  });

  function renderProgress() {
    progressText.textContent = progress();
    const total = prompts.length || 1;
    progressFill.style.width = Math.round(100 * doneCount() / total) + '%';
  }

  function renderList() {
    studioList.replaceChildren();
    if (!prompts.length) {
      const empty = document.createElement('div');
      empty.className = 'hint';
      empty.style.padding = '10px';
      empty.textContent = '대본 목록이 비어 있습니다.';
      studioList.appendChild(empty);
      return;
    }
    const shown = prompts.map(function (p, i) { return { p: p, i: i }; })
      .filter(function (row) { return !filter || !recorded.includes(row.p.prompt_id); });
    if (!shown.length) {
      const empty = document.createElement('div');
      empty.className = 'hint';
      empty.style.padding = '10px';
      empty.textContent = '미완료 문장이 없습니다. 모두 반영했습니다.';
      studioList.appendChild(empty);
      return;
    }
    shown.forEach(function (row) {
      const p = row.p;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'prompt-item' + (current && current.prompt_id === p.prompt_id ? ' active' : '');
      btn.setAttribute('data-prompt-id', p.prompt_id);
      const pid = document.createElement('span');
      pid.className = 'pid';
      pid.textContent = p.prompt_id;
      const ptext = document.createElement('span');
      ptext.className = 'ptext';
      ptext.textContent = p.text;
      btn.append(pid, ptext);
      const count = (takes[p.prompt_id] || []).length;
      if (count > 1 || (count && stateOf(p) !== 'done')) {
        const chip = document.createElement('span');
        chip.className = 'pchip';
        chip.style.color = '#5d6b7a';
        chip.textContent = 'take ' + count;
        btn.appendChild(chip);
      }
      const badge = document.createElement('span');
      const info = STATUS[stateOf(p)];
      badge.className = 'studio-badge ' + info.className;
      badge.textContent = info.label;
      btn.appendChild(badge);
      btn.addEventListener('click', function () { select(row.i); });
      studioList.appendChild(btn);
    });
  }

  function renderTakes() {
    takesBox.replaceChildren();
    if (!current) {
      const hint = document.createElement('p');
      hint.className = 'studio-takes-empty';
      hint.textContent = '문장을 고르면 그 문장에 저장된 take 가 여기에 보입니다.';
      takesBox.appendChild(hint);
      return;
    }
    const items = kind === 'ref'
      ? (recorded.includes('ref') ? [{ take: 1, filename: reference && reference.source ? '학습 녹음에서 고름' : 'data/eval/ref.wav', accepted: true, created_at: '',
        duration_sec: reference && reference.duration_sec, said: reference && reference.text }] : [])
      : (takes[current.prompt_id] || []);
    if (!items.length) {
      const hint = document.createElement('p');
      hint.className = 'studio-takes-empty';
      hint.textContent = '이 문장에 저장된 녹음이 아직 없습니다. 위에서 녹음하고 저장하세요.';
      takesBox.appendChild(hint);
      return;
    }
    items.forEach(function (item) {
      const row = document.createElement('div');
      row.className = 'studio-take' + (item.accepted && !item.read_only ? ' adopted' : '');
      const name = document.createElement('span');
      name.className = 'take-name';
      name.textContent = 'take #' + item.take;
      const badge = document.createElement('span');
      badge.className = 'studio-badge ' + (item.read_only ? 'st-none' : item.accepted ? 'st-done' : 'st-none');
      badge.textContent = item.read_only ? '가져온 녹음' : item.accepted ? '★ 반영됨' : '미채택';
      const meta = document.createElement('span');
      meta.className = 'take-meta';
      const bits = [item.filename];
      if (item.duration_sec) bits.push(Number(item.duration_sec).toFixed(2) + '초');
      if (item.created_at) bits.push(String(item.created_at).replace('T', ' ').replace('Z', ''));
      if (item.said) bits.push('“' + item.said + '”');
      if (item.read_only) bits.push('읽기 전용' + (item.source ? ' · ' + item.source + ' 폴더' : ''));
      meta.textContent = bits.join(' · ');
      row.append(name, badge, meta);
      if (item.read_only) {
        // 다른 폴더에서 가져온 녹음은 읽기 전용이다(테이크 반영·듣기는 inbox/studio 정본만)
      } else if (kind !== 'ref') {
        const play = document.createElement('button');
        play.type = 'button';
        play.className = 'small';
        play.textContent = '▶ 듣기';
        play.addEventListener('click', function () { playTake(current.prompt_id, item.take, play); });
        row.appendChild(play);
        if (kind === 'train' && item.accepted && item.duration_sec >= 3 && item.duration_sec <= 10) {
          const refer = document.createElement('button');
          refer.type = 'button';
          refer.className = 'small';
          refer.textContent = '참조 음성으로 쓰기';
          refer.title = '합성할 때 목소리와 말투의 기준으로 이 녹음을 씁니다. 학습에도 그대로 들어갑니다.';
          refer.addEventListener('click', function () { referTake(current.prompt_id, item.take, refer); });
          row.appendChild(refer);
        }
        if (!item.accepted) {
          const adopt = document.createElement('button');
          adopt.type = 'button';
          adopt.className = 'small primary';
          adopt.textContent = '★ 이 take 반영';
          adopt.addEventListener('click', function () { adoptTake(current.prompt_id, item.take, adopt); });
          row.appendChild(adopt);
        }
      }
      takesBox.appendChild(row);
    });
  }

  function renderAll() {
    renderProgress();
    renderList();
    renderTakes();
  }

  function select(index) {
    document.dispatchEvent(new CustomEvent('recorder:select', { detail: { index: index } }));
  }

  function nextUnfinished() {
    if (!prompts.length) return;
    const here = current ? prompts.findIndex(function (p) { return p.prompt_id === current.prompt_id; }) : -1;
    for (let step = 1; step <= prompts.length; step += 1) {
      const index = ((here + step) % prompts.length + prompts.length) % prompts.length;
      if (!recorded.includes(prompts[index].prompt_id)) { select(index); return; }
    }
    say('미완료 문장이 없습니다.');
  }

  async function refreshPrompts() {
    const reply = await studio.json('/api/prompts/' + kind);
    prompts = reply.prompts;
    recorded = reply.recorded;
    takes = reply.takes || {};
    reference = reply.reference || null;
    shareBaseline(reply);
    renderAll();
  }

  /** 서버가 준 본인 기준(baseline)을 녹음기 코어에 넘긴다. 없으면 null. */
  function shareBaseline(reply) {
    if (!reply || !reply.baseline) return;
    document.dispatchEvent(new CustomEvent('recorder:baseline', { detail: { baseline: reply.baseline } }));
  }

  async function playTake(promptId, take, button) {
    button.disabled = true;
    try {
      const response = await studio.call('/api/takes/' + kind + '/' + encodeURIComponent(promptId) + '/' + take + '.wav');
      const blob = await response.blob();
      if (recording()) throw new Error('녹음을 멈춘 뒤에 들어 주세요.');
      const url = URL.createObjectURL(blob);
      player.pause();
      player.src = url;
      player.play().catch(function () {});
      if (playingUrl) URL.revokeObjectURL(playingUrl);
      playingUrl = url;
    } catch (error) {
      say('소리를 불러오지 못했습니다. ' + error.message, true);
    }
    button.disabled = false;
  }

  async function referTake(promptId, take, button) {
    button.disabled = true;
    try {
      await studio.json('/api/reference/from-train/' + encodeURIComponent(promptId) + '/' + take, { method: 'POST' });
      say('이 녹음을 참조 음성으로 씁니다. 이미 한 자동 평가는 다시 해야 합니다.');
    } catch (error) {
      say('참조 음성으로 쓰지 못했습니다. ' + error.message, true);
    }
    button.disabled = false;
  }

  async function adoptTake(promptId, take, button) {
    button.disabled = true;
    say('take #' + take + ' 를 반영하는 중…');
    try {
      const reply = await studio.json('/api/recordings/' + kind + '/' + encodeURIComponent(promptId) + '/adopt/' + take, { method: 'POST' });
      recorded = reply.recorded;
      await refreshPrompts();
      say('take #' + take + ' 를 반영했습니다: ' + reply.adopted);
    } catch (error) {
      say('반영하지 못했습니다. ' + error.message, true);
    }
    button.disabled = false;
  }

  function renderPrompt(detail) {
    const prompt = detail && detail.prompt;
    if (!prompt) {
      promptMeta.textContent = '';
      promptText.textContent = '대본을 불러오는 중…';
      return;
    }
    const info = STATUS[stateOf(prompt)];
    promptMeta.textContent = KINDS[kind] + ' ' + (detail.index + 1) + ' / ' + detail.total
      + ' · ' + info.label + ' · ' + prompt.prompt_id;
    promptText.textContent = prompt.text;
  }

  document.addEventListener('recorder:prompt', function (event) {
    current = event.detail.prompt || null;
    renderPrompt(event.detail);
    if (current) remember(current.prompt_id);
    renderAll();
  });

  document.addEventListener('recorder:save', async function (event) {
    event.preventDefault();
    const row = event.detail.row;
    say('저장하는 중…');
    try {
      const reply = await studio.json('/api/recordings/' + kind + '/' + encodeURIComponent(row.prompt_id), {
        method: 'POST', body: event.detail.blob,
        headers: { 'Content-Type': 'audio/wav', 'X-Prompt-Text': encodeURIComponent(row.text) }
      });
      recorded = reply.recorded;
      await refreshPrompts();
      say('저장했습니다: ' + reply.saved);
      advance(row.prompt_id);
    } catch (error) {
      say('저장하지 못했습니다. ' + error.message, true);
    }
  });

  /** 저장한 문장 다음의, 아직 저장하지 않은 문장으로 넘어간다. 다 저장했으면 그대로 둔다. */
  function advance(promptId) {
    if (!prompts.length) return;
    const here = prompts.findIndex(function (p) { return p.prompt_id === promptId; });
    const next = prompts.findIndex(function (p, i) { return i > here && !recorded.includes(p.prompt_id); });
    const target = next >= 0 ? next : prompts.findIndex(function (p) { return !recorded.includes(p.prompt_id); });
    if (target < 0) {
      say('모든 문장을 저장했습니다.');
      return;
    }
    select(target);
    say('저장했습니다. 다음 문장으로 넘어갑니다.');
  }

  document.addEventListener('keydown', function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
    const tag = document.activeElement && document.activeElement.tagName;
    // 녹음 버튼을 눌러 멈추면 초점이 그 버튼에 남는다. 이때 Enter 로 다시 녹음하면 방금 녹음을 잃는다
    const save = $('saveWavBtn');
    const justRecorded = event.key === 'Enter' && document.activeElement === $('recordBtn') && !save.disabled && !$('resultPanel').hidden;
    if (!justRecorded && (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || tag === 'BUTTON')) return; // 버튼은 브라우저 기본 동작에 맡긴다
    if (event.key === ' ') {
      const record = $('recordBtn');
      if (record.disabled || record.closest('section').hidden) return;
      event.preventDefault();
      record.click();
    } else if (event.key === 'Enter') {
      if (save.disabled || $('resultPanel').hidden) return;
      event.preventDefault();
      save.click();
    }
  });

  studio.json('/api/prompts/' + kind).then(function (reply) {
    prompts = reply.prompts;
    recorded = reply.recorded;
    takes = reply.takes || {};
    reference = reply.reference || null;
    shareBaseline(reply);
    renderAll();
    const resumed = prompts.findIndex(function (p) { return p.prompt_id === saved.prompt_id; });
    const next = prompts.findIndex(function (p) { return !recorded.includes(p.prompt_id); });
    const start = resumed >= 0 ? resumed : Math.max(0, next);
    const text = prompts.map(function (p) { return JSON.stringify(p); }).join('\n');
    document.dispatchEvent(new CustomEvent('recorder:load', { detail: { text: text, label: KINDS[kind], index: start } }));
    say(resumed >= 0 ? '지난번에 보던 문장에서 이어 갑니다.' : '대본을 불러왔습니다.');
  }).catch(function (error) {
    say(error.status === 401 ? '통합 화면에서 토큰을 먼저 넣어 주세요.' : error.message, true);
  });
})();
