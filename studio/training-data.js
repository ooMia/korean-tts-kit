/* 학습 버튼을 누르기 전에 볼 요약. 개수와 길이, 본인 평균에서 벗어난 녹음, 참조 음성, 대본 대조를 보여 준다.
   판단은 서버(GET /api/training/data)가 하고, 녹음을 빼거나 대본을 바꾸는 일은 사람이 누를 때만 한다. */
'use strict';
const trainingData = (function () {
  const SHOWN = 20;
  let last = '';
  const player = new Audio();

  function make(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function button(label, action) {
    const made = make('button', label);
    made.type = 'button';
    made.addEventListener('click', function () { action(made); });
    return made;
  }

  function length(seconds) {
    const whole = Math.round(seconds);
    return (whole >= 60 ? Math.floor(whole / 60) + '분 ' : '') + (whole % 60) + '초';
  }

  function toRecorder(set, label, promptId) {
    const link = make('a', label, 'button');
    link.href = '/recorder/?set=' + set;
    if (promptId && window.uiState) link.addEventListener('click', function () { uiState.rememberSentence(set, promptId, false); });
    return link;
  }

  function line(title, note, bad) {
    const row = make('div', '', 'line');
    const text = make('div');
    const actions = make('div', '', 'actions');
    text.append(make('strong', title), make('div', note, bad ? 'bad' : 'muted'));
    row.append(text, actions);
    return { row: row, text: text, actions: actions };
  }

  function listen(item) {
    return button('듣기', async function (b) {
      b.disabled = true;
      try {
        const reply = await studio.call('/api/takes/train/' + encodeURIComponent(item.prompt_id) + '/' + item.take + '.wav');
        if (player.src) URL.revokeObjectURL(player.src);
        player.src = URL.createObjectURL(await reply.blob());
        await player.play();
      } catch (error) { /* 소리가 막히면 그대로 둔다 */ }
      b.disabled = false;
    });
  }

  function flagged(item, settle) {
    const row = line(item.text, item.note || (item.percent !== null ? '글자 ' + item.percent + '%가 다르게 들렸습니다' : ''));
    row.row.dataset.script = item.id;
    if (item.heard !== null) row.text.append(make('div', '받아쓰기: ' + (item.heard || '(아무 말도 못 알아들음)'), 'muted'));
    if (item.editable) row.actions.append(listen(item));
    row.actions.append(button('대본대로 읽음', function (b) { settle(b, item.id, null); }));
    if (item.editable) {
      row.actions.append(button('대본 고치기', function (b) {
        const input = make('input');
        input.value = item.text;
        input.maxLength = 300;
        input.setAttribute('aria-label', '실제로 말한 문장');
        b.hidden = true;
        row.text.append(input);
        row.actions.append(button('고친 대본 저장', function (save) { settle(save, item.id, input.value); }));
        input.focus();
      }));
      row.actions.append(toRecorder('train', '다시 녹음', item.prompt_id));
    }
    return row.row;
  }

  function more(list, build) {
    const nodes = list.slice(0, SHOWN).map(build);
    if (list.length > SHOWN) nodes.push(make('p', '이 밖에 ' + (list.length - SHOWN) + '개가 더 있습니다. 위의 것을 정리하면 이어서 보입니다.', 'muted'));
    return nodes;
  }

  /** hooks: running, check(button), settle(button, id, text) */
  function render(box, data, hooks) {
    const key = JSON.stringify([data, hooks.running]);
    if (key === last || box.contains(document.activeElement) && document.activeElement.tagName === 'INPUT') return;
    last = key;
    const nodes = [];
    if (data.reference_problem) {
      const bad = line('참조 음성을 바꿔야 합니다', data.reference_problem, true);
      bad.actions.append(toRecorder('ref', '다시 녹음'), toRecorder('train', '학습 녹음에서 고르기'));
      nodes.push(bad.row);
    }
    const ready = data.baseline && data.baseline.ready;
    nodes.push(line('학습 녹음 ' + data.count + '개, ' + length(data.seconds), !data.count ? '' : !ready
      ? '녹음이 10개가 되면 본인 평균과 다른 녹음을 찾아 줍니다.'
      : data.outliers.length ? '본인 평균과 다른 녹음이 ' + data.outliers.length + '개 있습니다. 그대로 학습할 수도 있지만 다시 녹음하는 편이 낫습니다.'
        : '선명도와 음량이 고릅니다.').row);
    nodes.push.apply(nodes, more(data.outliers, function (item) {
      const row = line(item.text, item.reasons.join(', '));
      row.row.dataset.outlier = item.prompt_id;
      if (!item.read_only) row.actions.append(listen(item), toRecorder('train', '다시 녹음', item.prompt_id));
      return row.row;
    }));
    const scripts = data.scripts;
    if (scripts.total) {
      const left = scripts.total - scripts.checked;
      const row = line('대본 대조 ' + scripts.checked + ' / ' + scripts.total, scripts.flagged.length
        ? '대본과 다르게 읽었을 수 있는 녹음이 ' + scripts.flagged.length + '개 있습니다. 받아쓰기도 틀리니 들어 보고 정하세요.'
        : left ? '녹음을 받아 적어 대본과 다르게 읽은 것을 찾습니다. 하지 않아도 학습할 수 있습니다. CPU 로 하며 처음에는 받아쓰기 모델을 내려받습니다.'
          : '대본과 다르게 읽은 녹음이 없습니다.');
      if (left) {
        const start = button('대본과 대조하기', hooks.check);
        start.id = 'scriptCheckBtn';
        start.disabled = hooks.running;
        row.actions.append(start);
      }
      nodes.push(row.row);
      nodes.push.apply(nodes, more(scripts.flagged, function (item) { return flagged(item, hooks.settle); }));
    }
    if (hooks.running) nodes.forEach(function (node) {
      node.querySelectorAll('button').forEach(function (b) { if (b.textContent !== '듣기') b.disabled = true; });
    });
    box.replaceChildren.apply(box, nodes);
  }

  return { render: render };
})();
