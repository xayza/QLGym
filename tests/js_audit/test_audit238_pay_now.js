// Vòng 238 — thanh toán luôn/ghi nợ: QR chuyển khoản một phần
// phải đúng số đã nhập (không mở QR đủ nợ), ô tiền trống/0 không
// tự thu đủ tiền mặt, thu vượt nợ báo tiền thừa.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}
function asyncFn(name) {
  const i = src.indexOf(`async function ${name}`);
  let depth = 0;
  const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k += 1) {
    if (src[k] === '{') depth += 1;
    if (src[k] === '}') { depth -= 1; if (!depth) return src.slice(i, k + 1); }
  }
  throw new Error(name);
}
check('newPayment preset amount',
  /function newPayment\(invoiceId = '', presetMethod = '', presetAmount/.test(src), true);

(async () => {
  const payments = [];
  const scheduled = [];
  global.state = { invoices: [{ id: 9, subscription_id: 5, total_vnd: 400000, paid_vnd: 0 }] };
  global.legacyId = (v) => Number(v) || 0;
  global.invoiceDebt = (i) => i.total_vnd - i.paid_vnd;
  global.moneyDigits = (v) => String(v ?? '').replace(/\D/g, '');
  global.loadAll = async () => {};
  global.api = async (url, opts) => { payments.push([url, JSON.parse(opts.body)]); return {}; };
  global.scheduleAfterModal = (fn) => scheduled.push(fn);
  global.newPayment = (...args) => scheduled.push(['newPayment', ...args]);
  global.toast = (msg) => scheduled.push(['toast', msg]);
  global.money = (v) => `${Number(v).toLocaleString('vi-VN')}đ`;
  eval(asyncFn('settleInvoicePayment'));

  // Chuyển khoản một phần 100k: QR đúng 100k.
  scheduled.length = 0;
  let result = await settleInvoicePayment(5, {
    payment_mode: 'pay_now', payment_method: 'transfer', paid_amount: '100.000' });
  check('transfer partial result', result, 'qr');
  scheduled.filter((x) => typeof x === 'function').forEach((f) => f());
  check('qr amount preset', JSON.stringify(scheduled.at(-1)),
    JSON.stringify(['newPayment', 9, 'transfer', 100000]));

  // Tiền mặt ô trống: không tự thu đủ.
  payments.length = 0;
  result = await settleInvoicePayment(5, {
    payment_mode: 'pay_now', payment_method: 'cash', paid_amount: '' });
  check('cash empty no collect', payments.length, 0);
  check('cash empty unpaid', result, 'unpaid');

  // Tiền mặt 0: không thu.
  result = await settleInvoicePayment(5, {
    payment_mode: 'pay_now', payment_method: 'cash', paid_amount: '0' });
  check('cash zero no collect', payments.length, 0);

  // Thu vượt nợ: chỉ ghi đủ nợ + báo thừa.
  payments.length = 0; scheduled.length = 0;
  result = await settleInvoicePayment(5, {
    payment_mode: 'pay_now', payment_method: 'cash', paid_amount: '500.000' });
  check('overpay capped', payments[0][1].amount_vnd, 400000);
  scheduled.filter((x) => typeof x === 'function').forEach((f) => f());
  check('overpay toast', scheduled.some((x) => Array.isArray(x)
    && x[0] === 'toast' && /thừa/.test(x[1])), true);

  // Ghi nợ: không thu.
  payments.length = 0;
  result = await settleInvoicePayment(5, { payment_mode: 'debt' });
  check('debt no collect', payments.length, 0);
  check('debt result', result, 'debt');

  if (failed) { console.log(`${failed} FAIL`); process.exit(1); }
  console.log('OK audit238 pay now');
})();
