// Vòng 266 — VietQR: khung QR có nút sao chép nội dung chuyển khoản
// cho khách chuyển tay/gửi qua chat, khỏi gõ lại mã hóa đơn.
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
check('copy helper', src.includes('async function copyVietqrCode'), true);
const fn = src.slice(src.indexOf('async function toggleVietqr'),
  src.indexOf('async function saveVietqr'));
check('qr box copy button', fn.includes('Sao chép nội dung'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit266 vietqr copy');
