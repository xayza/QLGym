// Vòng 234 — lịch tiếng Việt sâu: dán ngày có khoảng trắng quanh
// dấu ngăn / chữ số full-width phải đọc được; gõ/dán 9 chữ số liền
// không được cắt cụt thành ngày hợp lệ khác; validate lúc submit
// (Enter trong ô ngày) phải phát change để preview cập nhật.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
function fn(name) {
  const i = src.indexOf(`function ${name}`);
  let depth = 0;
  const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k += 1) {
    if (src[k] === '{') depth += 1;
    if (src[k] === '}') { depth -= 1; if (!depth) return src.slice(i, k + 1); }
  }
  throw new Error(name);
}
eval(['makeIsoDate', 'isoDateParts', 'formatDateDisplay',
  'parseDateDisplay', 'maskDateDisplayText', 'dateValueError',
  'dateFieldLimits', 'syncDateFieldFromDisplay', 'validateDateFields',
  'localDateText'].map(fn).join('\n'));

check('space separators', parseDateDisplay('01 / 02 / 2026'), '2026-02-01');
check('fullwidth digits', parseDateDisplay('０１/０２/２０２６'), '2026-02-01');
check('fullwidth 8 digits', parseDateDisplay('０１０２２０２６'), '2026-02-01');
check('mask 9 digits not truncated', maskDateDisplayText('311220269'), '311220269');
check('mask 8 digits', maskDateDisplayText('31122026'), '31/12/2026');
check('invalid still invalid', parseDateDisplay('31 / 04 / 2026'), '');

// validateDateFields phát change khi hidden đổi (Enter submit).
const events = [];
const hidden = { value: '2026-01-01' };
const display = {
  value: '15/02/2026',
  dataset: {},
  _qlgymDateHidden: hidden,
  classList: { toggle() {} },
  setCustomValidity() {},
  focus() {},
  reportValidity() {},
  dispatchEvent(event) { events.push(event.type); return true; },
};
const root = { querySelectorAll: () => [display] };
check('validate ok', validateDateFields(root), true);
check('hidden synced', hidden.value, '2026-02-15');
check('change fired', events.includes('change'), true);
// Validate lần hai không đổi thì không phát change thừa.
events.length = 0;
validateDateFields(root);
check('no spurious change', events.length, 0);

if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit234 date picker');
