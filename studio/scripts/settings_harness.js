/* 표준 입력으로 {document, engine, texts} 를 받아 studio/settings-schema.js 의 판정을 JSON 으로 돌려준다. 계약 테스트가 부른다. */
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const studio = path.join(__dirname, '..');
vm.runInThisContext(fs.readFileSync(path.join(studio, 'vendor', 'zod.js'), 'utf8').replace(/^("use strict";)?/, ''));
const settings = require(path.join(studio, 'settings-schema.js'));
const asked = JSON.parse(fs.readFileSync(0, 'utf8')), schema = settings.compile(asked.document, asked.engine);
process.stdout.write(JSON.stringify(asked.texts.map(function (text) {
  const found = settings.read(schema, text);
  return { issues: found.issues, again: found.issues.length ? null : settings.read(schema, settings.write(schema, found.values)).values };
})));
