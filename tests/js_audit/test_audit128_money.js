// Vòng 128: tiền/hóa đơn biến thể thập phân .00/vô hình, phương thức
// tiếng Việt và hóa đơn thiếu debt_vnd vẫn hiện đúng nợ/nút thu.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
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
function grabOptional(re) { const m = src.match(re); return m ? m[0] : ''; }

check('bảng hóa đơn/phiếu thu vòng 128', () => {
  const tables = {};
  const state = {
    user: { role: 'admin' },
    invoices: [{
      id: '７', code: 'HD000007', member_id: '１',
      member_name: 'Hoi Vien', member_code: 'HV0007', member_avatar: '',
      plan_name: '1 thang', promotion_name: '',
      total_vnd: '300.000,00', discount_vnd: '50\u200b000',
      credit_vnd: 0, cancel_wipe_vnd: 0,
      paid_vnd: '100000.00', status: 'partial',
      due_date: '2026-12-17', last_paid_at: '2026-12-10 10:00:00',
      // Không có debt_vnd: phải suy 300k - 50k - 100k = 150k.
    }],
    payments: [{
      id: 1, member_id: 1, member_name: 'Hoi Vien',
      member_code: 'HV0007', member_avatar: '',
      amount_vnd: '100.000,00', method: 'Tiền mặt',
      paid_at: '2026-12-10 10:00:00',
    }, {
      id: 2, member_id: 1, member_name: 'Hoi Vien',
      member_code: 'HV0007', member_avatar: '',
      amount_vnd: '50 000', method: 'Chuyển khoản',
      paid_at: '2026-12-10 11:00:00',
    }],
  };
  function $(selector) {
    if (!tables[selector]) tables[selector] = { innerHTML: '' };
    return tables[selector];
  }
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
    grabOptional(/function invoiceDebt\(invoice\) \{[\s\S]*?\n\}/),
    grabOptional(/function paymentMethod\(value\) \{[\s\S]*?\n\}/),
    grab(/const money = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/const finiteNumber = [^\n]+/),
    grabOptional(/function legacyId\(value\) \{[^\n]+\}/),
    grabOptional(/function legacyDateText[\s\S]*?\n\}/),
    grabOptional(/function invoiceStatus\(value\) \{[^\n]+\}/),
    grab(/function esc\(value\) \{[\s\S]*?\n\}/),
    grab(/const statusText = [^\n]+/),
    grab(/function badge\(status\) \{[\s\S]*?\n\}/),
    grab(/function fmtUtcToLocal\(value\) \{[\s\S]*?\n\}/),
    grab(/function table\(el, headers, rows\) \{[\s\S]*?\n\}/),
    grab(/const ICONS = \{[\s\S]*?\n\};/),
    grab(/function initials\(name\) \{[\s\S]*?\n\}/),
    grabOptional(/function avatarHtml[\s\S]*?\n\}/),
    grab(/function memberCell\(name[\s\S]*?\n\}/),
    grab(/function memberCellButton[\s\S]*?\n\}/),
    grab(/function renderPayments\(\) \{[\s\S]*?\n\}/),
    grab(/function printReceipt\(invoiceId\) \{[\s\S]*?\n\}/),
    grab(/function localDateText\(d\) \{[\s\S]*?\n\}/),
    grab(/function invoiceOptions\(selected = ''\) \{[^\n]+\}/),
  ].join('\n'));

  renderPayments();
  const strip = tables['#paymentSummaryStrip'].innerHTML;
  const html = tables['#invoicesTable'].innerHTML
    + tables['#paymentsTable'].innerHTML;
  for (const text of [
    'Đã thu: <strong>100.000đ</strong>',
    'Tổng công nợ: <strong>150.000đ</strong>',
    'Hóa đơn còn nợ: <strong>1</strong>',
  ]) {
    if (!strip.includes(text)) throw new Error(`tổng kết thiếu "${text}": ${strip}`);
  }
  for (const text of [
    '300.000đ', '50.000đ', '100.000đ', '150.000đ',
    'newPayment(7)', 'Tiền mặt', 'Chuyển khoản',
  ]) {
    if (!html.includes(text)) throw new Error(`bảng thiếu "${text}": ${html.slice(0, 2200)}`);
  }
  if (html.includes('0đ</strong>') && !html.includes('150.000đ')) {
    throw new Error('bảng hiện tiền về 0: ' + html.slice(0, 2200));
  }
  const options = invoiceOptions('７');
  if (!options.includes('value="7" selected')
      || !options.includes('còn nợ 150.000đ')) {
    throw new Error('invoice options sai: ' + options);
  }
  printReceipt('７');
  for (const text of ['300.000đ', '100.000đ', '150.000đ']) {
    if (!written.includes(text)) throw new Error(`biên nhận thiếu "${text}": ${written}`);
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit128 money');
