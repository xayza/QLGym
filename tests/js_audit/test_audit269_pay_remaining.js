// Vòng 269 — thanh toán luôn/ghi nợ: gõ số tiền thu một phần hiện
// ngay còn nợ bao nhiêu (hoặc thừa trả lại), khỏi tính nhẩm.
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
check('remaining helper', src.includes('function updatePayRemaining'), true);
const fields = src.slice(src.indexOf('function paymentChoiceFields'),
  src.indexOf('function togglePaymentChoice'));
check('hint element', fields.includes('id="payRemainingHint"'), true);
check('input hook', fields.includes('updatePayRemaining(this.form)'), true);
if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
console.log('OK audit269 pay remaining');
