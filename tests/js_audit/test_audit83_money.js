// Vòng 83: tiền/hóa đơn phía giao diện — phương thức thu đời cũ viết
// hoa/thừa khoảng trắng không báo nhầm chuyển khoản, phương thức lạ
// hiện nguyên văn; thành phần giảm giá/credit/giảm nợ vượt tổng không
// cộng thừa trên bảng hóa đơn/biên nhận; tổng đã thu/công nợ âm đời
// cũ không hiện số âm.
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
      discount_vnd: 500000, credit_vnd: 600000, cancel_wipe_vnd: 700000,
      paid_vnd: -50000, debt_vnd: -20000, status: 'paid',
      last_paid_at: '', due_date: '',
    },
  ],
  payments: [
    { id: 1, member_id: 1, member_name: 'Hội Viên', member_code: 'HV0007', member_avatar: '', amount_vnd: 100000, method: 'Cash', paid_at: '2026-12-09 10:00:00' },
    { id: 2, member_id: 1, member_name: 'Hội Viên', member_code: 'HV0007', member_avatar: '', amount_vnd: 50000, method: ' transfer ', paid_at: '2026-12-09 10:00:00' },
    { id: 3, member_id: 1, member_name: 'Hội Viên', member_code: 'HV0007', member_avatar: '', amount_vnd: 20000, method: 'bank', paid_at: '2026-12-09 10:00:00' },
  ],
  user: { role: 'admin' },
};
function esc(s) { return String(s ?? ''); }
function money(v) { return `${Number(v || 0).toLocaleString('vi-VN')}đ`; }
function badge(s) { return `<span>${s}</span>`; }
function memberCellButton(name) { return `<span>${name}</span>`; }
function fmtUtcToLocal(s) { return s; }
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

check('phương thức thu đời cũ hiện đúng, lạ hiện nguyên văn', () => {
  const html = renderHtml();
  if (!html.includes('Tiền mặt')) throw new Error('Cash không hiện tiền mặt: ' + html);
  if (!html.includes('Chuyển khoản')) throw new Error('transfer không hiện CK: ' + html);
  if (!html.includes('bank')) throw new Error('phương thức lạ bị báo CK: ' + html);
  const transferCount = (html.match(/Chuyển khoản/g) || []).length;
  if (transferCount !== 1) throw new Error(`CK hiện ${transferCount} lần: ` + html);
});

check('bảng hóa đơn kẹp thành phần giảm và tổng âm', () => {
  const html = renderHtml();
  if (html.includes('600.000đ') || html.includes('700.000đ')) {
    throw new Error('thành phần giảm vượt tổng vẫn hiện thừa: ' + html);
  }
  if (!html.includes('Trừ gói cũ 300.000đ')) {
    throw new Error('credit chưa kẹp theo tổng: ' + html);
  }
  if (html.includes('-50.000đ') || html.includes('-20.000đ')) {
    throw new Error('tổng tiền âm vẫn hiện: ' + html);
  }
});

check('biên nhận kẹp thành phần giảm và tiền âm', () => {
  written = '';
  printReceipt(7);
  if (written.includes('600.000đ') || written.includes('700.000đ')) {
    throw new Error(written);
  }
  if (!written.includes('Trừ giá trị gói cũ</span><span>300.000đ')) {
    throw new Error(written);
  }
  if (written.includes('-50.000đ') || written.includes('-20.000đ')) {
    throw new Error(written);
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit83 money');
