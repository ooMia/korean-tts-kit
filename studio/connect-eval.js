/* 청취 평가 화면을 통합 화면에 잇는다. 들어 볼 세트를 서버에서 받고, 결과를 승인 요청으로 보낸다. */
'use strict';
(function () {
  const model = new URLSearchParams(location.search).get('model') || '';
  const banner = document.querySelector('.banner');
  const status = document.createElement('div');
  const back = document.createElement('a');
  back.href = '/';
  back.textContent = '← 통합 화면으로';
  banner.replaceChildren(status, back);
  document.getElementById('exportJsonBtn').textContent = '결과 보내고 승인';
  document.getElementById('exportHint').textContent = 'MUSHRA 와 블라인드 튜링을 모두 끝낸 뒤 누릅니다. 결과는 이 PC 의 컨테이너에만 저장됩니다.';

  function say(message, failed) {
    status.textContent = message;
    status.style.color = failed ? '#b42318' : '';
  }

  document.addEventListener('eval:export', async function (event) {
    if (!model) return;
    event.preventDefault();
    say('결과를 보내는 중…');
    try {
      const reply = await studio.json('/api/models/' + encodeURIComponent(model) + '/approve', {
        method: 'POST', body: JSON.stringify(event.detail), headers: { 'Content-Type': 'application/json' }
      });
      say('승인했습니다. 통합 화면에서 이 모델을 쓰기 시작할 수 있습니다. ' + reply.message);
    } catch (error) {
      say('승인하지 못했습니다. ' + error.message, true);
    }
    banner.scrollIntoView({ block: 'center' });
  });

  async function load() {
    const base = '/api/listening/' + encodeURIComponent(model);
    const set = await studio.json(base);
    const files = [];
    for (const path of set.files) {
      say('소리를 불러오는 중… ' + (files.length + 1) + ' / ' + set.files.length);
      const blob = await (await studio.call(base + '/' + path)).blob();
      const file = new File([blob], path.split('/')[1], { type: 'audio/wav' });
      Object.defineProperty(file, 'webkitRelativePath', { value: path });
      files.push(file);
    }
    const manifest = new File([JSON.stringify(set.manifest)], 'eval_manifest.json', { type: 'application/json' });
    const detail = { manifest: manifest, files: files };
    document.dispatchEvent(new CustomEvent('eval:load', { detail: detail }));
    await detail.done;
    say('들어 볼 준비가 됐습니다: ' + model + '. 두 모드에서 30문장씩 끝낸 뒤 결과를 보냅니다.');
  }

  if (model) load().catch(function (error) { say(error.message, true); });
  else say('통합 화면에서 들어 볼 모델을 고르세요.');
})();
