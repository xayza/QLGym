// Vòng 68: tiền/hóa đơn phía giao diện — phần giảm công nợ khi hủy gói
// không báo là giảm giá khuyến mại ở bảng hóa đơn/biên nhận; hồ sơ ghi
// rõ hóa đơn đã hủy thay vì "đã thanh toán"; nút Thu tiền của gói đã đổi
// tìm được hóa đơn chuỗi cũ còn nợ khi hóa đơn gói mới đã trả đủ.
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
      id: 7, subscription_id: 2, code: 'HD000007', member_id: 1,
      member_name: 'Hội Viên', member_code: 'HV0007', member_avatar: '',
      plan_name: '1 tháng', promotion_name: '', total_vnd: 300000,
      discount_vnd: 200000, credit_vnd: 0, cancel_wipe_vnd: 200000,
      paid_vnd: 50000, debt_vnd: 50000, status: 'partial',
      last_paid_at: '2026-12-09 10:00:00', due_date: '',
    },
    {
      id: 8, subscription_id: 3, code: 'HD000008', member_id: 1,
      member_name: 'Hội Viên', member_code: 'HV0007', member_avatar: '',
      plan_name: '3 tháng', promotion_name: '', total_vnd: 800000,
      discount_vnd: 300000, credit_vnd: 300000, cancel_wipe_vnd: 0,
      paid_vnd: 500000, debt_vnd: 0, status: 'paid',
      last_paid_at: '2026-12-09 10:00:00', due_date: '',
    },
    {
      id: 6, subscription_id: 1, code: 'HD000006', member_id: 1,
      member_name: 'Hội Viên', member_code: 'HV0007', member_avatar: '',
      plan_name: '1 tháng', promotion_name: '', total_vnd: 300000,
      discount_vnd: 0, credit_vnd: 0, cancel_wipe_vnd: 0,
      paid_vnd: 0, debt_vnd: 300000, status: 'unpaid',
      last_paid_at: '', due_date: '',
    },
  ],
  payments: [],
  subscriptions: [
    { id: 3, status: 'active', renewed_from_id: 1 },
    { id: 1, status: 'changed', renewed_from_id: null },
  ],
  user: { role: 'admin' },
};
function localDateText(d) { const p=(n)=>String(n).padStart(2,'0'); return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}`; }
function esc(s) { return String(s ?? ''); }
function money(v) { return `${Number(v || 0).toLocaleString('vi-VN')}đ`; }
function badge(s) { return `<span>${s}</span>`; }
function memberCellButton(name) { return `<span>${name}</span>`; }
const ICONS = { tag: '' };
let written = '';
const window = {
  open: () => ({
    document: { write: (html) => { written = html; }, close: () => {} },
  }),
};
function toast() {}

eval([
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/const finiteNumber = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
  grab(/function legacyDateText[\s\S]*?\n\}/),
  grab(/function subscriptionStatus[\s\S]*?\n\}/),
  grab(/function planDisplayName[\s\S]*?\n\}/),
  grab(/function renderPayments\(\) \{[\s\S]*?\n\}/),
  grab(/function printReceipt\(invoiceId\) \{[\s\S]*?\n\}/),
  grab(/function subscriptionDebtInvoice\(subscriptionId\) \{[\s\S]*?\n\}/),
].join('\n'));

check('bảng hóa đơn tách giảm nợ khi hủy khỏi giảm giá', () => {
  const tables = [];
  global.table = (el, cols, rows) => { tables.push(rows.join('')); };
  global.$ = () => ({ innerHTML: '' });
  renderPayments();
  const html = tables.join('');
  if (!html.includes('Giảm nợ khi hủy')) {
    throw new Error('thiếu dòng giảm nợ khi hủy: ' + html);
  }
  if (html.includes('<td>200.000đ</td>')) {
    throw new Error('vẫn báo 200.000đ là giảm giá: ' + html);
  }
});

check('biên nhận tách giảm nợ khi hủy khỏi giảm giá', () => {
  written = '';
  printReceipt(7);
  if (!written.includes('<span>Giảm giá</span><span>0đ</span>')) {
    throw new Error(written);
  }
  if (!written.includes('Giảm nợ khi hủy gói')) throw new Error(written);
  if (!written.includes('200.000đ')) throw new Error(written);
});

check('hồ sơ ghi rõ hóa đơn đã hủy, không báo đã thanh toán', () => {
  const detail = grab(/async function openMemberDetail\(memberId\) \{[\s\S]*?\n\}/);
  if (!/invoiceStatus\([^)]*\) === 'cancelled'/.test(detail)) {
    throw new Error('danh sách hóa đơn hồ sơ không xét trạng thái hủy');
  }
  if (!detail.includes('hóa đơn đã hủy')) {
    throw new Error('hồ sơ không ghi hóa đơn đã hủy');
  }
});

check('thu tiền gói đã đổi tìm hóa đơn chuỗi cũ còn nợ', () => {
  const invoice = subscriptionDebtInvoice(3);
  if (!invoice || invoice.id !== 6) {
    throw new Error('không tìm thấy hóa đơn chuỗi cũ: ' + JSON.stringify(invoice));
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit68 money');
