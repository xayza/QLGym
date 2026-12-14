// Vòng 256 — hội viên: SĐT trong bảng bấm gọi được (tel:) với số
// đã chuẩn hóa, không chèn nguyên văn dữ liệu cũ vào href.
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
check('phone href helper', src.includes('function phoneHref'), true);
const fn = src.slice(src.indexOf('function renderMembers'),
  src.indexOf('function renderPlans'));
check('member phone is tel link', fn.includes('href="tel:'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit256 member phone link');
