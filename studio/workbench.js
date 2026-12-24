/* 심화 워크벤치(/workbench/) 셸: 4탭 전환 · 딥링크(?tab=) · 서버 상태 칩 · Engine Console 마운트.
   - 탭 전환은 숨김/표시만 하고 다시 요청하지 않는다.
   - 선택 상태(모드·탭·엔진·옵션)는 uiState(korean-tts-kit-ui-v1)에 남긴다.
   - Engine Console 의 동적 폼·헬스·프리셋·미리듣기는 studio/engine-console.js 가 맡는다. */
'use strict';
(function () {
  const TABS = ['engine', 'dataset', 'training', 'eval'];
  const $ = function (id) { return document.getElementById(id); };
  const tabButtons = TABS.map(function (name) { return $('tab-' + name); });
  let activeTab = 'engine';
  let consoleApi = null;

  function showTab(name, save) {
    if (TABS.indexOf(name) < 0) name = 'engine';
    activeTab = name;
    TABS.forEach(function (tab) {
      const button = $('tab-' + tab);
      const panel = $('panel-' + tab);
      const selected = tab === name;
      button.setAttribute('aria-selected', selected ? 'true' : 'false');
      button.tabIndex = selected ? 0 : -1;
      panel.hidden = !selected;
    });
    if (save) {
      if (window.uiState) uiState.patch({ tab: name });
      if (window.history && history.replaceState) {
        const url = new URL(location.href);
        url.searchParams.set('tab', name);
        history.replaceState(null, '', url.pathname + url.search);
      }
    }
    if (name === 'engine' && consoleApi) consoleApi.refreshHealth();
  }

  tabButtons.forEach(function (button, index) {
    button.addEventListener('click', function () { showTab(button.dataset.tab, true); });
    button.addEventListener('keydown', function (event) {
      let next = -1;
      if (event.key === 'ArrowRight') next = (index + 1) % TABS.length;
      else if (event.key === 'ArrowLeft') next = (index - 1 + TABS.length) % TABS.length;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = TABS.length - 1;
      if (next < 0) return;
      event.preventDefault();
      tabButtons[next].focus();
      showTab(TABS[next], true);
    });
  });

  $('toQuick').addEventListener('click', function () {
    if (window.uiState) uiState.patch({ mode: 'quick' });
  });

  // 우선순위: URL 질의(?tab=) > 저장값 > 기본값(engine)
  const initial = (window.uiState && uiState.tab()) || 'engine';
  showTab(TABS.indexOf(initial) >= 0 ? initial : 'engine', false);
  if (window.uiState) uiState.patch({ mode: 'workbench', tab: activeTab });

  async function refreshStatus() {
    const chip = $('serverChip');
    const states = { ok: '합성 준비 ok', loading: '모델을 올리는 중', paused: '학습·평가 때문에 합성 쉼' };
    let health = null;
    try {
      const response = await fetch('/healthz', { cache: 'no-store' });
      health = await response.json().catch(function () { return null; });
    } catch (error) { health = null; }
    let prod = '';
    try {
      const data = await studio.json('/api/studio');
      prod = (data.serving && data.serving.prod) || '';
    } catch (error) { /* 토큰이 없으면 모델 이름만 빈다 */ }
    const label = health && states[health.status] ? states[health.status] : (health ? String(health.status || '상태 없음') : '연결 실패');
    chip.textContent = '지금 쓰는 모델: ' + (prod || '-') + ' · ' + label;
  }
  refreshStatus();
  setInterval(function () {
    if (document.visibilityState !== 'visible') return;
    refreshStatus();
    if (activeTab === 'engine' && consoleApi) consoleApi.refreshHealth();
  }, 5000);
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') refreshStatus();
  });

  if (typeof engineConsole !== 'undefined') consoleApi = engineConsole.mount({ embedded: true });
})();
