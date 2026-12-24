/* 레거시 선형 허브(studio/index.html)를 서버 모드(/studio/legacy/)에서만 감싸는 어댑터.
   원본 studio/index.html 은 file:// 오프라인 번들 도구로 그대로 둔다 — 이 파일은 page() 가 서버에서만 주입한다.
   - deprecated 안내 배너를 맨 위에 붙이고 심화 워크벤치 QC 탭으로 안내한다.
   - 상대 링크 ../recorder/... → /recorder/, ../eval-ui/... → /eval/ 로 재배선한다(N4).
   - recordings.jsonl 을 Import 하면 JSON.parse 로 읽지 않고 POST /api/bundle/import-recordings 로 서버에 위임한다(M6).
   - 네트워크 호출은 서버 모드의 .jsonl 위임 한 곳뿐이다. */
'use strict';
(function () {
  var IMPORT_URL = '/api/bundle/import-recordings?split_ratio=0.1&seed=42';
  var QC_URL = '/workbench/?tab=dataset';

  function make(tag, attrs, text) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) {
        var value = attrs[key];
        if (value === undefined || value === null) return;
        if (key === 'text') node.textContent = value;
        else if (key === 'style') node.setAttribute('style', value);
        else node.setAttribute(key, String(value));
      });
    }
    if (text) node.textContent = text;
    return node;
  }

  function buildBanner() {
    if (document.getElementById('legacyBanner')) return document.getElementById('legacyBanner');
    var banner = make('div', {
      id: 'legacyBanner', role: 'note', 'data-deprecated': 'true',
      style: 'margin:0;padding:12px 18px;background:#fff7e6;border-bottom:1px solid #f0c36d;color:#5c4300;font-size:14px;line-height:1.55;'
    });
    banner.appendChild(make('strong', { text: '예전 선형 허브입니다 (deprecated) — 심화 워크벤치로 옮겼습니다.' }));
    banner.appendChild(make('span', {
      text: ' 오프라인(file://) 번들 편집 도구로는 계속 쓸 수 있습니다. 서버 모드에서는 Voice Spec & Dataset QC 탭이 같은 일을 하고, 여기서 recordings.jsonl 을 Import 하면 서버 번들로 가져옵니다.'
    }));
    var qc = make('a', { href: QC_URL, id: 'legacyToQc', style: 'margin-left:8px;font-weight:700;' }, 'QC 탭 열기 →');
    banner.appendChild(qc);
    var engine = make('a', { href: '/workbench/?tab=engine', id: 'legacyToEngine', style: 'margin-left:8px;' }, '엔진 콘솔 →');
    banner.appendChild(engine);
    banner.appendChild(make('div', {
      id: 'legacyStatus', role: 'status', 'aria-live': 'polite',
      style: 'margin-top:6px;font-weight:600;'
    }));
    banner.querySelector('#legacyStatus').hidden = true;
    var body = document.body;
    body.insertBefore(banner, body.firstChild);
    return banner;
  }

  function say(text, tone) {
    var box = document.getElementById('legacyStatus');
    if (!box) return;
    box.hidden = !text;
    box.textContent = text;
    box.style.color = tone === 'bad' ? '#b42318' : tone === 'good' ? '#157347' : '#5c4300';
  }

  function rewireLinks() {
    var links = document.querySelectorAll('a[href]');
    Array.prototype.forEach.call(links, function (link) {
      var href = link.getAttribute('href') || '';
      if (href.indexOf('../recorder/') === 0) {
        link.setAttribute('href', '/recorder/');
        link.setAttribute('data-rewired', 'recorder');
      } else if (href.indexOf('../eval-ui/') === 0) {
        link.setAttribute('href', '/eval/');
        link.setAttribute('data-rewired', 'eval');
      } else if (href.indexOf('../studio/') === 0) {
        link.setAttribute('href', '/workbench/?tab=dataset');
        link.setAttribute('data-rewired', 'workbench');
      }
    });
    var inputs = document.querySelectorAll('input[type="file"]');
    Array.prototype.forEach.call(inputs, function (input) {
      var accept = input.getAttribute('accept') || '.json,application/json';
      if (accept.indexOf('.jsonl') < 0) {
        input.setAttribute('accept', accept + ',.jsonl,application/x-ndjson,text/plain');
        input.setAttribute('data-legacy-accept', 'true');
      }
    });
  }

  async function uploadRecordings(input, file) {
    say('recordings.jsonl 가져오는 중… (' + file.name + ')', '');
    var response;
    try {
      if (typeof studio === 'undefined' || !studio || typeof studio.json !== 'function') {
        throw new Error('연결 스크립트(session.js)가 없다. 서버에서 /studio/legacy/ 로 연다.');
      }
      var text = await file.text();
      response = await studio.json(IMPORT_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain; charset=utf-8' },
        body: text
      });
    } catch (error) {
      input.value = '';
      say('가져오지 못했습니다: ' + (error && error.message ? error.message : String(error)), 'bad');
      return;
    }
    input.value = '';
    var gates = response.gates || {};
    var labels = ['0', '0-1', '0-2', '1', '2', '3', '4', '5'].filter(function (stage) {
      return gates[stage];
    }).map(function (stage) {
      return stage + ' ' + gates[stage].label;
    }).join(' · ');
    var message = '서버 번들에 가져왔습니다: ' + (response.rows || 0) + '줄 · 추가 ' + response.added + '개 · 동일 ' +
      response.skipped + '개 · 아티팩트 ' + response.artifacts_count + '개' +
      (response.valid ? '' : ' · 번들 오류 ' + ((response.errors || []).length) + '건') +
      (labels ? ' — ' + labels : '');
    var box = document.getElementById('legacyStatus');
    if (box) {
      box.hidden = false;
      box.style.color = response.valid ? '#157347' : '#b42318';
    }
    say(message, response.valid ? 'good' : 'bad');
    if (box) {
      var link = make('a', { href: QC_URL, id: 'legacyResultLink', style: 'margin-left:8px;' }, 'QC 탭에서 확인 →');
      box.appendChild(link);
    }
  }

  // 파일 입력의 change 는 문서 캡처 단계에서 먼저 가로챈다(레거시 페이지의 JSON.parse 핸들러보다 앞서).
  document.addEventListener('change', function (event) {
    var input = event.target;
    if (!input || input.tagName !== 'INPUT' || input.type !== 'file') return;
    var file = input.files && input.files[0];
    if (!file) return;
    var name = String(file.name || '').toLowerCase();
    if (!/\.(jsonl|ndjson)$/.test(name)) return;
    event.preventDefault();
    event.stopPropagation();
    if (typeof event.stopImmediatePropagation === 'function') event.stopImmediatePropagation();
    uploadRecordings(input, file);
  }, true);

  buildBanner();
  rewireLinks();
})();
