// Vòng 257 — gói tập: bảng gói hiện giá quy đổi mỗi tháng/buổi để
// lễ tân tư vấn so sánh gói dài/ngắn không phải tự chia.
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
check('unit price helper', src.includes('function planUnitPriceText'), true);
const fn = src.slice(src.indexOf('function renderPlans'),
  src.indexOf('function renderPromotions'));
check('plan table shows unit price', fn.includes('planUnitPriceText'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit257 plan unit price');
