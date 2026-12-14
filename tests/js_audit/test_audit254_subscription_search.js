// Vòng 254 — JS logic: trang Đăng ký gói tìm theo hội viên/gói/
// khuyến mại không dấu như trang Thanh toán.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const html = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/index.html'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('subscription search input', html.includes('id="subscriptionSearch"'), true);
const fn = src.slice(src.indexOf('function renderSubscriptions'),
  src.indexOf('function renderPayments'));
check('render filters subscriptions', fn.includes('subscriptionSearch'), true);
check('logout clears search', src.includes("'#subscriptionSearch'"), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit254 subscription search');
