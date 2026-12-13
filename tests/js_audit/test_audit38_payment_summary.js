// Vòng 38: dải tổng kết trang Thanh toán — "Đã thu" phải gồm phần tiền
// giữ lại của hóa đơn đã hủy (paid_vnd sau hoàn), khớp doanh thu ròng
// tổng quan/báo cáo; công nợ vẫn chỉ tính hóa đơn chưa hủy.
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
    { id: 1, status: 'paid', paid_vnd: 300000, debt_vnd: 0 },
    { id: 2, status: 'cancelled', paid_vnd: 9677, debt_vnd: 0 },
    { id: 3, status: 'partial', paid_vnd: 100000, debt_vnd: 200000 },
  ],
  payments: [],
};
let stripHtml = '';
const strip = { set innerHTML(v) { stripHtml = v; }, get innerHTML() { return stripHtml; } };
function $(sel) { return sel === '#paymentSummaryStrip' ? strip : null; }
function table() {}
function money(v) { return `${Number(v || 0).toLocaleString('vi-VN')}đ`; }
function esc(s) { return String(s ?? ''); }
function badge(s) { return String(s); }
function memberCellButton() { return ''; }
const ICONS = { tag: '' };
eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function legacyDateText[\s\S]*?\n\}/),
  grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
  grab(/function renderPayments\(\) \{[\s\S]*?\n\}/),
].join('\n'));
renderPayments();

check('Đã thu gồm phần giữ lại của hóa đơn đã hủy', () => {
  if (!stripHtml.includes('409.677')) throw new Error(stripHtml);
});
check('Tổng công nợ chỉ hóa đơn còn nợ', () => {
  if (!stripHtml.includes('200.000')) throw new Error(stripHtml);
  if (!stripHtml.includes('Hóa đơn còn nợ: <strong>1</strong>')) throw new Error(stripHtml);
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit38 payment summary');
