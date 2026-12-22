// 녹음기의 실제 파서가 평가 문장 파일을 읽는지, 파일 이름에 문장 번호가 들어가는지 본다.
const fs = require('fs'), path = require('path');
const root = path.resolve(__dirname, '../..');
const html = fs.readFileSync(path.join(root, 'recorder/recorder/index.html'), 'utf8');
const core = html.slice(html.indexOf('/* CORE_START */'), html.indexOf('/* CORE_END */'));
const f = new Function(core + '\n;return {parsePromptsText, buildStandardFilename};')();
const r = f.parsePromptsText(fs.readFileSync(path.join(root, 'pipeline/scripts/eval_sentences_ko.tsv'), 'utf8'), 'eval_sentences_ko.tsv');
console.log('문장', r.prompts.length, '오류', r.errors.length, f.buildStandardFilename('read', r.prompts[0].prompt_id, 1));
