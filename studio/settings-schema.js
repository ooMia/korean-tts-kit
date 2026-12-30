/* 학습 설정을 검사하고 JSON 글과 값을 오간다. 화면을 그리지 않아 Node.js 에서도 그대로 돈다.
   - 규칙은 GET /api/training/schema 의 json_schema 에서만 온다. 그것으로 Zod 의 .strict() 검사를 만든다.
   - 서버(engines/training_options.py)와 판정이 같아야 한다. scripts/test_settings_contract.py 가 같은 자료로 견준다.
   - 최종 판정은 서버가 한다. 여기서는 보내기 전에 어느 줄, 어느 항목이 왜 안 되는지 알려 준다. */
'use strict';
const settingsSchema = (function (z) {
  z.config({ jitless: true });
  const CODES = { invalid_type: 'type', too_small: 'minimum', too_big: 'maximum', invalid_value: 'choice', unrecognized_keys: 'unknown_key' };
  const ORDER = ['duplicate', 'unknown_key', 'type', 'choice', 'minimum', 'maximum', 'step', 'conflict'];

  // --- 간격. 서버처럼 적힌 그대로의 십진수로 센다 ---

  function decimal(value) {
    const [digits, power] = String(value).split('e'), [whole, part = ''] = digits.split('.');
    return { units: BigInt(whole + part), places: part.length - Number(power || 0) };
  }
  function onStep(value, step) {
    const all = [value, step.from, step.by].map(decimal), places = Math.max(0, ...all.map(function (item) { return item.places; }));
    const [v, from, by] = all.map(function (item) { return item.units * 10n ** BigInt(places - item.places); });
    return (v - from) % by === 0n;
  }

  // --- JSON Schema 에서 Zod 로 ---

  function one(field) {
    if (field.enum) return z.literal(field.enum);
    if (field.type === 'boolean') return z.boolean();
    let made = z.number();
    if (field.type === 'integer') made = made.int();
    if (field.minimum !== undefined) made = made.min(field.minimum);
    if (field.maximum !== undefined) made = made.max(field.maximum);
    const step = field['x-step'];
    return step ? made.refine(function (value) { return !Number.isFinite(value) || onStep(value, step); }, { params: { code: 'step' } }) : made;
  }
  function compile(document, engine) {
    const found = document.$defs[engine];
    const fields = Object.entries(found.properties).map(function ([name, property]) { return Object.assign({ name: name }, property); });
    const defaults = Object.fromEntries(fields.map(function (field) { return [field.name, field.default]; }));
    const shape = Object.fromEntries(fields.map(function (field) { return [field.name, one(field).optional()]; }));
    const checker = z.object(shape).strict().superRefine(function (values, context) {
      if (!Object.keys(values).length) return;
      const all = Object.assign({}, defaults, values);
      found['x-rules'].forEach(function (rule) {
        if (all[rule.field] > all[rule.limit]) context.addIssue({ code: 'custom', path: [rule.field], params: { code: 'conflict', limit: rule.limit } });
      });
    });
    // 화면의 JSON 에는 엔진 내부 이름이 없는 공개 이름(x-name)을 쓴다. 읽을 때는 서버가 쓰는 이름도 알아듣는다
    const names = new Map(fields.flatMap(function (field) { return [[field['x-name'], field.name], [field.name, field.name]]; }));
    return { fields: fields, names: names, defaults: defaults, rules: found['x-rules'], checker: checker, byName: Object.fromEntries(fields.map(function (field) { return [field.name, field]; })) };
  }

  // --- 문구 ---

  function say(schema, name, code, values) {
    const field = schema.byName[name];
    const step = field && field['x-step'];
    if (code === 'duplicate') return '같은 항목이 두 번 있습니다. 하나만 남기세요.';
    if (code === 'unknown_key') return '이 엔진의 학습 옵션이 아닙니다. 이름을 고치거나 지우세요.';
    if (code === 'choice') return field.enum.join(', ') + ' 가운데 하나여야 합니다.';
    if (code === 'type') return field.type === 'boolean' ? 'true 또는 false 여야 합니다.' : field.type === 'integer' ? '정수를 입력하세요. 따옴표와 소수점은 쓸 수 없습니다.' : '숫자를 입력하세요. 따옴표는 쓸 수 없습니다.';
    if (code === 'minimum') return field.minimum + ' 이상이어야 합니다.';
    if (code === 'maximum') return field.maximum === undefined ? '너무 큰 수입니다.' : field.maximum + ' 이하여야 합니다.';
    if (code === 'step') return step.from + '부터 ' + step.by + ' 간격이어야 합니다.';
    const rule = schema.rules.find(function (item) { return item.field === name; });
    const all = Object.assign({}, schema.defaults, values);
    return schema.byName[rule.limit].title + '(' + all[rule.limit] + ') 이하여야 합니다. ' + rule.reason;
  }

  /** 값을 검사한다. early 는 글에서만 알 수 있는 문제(8.0 처럼 적은 정수, 두 번 적은 항목)다. 항목마다 가장 앞선 문제 하나만 준다. */
  function check(schema, values, early) {
    if (values === null || typeof values !== 'object' || Array.isArray(values)) return [{ field: null, code: 'type', message: '설정은 { } 로 감싼 JSON 객체여야 합니다.' }];
    const found = (early || []).slice(), result = schema.checker.safeParse(values);
    (result.success ? [] : result.error.issues).forEach(function (issue) {
      const code = issue.code === 'custom' ? issue.params.code : CODES[issue.code] || 'type';
      (issue.keys || [issue.path[0]]).forEach(function (name) { found.push({ field: name, code: code }); });
    });
    if (Object.hasOwn(values, '__proto__')) found.push({ field: '__proto__', code: 'unknown_key' });  // Zod 는 이 이름을 건너뛴다
    const simple = found.filter(function (item) { return item.code !== 'conflict'; }), kept = new Map();
    (simple.length ? simple : found).sort(function (a, b) { return ORDER.indexOf(a.code) - ORDER.indexOf(b.code); })
      .forEach(function (item) { if (!kept.has(item.field)) kept.set(item.field, Object.assign({ message: say(schema, item.field, item.code, values) }, item)); });
    return [...kept.values()];
  }

  // --- 줄 번호를 아는 JSON 읽기 ---

  function parse(text) {
    const places = [];  // 맨 바깥 객체의 항목마다 {name, start, end, raw}
    let at = 0;
    function stop(message, where) { throw Object.assign(new Error(message), { at: where === undefined ? at : where }); }
    function space() { while (/[ \t\r\n]/.test(text[at] || '')) at += 1; }
    function take(pattern) {
      pattern.lastIndex = at;
      const found = pattern.exec(text);
      if (found) at += found[0].length;
      return found && found[0];
    }
    function string() {
      const from = at, raw = take(/"(?:[^"\\\u0000-\u001f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"/y);
      if (!raw) stop('따옴표가 닫히지 않았거나 쓸 수 없는 글자가 있습니다.', from);
      return JSON.parse(raw);
    }
    function list(close, item) {
      at += 1; space();
      if (text[at] === close) { at += 1; return; }
      for (;;) {
        space(); item(); space();
        if (text[at] === close) { at += 1; return; }
        if (text[at] !== ',') stop(at >= text.length ? close + ' 가 없습니다.' : '쉼표나 ' + close + ' 가 필요합니다.');
        at += 1; space();
        if (text[at] === close) stop('마지막 항목 뒤에는 쉼표를 쓰지 않습니다.');
      }
    }
    function value(depth) {
      const from = at;
      if (depth > 50) stop('너무 깊이 겹쳐 있습니다.');
      if (text[at] === '"') return string();
      if (text[at] === '{') {
        const made = {};
        list('}', function () {
          const start = at;
          if (text[at] !== '"') stop('항목 이름은 큰따옴표로 감쌉니다.');
          const name = string();
          space();
          if (text[at] !== ':') stop('항목 이름 뒤에 : 이 필요합니다.');
          at += 1; space();
          const begin = at, inner = value(depth + 1);
          Object.defineProperty(made, name, { value: inner, enumerable: true, configurable: true, writable: true });
          if (depth === 0) places.push({ name: name, start: start, end: at, raw: text.slice(begin, at) });
        });
        return made;
      }
      if (text[at] === '[') { const made = []; list(']', function () { made.push(value(depth + 1)); }); return made; }
      const word = take(/-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?(?![\w.])|(?:true|false|null)(?!\w)/y);
      if (!word) stop(at >= text.length ? '값이 없습니다.' : '값을 읽을 수 없습니다. 숫자, true, false, 큰따옴표로 감싼 글만 쓸 수 있습니다.', from);
      return word === 'true' ? true : word === 'false' ? false : word === 'null' ? null : Number(word);
    }
    space();
    const made = value(0);
    space();
    if (at < text.length) stop('설정이 끝난 뒤에 다른 글자가 있습니다.');
    return { value: made, places: places };
  }
  function line(text, at) {
    const before = text.slice(0, at).split('\n');
    return { line: before.length, column: before[before.length - 1].length + 1 };
  }

  /** 글을 읽어 검사한다. {values, issues}. issues 에는 항목과 줄, 글에서의 자리(start, end)가 있다. */
  function read(schema, text) {
    let found;
    try { found = parse(text); }
    catch (error) {
      if (error.at === undefined) throw error;
      return { values: null, issues: [Object.assign({ field: null, code: 'syntax', message: error.message, start: error.at, end: Math.min(error.at + 1, text.length) }, line(text, error.at))] };
    }
    const early = [], place = new Map(), plain = found.value === null || typeof found.value !== 'object' || Array.isArray(found.value), values = plain ? found.value : {};
    found.places.forEach(function (item) {
      const written = item.name;
      item.name = schema.names.get(written) || written;
      Object.defineProperty(values, item.name, { value: found.value[written], enumerable: true, configurable: true, writable: true });
      const field = schema.byName[item.name], whole = /^-?\d+$/.test(item.raw), number = /^-?\d/.test(item.raw);
      if (place.has(item.name)) early.push({ field: item.name, code: 'duplicate' });
      if (field && number && field.type === 'integer' && !whole) early.push({ field: item.name, code: 'type' });  // 서버는 8.0 을 정수로 받지 않는다
      if (field && number && !Number.isFinite(Number(item.raw))) early.push({ field: item.name, code: !whole ? 'type' : item.raw[0] === '-' ? 'minimum' : 'maximum' });
      place.set(item.name, item);
    });
    const issues = check(schema, values, early).map(function (issue) {
      const spot = place.get(issue.field) || { start: 0, end: 1 };
      return Object.assign(issue, { start: spot.start, end: spot.end }, line(text, spot.start));
    });
    return { values: values, issues: issues.sort(function (a, b) { return a.start - b.start; }) };
  }

  /** 모든 항목을 선언한 순서대로 적은 글. 빠진 항목은 기본값으로 채운다. */
  function write(schema, values) {
    return JSON.stringify(Object.fromEntries(schema.fields.map(function (field) { return [field['x-name'], field.name in values ? values[field.name] : field.default]; })), null, 2);
  }
  /** 두 설정에서 다른 항목. 적지 않은 항목은 기본값으로 본다. */
  function diff(schema, from, to) {
    return schema.fields.map(function (field) {
      const pick = function (values) { return field.name in values ? values[field.name] : field.default; };
      return { field: field.name, label: field.title, from: pick(from), to: pick(to) };
    }).filter(function (item) { return item.from !== item.to; });
  }

  return { compile: compile, check: check, read: read, write: write, diff: diff };
})(typeof zod === 'undefined' ? null : zod);
if (typeof module !== 'undefined') module.exports = settingsSchema;
