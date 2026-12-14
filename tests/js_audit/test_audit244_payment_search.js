// Vòng 244 — tiền/hóa đơn: trang Thanh toán có ô tìm hóa đơn/phiếu
// thu theo tên hội viên, mã HĐ, mã hội viên (không dấu cũng khớp).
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
check('search input exists', html.includes('id="paymentSearch"'), true);
const fn = src.slice(src.indexOf('function renderPayments'),
  src.indexOf('function renderCheckins'));
check('render filters by query', fn.includes('paymentSearch'), true);
check('matches invoice code', fn.includes('invoiceCodeText(i.code, i.id)'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit244 payment search');
