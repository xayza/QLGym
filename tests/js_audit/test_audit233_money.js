// Vòng 233 — tiền/hóa đơn: status hủy void/đã hủy hóa đơn, nhãn đã
// trả/chưa trả, phương thức nộp tiền mặt/chuyển tiền/VietQR/banking,
// số tiền đời cũ kèm đơn vị ngàn/₫ hiện đúng, nợ suy từ số kèm đơn vị.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) {
  const m = src.match(re);
  if (!m) throw new Error('missing ' + re);
  return m[0];
}
eval([
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/),
  grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = \(value\) => \{[^\n]+\};/)
    .replace('const legacyNumber', 'var legacyNumber'),
  grab(/const nonnegativeInt = \(value\) => \{[^\n]+\};/)
    .replace('const nonnegativeInt', 'var nonnegativeInt'),
  grab(/function promotionNumber\(value\) \{[\s\S]*?\n\}/),
  grab(/const money = \(value\) => \{[^\n]+\};/)
    .replace('const money', 'var money'),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
  grab(/function invoiceDebt\(invoice\) \{[\s\S]*?\n\}/),
  grab(/function paymentMethod\(value\) \{[\s\S]*?\n\}/),
  grab(/const statusText = \{[^\n]+\};/)
    .replace('const statusText', 'var statusText'),
  grab(/function badge\(status\) \{[\s\S]*?\n\}/),
].join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('status void', invoiceStatus('void'), 'cancelled');
check('status voided', invoiceStatus('voided'), 'cancelled');
check('status da huy hoa don', invoiceStatus('đã hủy hóa đơn'), 'cancelled');
check('status huy roi', invoiceStatus('hủy rồi'), 'cancelled');
check('status da tra du', invoiceStatus('đã trả đủ'), 'paid');
check('status chua tra', invoiceStatus('chưa trả'), 'unpaid');
check('status tra mot phan', invoiceStatus('trả một phần'), 'partial');
check('status qua han guard', invoiceStatus('quá hạn'), 'qua han');
check('debt void', invoiceDebt({ status: 'void', total_vnd: 300000, discount_vnd: 0, paid_vnd: 100000 }), 0);
check('badge void', badge('void').includes('Đã hủy'), true);
check('badge da tra du', badge('đã trả đủ').includes('Đã thanh toán'), true);
check('method nop tien mat', paymentMethod('nộp tiền mặt'), 'cash');
check('method thu tien mat', paymentMethod('thu tiền mặt'), 'cash');
check('method tien mat tai phong', paymentMethod('tiền mặt tại phòng'), 'cash');
check('method tra bang tien mat', paymentMethod('trả bằng tiền mặt'), 'cash');
check('method chuyen tien', paymentMethod('chuyển tiền'), 'transfer');
check('method tra chuyen khoan', paymentMethod('trả chuyển khoản'), 'transfer');
check('method ck vietqr', paymentMethod('chuyển khoản VietQR'), 'transfer');
check('method quet vietqr', paymentMethod('quét VietQR'), 'transfer');
check('method banking', paymentMethod('banking'), 'transfer');
check('method ebanking', paymentMethod('e-banking'), 'transfer');
check('method momo guard', paymentMethod('momo'), 'momo');
check('money ngan', money('400 ngàn'), '400.000đ');
check('money dong symbol', money('400.000₫'), '400.000đ');
check('money k', money('400k'), '400.000đ');
check('money plain', money(400000), '400.000đ');
check('debt unit fields', invoiceDebt({ status: 'unpaid', total_vnd: '400 ngàn', discount_vnd: '100.000₫', paid_vnd: '50 ngàn' }), 250000);
check('debt unit raw', invoiceDebt({ status: 'unpaid', debt_vnd: '250 ngàn', total_vnd: 400000, discount_vnd: 0, paid_vnd: 0 }), 250000);

if (failed) { console.log(failed + ' check(s) failed'); process.exit(1); }
console.log('audit233 money harness OK');
