// Vòng 143: hóa đơn đã cũ không rơi sang hóa đơn nợ đầu danh sách,
// biên nhận đã cũ báo làm mới, status canceled là đã hủy, phương
// thức dấu phân cách và số tiền chữ số Ả Rập hiện đúng như server.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOptional(re) { const m = src.match(re); return m ? m[0] : ''; }

check('tiền/hóa đơn biến thể và đã cũ', () => {
  const toasts = [];
  const modals = [];
  let opened = 0;
  const state = {
    invoices: [
      { id: 1, code: 'HD000001', member_name: 'A', member_code: 'HV1', plan_name: '1 tháng', total_vnd: '٣٠٠٠٠٠', discount_vnd: 0, credit_vnd: 0, cancel_wipe_vnd: 0, paid_vnd: '١٠٠٠٠٠', debt_vnd: 200000, status: 'partial' },
      { id: 2, code: 'HD000002', member_name: 'B', member_code: 'HV2', plan_name: '1 tháng', total_vnd: 300000, discount_vnd: 0, credit_vnd: 0, cancel_wipe_vnd: 0, paid_vnd: 0, debt_vnd: 300000, status: 'canceled' },
    ],
  };
  function toast(message, isError) { toasts.push([message, isError]); }
  function openModal(title) { modals.push(title); }
  const window = { open() { opened += 1; return null; } };
  eval([
    grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grabOptional(/function legacyDigitText[\s\S]*?\n\}/),
    grab(/const legacyNumber = [^\n]+/).replace('const legacyNumber', 'var legacyNumber'),
    grab(/function invoiceStatus[^\n]+/),
    grab(/function invoiceCodeText\(value, invoiceId\) \{[\s\S]*?\n\}/),
    grab(/const money = [^\n]+/).replace('const money', 'var money'),
    grab(/const nonnegativeInt = [^\n]+/).replace('const nonnegativeInt', 'var nonnegativeInt'),
    grab(/function invoiceDebt\(invoice\) \{[\s\S]*?\n\}/),
    grab(/function paymentMethod\(value\) \{[\s\S]*?\n\}/),
    grab(/function legacyId\(value\) \{[^\n]+\}/),
    grab(/function esc\(value\) \{[\s\S]*?\n\}/),
    grab(/const statusText = [^\n]+/).replace('const statusText', 'var statusText'),
    grab(/function badge\(status\) \{[\s\S]*?\n\}/),
    grab(/function invoiceOptions\(selected = ''\) \{[^\n]+\}/),
    grab(/function printReceipt\(invoiceId\) \{[\s\S]*?\n\}/),
    grab(/function newPayment\(invoiceId = '', presetMethod = '', presetAmount = 0\) \{[\s\S]*?\n\}/),
  ].join('\n'));

  if (money('٣٠٠٠٠٠') !== '300.000đ') {
    throw new Error('số tiền Ả Rập hiện sai: ' + money('٣٠٠٠٠٠'));
  }
  if (invoiceDebt(state.invoices[1]) !== 0) {
    throw new Error('hóa đơn canceled vẫn còn nợ: ' + invoiceDebt(state.invoices[1]));
  }
  if (!badge('canceled').includes('Đã hủy')) {
    throw new Error('badge canceled hiện sai: ' + badge('canceled'));
  }
  if (paymentMethod('transfer_payment') !== 'transfer'
      || paymentMethod('cash-on-delivery') !== 'cash'
      || paymentMethod('payment-transfer') !== 'transfer') {
    throw new Error('phương thức dấu phân cách hiện sai');
  }
  if (invoiceOptions().includes('HD000002')) {
    throw new Error('hóa đơn canceled vẫn nằm trong options thu tiền');
  }
  // Hóa đơn đã cũ (không còn trong danh sách): không mở thu tiền
  // cho hóa đơn nợ đầu danh sách của người khác.
  newPayment(99999);
  if (modals.length) {
    throw new Error('hóa đơn đã cũ vẫn mở modal thu tiền: ' + modals);
  }
  if (!toasts.some(([message]) => String(message).includes('Làm mới'))) {
    throw new Error('hóa đơn đã cũ không báo làm mới: ' + JSON.stringify(toasts));
  }
  printReceipt(99999);
  if (opened) throw new Error('biên nhận đã cũ vẫn mở cửa sổ in');
  if (toasts.filter(([message]) => String(message).includes('Làm mới')).length < 2) {
    throw new Error('biên nhận đã cũ không báo làm mới: ' + JSON.stringify(toasts));
  }
  // Không chỉ định hóa đơn vẫn mở thu tiền như cũ; hóa đơn canceled
  // không in biên nhận.
  newPayment();
  if (modals.length !== 1) throw new Error('thu tiền không chỉ định không mở modal');
  printReceipt(2);
  if (opened) throw new Error('hóa đơn canceled vẫn in biên nhận');
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit143 money');
