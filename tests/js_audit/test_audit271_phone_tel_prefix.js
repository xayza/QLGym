// Vòng 271 — hội viên/lead: link SĐT phải có tiền tố tel: mới gọi
// được; href chỉ là dãy số thì trình duyệt coi như đường dẫn trang.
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
check('dayticket phone plain', !src.includes('href="tel:') && src.includes('t.member_phone'), true);
check('lead tel', src.includes('lead.phone'), true);
check('detail tel', src.includes('m.phone'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit271 phone tel prefix');
