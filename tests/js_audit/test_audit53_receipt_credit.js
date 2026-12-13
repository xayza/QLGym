// Vòng 53: biên nhận hóa đơn đổi gói — discount_vnd gồm cả khuyến mại
// lẫn credit giá trị gói cũ; biên nhận phải tách hai dòng, không báo
// toàn bộ là "Giảm giá".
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
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const state = {
  invoices: [
    {
      id: 7, code: 'HD000007', member_name: 'Hội Viên', member_code: 'HV0007',
      plan_name: '3 tháng', total_vnd: 800000, discount_vnd: 380000,
      credit_vnd: 300000, paid_vnd: 420000, debt_vnd: 0, status: 'paid',
      last_paid_at: '2026-12-09 10:00:00',
    },
  ],
};
let written = '';
const window = {
  open: () => ({
    document: { write: (html) => { written = html; }, close: () => {} },
  }),
};
function toast() {}
function money(v) { return `${Number(v || 0).toLocaleString('vi-VN')}đ`; }
function localDateText(d) { const p=(n)=>String(n).padStart(2,'0'); return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}`; }
function esc(s) { return String(s ?? ''); }
eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function legacyDateText[\s\S]*?\n\}/),
  grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
  grab(/function printReceipt\(invoiceId\) \{[\s\S]*?\n\}/),
].join('\n'));
printReceipt(7);

check('Giảm giá chỉ phần khuyến mại 80.000đ', () => {
  if (!written.includes('<span>Giảm giá</span><span>80.000đ</span>')) {
    throw new Error(written);
  }
});
check('Có dòng trừ giá trị gói cũ 300.000đ', () => {
  if (!written.includes('Trừ giá trị gói cũ')) throw new Error(written);
  if (!written.includes('300.000đ')) throw new Error(written);
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit53 receipt credit');
