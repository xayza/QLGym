// Vòng 242 — gói/đăng ký: đổi gói có thanh toán luôn/ghi nợ phần
// chênh như đăng ký/gia hạn, không lặng lẽ ghi nợ.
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
const fn = src.slice(src.indexOf('function changeSubscription'),
  src.indexOf('function syncPaymentAmount'));
check('payment choice', fn.includes('paymentChoiceFields'), true);
check('settles payment', fn.includes('settleInvoicePayment'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit242 change plan pay');
