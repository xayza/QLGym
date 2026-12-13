// Vòng 218 — tiền/hóa đơn: status tiếng Việt, phương thức nhãn giao
// diện, mã HD dấu tổ hợp/HĐ khớp server.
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
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
  grab(/function invoiceCodeText\(value, invoiceId\) \{[\s\S]*?\n\}/),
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
check('status da huy', invoiceStatus('đã hủy'), 'cancelled');
check('status da huy no diacritic', invoiceStatus('da huy'), 'cancelled');
check('status da thanh toan', invoiceStatus('đã thanh toán'), 'paid');
check('status chua thanh toan', invoiceStatus('chưa thanh toán'), 'unpaid');
check('status mot phan', invoiceStatus('thanh toán một phần'), 'partial');
check('status qua han guard', invoiceStatus('quá hạn'), 'qua han');
check('debt cancelled vn', invoiceDebt({ status: 'đã hủy', total_vnd: 300000, discount_vnd: 0, paid_vnd: 100000 }), 0);
check('badge da huy', badge('đã hủy').includes('Đã hủy'), true);
check('badge da thanh toan', badge('đã thanh toán').includes('Đã thanh toán'), true);
check('method ui label', paymentMethod('Chuyển khoản (quét QR)'), 'transfer');
check('method quet qr', paymentMethod('quét QR'), 'transfer');
check('method ck ngan hang', paymentMethod('chuyển khoản ngân hàng'), 'transfer');
check('method momo guard', paymentMethod('momo'), 'momo');
check('code combining', invoiceCodeText('H\u0301D000781', 5), 'HD000781');
check('code combining digit', invoiceCodeText('HD00078\u03011', 5), 'HD000781');
check('code hd viet', invoiceCodeText('HĐ000781', 5), 'HD000781');
check('code zero lead guard', invoiceCodeText('HD0000012', 1), 'HD000001');
if (failed) process.exit(1);
console.log('audit218 money OK');
