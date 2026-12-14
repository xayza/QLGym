// Vòng 258 — khuyến mại: bảng hiện còn bao nhiêu ngày/suất để lễ tân
// biết chương trình sắp hết mà mời khách kịp.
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
check('remaining helper', src.includes('function promotionRemainingText'), true);
const fn = src.slice(src.indexOf('function renderPromotions'),
  src.indexOf('function renderSubscriptions'));
check('table shows remaining', fn.includes('promotionRemainingText'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit258 promotion remaining');
