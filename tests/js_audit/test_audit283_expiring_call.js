// Vòng 283 — tổng quan chéo khu vực: gói sắp hết hạn có nút Gọi
// nhắc gia hạn ngay, SĐT server đã gửi kèm mà giao diện chưa dùng.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const fn = src.slice(src.indexOf("$('#expiringList')"),
  src.indexOf("const insideEl"));
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('call button', fn.includes('phoneHref') && fn.includes('item.phone'), true);
check('tel link', fn.includes('tel:'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit283 expiring call');
