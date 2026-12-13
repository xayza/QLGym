// Vòng 98: tiền/hóa đơn phía giao diện — phương thức thu toàn giác/
// zero-width hiện đúng tiền mặt/chuyển khoản, biên nhận không hiện
// ngày thanh toán tương lai, hồ sơ nhận hóa đơn đã hủy viết hoa/thừa
// khoảng trắng thay vì báo đã thanh toán.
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

const future = new Date(Date.now() + 30 * 86400000).toISOString().slice(0, 10);
const state = {
  invoices: [{
    id: 7, subscription_id: 2, code: 'HD000007', member_id: 1,
    member_name: 'Hội Viên', member_code: 'HV0007', member_avatar: '',
    plan_name: '1 tháng', promotion_name: '', total_vnd: 300000,
    discount_vnd: 0, credit_vnd: 0, cancel_wipe_vnd: 0,
    paid_vnd: 300000, debt_vnd: 0, status: 'paid',
    last_paid_at: `${future} 10:00:00`, due_date: '',
  }],
  payments: [
    { id: 1, member_id: 1, member_name: 'Hội Viên', member_code: 'HV0007', member_avatar: '', amount_vnd: 100000, method: 'ＣＡＳＨ', paid_at: '2026-12-09 10:00:00' },
    { id: 2, member_id: 1, member_name: 'Hội Viên', member_code: 'HV0007', member_avatar: '', amount_vnd: 50000, method: 'transfer\u200b', paid_at: '2026-12-09 10:00:00' },
  ],
  user: { role: 'admin' },
};
function esc(s) { return String(s ?? ''); }
function money(v) { return `${Number(v || 0).toLocaleString('vi-VN')}đ`; }
function badge(s) { return `<span>${s}</span>`; }
function memberCellButton(name) { return `<span>${name}</span>`; }
function fmtUtcToLocal(s) { return s; }
function localDateText(d) {
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
const ICONS = { tag: '' };
let written = '';
const window = {
  open: () => ({
    document: { write: (html) => { written = html; }, close: () => {} },
  }),
};
function toast() {}

eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function legacyDateText[\s\S]*?\n\}/),
  grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
  grab(/function renderPayments\(\) \{[\s\S]*?\n\}/),
  grab(/function printReceipt\(invoiceId\) \{[\s\S]*?\n\}/),
].join('\n'));

function renderHtml() {
  const tables = [];
  global.table = (el, cols, rows) => { tables.push(rows.join('')); };
  const strip = { innerHTML: '' };
  global.$ = () => strip;
  renderPayments();
  return strip.innerHTML + tables.join('');
}

check('phương thức toàn giác/zero-width hiện đúng', () => {
  const html = renderHtml();
  if (!html.includes('Tiền mặt')) throw new Error('ＣＡＳＨ không hiện tiền mặt: ' + html);
  if (!html.includes('Chuyển khoản')) throw new Error('transfer zw không hiện CK: ' + html);
  if (html.includes('ＣＡＳＨ')) throw new Error('phương thức toàn giác hiện nguyên văn');
});

check('biên nhận không hiện ngày thanh toán tương lai', () => {
  written = '';
  printReceipt(7);
  if (written.includes(future)) {
    throw new Error('biên nhận hiện ngày tương lai: ' + written);
  }
});

check('hồ sơ nhận hóa đơn đã hủy biến thể', () => {
  const detail = src.slice(src.indexOf('const invoiceList ='));
  const segment = detail.slice(0, detail.indexOf("|| '<p class=\"empty-state\">Chưa có hóa đơn.</p>'"));
  if (!/invoiceStatus\([^)]*\) === 'cancelled'/.test(segment)) {
    throw new Error('hồ sơ vẫn so status cancelled chính xác');
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit98 money');
