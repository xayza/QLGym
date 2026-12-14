// Vòng 245 — điểm danh: form check-in thủ công chỉ liệt kê người
// vào được lúc này (có gói/tập thử/vé ngày, không khóa, chưa trong
// phòng), không chọn nhầm người bị server từ chối.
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
const fn = src.slice(src.indexOf('function newCheckin'),
  src.indexOf('async function checkout'));
check('eligible filter', fn.includes('eligibleMembers'), true);
check('excludes inside', fn.includes('isInsideNow'), true);
check('empty message', fn.includes('Chưa có hội viên nào vào được'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit245 checkin eligible');
