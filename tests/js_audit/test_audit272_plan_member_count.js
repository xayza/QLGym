// Vòng 272 — gói tập: hiện số hội viên đang dùng gói ngay ở bảng gói,
// khỏi bấm Hội viên từng gói mới biết gói nào đông.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const fn = src.slice(src.indexOf('function renderPlans'),
  src.indexOf('function promotionRemainingText'));
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('count helper', src.includes('function planActiveMemberCount'), true);
check('shown in table', fn.includes('planActiveMemberCount'), true);
check('label', fn.includes('hội viên đang dùng'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit272 plan member count');
