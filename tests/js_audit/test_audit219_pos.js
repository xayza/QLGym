// Vòng 219 — POS/chi phí: phương thức CK/nhãn thanh toán, is_active
// còn bán/đang kinh doanh, ký tự filler vô hình khớp server.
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
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function paymentMethod\(value\) \{[\s\S]*?\n\}/),
  grab(/function productIsActive\(p\) \{[\s\S]*?\n\}/),
  grab(/function saleMethodLabel\(method\) \{[\s\S]*?\n\}/),
].join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
check('method CK', paymentMethod('CK'), 'transfer');
check('method ck label', saleMethodLabel('CK'), 'CK');
check('method thanh toan tien mat', paymentMethod('Thanh toán tiền mặt'), 'cash');
check('method tien mat tai quay', paymentMethod('Tiền mặt tại quầy'), 'cash');
check('method thanh toan ck', paymentMethod('Thanh toán chuyển khoản'), 'transfer');
check('method ck qua ngan hang', paymentMethod('Chuyển khoản qua ngân hàng'), 'transfer');
check('method quet ma qr', paymentMethod('Quét mã QR'), 'transfer');
check('method ma qr', paymentMethod('Mã QR'), 'transfer');
check('method internet banking', paymentMethod('Internet Banking'), 'transfer');
check('method momo guard', paymentMethod('momo'), 'momo');
check('active con ban', legacyBool('còn bán'), true);
check('active dang kinh doanh', legacyBool('đang kinh doanh'), true);
check('active tam ngung', legacyBool('tạm ngưng'), false);
check('product con ban', productIsActive({ is_active: 'còn bán' }), true);
check('product tam ngung', productIsActive({ is_active: 'tạm ngưng' }), false);
check('filler hangul', cleanLegacyText('Nước\u3164 suối'), 'Nước suối');
check('filler braille', cleanLegacyText('Điện\u2800 nước'), 'Điện nước');
check('symbol name kept', cleanLegacyText('⭐'), '⭐');
if (failed) process.exit(1);
console.log('audit219 pos OK');
