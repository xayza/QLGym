// Vòng 277 — báo cáo: doanh thu theo gói hiện tỉ trọng % trong kỳ,
// biết gói nào đang gánh doanh thu.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const fn = src.slice(src.indexOf('function renderReports'),
  src.indexOf('const auditActionText'));
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('share calc', fn.includes('byPlanTotal'), true);
check('percent label', fn.includes('% doanh thu kỳ'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit277 report plan share');
