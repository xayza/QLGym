// Vòng 267 — lịch Việt: dán ngày dạng yyyy/mm/dd và yyyymmdd từ
// Excel/tài liệu đọc đúng như yyyy-mm-dd, ngày không tồn tại vẫn chặn.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(name) {
  const from = src.indexOf(`function ${name}(`);
  let depth = 0;
  for (let i = src.indexOf('{', from); i < src.length; i += 1) {
    if (src[i] === '{') depth += 1;
    if (src[i] === '}') depth -= 1;
    if (depth === 0 && i > from) return src.slice(from, i + 1);
  }
  throw new Error(name);
}
eval([grab('makeIsoDate'), grab('parseDateDisplay'), grab('maskDateDisplayText')].join('\n'));
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('yyyy/mm/dd', parseDateDisplay('2026/02/01'), '2026-02-01');
check('yyyymmdd', parseDateDisplay('20260201'), '2026-02-01');
check('invalid still blocked', parseDateDisplay('2026/04/31'), '');
check('dd/mm/yyyy kept', parseDateDisplay('01/02/2026'), '2026-02-01');
check('mask yyyymmdd paste', maskDateDisplayText('20260201'), '01/02/2026');
check('mask ddmmyyyy kept', maskDateDisplayText('01022026'), '01/02/2026');
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit267 date paste iso');
