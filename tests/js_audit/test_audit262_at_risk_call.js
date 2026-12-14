// Vòng 262 — báo cáo: hội viên lâu chưa đến có nút gọi ngay từ
// danh sách chăm sóc, kèm SĐT để khỏi mở hồ sơ tìm số.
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
const fn = src.slice(src.indexOf("$('#reportAtRisk')"),
  src.indexOf('const isAdmin', src.indexOf("$('#reportAtRisk')")));
check('at-risk call link', fn.includes('tel:') && fn.includes('phoneHref'), true);
check('at-risk phone shown', fn.includes('item.phone'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit262 at-risk call');
