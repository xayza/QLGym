// Vòng 113: tiền/hóa đơn đời cũ biến thể toàn giác/nhóm nghìn/vô hình
// hiện đúng mã/tên/số tiền/trạng thái/nút, hóa đơn hủy biến thể không
// hiện nút thu/in biên nhận và không tính vào tổng công nợ.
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
function grabOptional(re) { const m = src.match(re); return m ? m[0] : ''; }

check('bảng hóa đơn/phiếu thu biến thể', () => {
  const tables = {};
  const state = {
    user: { role: 'admin' },
    invoices: [{
      id: '７', subscription_id: '２', code: ' ＨＤ０００００７\u200b ',
      member_id: '１', member_name: ' Ｈｏｉ\u200b Ｖｉｅｎ ',
      member_code: 'ＨＶ０００７', member_avatar: '',
      plan_name: '１ ｆｈａｎｇ', promotion_name: ' Ｇｉａｍ\u200b １０ ',
      total_vnd: '300.000', discount_vnd: '50.000',
      credit_vnd: '20.000', cancel_wipe_vnd: '10.000',
      paid_vnd: '100.000', debt_vnd: '150.000',
      status: ' Ｐａｒｔｉａｌ ', due_date: '17-12-2026',
      last_paid_at: '2026-12-10 10:00:00',
    }, {
      id: '８', subscription_id: '３', code: 'ＨＤ０００００８',
      member_id: '１', member_name: 'Hoi Vien', member_code: 'HV0007',
      member_avatar: '', plan_name: '1 thang', promotion_name: '',
      total_vnd: '300.000', discount_vnd: 0, credit_vnd: 0,
      cancel_wipe_vnd: 0, paid_vnd: '100.000', debt_vnd: '200.000',
      status: ' Ｃａｎｃｅｌｌｅｄ\u200b ', due_date: '17-12-2026',
    }],
    payments: [{
      id: '１', member_id: '１', member_name: ' Ｈｏｉ\u200b Ｖｉｅｎ ',
      member_code: 'ＨＶ０００７', member_avatar: '',
      amount_vnd: '100.000', method: 'ＣＡＳＨ',
      paid_at: '2026-12-10 10:00:00',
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
  let toastMessage = '';
  function toast(message) { toastMessage = message; }

  eval([
    grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const money = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/const finiteNumber = [^\n]+/),
    grabOptional(/function legacyId\(value\) \{[^\n]+\}/),
    grabOptional(/function legacyDateText[\s\S]*?\n\}/),
    grabOptional(/function moneyNumber\(value\) \{[\s\S]*?\n\}/),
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
    'Đã thu: <strong>200.000đ</strong>',
    'Tổng công nợ: <strong>150.000đ</strong>',
    'Hóa đơn còn nợ: <strong>1</strong>',
  ]) {
    if (!strip.includes(text)) throw new Error(`tổng kết thiếu "${text}": ${strip}`);
  }
  for (const text of [
    'HD000007', 'Hoi Vien', 'HV0007', '1 fhang', 'Giam 10',
    '300.000đ', '20.000đ', 'Trừ gói cũ 20.000đ',
    'Giảm nợ khi hủy 10.000đ', '100.000đ', '150.000đ',
    'Hạn thu 2026-12-17', 'Thanh toán một phần', 'Đã hủy',
    'openMemberDetail(1)', 'printReceipt(7)', 'newPayment(7)',
    'Tiền mặt',
  ]) {
    if (!html.includes(text)) throw new Error(`bảng thiếu "${text}": ${html.slice(0, 2200)}`);
  }
  for (const bad of [
    '\u200b', 'ＨＤ', 'Ｈｏｉ', 'Ｐａｒｔｉａｌ', 'Ｃａｎｃｅｌｌｅｄ',
    '300đ', 'printReceipt(8)', 'newPayment(8)', '(0)', '17-12-2026',
  ]) {
    if (html.includes(bad)) throw new Error(`bảng còn nguyên văn/sai "${bad}": ${html.slice(0, 2200)}`);
  }

  const options = invoiceOptions('７');
  if (!options.includes('value="7" selected')
      || !options.includes('HD000007')
      || !options.includes('còn nợ 150.000đ')
      || options.includes('HD000008')) {
    throw new Error('invoice options sai: ' + options);
  }

  written = '';
  printReceipt('７');
  for (const text of [
    'HD000007', 'Hoi Vien', '300.000đ', '20.000đ',
    'Trừ giá trị gói cũ', 'Giảm nợ khi hủy gói', '150.000đ',
  ]) {
    if (!written.includes(text)) throw new Error(`biên nhận thiếu "${text}": ${written}`);
  }
  written = '';
  toastMessage = '';
  printReceipt('８');
  if (written || !toastMessage.includes('đã hủy')) {
    throw new Error('biên nhận hóa đơn hủy biến thể vẫn in: ' + written);
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit113 money');
