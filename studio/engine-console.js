/* JSON Schema 동적 옵션 콘솔 — 독립 화면(studio/engine-console.html)과 /workbench/ Engine Console 탭이
   같은 코드를 쓴다. UI 는 GET /api/engines 가 준 capabilities 와 options_schema 만 보고 폼을 만든다.
   - embedded: true 이면 같은 오리진(9880)의 /api/engines · /api/engines/health · /api/engines/presets ·
     /v1/synthesize 를 토큰(korean-tts-kit-token)과 함께 부른다.
   - embedded: false 이면 주소·토큰 입력칸을 읽어 단독 컨트롤러(8000)에 붙는다(프리셋은 브라우저에만).
   엔진 ID · 서드파티 필드 이름은 이 파일에 없다. */
'use strict';
var engineConsole = (function () {
  'use strict';

  function mount(options) {
    var opts = options || {};
    var embedded = !!opts.embedded;

    function byId(id) { return document.getElementById(id); }

    var apiBaseInput = byId('apiBase');
    var tokenInput = byId('token');
    var loadBtn = byId('loadBtn');
    var connectionHint = byId('connectionHint');

    var healthList = byId('healthList');
    var gatewayHealth = byId('gatewayHealth');

    var engineCard = byId('engineCard');
    var engineSelect = byId('engineSelect');
    var styleSelect = byId('styleSelect');
    var engineMeta = byId('engineMeta');

    var optionsCard = byId('optionsCard');
    var optionsForm = byId('optionsForm');
    var schemaSource = byId('schemaSource');
    var savePresetBtn = byId('savePresetBtn');
    var presetStatus = byId('presetStatus');

    var synthCard = byId('synthCard');
    var textInput = byId('textInput');
    var synthBtn = byId('synthBtn');
    var status = byId('status');
    var audioPlayer = byId('audioPlayer');
    var requestPreview = byId('requestPreview');
    var errorBox = byId('errorBox');

    var catalog = [];
    var current = null;
    var drafts = {};
    var health = null;
    var paused = false;
    var synthesizing = false;
    var lastAudioUrl = null;

    function make(tag, attrs, children) {
      var node = document.createElement(tag);
      if (attrs) {
        Object.keys(attrs).forEach(function (key) {
          var value = attrs[key];
          if (value === undefined || value === null || value === false) return;
          if (key === 'text') node.textContent = value;
          else if (key === 'className') node.className = value;
          else if (key === 'dataset') Object.assign(node.dataset, value);
          else if (key.indexOf('on') === 0 && typeof value === 'function') node.addEventListener(key.slice(2), value);
          else if (value === true) node.setAttribute(key, '');
          else node.setAttribute(key, String(value));
        });
      }
      if (children) {
        (Array.isArray(children) ? children : [children]).forEach(function (child) {
          if (child === undefined || child === null) return;
          node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
        });
      }
      return node;
    }

    function baseUrl() {
      if (embedded) return '';
      return apiBaseInput ? apiBaseInput.value.trim().replace(/\/+$/, '') : '';
    }

    function pathFor(path) { return baseUrl() + path; }

    function authHeaders(extra) {
      var headers = extra || {};
      if (embedded) {
        headers.Authorization = 'Bearer ' + (localStorage.getItem('korean-tts-kit-token') || '');
        return headers;
      }
      var token = tokenInput ? tokenInput.value.trim() : '';
      if (token) headers.Authorization = 'Bearer ' + token;
      return headers;
    }

    function errorText(data, statusCode) {
      if (data && data.error) {
        var lines = [data.error.code + ': ' + data.error.message];
        if (Array.isArray(data.error.details)) {
          data.error.details.forEach(function (detail) { lines.push('- ' + detail); });
        }
        return lines.join('\n');
      }
      return 'HTTP ' + statusCode;
    }

    function controlKind(prop) {
      if (Array.isArray(prop.enum)) return 'enum';
      var type = prop.type;
      if (Array.isArray(type)) {
        type = type.filter(function (item) { return item !== 'null'; })[0] || type[0];
      }
      if (type === 'boolean') return 'boolean';
      if (type === 'integer') return 'integer';
      if (type === 'number') return 'number';
      return 'string';
    }

    function fieldId(name) {
      return 'opt-' + String(name).replace(/[^A-Za-z0-9_-]/g, '_');
    }

    function optionValue(name, prop, draft) {
      if (Object.prototype.hasOwnProperty.call(draft, name)) return draft[name];
      if (Object.prototype.hasOwnProperty.call(prop, 'default')) return prop.default;
      if (controlKind(prop) === 'boolean') return false;
      if (Array.isArray(prop.enum) && prop.enum.length) return prop.enum[0];
      return '';
    }

    function buildField(name, prop, draft) {
      var kind = controlKind(prop);
      var id = fieldId(name);
      var value = optionValue(name, prop, draft);
      var description = typeof prop.description === 'string' ? prop.description : '';
      var row = make('div', { className: 'option-row', dataset: { option: name, kind: kind } });
      var titleAttr = description || null;

      if (kind === 'boolean') {
        var check = make('input', {
          type: 'checkbox', id: id, dataset: { option: name, kind: 'boolean' }, title: titleAttr
        });
        check.checked = value === true;
        row.appendChild(make('label', { className: 'switch', for: id, title: titleAttr }, [check, make('span', { text: name })]));
      } else {
        var label = make('label', { className: 'option-label', for: id, title: titleAttr }, [
          name,
          make('span', { className: 'badge-type', text: kind })
        ]);
        row.appendChild(label);

        if (kind === 'enum') {
          var select = make('select', { id: id, dataset: { option: name, kind: 'enum' }, title: titleAttr });
          (prop.enum || []).forEach(function (item) {
            select.appendChild(make('option', { value: String(item), text: String(item) }));
          });
          select.value = value === undefined || value === null ? '' : String(value);
          if (select.value === '' && prop.enum && prop.enum.length) select.value = String(prop.enum[0]);
          row.appendChild(select);
        } else if (kind === 'number' || kind === 'integer') {
          var hasRange = typeof prop.minimum === 'number' && typeof prop.maximum === 'number';
          var input = make('input', {
            type: 'number', id: id, dataset: { option: name, kind: kind }, title: titleAttr,
            min: hasRange ? prop.minimum : null,
            max: hasRange ? prop.maximum : null,
            step: kind === 'integer' ? '1' : 'any'
          });
          input.value = value === undefined || value === null ? '' : String(value);
          if (hasRange) {
            var span = prop.maximum - prop.minimum;
            var rangeStep = kind === 'integer' ? '1' : (span <= 10 ? '0.1' : '1');
            var slider = make('input', {
              type: 'range', id: id + '-range', title: titleAttr, 'aria-label': name + ' slider',
              min: prop.minimum, max: prop.maximum, step: rangeStep,
              dataset: { sliderFor: name }
            });
            slider.value = input.value;
            slider.addEventListener('input', function () { input.value = slider.value; });
            input.addEventListener('input', function () { slider.value = input.value; });
            row.appendChild(make('div', { className: 'control-row' }, [slider, input]));
          } else {
            row.appendChild(input);
          }
        } else {
          var text = make('input', {
            type: 'text', id: id, dataset: { option: name, kind: 'string' }, title: titleAttr
          });
          text.value = value === undefined || value === null ? '' : String(value);
          row.appendChild(text);
        }
      }

      if (description) row.appendChild(make('p', { className: 'help', text: description }));
      return row;
    }

    function buildGroup(title, fields) {
      var fieldset = make('fieldset', { className: 'option-group' });
      fieldset.appendChild(make('legend', { text: title }));
      fields.forEach(function (field) { fieldset.appendChild(field); });
      return fieldset;
    }

    function renderOptions(engine) {
      var schema = engine.options_schema || {};
      var props = schema.properties || {};
      var draft = drafts[engine.engine_id] || {};
      optionsForm.replaceChildren();
      optionsForm.dataset.engine = engine.engine_id;

      var groups = new Map();
      var advanced = [];
      Object.keys(props).forEach(function (name) {
        var prop = props[name] || {};
        var field = buildField(name, prop, draft);
        if (prop['x-advanced'] === true) {
          advanced.push(field);
        } else {
          var groupName = prop['x-group'] || '옵션';
          if (!groups.has(groupName)) groups.set(groupName, []);
          groups.get(groupName).push(field);
        }
      });

      groups.forEach(function (fields, groupName) {
        optionsForm.appendChild(buildGroup(groupName, fields));
      });
      if (advanced.length) {
        var details = make('details', { className: 'advanced', id: 'advancedOptions' });
        details.appendChild(make('summary', { text: '고급 옵션 (' + advanced.length + '개) — 기본값 그대로 두면 된다' }));
        var body = make('div', { className: 'advanced-body' });
        advanced.forEach(function (field) { body.appendChild(field); });
        details.appendChild(body);
        optionsForm.appendChild(details);
      }
      if (!groups.size && !advanced.length) {
        optionsForm.appendChild(make('p', { className: 'empty', text: '이 엔진은 옵션이 없다.' }));
      }

      var count = Object.keys(props).length;
      var advancedCount = advanced.length;
      if (schemaSource) {
        schemaSource.textContent = '스키마 출처: GET /api/engines → ' + engine.engine_id +
          '.options_schema · 옵션 ' + count + '개(고급 ' + advancedCount + '개) · ' +
          'x-group 으로 묶고 x-advanced 는 접어서 그립니다.';
      }
    }

    function collectOptions() {
      var values = {};
      optionsForm.querySelectorAll('[data-option]').forEach(function (control) {
        var name = control.dataset.option;
        var kind = control.dataset.kind;
        if (kind === 'boolean') {
          values[name] = Boolean(control.checked);
        } else if (kind === 'integer') {
          var intValue = Number(control.value);
          values[name] = Number.isFinite(intValue) && control.value !== '' ? Math.trunc(intValue) : control.value;
        } else if (kind === 'number') {
          var numValue = Number(control.value);
          values[name] = Number.isFinite(numValue) && control.value !== '' ? numValue : control.value;
        } else {
          values[name] = control.value;
        }
      });
      return values;
    }

    function saveDraft() {
      if (!current) return;
      drafts[current.engine_id] = collectOptions();
      if (typeof uiState !== 'undefined') {
        uiState.patch({
          engine: { id: current.engine_id, style: styleSelect ? (styleSelect.value || '') : '', options: drafts[current.engine_id] }
        });
      }
    }

    function fillStyles(engine) {
      var styles = (engine.capabilities && Array.isArray(engine.capabilities.styles)) ? engine.capabilities.styles : [];
      styleSelect.replaceChildren();
      if (!styles.length) {
        styleSelect.appendChild(make('option', { value: '', text: '(참조 음성 없음)' }));
        styleSelect.disabled = true;
        return;
      }
      styleSelect.disabled = false;
      styles.forEach(function (style) {
        styleSelect.appendChild(make('option', { value: style, text: style }));
      });
      var preferred = engine.capabilities.default_style;
      if (preferred && styles.indexOf(preferred) >= 0) styleSelect.value = preferred;
    }

    function selectedEngineId() {
      if (typeof uiState !== 'undefined') {
        var saved = uiState.load().engine;
        if (saved && saved.id && catalog.some(function (item) { return item.engine_id === saved.id; })) return saved.id;
      }
      return catalog.length ? catalog[0].engine_id : null;
    }

    function selectEngine(engineId) {
      var engine = catalog.find(function (item) { return item.engine_id === engineId; });
      if (!engine) return;
      if (current && current.engine_id !== engineId) saveDraft();
      current = engine;
      engineSelect.value = engine.engine_id;

      var capabilities = engine.capabilities || {};
      var bits = [];
      if (capabilities.description) bits.push(capabilities.description);
      if (typeof capabilities.max_text_length === 'number') bits.push('최대 ' + capabilities.max_text_length + '자');
      bits.push(capabilities.inline_style_tags ? '인라인 스타일 태그 지원' : '인라인 스타일 태그 미지원 — style 로 선택');
      bits.push('형식: ' + ((capabilities.formats || ['wav']).join(', ')));
      engineMeta.textContent = bits.join(' · ');

      fillStyles(engine);
      if (typeof uiState !== 'undefined') {
        var saved = uiState.load().engine;
        if (saved && saved.id === engine.engine_id && saved.style && !styleSelect.disabled) {
          var found = Array.prototype.some.call(styleSelect.options, function (option) { return option.value === saved.style; });
          if (found) styleSelect.value = saved.style;
        }
      }
      renderOptions(engine);
      engineCard.hidden = false;
      optionsCard.hidden = false;
      synthCard.hidden = false;
      if (typeof uiState !== 'undefined') {
        uiState.patch({
          engine: { id: engine.engine_id, style: styleSelect.disabled ? '' : (styleSelect.value || ''), options: drafts[engine.engine_id] || {} }
        });
      }
      updateSynthButton();
    }

    function normalizeEngines(data) {
      var list = data && Array.isArray(data.engines) ? data.engines : [];
      return list.filter(function (item) {
        return item && typeof item.engine_id === 'string' && item.options_schema && typeof item.options_schema === 'object';
      });
    }

    async function loadEngines() {
      var base = baseUrl();
      if (!embedded && !base) {
        if (connectionHint) {
          connectionHint.textContent = '컨트롤러 주소를 넣으세요.';
          connectionHint.className = 'hint bad';
        }
        return;
      }
      if (connectionHint) {
        connectionHint.textContent = '불러오는 중… ' + pathFor('/api/engines');
        connectionHint.className = 'hint';
      }
      if (loadBtn) loadBtn.disabled = true;
      var controller = new AbortController();
      var timer = setTimeout(function () { controller.abort(); }, 8000);
      try {
        var response = await fetch(pathFor('/api/engines'), {
          method: 'GET', headers: authHeaders(), signal: controller.signal
        });
        var data = null;
        try { data = await response.json(); } catch (parseError) { data = null; }
        if (!response.ok) throw new Error(errorText(data, response.status));
        catalog = normalizeEngines(data);
        if (!catalog.length) throw new Error('등록된 엔진이 없다.');
        current = null;
        engineSelect.replaceChildren();
        catalog.forEach(function (engine) {
          var label = ((engine.capabilities && engine.capabilities.display_name) || engine.engine_id) +
            ' (' + engine.engine_id + ')';
          engineSelect.appendChild(make('option', { value: engine.engine_id, text: label }));
        });
        selectEngine(selectedEngineId());
        if (connectionHint) {
          connectionHint.textContent = '연결됨: 엔진 ' + catalog.length + '개 (' +
            catalog.map(function (engine) { return engine.engine_id; }).join(', ') + ')';
          connectionHint.className = 'hint good';
        }
      } catch (error) {
        if (connectionHint) {
          connectionHint.textContent = '불러오지 못했다: ' + (error && error.message ? error.message : String(error));
          connectionHint.className = 'hint bad';
        }
      } finally {
        clearTimeout(timer);
        if (loadBtn) loadBtn.disabled = false;
      }
    }

    async function loadPresets() {
      if (!embedded) {
        if (typeof uiState !== 'undefined') {
          var local = uiState.load().engine;
          if (local && local.id && local.options && typeof local.options === 'object') drafts[local.id] = local.options;
        }
        return;
      }
      try {
        var response = await fetch(pathFor('/api/engines/presets'), { headers: authHeaders() });
        var data = null;
        try { data = await response.json(); } catch (parseError) { data = null; }
        if (!response.ok) return;
        var given = (data && data.presets) || {};
        Object.keys(given).forEach(function (id) {
          if (given[id] && typeof given[id] === 'object' && !Array.isArray(given[id])) drafts[id] = given[id];
        });
        if (typeof uiState !== 'undefined') {
          var saved = uiState.load().engine;
          if (saved && saved.id && saved.options && typeof saved.options === 'object' && !drafts[saved.id]) {
            drafts[saved.id] = saved.options;
          }
        }
      } catch (error) { /* 프리셋이 없어도 콘솔은 동작한다 */ }
    }

    function renderHealth(data) {
      if (!healthList) return;
      healthList.replaceChildren();
      var engines = (data && data.engines) || {};
      var ids = Object.keys(engines);
      if (!ids.length) {
        healthList.appendChild(make('p', { className: 'empty', text: '엔진 헬스 정보가 없다.' }));
      }
      ids.forEach(function (id) {
        var item = engines[id] || {};
        var row = make('div', { className: 'health-row ' + (item.ok ? 'ok' : 'bad'), dataset: { engine: id } });
        row.appendChild(make('strong', { text: id }));
        row.appendChild(make('span', { className: 'badge ' + (item.ok ? 'ok' : 'bad'), text: item.ok ? '준비됨' : '쉴거나 사용 불가' }));
        row.appendChild(make('span', { className: 'health-detail', text: item.detail || '' }));
        if (Array.isArray(item.styles)) {
          row.appendChild(make('span', { className: 'health-styles', text: '스타일: ' + (item.styles.join(', ') || '(없음)') }));
        }
        healthList.appendChild(row);
      });
      paused = !!(data && data.gateway && data.gateway.status === 'paused');
      if (gatewayHealth) {
        if (data && data.gateway) {
          gatewayHealth.textContent = '게이트웨이: ' + (data.gateway.status || '') +
            ' · revision ' + (data.gateway.revision !== undefined && data.gateway.revision !== null ? data.gateway.revision : '-');
        } else {
          gatewayHealth.textContent = '';
        }
      }
      if (paused) {
        status.textContent = '학습 중이라 합성이 쉽니다.';
        status.className = 'hint';
      } else if (status.textContent === '학습 중이라 합성이 쉽니다.') {
        status.textContent = '';
      }
      updateSynthButton();
    }

    async function loadHealth() {
      if (!healthList) return;
      try {
        var response = await fetch(pathFor('/api/engines/health'), { headers: authHeaders() });
        var data = null;
        try { data = await response.json(); } catch (parseError) { data = null; }
        if (!response.ok) throw new Error(errorText(data, response.status));
        health = data;
        renderHealth(health);
      } catch (error) {
        health = null;
        healthList.textContent = '헬스를 불러오지 못했다: ' + (error && error.message ? error.message : String(error));
      }
    }

    function updateSynthButton() {
      if (!synthBtn) return;
      synthBtn.disabled = !current || paused || synthesizing;
    }

    function showError(message) {
      if (!errorBox) return;
      errorBox.hidden = false;
      errorBox.textContent = message;
    }

    async function savePreset() {
      if (!current) return;
      var options = collectOptions();
      drafts[current.engine_id] = options;
      if (!presetStatus) return;
      if (!embedded) {
        saveDraft();
        presetStatus.textContent = '브라우저에만 저장했습니다(단독 콘솔).';
        return;
      }
      presetStatus.textContent = '저장 중…';
      try {
        var response = await fetch(pathFor('/api/engines/presets'), {
          method: 'POST',
          headers: authHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ engine_id: current.engine_id, options: options })
        });
        var data = null;
        try { data = await response.json(); } catch (parseError) { data = null; }
        if (!response.ok) throw new Error(errorText(data, response.status));
        drafts[current.engine_id] = (data && data.options) || options;
        presetStatus.textContent = '저장했습니다: ' + current.engine_id + ' 옵션';
        renderOptions(current);
      } catch (error) {
        presetStatus.textContent = '저장하지 못했다: ' + (error && error.message ? error.message : String(error));
      }
    }

    async function synthesize() {
      if (!current || paused || synthesizing) return;
      var payload = {
        text: textInput.value,
        style: styleSelect.disabled ? '' : (styleSelect.value || ''),
        engine: current.engine_id,
        options: collectOptions()
      };
      requestPreview.hidden = false;
      requestPreview.textContent = JSON.stringify(payload, null, 2);
      errorBox.hidden = true;
      errorBox.textContent = '';
      status.textContent = '합성 중…';
      status.className = 'hint';
      synthesizing = true;
      updateSynthButton();
      try {
        var response = await fetch(pathFor('/v1/synthesize'), {
          method: 'POST',
          headers: authHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify(payload)
        });
        if (!response.ok) {
          var data = null;
          try { data = await response.json(); } catch (parseError) { data = null; }
          throw new Error(errorText(data, response.status));
        }
        var blob = await response.blob();
        if (lastAudioUrl) URL.revokeObjectURL(lastAudioUrl);
        lastAudioUrl = URL.createObjectURL(blob);
        audioPlayer.src = lastAudioUrl;
        audioPlayer.hidden = false;
        audioPlayer.play().catch(function () {});
        var usedEngine = response.headers.get('X-TTS-Engine') || payload.engine;
        status.textContent = '받았다: ' + blob.size.toLocaleString() + '바이트 · ' + blob.type + ' · 엔진 ' + usedEngine;
        status.className = 'hint good';
      } catch (error) {
        status.textContent = '합성 실패';
        status.className = 'hint bad';
        showError(error && error.message ? error.message : String(error));
      } finally {
        synthesizing = false;
        updateSynthButton();
      }
    }

    engineSelect.addEventListener('change', function () { selectEngine(engineSelect.value); });
    optionsForm.addEventListener('input', saveDraft);
    optionsForm.addEventListener('change', saveDraft);
    styleSelect.addEventListener('change', saveDraft);
    if (loadBtn) loadBtn.addEventListener('click', function () { loadEngines(); loadHealth(); });
    if (savePresetBtn) savePresetBtn.addEventListener('click', function () { savePreset(); });
    synthBtn.addEventListener('click', synthesize);

    if (embedded) {
      // 같은 오리진의 통합 서버(9880): 프리셋 → 엔진 목록 → 헬스 순으로 불러온다
      loadPresets().then(loadEngines).then(loadHealth);
    } else {
      var params = new URLSearchParams(window.location.search);
      var queryApi = params.get('api');
      if (queryApi && apiBaseInput) {
        apiBaseInput.value = queryApi;
        loadPresets().then(loadEngines).then(loadHealth);
      }
    }

    return {
      refreshHealth: loadHealth,
      reloadEngines: loadEngines,
      synthesize: synthesize,
      get currentEngineId() { return current ? current.engine_id : null; }
    };
  }

  return { mount: mount };
})();
