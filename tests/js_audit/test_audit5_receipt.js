// Vòng 5 F1: biên nhận phải có mã hóa đơn và ngày thanh toán.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceCodeText', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const pieces = [
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/const legacyNumber = [^\n]+/), grab(/const money = [^\n]+/), grab(/const nonnegativeInt = [^\n]+/), grab(/function legacyId\(value\) \{[^\n]+\}/), grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
  grab(/function printReceipt\(invoiceId\) \{[\s\S]*?\n\}/),
].join('\n');
function localDateText(d) { const p=(n)=>String(n).padStart(2,'0'); return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}`; }
const state = { invoices: [] };

let written = '';
global.window = {
  open: () => ({
    document: { write: (html) => { written = html; }, close: () => {} },
  }),
};
eval(pieces);

state.invoices = [{
  id: 1, code: 'HD000013', member_name: 'Kiểm Hành Trình', member_code: 'HV0012',
  plan_name: '1 tháng', total_vnd: 300000, discount_vnd: 100000, paid_vnd: 200000,
  debt_vnd: 0, last_paid_at: '2026-12-07 03:55:00',
}];
printReceipt(1);
if (!written.includes('HD000013')) throw new Error('biên nhận thiếu mã hóa đơn HD000013');
if (!written.includes('2026-12-07')) throw new Error('biên nhận thiếu ngày thanh toán 2026-12-07');
console.log('F1 OK: biên nhận có mã hóa đơn và ngày thanh toán');
process.exit(0);
