// Vòng 243 — khuyến mại: form mới điền sẵn từ hôm nay đến +30
// ngày, ô giảm % có trần 100 (giảm tiền cố định không trần đó).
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
const formFn = src.slice(src.indexOf('function promotionForm'),
  src.indexOf('function togglePromotionFields'));
check('default start today', /legacyDateText\(promotion\.start_date\) \|\| \(promotion\.id/.test(formFn), true);
check('default end +30', formFn.includes('30'), true);
const toggleFn = src.slice(src.indexOf('function togglePromotionFields'),
  src.indexOf('function normalizePromotion'));
check('percent max 100', /max\s*=\s*['"]100['"]|setAttribute\(['"]max['"],\s*['"]100['"]\)/.test(toggleFn), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit243 promotion form');
