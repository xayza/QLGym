// Vòng 270 — tặng ngày tùy ý: gợi ý nhanh 7/14/30 ngày trong ô nhập,
// lễ tân khỏi gõ số mỗi lần tặng chuẩn.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const fn = src.slice(src.indexOf('function manualBonusField'),
  src.indexOf('function manualBonusDays'));
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('datalist', fn.includes('manualBonusOptions'), true);
check('7 days', fn.includes('value="7"'), true);
check('30 days', fn.includes('value="30"'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit270 manual bonus quick');
