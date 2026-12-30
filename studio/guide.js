/* 지금 상태와 다음에 할 일 하나를 보여 주는 안내 상자. 간편 모드와 심화 워크벤치가 함께 쓴다.
   무엇을 보일지는 서버가 정한다(scripts/studio_guide.py). 여기서는 그리기만 한다. */
'use strict';
const studioGuide = (function () {
  const STYLE = [
    '.guide { background: #fff; border: 1px solid #dbe2ea; border-left: 5px solid #2457d6; border-radius: 14px; padding: 16px 18px; margin-top: 14px; }',
    '.guide.problem { border-left-color: #b42318; } .guide.done { border-left-color: #157347; }',
    '.guide ol { display: flex; flex-wrap: wrap; gap: 6px; list-style: none; margin: 0 0 10px; padding: 0; font-size: 0.82rem; }',
    '.guide li { border: 1px solid #dbe2ea; border-radius: 999px; padding: 2px 10px; color: #5d6b7a; }',
    '.guide li.done { color: #157347; border-color: #a9dcbe; } .guide li.now { color: #fff; background: #2457d6; border-color: #2457d6; font-weight: 700; }',
    '.guide li.problem { color: #fff; background: #b42318; border-color: #b42318; font-weight: 700; }',
    '.guide h2 { margin: 0 0 4px; font-size: 1.08rem; } .guide p { margin: 0 0 10px; color: #455263; overflow-wrap: anywhere; }',
    '.guide .guide-error { color: #b42318; margin: 10px 0 0; } .guide progress { width: 100%; height: 10px; margin-bottom: 10px; } .guide .guide-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }',
    '.guide a, .guide button { font: inherit; font-weight: 600; border: 1px solid #dbe2ea; border-radius: 10px; padding: 8px 14px; background: #fff; color: #1c2430; text-decoration: none; cursor: pointer; }',
    '.guide .guide-main { background: #2457d6; border-color: #2457d6; color: #fff; } .guide button:disabled { opacity: 0.45; }'
  ].join('\n');
  const MARK = { done: '✓ ', now: '● ', problem: '! ', todo: '' };
  const WORD = { done: '끝남', now: '지금', problem: '확인 필요', todo: '아직' };
  let shown = '';

  function add(parent, tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    parent.appendChild(node);
    return node;
  }

  function fail(row, message) {
    const note = row.parentNode.querySelector('.guide-error') || add(row.parentNode, 'p', '', 'guide-error');
    note.setAttribute('role', 'alert');
    note.textContent = message;
  }

  function choice(row, item, main, after) {
    if (!item) return;
    const node = add(row, item.href ? 'a' : 'button', item.label, main ? 'guide-main' : '');
    if (item.href) { node.href = item.href; return; }
    node.type = 'button';
    node.addEventListener('click', async function () {
      node.disabled = true;
      try {
        await studio.json(item.post, { method: 'POST', body: '' });
        after(item.label);
      } catch (error) { fail(row, error.message); }
      node.disabled = false;
    });
  }

  /* 같은 안내면 다시 그리지 않는다. 몇 초마다 불러도 누르려던 버튼과 초점이 사라지지 않는다. */
  function render(box, guide, after) {
    if (!box || !guide) return;
    const key = JSON.stringify(guide);
    if (key === shown) return;
    shown = key;
    if (!document.getElementById('guideStyle')) {
      const style = add(document.head, 'style', STYLE);
      style.id = 'guideStyle';
    }
    box.hidden = false;
    box.className = 'guide ' + guide.state;
    box.replaceChildren();
    const steps = add(box, 'ol');
    steps.setAttribute('aria-label', '전체 순서');
    guide.steps.forEach(function (step) {
      const item = add(steps, 'li', MARK[step.state] + step.label, step.state);
      item.setAttribute('aria-label', step.label + ': ' + WORD[step.state]);
      if (step.state === 'now' || step.state === 'problem') item.setAttribute('aria-current', 'step');
    });
    add(box, 'h2', guide.title).id = 'guideTitle';
    if (guide.detail) add(box, 'p', guide.detail).id = 'guideDetail';
    if (guide.progress) {
      const bar = add(box, 'progress');
      bar.max = guide.progress.total;
      bar.value = guide.progress.done;
      bar.setAttribute('aria-label', guide.progress.done + ' / ' + guide.progress.total);
    }
    if (guide.action || guide.more) {
      const row = add(box, 'div', '', 'guide-actions');
      choice(row, guide.action, true, after);
      choice(row, guide.more, false, after);
    }
  }

  return { render: render };
})();
