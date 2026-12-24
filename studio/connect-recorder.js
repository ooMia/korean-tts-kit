/* 녹음기를 통합 화면에 잇는다. 대본을 서버에서 받고, 저장을 누른 녹음을 서버로 보낸다. */
'use strict';
(function () {
  const KINDS = { ref: '참조 음성', eval: '평가 문장', train: '학습 문장' };
  const asked = new URLSearchParams(location.search).get('set');
  const kind = KINDS[asked] ? asked : 'train';
  const notice = document.getElementById('envNotice');
  const status = document.createElement('div');
  let prompts = [];
  let recorded = [];

  function say(message, failed) {
    status.textContent = message;
    status.style.color = failed ? '#b42318' : '';
    document.getElementById('recordStatus').textContent = message;
  }

  function progress() {
    return KINDS[kind] + ' ' + prompts.filter(function (p) { return recorded.includes(p.prompt_id); }).length + ' / ' + prompts.length + '개 저장됨';
  }

  notice.replaceChildren(status);
  const back = document.createElement('a');
  back.href = '/';
  back.textContent = '← 통합 화면으로';
  notice.appendChild(back);
  if (kind === 'eval') {
    const hint = document.createElement('div');
    hint.textContent = '긴 문장은 10초를 넘어도 저장됩니다. 숫자와 영어는 평소 읽는 대로 읽습니다.';
    notice.appendChild(hint);
  }
  document.getElementById('saveWavBtn').textContent = '이 녹음 저장';
  ['promptFileBtn', 'samplePromptsBtn', 'downloadManifestBtn'].forEach(function (id) { document.getElementById(id).hidden = true; });
  document.getElementById('speakerInput').closest('.row').hidden = true;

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
      say('저장했습니다: ' + reply.saved + ' · ' + progress());
    } catch (error) {
      say('저장하지 못했습니다. ' + error.message, true);
    }
  });

  studio.json('/api/prompts/' + kind).then(function (reply) {
    prompts = reply.prompts;
    recorded = reply.recorded;
    const next = prompts.findIndex(function (p) { return !recorded.includes(p.prompt_id); });
    const text = prompts.map(function (p) { return JSON.stringify(p); }).join('\n');
    document.dispatchEvent(new CustomEvent('recorder:load', { detail: { text: text, label: KINDS[kind], index: Math.max(0, next) } }));
    say(progress());
  }).catch(function (error) {
    say(error.status === 401 ? '통합 화면에서 토큰을 먼저 넣어 주세요.' : error.message, true);
  });
})();
