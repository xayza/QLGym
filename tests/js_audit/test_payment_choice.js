// Thanh toán luôn/Ghi nợ trong form thêm hội viên/đăng ký/gia hạn:
// tự điền đủ số phải trả sau khuyến mại, tiền mặt Lưu là hết nợ,
// chuyển khoản mở QR, ghi nợ không thu.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
const nonnegativeInt = (v) => Math.max(Math.trunc(Number(v)) || 0, 0);
let payments = [];
let scheduled = [];
const state = { invoices: [{ id: 7, subscription_id: 3, total_vnd: 360000, discount_vnd: 0, paid_vnd: 0, status: 'unpaid' }] };
async function api(path, opts) {
  if (path === '/api/payments') { payments.push(JSON.parse(opts.body)); return { ok: true }; }
  if (path === '/api/invoices') return state.invoices;
  throw new Error('unexpected ' + path);
}
async function loadAll() {}
function scheduleAfterModal(fn) { scheduled.push(fn); }
function newPayment(id, method) { scheduled.push(['newPayment', id, method]); }
function asObjectList(v) { return Array.isArray(v) ? v : []; }
function invoiceStatus(s) { return s; }
const legacyNumber = (v) => Number(v) || 0;
eval(['cleanLegacyText', 'moneyDigits', 'legacyId', 'invoiceDebt',
  'paymentChoiceFields', 'togglePaymentChoice', 'autofillPayAmount',
  'settleInvoicePayment']
  .map((n) => { const m = src.match(new RegExp('(async )?function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));

let failed = 0;
function check(name, got, want) {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

(async () => {
  const fields = paymentChoiceFields('paid_amount');
  check('has pay now', fields.includes('Thanh toán luôn'), true);
  check('has debt', fields.includes('Ghi nợ'), true);
  check('has qr method', fields.includes('Chuyển khoản QR'), true);

  // Tự điền đủ sau khuyến mại (400.000 - 10% = 360.000), sửa tay giữ nguyên.
  const input = { value: '', dataset: {} };
  const form = { elements: { paid_amount: input } };
  autofillPayAmount(form, 'paid_amount', 360000);
  check('autofill promo total', input.value, '360.000');
  input.value = '100.000';
  autofillPayAmount(form, 'paid_amount', 360000);
  check('manual partial kept', input.value, '100.000');

  // Tiền mặt thanh toán luôn: ghi thu đủ, hết nợ.
  payments = []; scheduled = [];
  let result = await settleInvoicePayment(3,
    { payment_mode: 'pay_now', payment_method: 'cash', paid_amount: '360.000' });
  check('cash settled', result, 'paid');
  check('cash payment', payments, [{ invoice_id: 7, amount_vnd: 360000, method: 'cash' }]);

  // Ghi nợ: không thu đồng nào.
  payments = []; scheduled = [];
  result = await settleInvoicePayment(3,
    { payment_mode: 'debt', payment_method: 'cash', paid_amount: '360.000' });
  check('debt settled', result, 'debt');
  check('debt no payment', payments, []);

  // Chuyển khoản: mở QR đúng hóa đơn, chưa ghi thu tay.
  payments = []; scheduled = [];
  result = await settleInvoicePayment(3,
    { payment_mode: 'pay_now', payment_method: 'transfer', paid_amount: '360.000' });
  check('qr settled', result, 'qr');
  check('qr no manual payment', payments, []);
  scheduled[0]();
  check('qr opens transfer', scheduled[1], ['newPayment', 7, 'transfer']);

  // Form wiring: thêm hội viên/đăng ký/gia hạn đều có lựa chọn.
  check('member form choice', src.includes("paymentChoiceFields('paid_amount')"), true);
  check('renew preview autofill', src.includes('function updateRenewPreview'), true);
  check('subscription settle', (src.match(/settleInvoicePayment\(created\.id/g) || []).length >= 2, true);

  if (failed) process.exit(1);
  console.log('payment choice OK');
})();
