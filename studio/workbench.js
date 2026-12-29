/* 심화 워크벤치(/workbench/) 셸: 4탭 전환 · 딥링크(?tab=) · 서버 상태 칩 · Engine Console 마운트
   + ② Voice Spec & Dataset QC · ③ Training & Experiments · ④ Eval & Canary 탭(Phase 2 실동작).
   - 탭은 처음 열 때 한 번 불러오고, 탭 전환만으로 다시 요청하지 않는다(새로고침 버튼·동작 뒤에 갱신).
   - 선택 상태(모드·탭·엔진·옵션·모델·기준)는 uiState(korean-tts-kit-ui-v1)에 남긴다.
   - 규칙 판정(게이트·카나리 가능 여부·품질 검사)은 서버가 준 값만 표시하고 UI에서 다시 계산하지 않는다.
   - Engine Console 의 동적 폼·헬스·프리셋·미리듣기는 studio/engine-console.js 가 맡는다. */
'use strict';
(function () {
  const TABS = ['engine', 'dataset', 'training', 'eval'];
  const STAGES = ['0', '0-1', '0-2', '1', '2', '3', '4', '5'];
  const QUALITY_NAMES = { clipping: '클리핑', volume: '볼륨', duration: '길이', padding: '앞뒤 침묵', snr: '추정 SNR' };
  const $ = function (id) { return document.getElementById(id); };
  const tabButtons = TABS.map(function (name) { return $('tab-' + name); });
  let activeTab = 'engine';
  let consoleApi = null;
  let lastTrainState = null; // ③ 학습 시작 버튼과 프로필 카드가 함께 본다

  function make(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        const value = attrs[key];
        if (value === undefined || value === null || value === false) return;
        if (key === 'text') node.textContent = value;
        else if (key === 'className') node.className = value;
        else if (key === 'dataset') Object.assign(node.dataset, value);
        else if (key === 'style') node.setAttribute('style', String(value));
        else node.setAttribute(key, String(value));
      });
    }
    if (children !== undefined && children !== null) {
      (Array.isArray(children) ? children : [children]).forEach(function (child) {
        if (child === undefined || child === null) return;
        node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
      });
    }
    return node;
  }

  function tbody(id) { return document.querySelector('#' + id + ' tbody'); }

  function emptyRow(cols, text) {
    return make('tr', null, make('td', { colspan: cols, className: 'empty-cell', text: text }));
  }

  function errorMessage(error) { return error && error.message ? error.message : String(error); }

  function pill(text, tone) { return make('span', { className: 'pill ' + (tone || 'neutral'), text: text }); }

  async function postJson(path, body) {
    const options = { method: 'POST' };
    if (body !== undefined) {
      options.headers = { 'Content-Type': 'application/json' };
      options.body = JSON.stringify(body);
    } else {
      options.body = '';
    }
    return studio.json(path, options);
  }

  // --- 품질 라벨 쉬운 설명 + 툴팁 (11항목 · 마우스 hover · 키보드 focus) -------------------------

  const QUALITY_GUIDE = {
    clipping: {
      name: '소리 찢어짐', term: '클리핑',
      meaning: '소리가 너무 커서 파형이 위아래 한계에 닿아 찢어진 부분이 있어요.',
      fix: '마이크에서 조금 멀어지거나 입력 볼륨(게인)을 낮춰 다시 녹음해 주세요.'
    },
    volume: {
      name: '소리가 작음', term: '무음/저볼륨',
      meaning: '녹음 전체의 평균 음량이 너무 작거나 거의 무음에 가까워요.',
      fix: '마이크에 조금 가까이 대고 입력 볼륨을 올려 주세요. 브라우저 자동 게인(autoGainControl)은 꺼 주세요.'
    },
    duration: {
      name: '길이', term: '녹음 길이',
      meaning: '녹음 길이가 기준(3~10초)을 벗어났어요. 평가 문장은 길이 제한이 없어요.',
      fix: '녹음 시작을 누르고 바로 읽고, 문장을 마치면 바로 정지해 주세요.'
    },
    padding: {
      name: '앞뒤 침묵', term: '앞뒤 과도한 침묵',
      meaning: '문장 앞이나 뒤에 말소리 없는 침묵이 너무 길어요.',
      fix: '녹음 시작을 누르고 바로 읽고, 문장을 마치면 바로 정지해 주세요.'
    },
    snr: {
      name: '잡음 많음', term: '추정 SNR',
      meaning: '말소리와 배경 잡음의 차이가 작아 목소리가 잡음에 묻혀 있어요.',
      fix: '문을 닫고 에어컨·선풍기·컴퓨터 팬 소리를 줄인 뒤, 마이크를 입 가까이에 두고 녹음해 주세요.'
    },
    peak: {
      name: '소리가 큼', term: '최대 음량',
      meaning: '순간적으로 가장 큰 소리가 너무 커서 찢어지기 직전이에요.',
      fix: '입력 볼륨(게인)을 조금 낮추거나 마이크에서 2~3cm 멀어져 다시 녹음해 주세요.'
    },
    clarity: {
      name: '먹먹함', term: '선명도',
      meaning: '평소 목소리보다 고음이 적고 중저음이 많아 먹먹하게 들려요.',
      fix: '마이크가 입을 가리지 않게 두고 책상·벽에 너무 가깝지 않게 녹음해 주세요. 브라우저 노이즈 억제(noiseSuppression)는 꺼 주세요.'
    },
    active_rms: {
      name: '크기 들쭉날쭉', term: '말소리 음량 일관성',
      meaning: '평소 녹음하던 목소리 크기와 차이가 커요.',
      fix: '이전 녹음과 같은 마이크 위치와 볼륨을 유지하고 브라우저 자동 게인(autoGainControl)을 꺼 주세요.'
    },
    bandwidth: {
      name: '고음 없음', term: '녹음 대역폭',
      meaning: '고음(3.4kHz 이상)이 거의 없어 먹먹해요. 통화용·블루투스 마이크에서 자주 생겨요.',
      fix: '유선 또는 USB 마이크로 녹음하고 블루투스 이어폰·통화 모드를 피해 주세요. 노이즈 억제(noiseSuppression)도 꺼 주세요.'
    },
    dc_offset: {
      name: '한쪽 쏠림', term: 'DC 오프셋',
      meaning: '파형이 한쪽으로 치우쳐 저장돼요. 마이크나 오디오 장치 특성으로 생겨요.',
      fix: '마이크를 다시 꽂고 페이지를 새로고침한 뒤 녹음해 주세요.'
    },
    internal_silence: {
      name: '중간 침묵', term: '과도한 내부 침묵',
      meaning: '문장 중간에 말하지 않은 빈 구간이 너무 길어요.',
      fix: '문장을 끊지 말고 이어서 읽어 주세요. 중간에 크게 쉬었다면 다시 녹음해 주세요.'
    }
  };
  const EXTRA_GUIDE = {
    file: {
      name: '파일 확인 불가', term: '',
      meaning: '녹음 파일을 찾지 못했거나 읽지 못해서 품질을 확인하지 못했어요.',
      fix: '녹음 파일이 이동·삭제되지 않았는지 확인하고, 필요하면 다시 녹음해 주세요.'
    }
  };
  const QUALITY_ORDER = ['clipping', 'volume', 'duration', 'padding', 'snr', 'peak', 'clarity', 'active_rms', 'bandwidth', 'dc_offset', 'internal_silence'];

  const qualityTips = (function () {
    let currentTarget = null;

    function guideOf(id) { return QUALITY_GUIDE[id] || EXTRA_GUIDE[id] || null; }
    function nameOf(id, fallback) { const guide = guideOf(id); return guide ? guide.name : (fallback || id); }
    function statusText(status) { return status === 'fail' ? '불량' : status === 'warn' ? '주의' : status === 'pass' ? '통과' : '판정 불가'; }

    function decorate(node, id, detail, status) {
      node.setAttribute('data-quality-tip', id);
      if (detail) node.setAttribute('data-tip-detail', detail);
      if (status) node.setAttribute('data-tip-status', status);
      node.setAttribute('aria-describedby', 'qualityTooltip');
      return node;
    }

    function badge(check) {
      const id = (check && check.id) || 'file';
      const status = check && check.status === 'warn' ? 'warn' : check && check.status === 'pass' ? 'pass' : 'fail';
      const tone = status === 'warn' ? 'warn' : status === 'pass' ? 'pass' : (id === 'file' || !guideOf(id) ? 'unknown' : 'fail');
      const name = nameOf(id, check && check.label);
      const node = make('button', { type: 'button', className: 'q-badge ' + tone, text: name });
      decorate(node, id, (check && check.detail) || '', status);
      node.setAttribute('aria-label', name + ' ' + statusText(status) + (check && check.detail ? ': ' + check.detail : ''));
      return node;
    }

    function render(target) {
      const box = $('qualityTooltip');
      if (!box) return;
      box.replaceChildren();
      const id = target.getAttribute('data-quality-tip') || '';
      const detail = target.getAttribute('data-tip-detail') || '';
      const status = target.getAttribute('data-tip-status') || '';
      if (id === '__summary__') {
        box.appendChild(make('div', { className: 'tip-head', text: target.getAttribute('data-tip-title') || '통과한 항목' }));
        box.appendChild(make('p', { className: 'tip-detail', text: detail || '모두 기준 안에 있어요.' }));
        return;
      }
      const guide = guideOf(id) || { name: target.getAttribute('data-tip-name') || id, term: '', meaning: '이 항목은 기준을 통과하지 못했어요.', fix: '표시된 수치를 보고 다시 녹음해 주세요.' };
      const head = make('div', { className: 'tip-head' }, [document.createTextNode(guide.name)]);
      if (guide.term && guide.term !== guide.name) head.appendChild(make('span', { className: 'tip-term', text: '(' + guide.term + ')' }));
      if (status) head.appendChild(make('span', { className: 'tip-tag ' + (status === 'pass' ? 'pass' : status === 'warn' ? 'warn' : 'fail'), text: statusText(status) }));
      box.appendChild(head);
      if (detail) box.appendChild(make('p', { className: 'tip-detail', text: detail }));
      box.appendChild(make('p', null, [make('span', { className: 'tip-label', text: '무슨 뜻?' }), guide.meaning]));
      box.appendChild(make('p', null, [make('span', { className: 'tip-label', text: '이렇게 고쳐요' }), guide.fix]));
    }

    function show(target) {
      const box = $('qualityTooltip');
      if (!box) return;
      render(target);
      box.hidden = false;
      currentTarget = target;
      if (typeof target.getBoundingClientRect !== 'function' || typeof box.getBoundingClientRect !== 'function') return;
      const rect = target.getBoundingClientRect();
      const tip = box.getBoundingClientRect();
      const viewWidth = window.innerWidth || document.documentElement.clientWidth || 1280;
      const viewHeight = window.innerHeight || document.documentElement.clientHeight || 800;
      let left = rect.left;
      if (left + tip.width > viewWidth - 12) left = viewWidth - tip.width - 12;
      if (left < 12) left = 12;
      let top = rect.bottom + 8;
      if (top + tip.height > viewHeight - 12) top = rect.top - tip.height - 8;
      if (top < 12) top = 12;
      box.style.left = Math.round(left) + 'px';
      box.style.top = Math.round(top) + 'px';
    }

    function hide() {
      const box = $('qualityTooltip');
      if (box) box.hidden = true;
      currentTarget = null;
    }

    function wire() {
      function targetOf(event) {
        const node = event.target;
        return node && typeof node.closest === 'function' ? node.closest('[data-quality-tip]') : null;
      }
      document.addEventListener('mouseover', function (event) { const found = targetOf(event); if (found) show(found); });
      document.addEventListener('mouseout', function (event) {
        const found = targetOf(event);
        if (found && !(event.relatedTarget && typeof found.contains === 'function' && found.contains(event.relatedTarget))) hide();
      });
      document.addEventListener('focusin', function (event) { const found = targetOf(event); if (found) show(found); });
      document.addEventListener('focusout', function (event) { if (targetOf(event)) hide(); });
      document.addEventListener('keydown', function (event) { if (event.key === 'Escape') hide(); });
      if (typeof window.addEventListener === 'function') window.addEventListener('scroll', function () { if (currentTarget) hide(); }, true);
    }

    return { badge: badge, decorate: decorate, guideOf: guideOf, nameOf: nameOf, statusText: statusText, show: show, hide: hide, wire: wire, QUALITY_ORDER: QUALITY_ORDER };
  })();
  if (typeof window !== 'undefined') window.qualityTips = qualityTips;

  // --- 사전 학습 모델 프로필 레지스트리(v2ProPlus · v5-turbo · v5-dev) --------------------------

  const modelProfiles = (function () {
    const KEY = 'korean-tts-kit-model-selection-v1';
    let data = null;
    let profileId = '';
    let mode = 'finetune';
    const listeners = [];

    function readSaved() {
      try { return JSON.parse(localStorage.getItem(KEY) || 'null'); } catch (error) { return null; }
    }

    function writeSaved() {
      try { localStorage.setItem(KEY, JSON.stringify({ profile: profileId, mode: mode })); } catch (error) { /* 저장소를 못 쓰면 이 화면에서만 기억한다 */ }
    }

    function profiles() { return data && Array.isArray(data.profiles) ? data.profiles : []; }
    function findProfile(id) {
      return profiles().find(function (item) { return item.id === id; }) || null;
    }
    function selectedProfile() { return findProfile(profileId); }
    function selectedMode() { return mode; }

    function badgeText() {
      const profile = selectedProfile();
      if (profile && !profile.supports_finetune) {
        return profile.zero_shot_only_notice_ko || (data && data.zero_shot_only_notice_ko) || 'Zero-Shot 전용 · 업스트림 파인튜닝 미지원';
      }
      return profile && profile.experimental_finetune && mode === 'finetune'
        ? (profile.experimental_notice_ko || (data && data.experimental_notice_ko) || '')
        : '';
    }

    function normalizeMode() {
      // v5-turbo·v5-dev 는 Zero-Shot 전용이다. 저장값이나 URL 로 finetune 이 들어와도 Zero-Shot 으로 넘긴다.
      const profile = selectedProfile();
      if (profile && !profile.supports_finetune && mode === 'finetune') {
        mode = 'zero-shot';
        writeSaved();
      }
    }

    function renderModeOptions(modeSelect, profile) {
      if (!modeSelect) return;
      const finetuneAllowed = !!(profile && profile.supports_finetune);
      const zero = document.createElement('option');
      zero.value = 'zero-shot';
      zero.textContent = 'Zero-Shot 추론';
      const fine = document.createElement('option');
      fine.value = 'finetune';
      fine.textContent = finetuneAllowed ? '소수 데이터셋 파인튜닝' : '소수 데이터셋 파인튜닝 (미지원)';
      fine.disabled = !finetuneAllowed;
      modeSelect.replaceChildren(zero, fine);
      modeSelect.value = finetuneAllowed ? mode : 'zero-shot';
    }

    function statusText(profile) {
      if (!profile) return '프로필을 불러오지 못했다.';
      const bits = [];
      bits.push(profile.architecture === 'diffusion' ? 'diffusion(CFM) 48kHz' : 'VITS 32kHz');
      if (profile.inference_steps !== null && profile.inference_steps !== undefined) {
        bits.push(profile.inference_steps + '스텝' + (profile.inference_cfg_rate !== null && profile.inference_cfg_rate !== undefined ? ' · CFG ' + profile.inference_cfg_rate : ''));
      }
      if (profile.supports_zero_shot) bits.push('Zero-Shot 가능');
      if (profile.supports_finetune) bits.push(profile.finetune_maturity === 'experimental' ? '파인튜닝 실험적(experimental)' : '파인튜닝 검증됨(stable)');
      else bits.push('Zero-Shot 전용 · 파인튜닝 미지원');
      return bits.join(' · ');
    }

    function renderOne(suffix) {
      const select = $('profileSelect' + suffix);
      const modeSelect = $('profileMode' + suffix);
      const note = $('profileNote' + suffix);
      const badge = $('experimentalBadge' + suffix);
      const paths = $('profilePaths' + suffix);
      if (!select || !note || !badge || !paths) return;
      const items = profiles();
      if (!items.length) {
        if (note) note.textContent = '모델 프로필을 불러오지 못했다.';
        return;
      }
      const profile = selectedProfile();
      const list = items.map(function (item) {
        const option = document.createElement('option');
        option.value = item.id;
        option.textContent = item.label;
        option.dataset.architecture = item.architecture;
        option.dataset.experimental = item.experimental_finetune ? 'true' : 'false';
        return option;
      });
      select.replaceChildren.apply(select, list);
      select.value = profileId;
      if (!profile) return;
      renderModeOptions(modeSelect, profile);

      const ready = mode === 'zero-shot' ? profile.zero_shot_ready : profile.finetune_ready;
      const missing = mode === 'zero-shot' ? (profile.missing_zero_shot || []) : (profile.missing_finetune || []);
      const plan = mode === 'zero-shot' ? profile.zero_shot_plan : profile.finetune_plan;
      note.className = 'hint';
      note.textContent = profile.label + ' — ' + profile.notes_ko + ' · ' + statusText(profile) +
        ' · ' + (ready ? '로컬 가중치 준비됨' : '로컬 가중치 누락 ' + missing.length + '개') +
        (suffix === 'Eval' ? ' · ③ Training 의 학습 시작·Zero-Shot 등록에 이 설정이 쓰인다.' : '');
      const warning = badgeText();
      badge.hidden = !warning;
      badge.textContent = warning;
      badge.dataset.profile = profile.id;

      paths.replaceChildren();
      const status = make('div', { className: 'profile-status', id: 'profileStatus' + suffix });
      status.appendChild(pill('Zero-Shot ' + (profile.zero_shot_ready ? '준비됨' : '가중치 부족'), profile.zero_shot_ready ? 'ok' : 'bad'));
      status.appendChild(profile.supports_finetune
        ? pill('파인튜닝 ' + (profile.finetune_ready ? '준비됨' : '가중치 부족') + (profile.experimental_finetune ? ' · 실험적' : ''), profile.finetune_ready ? (profile.experimental_finetune ? 'warn' : 'ok') : 'bad')
        : pill('파인튜닝 미지원 · Zero-Shot 전용', 'neutral'));
      status.appendChild(make('span', { className: 'muted small-note', text: '프로필 ' + profile.id + ' · 버전 ' + profile.version + ' · 아키텍처 ' + profile.architecture }));
      paths.appendChild(status);

      if (!ready) {
        paths.appendChild(make('p', { className: 'bad', id: 'profileMissing' + suffix },
          '누락된 가중치: ' + missing.join(', ')));
        paths.appendChild(make('p', null, ['필요한 경로: ', make('code', { text: profile.resolved_dir })]));
        const docDir = profile.pretrained_dir === 'gsv-v5-pretrained' ? profile.v5_doc_dir_windows : profile.doc_root_windows;
        paths.appendChild(make('p', null, ['Windows 기본 경로 예: ', make('code', { text: docDir })]));
        paths.appendChild(make('p', null, ['확인 명령: ', make('code', { id: 'profileCheckCommand' + suffix, text: profile.check_command })]));
        paths.appendChild(make('p', null, ['Windows 확인 명령: ', make('code', { text: profile.check_command_windows })]));
        paths.appendChild(make('p', { className: 'small-note' },
          '기본값은 GPT-SoVITS 폴더 안의 GPT_SoVITS/pretrained_models 입니다(예: F:\\FDE\\GPT-SOVITS\\GPT_SOVITS\\PRETRAINED_MODELS).' +
          ' 다른 곳에 두었으면 환경 변수 PRETRAINED_MODELS_ROOT 또는 canary.json 의 pretrained_models_root 로 바꿉니다.'));
      } else {
        paths.appendChild(make('p', { className: 'good', id: 'profileReady' + suffix },
          ['로컬 가중치 확인됨: ', make('code', { text: profile.resolved_dir })]));
      }
      if (plan) {
        paths.appendChild(make('div', { className: 'plan-line', id: 'profilePlan' + suffix }, [
          plan.summary_ko + ' ', make('code', { text: plan.command_line })
        ]));
      }
    }

    function render() {
      normalizeMode();
      renderOne('Training');
      renderOne('Eval');
      refreshTrainStartButton();
      trainingApi.updateLaunch();
      listeners.forEach(function (callback) { try { callback(); } catch (error) { /* 다음 갱신에 다시 */ } });
    }

    function refreshTrainStartButton() {
      const button = $('trainStartBtn');
      if (!button) return;
      const profile = selectedProfile();
      const state = lastTrainState;
      if (!state) { button.disabled = true; return; }
      const missingRef = (state.missing || []).some(function (item) { return String(item).indexOf('참조 음성') === 0; });
      if (mode === 'zero-shot') {
        const ready = !!(profile && profile.zero_shot_ready);
        button.textContent = 'Zero-Shot 모델 등록';
        button.disabled = !!state.running || !profile || !ready || missingRef;
        const box = $('trainMissing');
        if (box) {
          box.textContent = missingRef
            ? 'Zero-Shot 등록 전에 더 녹음할 것: 참조 음성 1개'
            : (!ready ? '선택한 프로필의 사전 학습 가중치가 없다 — 아래 경로와 확인 명령을 본다.' : 'Zero-Shot 등록 준비됐습니다. 학습용·평가용 녹음은 필요 없고, 등록 뒤 ④에서 자동 평가한다.');
          box.className = (missingRef || !ready) ? '' : 'good';
        }
      } else {
        button.textContent = '학습 시작';
        const ready = !!(profile && profile.supports_finetune && profile.finetune_ready);
        const unsupported = !!(profile && !profile.supports_finetune);
        button.disabled = !!state.running || (state.missing || []).length > 0 || !profile || !ready;
        const box = $('trainMissing');
        if (box) {
          box.textContent = unsupported
            ? 'Zero-Shot 전용 프로필이라 소수 데이터셋 파인튜닝을 지원하지 않는다. Zero-Shot 추론으로 전환한다.'
            : (state.missingText || '');
          box.className = state.missingClass || '';
        }
      }
    }

    function setSelection(nextProfile, nextMode, save) {
      const profile = findProfile(nextProfile);
      if (profile) profileId = profile.id;
      if (nextMode === 'zero-shot' || nextMode === 'finetune') mode = nextMode;
      if (save) writeSaved();
      render();
    }

    function chooseProfile(value) {
      setSelection(value, mode, true);
    }

    function chooseMode(value) {
      setSelection(profileId, value, true);
    }

    async function load(force) {
      try {
        data = await studio.json('/api/models/profiles');
      } catch (error) {
        data = null;
        ['Training', 'Eval'].forEach(function (suffix) {
          const note = $('profileNote' + suffix);
          if (note) note.textContent = '모델 프로필을 불러오지 못했다: ' + errorMessage(error);
        });
        return;
      }
      const saved = readSaved();
      const items = profiles();
      const wanted = (saved && saved.profile) || (window.uiState && uiState.query('profile')) || (data && data.default) || '';
      const matched = items.find(function (item) { return item.id === wanted; });
      profileId = matched ? matched.id : (items[0] ? items[0].id : '');
      if (saved && (saved.mode === 'zero-shot' || saved.mode === 'finetune')) mode = saved.mode;
      normalizeMode();
      render();
    }

    function wire() {
      ['Training', 'Eval'].forEach(function (suffix) {
        const select = $('profileSelect' + suffix);
        const modeSelect = $('profileMode' + suffix);
        const refresh = $('profilesRefresh' + suffix);
        if (select) select.addEventListener('change', function (event) { chooseProfile(event.target.value); });
        if (modeSelect) modeSelect.addEventListener('change', function (event) { chooseMode(event.target.value); });
        if (refresh) refresh.addEventListener('click', function () { load(true); });
      });
    }

    return {
      load: load, wire: wire, render: render, refreshTrainStartButton: refreshTrainStartButton,
      selectedProfile: selectedProfile, selectedMode: selectedMode, badgeText: badgeText,
      profileId: function () { return profileId; },
      subscribe: function (callback) { listeners.push(callback); },
      setTrainState: function (state) { lastTrainState = state; refreshTrainStartButton(); }
    };
  })();

  // --- ② Voice Spec & Dataset QC --------------------------------------------------------------

  const datasetApi = (function () {
    let loaded = false;
    let takesKind = 'train';

    async function load() {
      loaded = true;
      await refreshAll();
    }

    async function refreshAll() {
      await Promise.allSettled([loadVoice(), loadProgress(), loadTakes(), loadBundle(), loadSnapshots()]);
    }

    async function loadVoice() {
      try {
        const data = await studio.json('/api/voice-spec');
        renderVoiceSpec(data);
        renderQualitySpec(data);
      } catch (error) {
        $('voiceSpec').textContent = '화자 스펙을 불러오지 못했다: ' + errorMessage(error);
      }
    }

    function renderVoiceSpec(spec) {
      const box = $('voiceSpec');
      box.replaceChildren();
      const ref = spec.ref || {};
      const limits = spec.limits || {};
      const rows = [];
      if (ref.exists) {
        const size = ref.duration_sec !== null && ref.duration_sec !== undefined ? ref.duration_sec + '초' : '길이를 읽지 못함';
        rows.push(['참조 음성 (실측)', size + ' · ' + (ref.sample_rate || '?') + 'Hz · ' + (ref.channels || '?') + 'ch · ' + (ref.bit_depth || '?') + '-bit']);
      } else {
        rows.push(['참조 음성', '아직 없습니다 — /recorder/?set=ref 에서 녹음합니다.']);
      }
      rows.push(['기준', limits.min_sec + '–' + limits.max_sec + '초 · Mono(' + limits.channels + 'ch) · ' + limits.bit_depth + '-bit PCM · 목표 샘플레이트 ' + (limits.target_sr || []).join(' / ') + 'Hz']);
      rows.push(['허용 라이선스', (spec.licenses || []).join(', ')]);
      rows.push(['화자', spec.speaker || '—']);
      const dl = make('dl', { className: 'kv' });
      rows.forEach(function (pair) {
        dl.appendChild(make('dt', { text: pair[0] }));
        dl.appendChild(make('dd', { text: pair[1] }));
      });
      box.appendChild(dl);
    }

    function renderQualitySpec(spec) {
      const t = spec.thresholds || {};
      const items = [
        ['clipping', '소리 찢어짐 (클리핑)', '|샘플| ≥ ' + t.clip_abs + ' 가 하나라도 있으면 불량'],
        ['volume', '소리가 작음 (무음/저볼륨)', 'RMS dBFS — 경고 < ' + t.rms_warn_dbfs + ', 불량 < ' + t.rms_fail_dbfs],
        ['duration', '길이', t.min_sec + '–' + t.max_sec + '초 밖이면 불량'],
        ['padding', '앞뒤 침묵', '경고 > ' + t.pad_warn_ms + 'ms, 불량 > ' + t.pad_fail_ms + 'ms'],
        ['snr', '잡음 대비 목소리 (추정 SNR)', '경고 < ' + t.snr_warn_db + 'dB, 불량 < ' + t.snr_fail_db + 'dB'],
        ['peak', '순간 최대 음량', '피크 > ' + t.peak_warn_dbfs + ' dBFS 경고, > ' + t.peak_fail_dbfs + ' dBFS 불량 (목표 -12 ~ -6)'],
        ['clarity', '목소리 선명도', '2~5kHz − 100~500Hz. 본인 기준 대비 -' + t.clarity_warn_db + 'dB 경고, -' + t.clarity_fail_db + 'dB 불량 (통과 녹음 ' + t.baseline_min_samples + '개부터)'],
        ['active_rms', '목소리 크기 일관성', '본인 기준 대비 ±' + t.active_rms_warn_db + 'dB 경고, ±' + t.active_rms_fail_db + 'dB 불량 (기준 없으면 권장 ' + t.active_rms_recommend_low_dbfs + '~' + t.active_rms_recommend_high_dbfs + ' dBFS)'],
        ['bandwidth', '고음 대역 (먹먹함)', t.band_cutoff_hz + 'Hz 이상 고역 비율 — ' + t.band_warn_db + 'dB 미만 경고, ' + t.band_fail_db + 'dB 미만 불량 (3.4kHz 컷 감지)'],
        ['dc_offset', '한쪽 쏠림 (DC 오프셋)', '평균 샘플 ±' + t.dc_offset_warn + ' 초과 경고'],
        ['internal_silence', '과도한 내부 침묵', '활성 구간 사이 빈 구간 ' + t.internal_silence_warn_ms + 'ms 초과 경고']
      ];
      const box = $('qualitySpec');
      box.replaceChildren();
      box.appendChild(make('p', { className: 'hint', text: '항목 이름에 마우스를 올리거나 키보드로 초점을 맞추면 쉬운 설명과 고치는 법이 보여요.' }));
      const chips = make('div', { className: 'q-chips' });
      items.forEach(function (item) {
        const chip = make('button', { type: 'button', className: 'q-chip', dataset: { quality: item[0] }, text: QUALITY_GUIDE[item[0]].name });
        qualityTips.decorate(chip, item[0], '', '');
        chips.appendChild(chip);
      });
      box.appendChild(chips);
      const dl = make('dl', { className: 'kv', style: 'margin-top:8px' });
      items.forEach(function (item) {
        dl.appendChild(qualityTips.decorate(make('dt', { tabindex: '0', text: item[1] }), item[0], '', ''));
        dl.appendChild(make('dd', { text: item[2] }));
      });
      box.appendChild(dl);
    }

    async function loadProgress() {
      try {
        const data = await studio.json('/api/studio');
        renderProgress(data);
      } catch (error) {
        $('qcProgress').textContent = '녹음 진행을 불러오지 못했다: ' + errorMessage(error);
      }
    }

    function renderProgress(data) {
      const rec = data.recordings || {};
      const box = $('qcProgress');
      box.replaceChildren();
      const dl = make('dl', { className: 'kv' });
      [['ref', '참조 음성'], ['eval', '평가 문장'], ['train', '학습 문장']].forEach(function (pair) {
        const item = rec[pair[0]] || { done: 0, total: 0 };
        dl.appendChild(make('dt', { text: pair[1] }));
        const dd = make('dd');
        dd.appendChild(make('span', { text: item.done + ' / ' + item.total }));
        if (item.total > 0 && item.done >= item.total) dd.appendChild(make('span', { className: 'pill ok', style: 'margin-left:6px', text: '완료' }));
        dl.appendChild(dd);
      });
      box.appendChild(dl);
      const missing = data.missing || [];
      $('qcMissing').textContent = missing.length ? '더 녹음할 것: ' + missing.join(', ') : '녹음이 준비됐습니다.';
      $('qcMissing').className = missing.length ? 'hint' : 'hint good';
    }

    let takesData = null;
    let takesFilter = 'failed'; // 실패 중심이 기본. "전체 take 보기" 로 모두 본다
    const promptCache = {};
    let loadSeq = 0;

    function promptText(kind, id) {
      const map = promptCache[kind];
      return map && map[id] ? map[id] : '';
    }

    async function loadTakes() {
      const seq = ++loadSeq;
      const kind = takesKind;
      try {
        const needPrompts = !promptCache[kind];
        const results = await Promise.all([
          studio.json('/api/dataset/takes?kind=' + encodeURIComponent(kind)),
          needPrompts ? studio.json('/api/prompts/' + kind).catch(function () { return null; }) : Promise.resolve(null)
        ]);
        if (seq !== loadSeq) return;
        if (results[1] && results[1].prompts) {
          promptCache[kind] = {};
          results[1].prompts.forEach(function (prompt) { promptCache[kind][prompt.prompt_id] = prompt.text || ''; });
        }
        renderTakes(results[0]);
      } catch (error) {
        if (seq !== loadSeq) return;
        takesData = null;
        tbody('takesTable').replaceChildren(emptyRow(3, 'take 이력을 불러오지 못했어요: ' + errorMessage(error)));
        $('takesSummary').textContent = 'take 이력을 불러오지 못했어요.';
      }
    }

    function checkList(quality) {
      return quality && Array.isArray(quality.checks) ? quality.checks : [];
    }

    function problemChecks(quality) {
      const checks = checkList(quality);
      const bad = checks.filter(function (check) { return check.status !== 'pass'; });
      if (bad.length) return bad;
      const reasons = quality && Array.isArray(quality.reasons)
        ? quality.reasons.filter(function (reason) { return reason.status !== 'pass'; }) : [];
      if (reasons.length) return reasons;
      if (quality && quality.verdict && quality.verdict !== 'pass') {
        return [{ id: 'file', label: '확인 불가', status: 'fail', detail: '품질 결과를 읽지 못했어요.' }];
      }
      return [];
    }

    function needsAttention(quality) {
      if (!quality) return true;
      return quality.verdict !== 'pass' || problemChecks(quality).length > 0;
    }

    function verdictRank(quality) {
      const bad = problemChecks(quality);
      if (bad.some(function (check) { return check.status === 'fail'; })) return 0;
      if (bad.length) return 1;
      if (quality && quality.verdict !== 'pass') return 2;
      return 3;
    }

    function entriesOf(data) {
      if (!data) return [];
      const kind = data.kind || takesKind;
      const list = [];
      const takes = data.takes || {};
      Object.keys(takes).sort().forEach(function (id) {
        (takes[id] || []).forEach(function (item) {
          list.push({
            kind: kind, promptId: id, take: item.take, text: promptText(kind, id),
            item: item, quality: item.quality || { verdict: 'unknown', checks: [] }, readOnly: !!item.read_only
          });
        });
      });
      return list;
    }

    function stateOfEntries(list) {
      const adoptedPass = {};
      list.forEach(function (entry) {
        if (entry.item.adopted && !needsAttention(entry.quality)) adoptedPass[entry.promptId] = entry.take;
      });
      return list.map(function (entry) {
        if (!needsAttention(entry.quality)) return { entry: entry, state: 'pass' };
        const fixed = adoptedPass[entry.promptId];
        if (fixed !== undefined && fixed !== entry.take) return { entry: entry, state: 'resolved', adoptedTake: fixed };
        return { entry: entry, state: 'active' };
      });
    }

    function durationText(value) {
      return value !== null && value !== undefined && !Number.isNaN(Number(value)) ? Number(value).toFixed(2) + '초' : '길이 모름';
    }

    function passSummary(quality, problemCount) {
      const passed = checkList(quality).filter(function (check) { return check.status === 'pass'; })
        .map(function (check) { return qualityTips.nameOf(check.id, check.label); });
      const rest = Math.max(0, (checkList(quality).length || 11) - problemCount);
      const text = '✓ 나머지 ' + rest + '항목 통과';
      const node = make('span', { className: 'q-pass-summary', tabindex: '0', text: text });
      if (passed.length) {
        node.setAttribute('data-quality-tip', '__summary__');
        node.setAttribute('data-tip-title', '통과한 항목 ' + passed.length + '개');
        node.setAttribute('data-tip-detail', passed.join(' · '));
        node.setAttribute('aria-describedby', 'qualityTooltip');
      }
      node.setAttribute('aria-label', text + (passed.length ? ': ' + passed.join(', ') : ''));
      return node;
    }

    function takeRow(entry, stateItem) {
      const item = entry.item;
      const quality = entry.quality;
      const problems = problemChecks(quality);
      const verdict = quality.verdict || 'unknown';
      const kindOfRow = stateItem && stateItem.state ? stateItem.state : (verdict === 'pass' && !problems.length ? 'pass' : 'active');
      const adoptedTake = stateItem && stateItem.adoptedTake !== undefined ? stateItem.adoptedTake : '';
      const row = make('tr', {
        className: 'take-row ' + (kindOfRow === 'active' ? 'problem' : kindOfRow),
        dataset: { prompt: entry.promptId, take: String(entry.take), kind: entry.kind, verdict: verdict, state: kindOfRow }
      });
      const main = make('td', { className: 'take-main' });
      main.appendChild(make('div', { className: 'take-line' }, [
        make('span', { className: 'take-pid', text: entry.promptId }),
        make('span', { className: 'take-text', text: entry.text || '문장 미리보기를 불러오지 못했어요', title: entry.text || '' })
      ]));
      const labels = make('div', { className: 'take-labels' });
      if (problems.length) {
        problems.forEach(function (check) { labels.appendChild(qualityTips.badge(check)); });
        if (kindOfRow === 'resolved') {
          labels.appendChild(make('span', { className: 'resolved-note', text: '해결됨 · 지금 반영된 take #' + adoptedTake + '가 통과했어요' }));
        }
        if (checkList(quality).length > problems.length) labels.appendChild(passSummary(quality, problems.length));
      } else if (verdict === 'pass') {
        labels.appendChild(make('span', { className: 'pill ok', text: '✓ 11항목 모두 통과' }));
      } else {
        labels.appendChild(make('span', { className: 'pill neutral', text: '판정 정보 없음' }));
      }
      main.appendChild(labels);
      row.appendChild(main);

      const meta = make('td', { className: 'take-meta-cell' });
      meta.appendChild(make('div', { className: 'take-no', text: '#' + entry.take }));
      meta.appendChild(make('div', { className: 'take-dur', text: durationText(item.duration_sec) }));
      const adopt = make('div', { className: 'take-adopt' });
      adopt.appendChild(pill(item.adopted ? '반영됨' : '미채택', item.adopted ? 'ok' : 'neutral'));
      if (entry.readOnly) adopt.appendChild(make('span', { className: 'muted small-note', style: 'margin-left:4px', text: '가져온 녹음' }));
      meta.appendChild(adopt);
      row.appendChild(meta);

      const actions = make('td', { className: 'take-actions' });
      if (entry.readOnly) {
        actions.appendChild(make('span', { className: 'muted small-note', text: '읽기 전용' }));
      } else {
        const rerecord = make('button', { type: 'button', className: 'rerecord-btn', dataset: { action: 'rerecord' }, text: '재녹음' });
        rerecord.title = '이 탭을 떠나지 않고 오른쪽 패널에서 다시 녹음해요';
        rerecord.addEventListener('click', function () { openRerecord(entry); });
        actions.appendChild(rerecord);
        const play = make('button', { type: 'button', className: 'ghost', dataset: { action: 'play' }, text: '듣기' });
        play.addEventListener('click', function () { playTake(entry.kind, entry.promptId, entry.take); });
        actions.appendChild(play);
        if (!item.adopted) {
          const adoptButton = make('button', { type: 'button', className: 'ghost', dataset: { action: 'adopt' }, text: '반영' });
          adoptButton.addEventListener('click', function () { adoptTake(entry.kind, entry.promptId, entry.take, adoptButton); });
          actions.appendChild(adoptButton);
        }
      }
      row.appendChild(actions);
      return row;
    }

    function renderTakes(data) {
      takesData = data;
      const body = tbody('takesTable');
      body.replaceChildren();
      const all = entriesOf(data);
      const states = stateOfEntries(all);
      const order = { active: 0, resolved: 1, pass: 2 };
      states.sort(function (a, b) {
        return order[a.state] - order[b.state] ||
          verdictRank(a.entry.quality) - verdictRank(b.entry.quality) ||
          a.entry.promptId.localeCompare(b.entry.promptId) || (Number(a.entry.take) - Number(b.entry.take));
      });
      const active = states.filter(function (item) { return item.state === 'active'; });
      const passCount = states.filter(function (item) { return item.state === 'pass'; }).length;
      const resolvedCount = states.filter(function (item) { return item.state === 'resolved'; }).length;
      const summary = $('takesSummary');
      summary.replaceChildren();
      summary.appendChild(document.createTextNode('손볼 take '));
      summary.appendChild(make('strong', { className: active.length ? 'bad' : '', text: String(active.length) }));
      summary.appendChild(document.createTextNode('개 · 통과 ' + passCount + '개 · 전체 ' + all.length + '개 take' + (resolvedCount ? ' · 해결됨 ' + resolvedCount + '개' : '')));
      const failedButton = $('takesFilterFailed');
      const allButton = $('takesFilterAll');
      if (failedButton) { failedButton.textContent = '실패만 (' + active.length + ')'; failedButton.setAttribute('aria-pressed', takesFilter === 'failed' ? 'true' : 'false'); }
      if (allButton) { allButton.textContent = '전체 take 보기 (' + all.length + ')'; allButton.setAttribute('aria-pressed', takesFilter === 'all' ? 'true' : 'false'); }
      const kindName = data.kind === 'eval' ? '평가 문장' : '학습 문장';
      $('takesStatus').textContent = all.length + '개 take · ' + kindName + (takesFilter === 'failed' ? ' · 통과하지 못한 항목만' : ' · 전체');
      $('takesStatus').className = 'hint';
      if (!all.length) {
        body.appendChild(emptyRow(3, '저장된 take가 없어요. 문장을 녹음하면 여기에 쌓여요.'));
        return;
      }
      const visible = takesFilter === 'failed' ? active : states;
      if (!visible.length) {
        body.appendChild(make('tr', null, make('td', { colspan: 3, className: 'takes-empty' }, [
          make('strong', { text: '통과하지 못한 take가 없어요' }),
          '모든 take가 11항목 품질 기준을 통과했어요. “전체 take 보기”에서 모두 볼 수 있어요.'
        ])));
        return;
      }
      visible.forEach(function (item) { body.appendChild(takeRow(item.entry, item)); });
    }

    function setFilter(filter) {
      takesFilter = filter === 'all' ? 'all' : 'failed';
      if (takesData) renderTakes(takesData);
    }

    function problemEntries() {
      return stateOfEntries(entriesOf(takesData))
        .filter(function (item) { return item.state === 'active' && !item.entry.readOnly; })
        .map(function (item) { return item.entry; });
    }

    function nextProblem(current) {
      const list = problemEntries();
      if (!list.length) return null;
      const here = list.findIndex(function (entry) { return entry.promptId === current.promptId && Number(entry.take) === Number(current.take); });
      for (let step = 1; step <= list.length; step += 1) {
        const candidate = list[((here < 0 ? 0 : here) + step) % list.length];
        if (candidate.promptId !== current.promptId) {
          return { kind: candidate.kind, promptId: candidate.promptId, take: candidate.take, text: candidate.text, quality: candidate.quality };
        }
      }
      return null;
    }

    function openRerecord(entry) {
      if (typeof datasetRecorder !== 'undefined' && datasetRecorder && typeof datasetRecorder.open === 'function') {
        datasetRecorder.open({
          kind: entry.kind, promptId: entry.promptId, take: entry.take, text: entry.text, quality: entry.quality,
          getNext: nextProblem,
          onSaved: async function () {
            await Promise.allSettled([loadTakes(), loadProgress(), loadBundle()]);
          }
        });
        return;
      }
      // dataset-recorder.js 가 없을 때만 쓰는 안전망. 평소에는 페이지를 떠나지 않는다.
      location.href = '/recorder/?set=' + encodeURIComponent(entry.kind);
    }

    async function adoptTake(kind, id, take, button) {
      button.disabled = true;
      try {
        await postJson('/api/recordings/' + encodeURIComponent(kind) + '/' + encodeURIComponent(id) + '/adopt/' + take);
        await Promise.allSettled([loadTakes(), loadProgress(), loadBundle()]);
        $('takesStatus').textContent = id + ' take #' + take + ' 를 반영했어요.';
        $('takesStatus').className = 'hint good';
      } catch (error) {
        $('takesStatus').textContent = '반영하지 못했어요: ' + errorMessage(error);
        $('takesStatus').className = 'hint bad';
        button.disabled = false;
      }
    }

    async function playTake(kind, id, take) {
      try {
        const response = await studio.call('/api/takes/' + encodeURIComponent(kind) + '/' + encodeURIComponent(id) + '/' + take + '.wav');
        const blob = await response.blob();
        const player = $('takePlayer');
        if (player.dataset.url) URL.revokeObjectURL(player.dataset.url);
        const url = URL.createObjectURL(blob);
        player.dataset.url = url;
        player.src = url;
        player.hidden = false;
        player.play().catch(function () {});
      } catch (error) {
        $('takesStatus').textContent = '소리를 불러오지 못했어요: ' + errorMessage(error);
        $('takesStatus').className = 'hint bad';
      }
    }

    async function loadSnapshots() {
      try {
        const data = await studio.json('/api/dataset');
        renderSnapshots(data);
      } catch (error) {
        const box = $('snapshotList');
        box.replaceChildren(make('p', { className: 'hint bad', text: '데이터 스냅샷을 불러오지 못했다: ' + errorMessage(error) }));
      }
    }

    function renderSnapshots(data) {
      const box = $('snapshotList');
      box.replaceChildren();
      const snapshots = data.snapshots || [];
      if (!snapshots.length) {
        box.appendChild(make('p', { className: 'empty', text: '아직 데이터 스냅샷이 없습니다. 학습을 시작하면 intake 단계가 dataset-vYYYYMMDD 스냅샷을 만듭니다. (학습 대본 ' + (data.prompts_count || 0) + '문장)' }));
        return;
      }
      const table = make('table', { className: 'res', id: 'snapshotTable' });
      table.appendChild(make('thead', null, make('tr', null, [
        make('th', { text: '스냅샷' }), make('th', { text: '만든 시각' }), make('th', { text: '학습' }), make('th', { text: '검증' }),
        make('th', { text: '추가' }), make('th', { text: '제외' }), make('th', { text: '남김' })
      ])));
      const tb = make('tbody');
      snapshots.slice().reverse().forEach(function (snap) {
        const nameCell = make('td', { className: 'mono' }, [snap.name]);
        if (snap.name === data.latest) nameCell.appendChild(make('span', { className: 'pill ok', style: 'margin-left:6px', text: '최신' }));
        tb.appendChild(make('tr', { dataset: { snapshot: snap.name } }, [
          nameCell,
          make('td', { className: 'mono', text: snap.created_at || '—' }),
          make('td', { className: 'num', text: String(snap.train) }),
          make('td', { className: 'num', text: String(snap.val) }),
          make('td', { className: 'num', text: String(snap.added) }),
          make('td', { className: 'num', text: String(snap.removed) }),
          make('td', { className: 'num', text: String(snap.held_count) })
        ]));
      });
      table.appendChild(tb);
      const wrap = make('div', { className: 'table-wrap' });
      wrap.appendChild(table);
      box.appendChild(wrap);
    }

    async function loadBundle() {
      try {
        const data = await studio.json('/api/bundle');
        renderBundle(data);
      } catch (error) {
        $('bundleSummary').textContent = '번들 상태를 불러오지 못했다: ' + errorMessage(error);
      }
    }

    function renderBundle(data) {
      const summary = $('bundleSummary');
      summary.replaceChildren();
      if (!data.exists) {
        summary.appendChild(make('p', { className: 'empty', text: '아직 작업용 번들이 없습니다. 아래에서 recordings.jsonl 을 가져오면 data/studio/pipeline_bundle.json 이 생깁니다.' }));
      } else {
        const dl = make('dl', { className: 'kv' });
        dl.appendChild(make('dt', { text: '상태' }));
        const dd = make('dd');
        dd.appendChild(pill(data.valid ? '유효' : '오류 ' + (data.errors || []).length + '건', data.valid ? 'ok' : 'bad'));
        dd.appendChild(make('span', {
          className: 'muted', style: 'margin-left:8px',
          text: '아티팩트 ' + (data.artifacts_count || 0) + '개 · 프롬프트 ' + (data.prompts_count || 0) + '개 · 경고 ' + ((data.warnings || []).length) + '건'
        }));
        dl.appendChild(dd);
        dl.appendChild(make('dt', { text: '경로' }));
        dl.appendChild(make('dd', { className: 'mono', text: 'data/studio/pipeline_bundle.json' }));
        summary.appendChild(dl);
      }
      const gatesBox = $('bundleGates');
      gatesBox.replaceChildren();
      const gates = data.gates || {};
      STAGES.forEach(function (stage) {
        const gate = gates[stage] || { gate: 'unmet', label: '미충족' };
        gatesBox.appendChild(make('span', {
          className: 'gate-badge ' + gate.gate, dataset: { stage: stage, gate: gate.gate }, text: stage + ' · ' + gate.label
        }));
      });
      const errorsBox = $('bundleErrors');
      errorsBox.replaceChildren();
      if (data.errors && data.errors.length) {
        const ul = make('ul', { className: 'err-list' });
        data.errors.slice(0, 12).forEach(function (item) {
          ul.appendChild(make('li', { text: (item.code ? item.code + ': ' : '') + (item.message || JSON.stringify(item)) }));
        });
        errorsBox.appendChild(ul);
      }
      if (data.warnings && data.warnings.length) {
        const ul = make('ul', { className: 'warn-list' });
        data.warnings.slice(0, 6).forEach(function (item) {
          ul.appendChild(make('li', { text: (item.code ? item.code + ': ' : '') + (item.message || '') }));
        });
        errorsBox.appendChild(ul);
      }
      const body = tbody('bundleTable');
      body.replaceChildren();
      const artifacts = data.artifacts || [];
      if (!artifacts.length) {
        body.appendChild(emptyRow(9, '아직 가져온 아티팩트가 없습니다.'));
        return;
      }
      artifacts.slice(0, 300).forEach(function (art) {
        body.appendChild(make('tr', { dataset: { artifact: art.id || '' } }, [
          make('td', { className: 'mono', text: art.prompt_id || '—' }),
          make('td', { className: 'num', text: art.take !== undefined && art.take !== null ? String(art.take) : '—' }),
          make('td', { text: art.role || '—' }),
          make('td', { text: art.speaker_id || '—' }),
          make('td', { className: 'mono', text: art.group_id || '—' }),
          make('td', { className: 'mono', text: art.parent_id || '—' }),
          make('td', { text: art.status || '—' }),
          make('td', { text: art.split || '—' }),
          make('td', { className: 'mono', text: art.sha256 ? String(art.sha256).slice(0, 12) : '—', title: art.sha256 || '' })
        ]));
      });
      if (artifacts.length > 300) {
        body.appendChild(emptyRow(9, '아티팩트가 많아 앞 300개만 보여 줍니다(전체 ' + artifacts.length + '개).'));
      }
    }

    async function importRecordings(file) {
      const status = $('importStatus');
      status.className = 'hint';
      status.textContent = '가져오는 중… ' + file.name;
      try {
        const text = await file.text();
        const data = await studio.json('/api/bundle/import-recordings?split_ratio=0.1&seed=42', {
          method: 'POST', headers: { 'Content-Type': 'text/plain; charset=utf-8' }, body: text
        });
        status.className = 'hint ' + (data.valid ? 'good' : 'bad');
        status.textContent = '가져왔습니다: ' + data.rows + '줄 · 추가 ' + data.added + '개 · 동일 ' + data.skipped + '개 · 아티팩트 ' + data.artifacts_count + '개' +
          (data.valid ? '' : ' · 번들 오류 ' + (data.errors || []).length + '건');
        await Promise.allSettled([loadBundle(), loadSnapshots(), loadTakes()]);
      } catch (error) {
        status.className = 'hint bad';
        status.textContent = '가져오지 못했습니다: ' + errorMessage(error);
      }
    }

    async function importBundle(file) {
      const status = $('importStatus');
      status.className = 'hint';
      status.textContent = '번들을 읽는 중… ' + file.name;
      try {
        const text = await file.text();
        let parsed;
        try { parsed = JSON.parse(text); } catch (error) { throw new Error('번들 JSON 을 읽을 수 없다: ' + error.message); }
        const data = await studio.json('/api/bundle/import', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(parsed)
        });
        status.className = 'hint ' + (data.valid ? 'good' : 'bad');
        status.textContent = '번들을 병합했습니다: 추가 ' + data.added + '개 · 동일 ' + data.skipped + '개 · 아티팩트 ' + data.artifacts_count + '개';
        await Promise.allSettled([loadBundle(), loadSnapshots()]);
      } catch (error) {
        status.className = 'hint bad';
        status.textContent = '가져오지 못했습니다: ' + errorMessage(error);
      }
    }

    async function validateBundle() {
      const status = $('importStatus');
      status.className = 'hint';
      status.textContent = '번들 다시 검증하는 중…';
      try {
        const data = await studio.json('/api/dataset/validate', { method: 'POST', body: '' });
        status.className = 'hint ' + (data.valid ? 'good' : 'bad');
        status.textContent = '검증 (' + (data.source || '') + '): ' + (data.valid ? '유효' : '오류 ' + (data.errors || []).length + '건') + ' · 경고 ' + ((data.warnings || []).length) + '건';
        await loadBundle();
      } catch (error) {
        status.className = 'hint bad';
        status.textContent = '검증하지 못했습니다: ' + errorMessage(error);
      }
    }

    function setKind(kind) {
      takesKind = kind === 'eval' ? 'eval' : 'train';
      takesData = null;
      loadTakes();
    }

    function wire() {
      if ($('datasetRefreshBtn')) $('datasetRefreshBtn').addEventListener('click', function () { refreshAll(); });
      if ($('takesKind')) $('takesKind').addEventListener('change', function (event) { setKind(event.target.value); });
      if ($('takesRefreshBtn')) $('takesRefreshBtn').addEventListener('click', function () { loadTakes(); });
      if ($('takesFilterFailed')) $('takesFilterFailed').addEventListener('click', function () { setFilter('failed'); });
      if ($('takesFilterAll')) $('takesFilterAll').addEventListener('click', function () { setFilter('all'); });
      if ($('bundleRefreshBtn')) $('bundleRefreshBtn').addEventListener('click', function () { validateBundle(); });
      if ($('importRecordingsInput')) $('importRecordingsInput').addEventListener('change', function (event) {
        const file = event.target.files && event.target.files[0];
        event.target.value = '';
        if (file) importRecordings(file);
      });
      if ($('importBundleInput')) $('importBundleInput').addEventListener('change', function (event) {
        const file = event.target.files && event.target.files[0];
        event.target.value = '';
        if (file) importBundle(file);
      });
    }

    return { load: load, refreshAll: refreshAll, wire: wire, isLoaded: function () { return loaded; } };
  })();

  // --- ③ Training & Experiments ---------------------------------------------------------------

  const trainingApi = (function () {
    let loaded = false;
    let lastStudio = null;
    let selectedRun = null;
    let shownCheckpoints = '';  // 폴링이 표를 다시 그려 듣던 소리를 끊지 않게, 지금 그려 둔 실행과 상태를 적어 둔다
    let runsCache = [];
    let schema = {};
    let editing = false;
    let chosen = null;
    let inputs = {};
    let comparisonVersion = 0;

    function currentRun() {
      return runsCache.find(run => run.run_id === chosen);
    }

    function failureFor(run) {
      if (run?.failure) return run.failure;
      const model = lastStudio?.models?.find(item => item.id === run?.model_id);
      if (model?.gate?.passed === false) {
        return { message: '자동 평가 탈락 · ' + (model.gate.reasons || []).join(' · '),
          action: '실험에서 기준 모델과 회귀 지표를 비교하세요.' };
      }
      return null;
    }

    function renderDesk() {
      const list = $('recordList');
      list.replaceChildren();
      $('deskCount').textContent = runsCache.length + '건';
      if (!runsCache.length) list.textContent = '첫 학습을 시작하면 기록이 여기에 표시됩니다.';
      for (const run of runsCache) {
        const failure = failureFor(run);
        const name = failure && run.registered ? '평가 탈락' : { registered: '등록 완료', failed: '실패', running: '진행 중' }[run.status] || run.status;
        const item = make('button', { className: 'desk-record', 'aria-pressed': String(run.run_id === chosen) }, [
          make('span', {}, [make('b', { text: run.run_id }), make('small', { text: run.dataset_id || '확인 안 함' })]),
          make('span', { text: run.started_at || '확인 안 함' }),
          make('span', { className: failure ? 'failed' : '', text: name })
        ]);
        item.onclick = () => {
          chosen = run.run_id;
          renderDesk();
          $('closeDetail').focus({ preventScroll: true });
        };
        list.appendChild(item);
      }
      const run = currentRun();
      $('deskDetail').hidden = editing || !run;
      if (editing) updateLaunch();
      if (!run) return;
      const failure = failureFor(run);
      $('recordSummary').replaceChildren(
        make('h3', { text: run.run_id }),
        make('p', { text: run.dataset_id || '데이터셋 확인 안 함' }),
        make('p', { text: failure ? failure.message + ' ' + failure.action :
          run.registered ? '모델이 등록됐습니다. 실험에서 회귀 지표를 비교하세요.' : '실행 로그에서 진행 상황을 확인하세요.' })
      );
    }

    function showDesk(experiment) {
      editing = experiment;
      const run = currentRun();
      $('historyView').setAttribute('aria-pressed', String(!editing));
      $('experimentView').setAttribute('aria-pressed', String(editing));
      $('deskHeading').textContent = editing ? '학습 조건 비교' : '학습 및 실험 이력';
      $('recordList').hidden = editing;
      $('deskCount').hidden = editing;
      $('adjustments').hidden = $('parameterList').hidden = $('comparison').hidden = !editing;
      $('trainStartBtn').hidden = editing && modelProfiles.selectedMode() !== 'zero-shot';
      const failure = failureFor(run);
      $('failureBanner').hidden = !editing || !failure;
      renderDesk();
      if (!editing) return;
      if (failure) $('failureBanner').textContent = run.run_id + ' · ' + failure.message + ' ' + failure.action;
      if ($('optionForm').dataset.source !== (chosen || '')) buildForm(run?.options);
      updateLaunch();
      const models = lastStudio?.models || [];
      const candidates = models.filter(model => model.id !== lastStudio.serving?.prod);
      const target = $('compareModel');
      target.replaceChildren(new Option('평가 대상 선택', ''), ...candidates.map(model => new Option(model.id, model.id)));
      if (run?.compare && candidates.some(model => model.id === run.model_id)) target.value = run.model_id;
      loadComparison(true);
    }

    function buildForm(values) {
      const form = $('optionForm');
      form.dataset.source = chosen || '';
      form.replaceChildren();
      inputs = {};
      for (const [key, rule] of Object.entries(schema)) {
        const field = make('input', { type: 'number', name: key, required: true, min: rule.minimum,
          max: rule.maximum, step: rule.step, value: values?.[key] ?? rule.default });
        const hint = rule.description || [rule.minimum ?? '확인 안 함', rule.maximum ?? '확인 안 함'].join(' – ');
        form.appendChild(make('label', {}, [rule.title + ' (' + rule.unit + ')', field, make('small', { text: hint })]));
        inputs[key] = field;
        field.oninput = updateTable;
      }
      updateTable();
    }

    function updateTable() {
      const run = currentRun();
      const table = make('table');
      table.appendChild(make('tr', {}, ['설정', '기본', '기록', '초안'].map(text => make('th', { text }))));
      let changes = 0;
      for (const [key, rule] of Object.entries(schema)) {
        const input = inputs[key];
        if (input.valueAsNumber !== rule.default) changes++;
        const cells = [rule.title + ' (' + rule.unit + ')', rule.default, run?.options?.[key] ?? '확인 안 함', input.validity.valid ? input.value : '입력 확인'];
        table.appendChild(make('tr', {}, cells.map(value => make('td', { text: String(value) }))));
      }
      $('parameterList').replaceChildren(make('p', { text: run?.run_id || '새 학습' }), table);
      $('useRecorded').disabled = !run?.options;
      $('presetNote').textContent = (changes ? '사용자 지정 · 기본값과 ' + changes + '개 다름' : '기본 설정') +
        (run?.options ? '' : ' · 복원할 기록값 없음');
    }

    function updateLaunch() {
      if (!editing) return;
      const run = currentRun();
      $('trainStartBtn').hidden = modelProfiles.selectedMode() !== 'zero-shot';
      const retry = run?.rerun;
      $('deskProfile').textContent = modelProfiles.selectedProfile()?.label || '프로필 확인 중';
      const profile = modelProfiles.selectedProfile();
      const reason = chosen && !run ? '선택한 기록이 없습니다. 새 학습 설정을 선택하세요.' :
        !Object.keys(schema).length ? '사용 가능한 학습 설정이 없습니다.' :
        modelProfiles.selectedMode() !== 'finetune' ? '아래 프로필에서 파인튜닝을 선택하세요.' :
        !profile?.finetune_ready ? '아래에서 사전 학습 모델 준비 상태를 확인하세요.' :
        !lastStudio || lastStudio.work?.running ? '작업 상태를 확인하세요.' :
        run && !retry ? '재실행할 승인 데이터가 없습니다. 새 학습 설정을 선택하세요.' :
        !retry && lastStudio.missing?.length ? '먼저 녹음하세요 · ' + lastStudio.missing.join(', ') : '';
      $('launchExperiment').disabled = !!reason;
      $('launchExperiment').textContent = retry ? '이 설정으로 재실행' : '이 설정으로 새 학습';
      $('launchNote').textContent = reason || (retry ? '선택한 데이터셋 · ' + retry.dataset_id : '새 녹음을 검사한 뒤 학습합니다.');
    }

    async function loadComparison(reset) {
      const version = ++comparisonVersion;
      const target = $('compareModel').value;
      const base = $('compareBase');
      const output = $('compareRows');
      if (reset) {
        const prod = lastStudio?.serving?.prod;
        base.replaceChildren(...(lastStudio?.models || []).map(model => {
          const option = new Option(model.id + (model.id === prod ? ' · 운영' : ''), model.id);
          option.disabled = model.id === target;
          return option;
        }));
        if (prod && prod !== target) base.value = prod;
      }
      output.textContent = '등록된 모델과 비교 기준을 선택하세요.';
      if (!target || !base.value || target === base.value) return;
      output.textContent = '회귀 지표를 불러오는 중…';
      try {
        const selected = currentRun();
        const path = selected?.model_id === target && selected.compare
          ? selected.compare : '/api/models/' + encodeURIComponent(target) + '/regression';
        const url = path + '?baseline=' + encodeURIComponent(base.value);
        const data = await studio.json(url);
        if (version !== comparisonVersion) return;
        if (!data.comparable) {
          output.textContent = data.reason || '이 기준으로 평가한 기록이 없습니다.';
          return;
        }
        output.replaceChildren(...data.rows.map(row => make('div', {
          text: row.metric + ' · ' + (row.baseline ?? '미측정') + ' → ' + (row.candidate ?? '미측정') +
            ' ' + (row.unit || '') + ' · 차이 ' + (row.delta ?? '미측정')
        })));
      } catch (error) {
        if (version === comparisonVersion) output.textContent = errorMessage(error);
      }
    }

    function wireDesk() {
      $('historyView').onclick = () => showDesk(false);
      $('deskDetail').onkeydown = event => {
        if (event.key === 'Escape') $('closeDetail').click();
      };
      $('experimentView').onclick = () => showDesk(true);
      $('editRun').onclick = () => { showDesk(true); $('experimentView').focus(); };
      $('newExperiment').onclick = () => { chosen = null; buildForm(); showDesk(true); };
      $('closeDetail').onclick = () => {
        const id = chosen;
        chosen = null;
        renderDesk();
        $('recordList').children[runsCache.findIndex(run => run.run_id === id)]?.focus();
      };
      $('inspectLog').onclick = async () => {
        const id = chosen;
        chosen = null;
        renderDesk();
        await showRun(id);
        $('runLog').focus();
      };
      $('compareModel').onchange = () => loadComparison(true);
      $('compareBase').onchange = () => loadComparison(false);
      $('useDefaults').onclick = () => buildForm();
      $('useRecorded').onclick = () => buildForm(currentRun()?.options);
      $('advancedTraining').onclick = () => {
        const open = $('optionForm').hidden;
        $('optionForm').hidden = !open;
        $('advancedTraining').setAttribute('aria-expanded', String(open));
        $('advancedTraining').textContent = '고급 파라미터 조정 ' + (open ? '−' : '＋');
      };
      $('optionForm').onsubmit = event => event.preventDefault();
      $('launchExperiment').onclick = async () => {
        if (!$('optionForm').checkValidity()) {
          if ($('optionForm').hidden) $('advancedTraining').click();
          $('optionForm').reportValidity();
          return;
        }
        const run = currentRun();
        if (chosen && !run?.rerun) { updateLaunch(); return; }
        const options = Object.fromEntries(Object.entries(inputs).map(([key, input]) => [key, input.valueAsNumber]));
        if (!window.confirm('학습 중 서비스가 일시 중단될 수 있습니다. ' + (run?.dataset_id || '새 데이터') + '로 시작할까요?')) return;
        $('launchExperiment').disabled = true;
        await startTrain({ options, ...run?.rerun });
        updateLaunch();
        $('trainStatus').scrollIntoView({ block: 'center' });
      };
    }

    const SECTION_NAMES = {
      retrain: '재학습 (retrain)', engine: '엔진 (engine)', intake: '수집 (intake)',
      gate: '자동 게이트 기준 (gate)', approval: '청취 승인 기준 (approval)', gateway: '게이트웨이 (gateway)'
    };

    function showValue(value) {
      if (value === null || value === undefined) return '—';
      if (typeof value === 'boolean') return value ? '켜짐 (true)' : '꺼짐 (false)';
      if (Array.isArray(value)) return value.join(', ');
      if (typeof value === 'object') return JSON.stringify(value);
      return String(value);
    }

    async function load() {
      loaded = true;
      // ④ 에서 넘어오면 그 모델을 학습한 실행을 펼친다(?run=, 없으면 ?model=. 학습한 모델과 실행은 이름이 같다)
      const from = routingContext();
      selectedRun = (window.uiState && uiState.query('run')) || (from && from.model) || null;
      await refreshAll();
    }

    async function refreshAll() {
      shownCheckpoints = '';
      await Promise.allSettled([loadConfig(), loadStudio(), loadRuns(), modelProfiles.load(true)]);
    }

    async function loadConfig() {
      try {
        const data = await studio.json('/api/runs/config');
        renderConfig(data);
        const nextSchema = data.options_schema?.properties || {};
        const changed = JSON.stringify(schema) !== JSON.stringify(nextSchema);
        schema = nextSchema;
        if (changed) delete $('optionForm').dataset.source;
        if (editing) {
          if (changed) buildForm(currentRun()?.options);
          updateLaunch();
        }
      } catch (error) {
        tbody('trainParams').replaceChildren(emptyRow(3, '파라미터를 불러오지 못했다: ' + errorMessage(error)));
      }
    }

    function renderConfig(data) {
      const body = tbody('trainParams');
      body.replaceChildren();
      Object.keys(SECTION_NAMES).forEach(function (section) {
        const block = data[section];
        if (!block || typeof block !== 'object') return;
        Object.keys(block).forEach(function (key) {
          body.appendChild(make('tr', { dataset: { section: section, key: key } }, [
            make('td', { text: SECTION_NAMES[section] }),
            make('td', { className: 'mono', text: key }),
            make('td', { className: 'mono', text: showValue(block[key]) })
          ]));
        });
      });
      if (!body.children.length) body.appendChild(emptyRow(3, '파라미터가 없다.'));
    }

    async function loadStudio() {
      try {
        const data = await studio.json('/api/studio');
        renderStudio(data);
      } catch (error) {
        $('trainWorkState').textContent = '작업 상태를 불러오지 못했다: ' + errorMessage(error);
      }
    }

    function renderStudio(data) {
      const firstLoad = !lastStudio;
      const completed = lastStudio?.work?.running && !data.work?.running;
      lastStudio = data;
      if (firstLoad || completed) {
        if (editing) showDesk(true);
        else renderDesk();
      }
      updateLaunch();
      const missing = data.missing || [];
      const work = data.work;
      const running = !!(work && work.running);
      lastTrainState = {
        running: running, missing: missing,
        missingText: missing.length ? '더 녹음할 것: ' + missing.join(', ') : '녹음이 준비됐습니다.',
        missingClass: missing.length ? '' : 'good'
      };
      modelProfiles.setTrainState(lastTrainState);
      $('trainStopBtn').hidden = !running;
      const stateBox = $('trainWorkState');
      const log = $('trainLog');
      if (!work) {
        stateBox.textContent = '아직 이 서버에서 시작한 작업이 없다.';
        stateBox.className = 'hint';
        log.hidden = true;
        return;
      }
      const kindName = { train: '학습', evaluate: '자동 평가', 'zero-shot': 'Zero-Shot 등록' }[work.kind] || work.kind;
      const result = work.running ? '진행 중' : work.stopped ? '멈춤' : work.code === 0 ? '끝남' : '끝까지 하지 못함 (코드 ' + work.code + ')';
      stateBox.textContent = kindName + ' · ' + result + (work.started_at ? ' · 시작 ' + work.started_at : '');
      stateBox.className = work.running ? 'hint' : work.code === 0 ? 'hint good' : 'hint';
      log.hidden = false;
      const text = work.lines && work.lines.length ? work.lines.join('\n') : '(출력 없음)';
      if (log.textContent !== text) {
        log.textContent = text;
        log.scrollTop = log.scrollHeight;
      }
    }

    async function loadRuns() {
      try {
        const data = await studio.json('/api/runs');
        runsCache = data.runs || [];
        renderDesk();
        renderRuns();
        if (selectedRun && runsCache.some(function (run) { return run.id === selectedRun; })) await showRun(selectedRun);
      } catch (error) {
        tbody('runTable').replaceChildren(emptyRow(8, '실행 이력을 불러오지 못했다: ' + errorMessage(error)));
      }
    }

    function statusTone(status) {
      return status === 'registered' ? 'ok' : status === 'failed' ? 'bad' : status === 'running' ? 'warn' : 'neutral';
    }

    function renderRuns() {
      const body = tbody('runTable');
      body.replaceChildren();
      if (!runsCache.length) {
        body.appendChild(emptyRow(8, '아직 학습 실행 기록이 없습니다. 위에서 학습을 시작하면 data/runs/<모델>/job.json 이 생깁니다.'));
        return;
      }
      runsCache.forEach(function (run) {
        const row = make('tr', { dataset: { run: run.id }, className: run.id === selectedRun ? 'selected' : null });
        row.appendChild(make('td', { className: 'mono', text: run.model_id }));
        row.appendChild(make('td', { className: 'mono', text: run.dataset_version || '—' }));
        const statusCell = make('td');
        statusCell.appendChild(pill(run.status, statusTone(run.status)));
        row.appendChild(statusCell);
        row.appendChild(make('td', { className: 'mono', text: run.started_at || '—' }));
        row.appendChild(make('td', { className: 'num', text: run.total_seconds !== undefined ? String(run.total_seconds) : '—' }));
        row.appendChild(make('td', { className: 'num', text: run.peak_mib !== undefined ? String(run.peak_mib) : '—' }));
        row.appendChild(make('td', { text: run.registered ? '등록됨' : '—' }));
        const buttonCell = make('td');
        const button = make('button', { type: 'button', dataset: { action: 'run-log' }, text: '로그 보기' });
        button.addEventListener('click', function () { showRun(run.id); });
        buttonCell.appendChild(button);
        row.appendChild(buttonCell);
        body.appendChild(row);
      });
    }

    async function showRun(id) {
      selectedRun = id;
      renderRuns();
      try {
        const data = await studio.json('/api/runs/' + encodeURIComponent(id));
        const job = data.job || {};
        const summary = data.summary || {};
        $('runDetail').hidden = false;
        $('runDetailTitle').textContent = '실행 ' + id + ' · ' + (job.status || summary.status || '') + (job.error ? ' — ' + job.error : '');
        const stepsBox = $('runSteps');
        stepsBox.replaceChildren();
        const steps = summary.steps || [];
        if (steps.length) {
          const table = make('table', { className: 'res' });
          table.appendChild(make('thead', null, make('tr', null, [
            make('th', { text: '단계' }), make('th', { text: '소요(초)' }), make('th', { text: 'GPU 피크(MiB)' })
          ])));
          const tb = make('tbody');
          steps.forEach(function (step) {
            tb.appendChild(make('tr', null, [
              make('td', { className: 'mono', text: step.name }),
              make('td', { className: 'num', text: String(step.seconds) }),
              make('td', { className: 'num', text: String(step.peak_mib) })
            ]));
          });
          table.appendChild(tb);
          const wrap = make('div', { className: 'table-wrap' });
          wrap.appendChild(table);
          stepsBox.appendChild(wrap);
        } else {
          stepsBox.appendChild(make('p', { className: 'empty', text: '단계 기록이 없다.' }));
        }
        const tail = data.log_tail || [];
        $('runLog').textContent = tail.length ? tail.join('\n') : '(job.log 가 없거나 비어 있다)';
        await loadCheckpoints(id, job.status || '');
      } catch (error) {
        $('runDetail').hidden = false;
        $('runDetailTitle').textContent = '실행 ' + id;
        $('runSteps').replaceChildren();
        $('runLog').textContent = '불러오지 못했다: ' + errorMessage(error);
      }
    }

    // --- 중간 체크포인트: 들어 보고(미리듣기) 새 후보로 만든다(되감기) ---

    async function loadCheckpoints(run, status) {
      const key = run + '|' + status;
      if (key === shownCheckpoints || selectedRun !== run) return;
      shownCheckpoints = key;
      $('checkpointPreview').hidden = true;
      $('checkpointPreview').replaceChildren();
      $('checkpointWrap').hidden = true;
      $('checkpointNote').className = 'hint';
      $('checkpointNote').textContent = '체크포인트를 확인하는 중…';
      try {
        const data = await runCheckpoints.list(run);
        if (selectedRun === run) renderCheckpoints(run, data);
      } catch (error) {
        if (selectedRun !== run) return;
        shownCheckpoints = '';
        $('checkpointNote').className = 'hint bad';
        $('checkpointNote').textContent = '체크포인트를 불러오지 못했다: ' + errorMessage(error);
      }
    }

    function renderCheckpoints(run, data) {
      const pairs = data.pairs || [];
      const every = data.checkpoint_every || 0;
      $('checkpointWrap').hidden = !pairs.length;
      $('checkpointNote').textContent = pairs.length
        ? 'checkpoint_every ' + every + ' · ' + pairs.length + '쌍. 미리듣기는 GPU를 쓰므로 게이트웨이가 잠시 쉰다. 되감으면 새 후보가 생기고, 서비스는 그대로다.'
        : (data.note || '체크포인트 없음 — 다음 학습은 --checkpoint-every 2로 켤 수 있다') + ' (이 실행의 checkpoint_every: ' + every + ')';
      const body = tbody('checkpointTable');
      body.replaceChildren();
      pairs.forEach(function (pair) {
        const listen = make('button', { type: 'button', id: 'previewBtn-' + pair.pair_id, dataset: { action: 'checkpoint-preview' }, text: '미리듣기' });
        listen.addEventListener('click', function () { previewCheckpoint(run, pair.pair_id); });
        const rewind = make('button', { type: 'button', id: 'rewindBtn-' + pair.pair_id, dataset: { action: 'checkpoint-rewind' }, text: '이 체크포인트로 후보 만들기', style: 'margin-left:8px' });
        rewind.addEventListener('click', function () { rewindCheckpoint(run, pair.pair_id); });
        listen.disabled = rewind.disabled = !pair.sha_ok;
        const check = pair.sha_ok ? pill('sha_ok', 'ok') : pill(pair.files_present ? '체크섬 다름' : '파일 없음', 'bad');
        body.appendChild(make('tr', { dataset: { pair: pair.pair_id, usable: pair.sha_ok ? 'true' : 'false' } }, [
          make('td', { className: 'mono', text: pair.pair_id }),
          make('td', { className: 'num', text: Math.round((pair.progress || 0) * 100) + '%' }),
          make('td', { className: 'mono', text: pair.sovits }),
          make('td', { className: 'mono', text: pair.gpt }),
          make('td', null, check),
          make('td', null, [listen, rewind])
        ]));
      });
    }

    /* 한 번에 하나만 돌린다. 끝나면 쓸 수 있는 쌍의 버튼만 다시 켠다. */
    async function withCheckpoint(run, message, work) {
      const buttons = Array.from(tbody('checkpointTable').querySelectorAll('button'));
      const were = buttons.map(function (button) { return button.disabled; });
      const box = $('checkpointPreview');
      buttons.forEach(function (button) { button.disabled = true; });
      box.hidden = false;
      box.replaceChildren(make('p', { className: 'hint', role: 'status', text: message }));
      let shown;
      try {
        shown = await work();
      } catch (error) {
        shown = [make('p', { className: 'hint bad', role: 'status', text: errorMessage(error) })];
      }
      buttons.forEach(function (button, index) { button.disabled = were[index]; });
      if (selectedRun === run) box.replaceChildren.apply(box, shown);
    }

    function measuredText(measured) {
      const bits = [];
      if (typeof measured.rms_dbfs === 'number') bits.push('RMS ' + measured.rms_dbfs.toFixed(1) + ' dBFS');
      if (typeof measured.audio_sec === 'number') bits.push(measured.audio_sec.toFixed(1) + '초');
      if (typeof measured.high_ratio_db === 'number') {
        bits.push('고역 ' + measured.high_ratio_db.toFixed(1) + ' dB' +
          (typeof measured.base_high_ratio_db === 'number' ? ' (기준 ' + measured.base_high_ratio_db.toFixed(1) + ')' : ''));
      }
      return bits.join(' · ') || '측정값 없음';
    }

    function previewCheckpoint(run, pair) {
      return withCheckpoint(run, pair + ' 로 실패 문장을 읽는 중… (GPU 10~20초, 게이트웨이가 쉴 때까지 더 걸릴 수 있다)', async function () {
        const data = await runCheckpoints.preview(run, pair);
        const probe = data.probe || {};
        const tone = { checkpoint_ok: 'ok', checkpoint_bad: 'bad' };
        const shown = [make('p', null, [
          make('strong', { text: pair + ' ' }), pill(probe.result, tone[probe.result] || 'warn'),
          make('span', { className: 'muted', style: 'margin-left:8px', text: data.cached ? '앞서 들어 본 결과(캐시)' : '방금 합성했다' })
        ])];
        if (probe.error) shown.push(make('p', { className: 'hint bad', text: '엔진 오류: ' + probe.error + ' — 체크포인트가 나쁘다는 뜻은 아니다. 다시 눌러 본다.' }));
        (probe.preview || []).forEach(function (item) {
          shown.push(make('p', { dataset: { sentence: item.sentence } }, [
            make('code', { text: item.sentence }), ' ', pill(item.result, tone[item.result] || 'warn'),
            make('span', { className: 'muted', style: 'margin-left:8px', text: measuredText(item.measured || {}) })
          ]));
          if (item.audio_wav_base64) shown.push(make('audio', { controls: '', src: 'data:audio/wav;base64,' + item.audio_wav_base64 }));
        });
        return shown;
      });
    }

    function rewindCheckpoint(run, pair) {
      if (!window.confirm(pair + ' 를 새 후보 모델로 등록할까요?\n원래 모델과 서비스는 그대로이고, 새 후보는 ④에서 자동 평가부터 다시 거칩니다.')) return Promise.resolve();
      return withCheckpoint(run, pair + ' 를 새 후보로 등록하는 중…', async function () {
        const data = await runCheckpoints.rewind(run, pair);
        return [make('p', { className: 'hint good', id: 'rewindResult', role: 'status' }, [
          '새 후보 ', make('code', { text: data.model_id }), ' 를 만들었다(부모 ' + (data.parent_model_id || '—') + ' · 데이터 ' + (data.dataset_version || '—') + '). ',
          make('a', { href: '/workbench/?tab=eval&model=' + encodeURIComponent(data.model_id), text: '④ 에서 자동 평가하기' })
        ])];
      });
    }

    async function startTrain(settings = {}) {
      const profile = modelProfiles.selectedProfile();
      const mode = modelProfiles.selectedMode();
      const zero = mode === 'zero-shot';
      const body = { mode: mode, ...settings };
      if (profile) body.model_profile = profile.id;
      $('trainStatus').className = 'hint';
      $('trainStatus').textContent = zero ? 'Zero-Shot 모델을 등록하는 중…' : '학습을 시작하는 중…';
      try {
        const data = await postJson('/api/train', body);
        $('trainStatus').className = 'hint good';
        if (data && data.already) {
          $('trainStatus').textContent = '이미 등록된 Zero-Shot 모델이다: ' + (data.model_id || '') + '. ④ Eval & Canary 에서 그대로 평가·승격한다.';
        } else if (zero) {
          $('trainStatus').textContent = 'Zero-Shot 모델 등록을 시작했습니다' + (data && data.model_id ? ' (' + data.model_id + ')' : '') + '. 등록 뒤 ④ Eval & Canary 에서 자동 평가한다.';
        } else {
          $('trainStatus').textContent = '학습을 시작했습니다. 아래 기록이 흐르고 실행 이력이 생깁니다.' + (profile && profile.experimental_finetune && mode === 'finetune' ? ' (실험적 experimental)' : '');
        }
        await Promise.allSettled([loadStudio(), loadRuns()]);
        setTimeout(pollLight, 1200);
      } catch (error) {
        $('trainStatus').className = 'hint bad';
        $('trainStatus').textContent = (zero ? 'Zero-Shot 모델을 등록하지 못했다: ' : '학습을 시작하지 못했다: ') + errorMessage(error);
      }
    }

    async function stopTrain() {
      $('trainStatus').className = 'hint';
      $('trainStatus').textContent = '작업을 멈추는 중…';
      try {
        await postJson('/api/stop');
        $('trainStatus').className = 'hint good';
        $('trainStatus').textContent = '작업을 멈췄습니다.';
      } catch (error) {
        $('trainStatus').className = 'hint bad';
        $('trainStatus').textContent = '멈추지 못했다: ' + errorMessage(error);
      }
      await Promise.allSettled([loadStudio(), loadRuns()]);
    }

    async function pollLight() {
      if (!loaded) return;
      try {
        const wasRunning = lastStudio?.work?.running;
        await loadStudio();
        if (wasRunning || lastStudio?.work?.running) await loadRuns();
      } catch (error) { /* 다음 폴링에 다시 시도한다 */ }
    }

    function wire() {
      wireDesk();
      if ($('trainingRefreshBtn')) $('trainingRefreshBtn').addEventListener('click', function () { refreshAll(); });
      if ($('trainStartBtn')) $('trainStartBtn').addEventListener('click', function () { startTrain(); });
      if ($('trainStopBtn')) $('trainStopBtn').addEventListener('click', function () { stopTrain(); });
    }

    return { load: load, refreshAll: refreshAll, pollLight: pollLight, wire: wire, updateLaunch };
  })();

  // --- ④ Eval & Canary ------------------------------------------------------------------------

  const evalApi = (function () {
    let loaded = false;
    let studioData = null;
    let models = [];
    let serving = null;
    let selected = null;
    let routingData = null;

    function modelPath(model, suffix) { return '/api/models/' + encodeURIComponent(model) + (suffix || ''); }

    async function load() {
      loaded = true;
      await refreshList();
      await selectModel(preferredModel(), true);
    }

    async function refreshList() {
      const results = await Promise.all([studio.json('/api/studio'), studio.json('/api/serving')]);
      studioData = results[0];
      models = studioData.models || [];
      serving = results[1];
      renderModelTable();
      renderServing(serving);
    }

    function preferredModel() {
      const asked = window.uiState && uiState.model ? uiState.model() : '';
      if (asked && models.some(function (m) { return m.id === asked; })) return asked;
      const stored = window.uiState ? uiState.load().eval.model : '';
      if (stored && models.some(function (m) { return m.id === stored; })) return stored;
      const prod = serving && serving.serving ? serving.serving.prod : '';
      if (prod && models.some(function (m) { return m.id === prod; })) return prod;
      return models.length ? models[0].id : '';
    }

    function modelStatusTone(status) {
      return status === 'prod' ? 'ok' : status === 'canary' ? 'warn' : status === 'staging' ? 'neutral' : 'neutral';
    }

    function renderModelTable() {
      const body = tbody('modelTable');
      body.replaceChildren();
      if (!models.length) {
        body.appendChild(emptyRow(10, '등록된 모델이 없습니다.'));
        return;
      }
      const state = (serving && serving.serving) || {};
      const chosenProfile = modelProfiles.profileId();
      models.forEach(function (model) {
        const matched = chosenProfile && model.model_profile === chosenProfile;
        const row = make('tr', { dataset: { model: model.id, profile: model.model_profile || '' }, className: (model.id === selected ? 'selected ' : '') + (matched ? 'profile-match' : '') || null });
        row.appendChild(make('td', { className: 'mono', text: model.id }));
        row.appendChild(make('td', null, model.model_profile ? pill(model.model_profile, matched ? 'ok' : 'neutral') : make('span', { className: 'muted', text: '—' })));
        row.appendChild(make('td', { text: model.mode || '—' }));
        const statusCell = make('td');
        statusCell.appendChild(pill(model.status, modelStatusTone(model.status)));
        row.appendChild(statusCell);
        row.appendChild(make('td', { text: model.trained ? '학습함' : '사전학습' }));
        row.appendChild(make('td', { className: 'mono', text: model.dataset_version || '—' }));
        const gateCell = make('td');
        if (model.gate) gateCell.appendChild(pill(model.gate.passed ? '통과' : '탈락', model.gate.passed ? 'ok' : 'bad'));
        else gateCell.appendChild(make('span', { className: 'muted', text: '—' }));
        row.appendChild(gateCell);
        const approvedCell = make('td');
        if (model.approved) approvedCell.appendChild(pill('승인됨', 'ok'));
        else approvedCell.appendChild(make('span', { className: 'muted', text: '—' }));
        row.appendChild(approvedCell);
        let servingText = '—';
        if (state.prod === model.id) servingText = 'prod';
        else if (state.canary === model.id) servingText = '카나리 ' + (state.canary_weight || 0) + '%';
        row.appendChild(make('td', { text: servingText }));
        const chooseCell = make('td');
        const choose = make('button', { type: 'button', dataset: { action: 'select-model' }, text: model.id === selected ? '선택됨' : '선택' });
        choose.addEventListener('click', function () { selectModel(model.id, true); });
        chooseCell.appendChild(choose);
        row.appendChild(chooseCell);
        body.appendChild(row);
      });
      $('modelListStatus').textContent = models.length + '개 모델 · 지금 쓰는 모델: ' + (state.prod || '—');
    }

    async function selectModel(id, save) {
      if (!id) {
        $('modelDetailCard').hidden = true;
        $('regressionCard').hidden = true;
        $('routingBanner').hidden = true;
        return;
      }
      selected = id;
      if (save && window.uiState) uiState.patch({ model: id, eval: { model: id } });
      renderModelTable();
      await loadModelDetail();
    }

    async function loadModelDetail() {
      if (!selected) return;
      let detail;
      try {
        detail = await studio.json(modelPath(selected, '/gate'));
      } catch (error) {
        $('modelDetailCard').hidden = false;
        $('modelDetailTitle').textContent = '모델 상세 · ' + selected;
        $('gateSummary').textContent = '모델 정보를 불러오지 못했다: ' + errorMessage(error);
        $('regressionCard').hidden = true;
        $('routingBanner').hidden = true;
        return;
      }
      renderModelDetail(detail);
      await loadRegression();
      await loadRouting();
    }

    function renderModelDetail(detail) {
      $('modelDetailCard').hidden = false;
      $('modelDetailTitle').textContent = '모델 상세 · ' + detail.model_id;
      const meta = [];
      meta.push('상태 ' + detail.status);
      meta.push('데이터 ' + (detail.dataset_version || '사전학습/없음'));
      if (detail.model_profile) meta.push('프로필 ' + detail.model_profile);
      if (detail.mode) meta.push('모드 ' + detail.mode);
      if (detail.finetune_maturity === 'experimental') meta.push('파인튜닝 실험적(experimental)');
      if (detail.parent_model_id) meta.push('부모 ' + detail.parent_model_id);
      if (detail.created_at) meta.push('등록 ' + detail.created_at);
      if (detail.is_prod) meta.push('지금 쓰는 모델(prod)');
      if (detail.is_canary) meta.push('카나리 ' + (detail.canary_weight || 0) + '%');
      $('modelMeta').textContent = meta.join(' · ');

      const box = $('gateSummary');
      box.replaceChildren();
      const gate = detail.gate;
      if (!gate) {
        box.appendChild(make('p', { className: 'empty', text: '자동 게이트 결과가 아직 없습니다(게이트 전 gate: null). 자동 평가를 실행하면 여기에 CER·RTF·p95 가 표시됩니다.' }));
      } else {
        const dl = make('dl', { className: 'kv' });
        function kv(label, value) {
          dl.appendChild(make('dt', { text: label }));
          dl.appendChild(make('dd', null, value));
        }
        kv('자동 게이트', [
          pill(gate.passed ? '통과' : '탈락', gate.passed ? 'ok' : 'bad'),
          make('span', {
            className: 'muted', style: 'margin-left:8px',
            text: '비교 기준 ' + (gate.baseline || '—') + ' · ' + (gate.at || '') + ' · 출처 ' +
              (detail.gate_source === 'gate.json' ? 'gate.json 파일' : 'manifest 요약')
          })
        ]);
        if (gate.cer) {
          const interval = Array.isArray(gate.cer.interval) ? ' · 95% 구간 [' + gate.cer.interval[0] + ', ' + gate.cer.interval[1] + ']' : '';
          const diff = typeof gate.cer.difference === 'number' ? (gate.cer.difference > 0 ? '+' : '') + gate.cer.difference : '—';
          kv('CER', (gate.cer.baseline !== undefined ? gate.cer.baseline + '% → ' : '') + gate.cer.candidate + '% (차이 ' + diff + '%p' + interval + ')');
        } else {
          kv('CER', notEvaluated(gate, 'cer') ? pill('미측정', 'neutral') : '—');
        }
        kv('RTF', gate.rtf !== undefined && gate.rtf !== null ? String(gate.rtf) : (notEvaluated(gate, 'rtf') ? pill('미측정', 'neutral') : '—'));
        kv('p95', gate.p95_sec !== undefined && gate.p95_sec !== null ? gate.p95_sec + '초' : (notEvaluated(gate, 'p95') ? pill('미측정', 'neutral') : '—'));
        if (gate.limits) {
          kv('기준선', 'CER 증가 +' + gate.limits.max_cer_increase + '%p 이내 · RTF ' + gate.limits.max_rtf + ' 이내 · p95 ' + gate.limits.max_p95_sec + '초 이내');
        }
        if (gate.folder) kv('게이트 폴더', make('span', { className: 'mono', text: gate.folder }));
        if (gate.reasons && gate.reasons.length) kv('실패 사유', gate.reasons.join(' / '));
        const listening = detail.eval_summary && detail.eval_summary.listening;
        kv('청취 승인', listening ? (listening.passed ? '승인됨 (기준 ' + listening.baseline + ')' : '기록 있음') : '없음');
        box.appendChild(dl);
      }

      const running = !!(studioData && studioData.work && studioData.work.running);
      $('evaluateBtn').disabled = running || detail.is_prod;
      $('evaluateBtn').title = detail.is_prod ? '지금 쓰는 prod 모델은 자동 평가 대상이 아니다.' : '';
      const gatePassed = !!(gate && gate.passed);
      $('listeningLink').href = '/eval/?model=' + encodeURIComponent(detail.model_id);
      $('listeningLink').hidden = !gatePassed;
      $('listeningLink').setAttribute('aria-disabled', gatePassed ? 'false' : 'true');
      const nextWeight = detail.next_canary_weight;
      $('canaryBtn').textContent = nextWeight ? '카나리 ' + nextWeight + '%' : '카나리';
      $('canaryBtn').dataset.weight = nextWeight ? String(nextWeight) : '';
      $('canaryBtn').disabled = !detail.canary_ready;
      $('canaryBtn').title = detail.canary_ready ? '트래픽의 ' + nextWeight + '% 를 이 모델로 보냅니다.' : (detail.canary_reasons || []).join(' · ');
      $('promoteBtn').disabled = !detail.promote_ready;
      $('promoteBtn').title = detail.promote_ready ? '승인된 카나리를 prod 로 바꿉니다.' : (detail.promote_reasons || []).join(' · ');
      $('rollbackBtn').disabled = !detail.rollback_available;
      $('rollbackBtn').title = detail.rollback_available ? '카나리를 내리거나 직전 prod 로 되돌립니다.' : '되돌릴 것이 없다.';
      const reasons = [];
      if (detail.canary_reasons && detail.canary_reasons.length) reasons.push('카나리: ' + detail.canary_reasons.join(' · '));
      if (detail.promote_reasons && detail.promote_reasons.length) reasons.push('승격: ' + detail.promote_reasons.join(' · '));
      $('evalReasons').textContent = reasons.join('\n');
    }

    function notEvaluated(gate, key) {
      const evaluated = gate && gate.metrics_evaluated;
      if (evaluated && typeof evaluated === 'object') return evaluated[key] === false;
      if (key === 'cer') return !gate.cer;
      if (key === 'rtf') return gate.rtf === undefined || gate.rtf === null;
      if (key === 'p95') return gate.p95_sec === undefined || gate.p95_sec === null;
      return false;
    }

    /* ④ 의 1클릭 GPU 프로브. 결과를 반영한 라우팅이 함께 오므로 배너를 바로 다시 그린다. */
    async function runProbe(data) {
      const wanted = data.manual_probe;
      const status = $('probeRunStatus');
      const select = $('baselineSelect');
      $('probeRunBtn').disabled = true;
      status.className = 'hint';
      status.textContent = '기준 모델로 다시 읽는 중… (게이트웨이가 쉴 때까지 더 걸릴 수 있다)';
      try {
        const reply = await postJson('/api/routing/probe' + (select && select.value ? '?baseline=' + encodeURIComponent(select.value) : ''), {
          model: data.model_id, gate_folder: wanted.gate_folder, probe_id: wanted.probe_id, sentences: wanted.sentences
        });
        if (selected !== data.model_id) return;
        routingData = reply.routing;
        if (reply.cached && routingData.probe && routingData.probe.id === reply.probe.id) routingData.probe.cached = true;
        renderRouting(routingData);
      } catch (error) {
        if (selected !== data.model_id) return;
        $('probeRunBtn').disabled = false;
        status.className = 'hint bad';
        status.textContent = '프로브를 돌리지 못했다: ' + errorMessage(error);
      }
    }

    async function loadRouting() {
      if (!selected) return;
      const baselineSelect = $('baselineSelect');
      const baseline = baselineSelect && baselineSelect.value ? baselineSelect.value : '';
      let data;
      try {
        data = await studio.json(modelPath(selected, '/routing') + (baseline ? '?baseline=' + encodeURIComponent(baseline) : ''));
      } catch (error) {
        $('routingBanner').hidden = false;
        $('routingBanner').dataset.status = 'error';
        $('routingStatusPill').replaceChildren();
        $('routingBody').replaceChildren(make('p', { className: 'hint bad', text: '회귀 라우팅을 불러오지 못했다: ' + errorMessage(error) }));
        return;
      }
      routingData = data;
      renderRouting(data);
    }

    function renderRouting(data) {
      const banner = $('routingBanner');
      const body = $('routingBody');
      const pillBox = $('routingStatusPill');
      banner.hidden = false;
      banner.dataset.status = data.status || '';
      banner.dataset.model = data.model_id || '';
      banner.dataset.code = data.primary ? data.primary.code : '';
      banner.dataset.hold = data.hold && data.hold.active ? 'true' : 'false';
      banner.className = 'card routing-banner' +
        (data.status === 'hold_blocked' || data.status === 'baseline_stale' ? ' stale' : '') +
        (data.status === 'ok' ? ' ok' : '');
      pillBox.replaceChildren();
      const statusTone = { hold_blocked: 'bad', routed: 'warn', unclassified: 'warn', baseline_stale: 'bad', ok: 'ok', no_gate: 'neutral' }[data.status] || 'neutral';
      const statusLabel = { hold_blocked: 'HOLD_BLOCKED', routed: '회귀 조치 있음', unclassified: '미분류 (v1)', baseline_stale: '재평가 필요', ok: '조치 없음', no_gate: '게이트 전' }[data.status] || data.status;
      pillBox.appendChild(pill(statusLabel, statusTone));
      body.replaceChildren();
      body.appendChild(make('p', { className: 'routing-headline', id: 'routingHeadline', text: data.headline || '' }));

      const primary = data.primary;
      if (primary) {
        const meta = make('div', { className: 'routing-meta', id: 'routingPrimaryMeta' });
        meta.appendChild(make('span', { text: '대표 코드 ' }));
        meta.appendChild(make('code', { text: primary.code }));
        meta.appendChild(make('span', { text: ' (' + primary.severity + ') → ' + (data.effective ? data.effective.target_node : primary.target_node) }));
        if (data.effective && data.effective.note) meta.appendChild(make('span', { text: ' · ' + data.effective.note }));
        if (data.sentences && data.sentences.length) meta.appendChild(make('span', { text: ' · 실패 문장 ' + data.sentences.join(', ') }));
        body.appendChild(meta);
        if (data.effective && data.effective.branch) {
          body.appendChild(make('p', { className: 'routing-meta', text: '프로브 결과 분기: ' + data.effective.branch }));
        }
      }
      if (data.probe) {
        const probe = data.probe;
        const bits = ['프로브 ' + probe.id + ': ' + probe.result];
        if (probe.measured && typeof probe.measured === 'object') {
          const values = Object.keys(probe.measured).map(function (pid) { return probe.measured[pid]; })
            .filter(function (item) { return item && typeof item.rms_dbfs === 'number'; });
          if (values.length) {
            const low = Math.min.apply(null, values.map(function (v) { return v.rms_dbfs; }));
            const high = Math.max.apply(null, values.map(function (v) { return v.rms_dbfs; }));
            bits.push('기준 WAV ' + values.length + '/' + (probe.sentences || []).length + '개 측정 · RMS ' + low.toFixed(1) + '~' + high.toFixed(1) + ' dBFS (경계 ' + probe.thresholds.silent_below_dbfs + ')');
          }
        }
        if (probe.error) bits.push('엔진 오류 ' + probe.error);
        if (probe.cost && probe.cost.gpu === false) bits.push('GPU 0');
        if (probe.cached) bits.push('캐시');
        body.appendChild(make('p', { className: 'routing-meta', id: 'routingProbeLine', text: bits.join(' · ') }));
      }
      if (data.manual_probe) {
        const wanted = data.manual_probe;
        const box = make('div', { className: 'routing-links', id: 'routingManualProbe' });
        const button = make('button', {
          type: 'button', id: 'probeRunBtn', className: 'primary', dataset: { probe: wanted.probe_id },
          text: 'base로 ' + (wanted.sentences || []).join(', ') + ' 재합성 (GPU ~10초 · 게이트웨이 잠시 정지)'
        });
        button.addEventListener('click', function () { runProbe(data); });
        box.appendChild(button);
        box.appendChild(make('span', {
          id: 'probeRunStatus', role: 'status', className: wanted.last_error ? 'hint bad' : 'hint',
          text: wanted.last_error ? '지난 프로브 ' + wanted.probe_id + ': engine_error — ' + wanted.last_error : ''
        }));
        body.appendChild(box);
      }
      const rewindable = data.checkpoints && data.checkpoints.available && data.checkpoints.suggested;
      if (rewindable) {
        body.appendChild(make('p', { className: 'routing-meta', id: 'routingCheckpoint' }, [
          '이전 체크포인트 되감기 가능: ', make('code', { text: rewindable }), ' ',
          make('a', { href: '/workbench/?tab=training&run=' + encodeURIComponent(data.checkpoints.run_id), text: '③ 에서 들어 보기' })
        ]));
      }
      const others = (data.probes || []).filter(function (item) { return !data.probe || item.id !== data.probe.id; });
      if (others.length) {
        body.appendChild(make('p', {
          className: 'routing-meta', id: 'routingOtherProbes',
          text: '보조 프로브: ' + others.map(function (item) { return item.id + ' ' + item.result; }).join(' · ')
        }));
      }
      if (data.secondary && data.secondary.length) {
        const ul = make('ul', { className: 'routing-secondary', id: 'routingSecondary' });
        data.secondary.forEach(function (item) {
          ul.appendChild(make('li', { text: item.code + ' (' + item.severity + ') → ' + item.target_node + (item.target_node === item.fallback_node ? '' : ' / ' + item.fallback_node) }));
        });
        body.appendChild(ul);
      }
      if (data.baseline_guard && data.baseline_guard.message) {
        const warn = make('div', { className: 'routing-warning', id: 'routingBaselineWarning' });
        warn.appendChild(make('span', { text: data.baseline_guard.message }));
        if (data.baseline_guard.requested_differs && data.baseline_guard.gate_baseline) {
          const fix = make('button', { type: 'button', id: 'routingFixBaseline', text: '기준 ' + data.baseline_guard.gate_baseline + '로 맞추기', style: 'margin-left:8px' });
          fix.addEventListener('click', function () {
            const select = $('baselineSelect');
            if (select) {
              select.value = data.baseline_guard.gate_baseline;
              select.dataset.touched = 'true';
            }
            if (window.uiState) uiState.patch({ baseline: data.baseline_guard.gate_baseline, eval: { baseline: data.baseline_guard.gate_baseline } });
            loadRegression().then(function () { return loadRouting(); });
          });
          warn.appendChild(fix);
        }
        body.appendChild(warn);
      }
      if (data.metrics_not_evaluated && data.metrics_not_evaluated.length) {
        body.appendChild(make('p', { className: 'routing-meta', id: 'routingNotEvaluated', text: '미측정: ' + data.metrics_not_evaluated.join(' · ') + ' — “넘음”이 아니라 측정되지 않은 값이다.' }));
      }
      if (data.hold && data.hold.active) {
        const hold = data.hold;
        const box = make('div', { className: 'routing-warning', id: 'routingHold' });
        box.appendChild(make('strong', { text: 'HOLD_BLOCKED — ' + (hold.message || '자동 회귀를 멈췄다.') }));
        box.appendChild(make('div', { text: '횟수 ' + hold.count + '회 · 코드 ' + (hold.code || '—') + ' · 증거가 바뀌면(데이터·참조·가중치·설정) 자동으로 풀린다.' }));
        const list = make('ul', { className: 'hold-checklist', id: 'routingHoldChecklist' });
        (hold.checklist || []).forEach(function (line) { list.appendChild(make('li', { text: line })); });
        box.appendChild(list);
        body.appendChild(box);
      }
      if (data.links && data.links.length) {
        const linksBox = make('div', { className: 'routing-links', id: 'routingLinks' });
        const disabled = !!(data.hold && data.hold.active);
        data.links.forEach(function (link) {
          const attrs = { className: 'button-link' + (link.tab === 'eval' ? '' : ' primary'), href: link.href, text: link.label, 'data-tab': link.tab, 'data-node': link.node || '' };
          if (disabled) { attrs['aria-disabled'] = 'true'; attrs.title = 'HOLD_BLOCKED — 자동 회귀 중단 상태다. 증거를 바꾸거나 수동 진단 후 해제한다.'; }
          else if (link.disabled) {
            attrs['aria-disabled'] = 'true';
            attrs.title = link.disabled_reason;
            attrs.className += ' probe-needed';
          }
          const anchor = make('a', attrs);
          if (attrs['aria-disabled']) anchor.addEventListener('click', function (event) { event.preventDefault(); });
          linksBox.appendChild(anchor);
        });
        if (!disabled && data.retrain && !data.retrain.allowed) {
          linksBox.appendChild(make('span', { className: 'hint', id: 'retrainBlocked', text: '재학습: ' + data.retrain.reason }));
        }
        body.appendChild(linksBox);
      }
    }

    async function loadRegression() {
      if (!selected) return;
      const baselineSelect = $('baselineSelect');
      const prod = (serving && serving.serving && serving.serving.prod) || '';
      const stored = window.uiState ? uiState.load().eval.baseline : '';
      let chosen = baselineSelect.dataset.touched === 'true' ? baselineSelect.value : (stored || prod);
      if (!models.some(function (m) { return m.id === chosen; })) chosen = prod;
      if (!models.some(function (m) { return m.id === chosen; })) chosen = models.length ? models[0].id : '';
      baselineSelect.replaceChildren();
      models.forEach(function (model) {
        baselineSelect.appendChild(make('option', { value: model.id, text: model.id + (model.status ? ' (' + model.status + ')' : '') }));
      });
      if (chosen) baselineSelect.value = chosen;
      const baseline = baselineSelect.value || chosen;
      let data;
      try {
        data = await studio.json(modelPath(selected, '/regression') + (baseline ? '?baseline=' + encodeURIComponent(baseline) : ''));
      } catch (error) {
        $('regressionCard').hidden = false;
        $('regressionNote').className = 'hint bad';
        $('regressionNote').textContent = '회귀 지표를 불러오지 못했다: ' + errorMessage(error);
        return;
      }
      $('regressionCard').hidden = false;
      if (data.comparable) {
        $('regressionNote').className = 'hint good';
        $('regressionNote').textContent = '기준 ' + data.baseline + ' 과 자동 게이트의 비교 대상이 같습니다.';
      } else {
        $('regressionNote').className = 'hint bad';
        $('regressionNote').textContent = '비교 주의: ' + (data.reason || '기준이 맞지 않는다.') +
          (data.baseline_guard && data.baseline_guard.message ? ' ' + data.baseline_guard.message : '');
      }
      const body = tbody('regressionTable');
      body.replaceChildren();
      (data.rows || []).forEach(function (row) {
        const passCell = make('td');
        if (row.status === 'not_evaluated' || row.pass === null || row.pass === undefined) {
          passCell.appendChild(pill('미측정', 'neutral'));
        } else {
          passCell.appendChild(pill(row.pass ? '통과' : '넘음', row.pass ? 'ok' : 'bad'));
        }
        body.appendChild(make('tr', { dataset: { metric: row.metric, status: row.status || '' } }, [
          make('td', { text: row.metric + (row.unit ? ' (' + row.unit + ')' : '') }),
          make('td', { className: 'num', text: row.baseline === null || row.baseline === undefined ? '—' : String(row.baseline) }),
          make('td', { className: 'num', text: row.candidate === null || row.candidate === undefined ? '—' : String(row.candidate) }),
          make('td', { className: 'num', text: row.delta === null || row.delta === undefined ? '—' : (row.delta > 0 ? '+' : '') + row.delta }),
          make('td', { text: row.limit_label || (row.limit !== null && row.limit !== undefined ? String(row.limit) : '—') }),
          passCell
        ]));
      });
      if (!(data.rows || []).length) body.appendChild(emptyRow(6, '게이트 결과가 없어 비교표가 비어 있습니다.'));
      const failBox = $('regressionFailures');
      failBox.replaceChildren();
      if (data.failures && data.failures.length) {
        const ul = make('ul', { className: 'err-list' });
        data.failures.forEach(function (reason) { ul.appendChild(make('li', { text: reason })); });
        failBox.appendChild(ul);
      }
      renderListening(data.listening, data.listening_comparable);
    }

    function renderListening(listening, comparable) {
      const box = $('listeningSummary');
      box.replaceChildren();
      if (!listening) {
        box.appendChild(make('p', { className: 'empty', text: '청취 승인 기록이 없습니다. 자동 게이트를 통과하면 듣고 승인 링크(/eval/?model=…)로 채점합니다.' }));
        return;
      }
      const dl = make('dl', { className: 'kv' });
      dl.appendChild(make('dt', { text: '승인 여부' }));
      dl.appendChild(make('dd', null, [
        pill(listening.passed ? '승인됨' : '미승인', listening.passed ? 'ok' : 'bad'),
        make('span', { className: 'muted', style: 'margin-left:8px', text: '기준 ' + (listening.baseline || '—') + ' · ' + (listening.at || '') })
      ]));
      if (listening.mushra) {
        dl.appendChild(make('dt', { text: 'MUSHRA' }));
        dl.appendChild(make('dd', { text: listening.mushra.baseline + '점 → ' + listening.mushra.candidate + '점 · 신뢰 ' + listening.mushra.reliable + '/' + listening.mushra.sentences + '문장' }));
      }
      if (listening.turing) {
        dl.appendChild(make('dt', { text: '튜링' }));
        dl.appendChild(make('dd', {
          text: '사람 음성을 맞힌 비율 ' + (listening.turing.accuracy === null || listening.turing.accuracy === undefined ? '—' : listening.turing.accuracy + '%') +
            ' · ' + listening.turing.sentences + '문장 · 구분 불가 ' + listening.turing.undecided
        }));
      }
      box.appendChild(dl);
      if (comparable === false) {
        box.appendChild(make('p', { className: 'hint bad', text: '이 청취 승인은 지금 고른 기준 모델이 아니라 다른 prod 모델과 비교한 것이다.' }));
      }
    }

    function renderServing(data) {
      const state = data.serving || {};
      const box = $('servingSummary');
      box.replaceChildren();
      const dl = make('dl', { className: 'kv' });
      function kv(label, value) {
        dl.appendChild(make('dt', { text: label }));
        dl.appendChild(make('dd', { text: value === null || value === undefined || value === '' ? '—' : String(value) }));
      }
      kv('지금 쓰는 모델 (prod)', state.prod);
      kv('직전 prod', state.previous_prod);
      kv('카나리', state.canary ? state.canary + ' · ' + (state.canary_weight || 0) + '%' : null);
      kv('강제 대상', state.force_target);
      kv('revision', state.revision);
      box.appendChild(dl);
      const eventsBox = $('servingEvents');
      eventsBox.replaceChildren();
      const events = (data.events || []).slice().reverse();
      if (!events.length) eventsBox.appendChild(make('p', { className: 'empty', text: '이벤트 기록이 없습니다.' }));
      events.forEach(function (event) {
        const bits = [event.at, event.event, event.model_id || '', event.reason || ''];
        if (event.canary_weight !== undefined && event.canary_weight !== null && event.event === 'canary') bits.push(event.canary_weight + '%');
        eventsBox.appendChild(make('div', { className: 'event-line', text: bits.filter(Boolean).join(' · ') }));
      });
      const body = tbody('requestTable');
      body.replaceChildren();
      const requests = data.requests || {};
      const ids = Object.keys(requests);
      if (!ids.length) {
        body.appendChild(emptyRow(4, '아직 요청 기록이 없습니다.'));
        return;
      }
      ids.forEach(function (id) {
        const item = requests[id] || {};
        body.appendChild(make('tr', null, [
          make('td', { className: 'mono', text: id }),
          make('td', { className: 'num', text: String(item.count) }),
          make('td', { className: 'num', text: String(item.failed) }),
          make('td', { className: 'num', text: item.p95_sec === null || item.p95_sec === undefined ? '—' : String(item.p95_sec) })
        ]));
      });
    }

    async function refreshAfterAction() {
      await refreshList();
      if (selected) await loadModelDetail();
      refreshStatus();
    }

    async function act(suffix, label) {
      if (!selected) return;
      $('evalStatus').className = 'hint';
      $('evalStatus').textContent = label + '…';
      try {
        const data = await postJson(modelPath(selected, suffix));
        $('evalStatus').className = 'hint good';
        const firstLine = data && data.message ? String(data.message).split('\n')[0] : '';
        $('evalStatus').textContent = label + ' 완료' + (firstLine ? ': ' + firstLine : '');
        await refreshAfterAction();
      } catch (error) {
        $('evalStatus').className = 'hint bad';
        $('evalStatus').textContent = label + ' 실패: ' + errorMessage(error);
      }
    }

    async function canary() {
      if (!selected) return;
      const weight = Number($('canaryBtn').dataset.weight || 0);
      if (!weight) return;
      $('evalStatus').className = 'hint';
      $('evalStatus').textContent = '카나리 ' + weight + '% 로 내보내는 중…';
      try {
        const data = await postJson(modelPath(selected, '/canary'), { weight: weight });
        $('evalStatus').className = 'hint good';
        $('evalStatus').textContent = '카나리 ' + weight + '% 로 내보냈습니다. ' + String((data && data.message) || '').split('\n')[0];
        await refreshAfterAction();
      } catch (error) {
        $('evalStatus').className = 'hint bad';
        $('evalStatus').textContent = '카나리 실패: ' + errorMessage(error);
      }
    }

    async function pollLight() {
      if (!loaded) return;
      try { await refreshList(); } catch (error) { /* 다음 폴링에 다시 시도한다 */ }
    }

    async function rollback() {
      $('evalStatus').className = 'hint';
      $('evalStatus').textContent = '되돌리는 중…';
      try {
        const data = await postJson('/api/rollback');
        $('evalStatus').className = 'hint good';
        const firstLine = data && data.message ? String(data.message).split('\n')[0] : '';
        $('evalStatus').textContent = '되돌리기 완료' + (firstLine ? ': ' + firstLine : '');
        await refreshAfterAction();
      } catch (error) {
        $('evalStatus').className = 'hint bad';
        $('evalStatus').textContent = '되돌리기 실패: ' + errorMessage(error);
      }
    }

    function wire() {
      if ($('evalRefreshBtn')) $('evalRefreshBtn').addEventListener('click', function () { refreshAfterAction(); });
      if ($('evaluateBtn')) $('evaluateBtn').addEventListener('click', function () { act('/evaluate', '자동 평가'); });
      if ($('canaryBtn')) $('canaryBtn').addEventListener('click', function () { canary(); });
      if ($('promoteBtn')) $('promoteBtn').addEventListener('click', function () { act('/promote', '승격'); });
      if ($('rollbackBtn')) $('rollbackBtn').addEventListener('click', function () { rollback(); });
      if ($('baselineSelect')) $('baselineSelect').addEventListener('change', function (event) {
        $('baselineSelect').dataset.touched = 'true';
        if (window.uiState) uiState.patch({ baseline: event.target.value, eval: { baseline: event.target.value } });
        loadRegression().then(function () { return loadRouting(); });
      });
    }

    return { load: load, pollLight: pollLight, wire: wire, renderTable: renderModelTable, isLoaded: function () { return loaded; } };
  })();

  // --- ④ → 대상 탭 회귀 컨텍스트 배너 (?tab=training&from=eval&model=…&code=…&sentences=…) --------

  function routingContext() {
    let params;
    try { params = new URLSearchParams(location.search); } catch (error) { return null; }
    if (params.get('from') !== 'eval') return null;
    return {
      model: params.get('model') || '',
      code: params.get('code') || '',
      sentences: params.get('sentences') || '',
      probe: params.get('probe_id') || '',
      gateBaseline: params.get('gate_baseline') || '',
      target: params.get('target') || '',
      nextAction: params.get('next_action') || ''
    };
  }

  const CONTEXT_HINTS = {
    engine: '이 탭에서 Engine Console 헬스·미리듣기·엔진 로그를 확인한다. GPU 프로브(P1_BASE_REPRO 등)는 사람 1클릭이다.',
    dataset: '이 탭에서 참조 음성 QC(11항목)·take 이력·데이터 스냅샷을 확인한다. 참조 교체는 재학습 없이 재평가만 한다.',
    training: '이 탭에서 학습 파라미터·실행 이력을 확인한다. 같은 스냅샷·참조로 재학습하기 전에 프로브 결과를 먼저 보고, 체크포인트가 있으면 들어 보고 되감는다.'
  };

  function renderRoutingContext() {
    const ctx = routingContext();
    ['engine', 'dataset', 'training'].forEach(function (tab) {
      const box = $('routing-context-' + tab);
      if (!box) return;
      box.replaceChildren();
      if (!ctx) { box.hidden = true; return; }
      box.hidden = false;
      box.dataset.code = ctx.code;
      box.dataset.model = ctx.model;
      box.dataset.probe = ctx.probe;
      const parts = [];
      parts.push(make('strong', { text: '④ Eval & Canary 회귀 컨텍스트' }));
      if (ctx.model) parts.push(make('span', { text: ' · 모델 ' + ctx.model }));
      if (ctx.code) parts.push(make('span', { text: ' · 코드 ' + ctx.code }));
      if (ctx.sentences) parts.push(make('span', { text: ' · 실패 문장 ' + ctx.sentences }));
      if (ctx.gateBaseline) parts.push(make('span', { text: ' · 게이트 기준 ' + ctx.gateBaseline }));
      if (ctx.probe) parts.push(make('span', { text: ' · 프로브 ' + ctx.probe }));
      box.appendChild(make('div', { className: 'context-line', id: 'routingContextLine' }, parts));
      box.appendChild(make('div', { className: 'context-line', text: CONTEXT_HINTS[tab] }));
      if (ctx.model) {
        box.appendChild(make('a', {
          href: '/workbench/?tab=eval&model=' + encodeURIComponent(ctx.model),
          text: '④ Eval & Canary로 돌아가기', id: 'routingContextBack'
        }));
      }
    });
  }

  // --- 탭 전환 · 상태 칩 · 폴링 ---------------------------------------------------------------

  const tabLoaders = { dataset: function () { return datasetApi.load(); }, training: function () { return trainingApi.load(); }, eval: function () { return evalApi.load(); } };
  const tabLoaded = { engine: true, dataset: false, training: false, eval: false };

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
    if (name !== 'engine' && !tabLoaded[name]) {
      tabLoaded[name] = true;
      Promise.resolve(tabLoaders[name]()).catch(function () {});
    } else if (name === 'training' && tabLoaded.training) {
      trainingApi.pollLight();
    } else if (name === 'eval' && tabLoaded.eval) {
      evalApi.pollLight();
    }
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
  datasetApi.wire();
  qualityTips.wire();
  modelProfiles.wire();
  modelProfiles.subscribe(function () { if (evalApi.isLoaded()) evalApi.renderTable(); });
  trainingApi.wire();
  evalApi.wire();
  modelProfiles.load();
  showTab(TABS.indexOf(initial) >= 0 ? initial : 'engine', false);
  renderRoutingContext();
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
    else if (activeTab === 'training') trainingApi.pollLight();
    else if (activeTab === 'eval') evalApi.pollLight();
  }, 5000);
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') {
      refreshStatus();
      if (activeTab === 'training') trainingApi.pollLight();
      else if (activeTab === 'eval') evalApi.pollLight();
    }
  });

  if (typeof engineConsole !== 'undefined') consoleApi = engineConsole.mount({ embedded: true });
})();
