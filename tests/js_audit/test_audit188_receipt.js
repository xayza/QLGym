// Vòng 188: biên nhận JS — tách giảm giá (promo/credit/wipe), chặn in
// hóa đơn hủy, ẩn ngày thanh toán tương lai; invoiceDebt fallback khi
// thiếu debt_vnd và dùng debt_vnd chuỗi.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); console.log('PASS ' + name); }
  catch (e) { failures.push(name + ': ' + e.message); console.log('FAIL ' + name + ' :: ' + e.message); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('khong tim thay: ' + re); return m[0]; }
function assert(cond, msg) { if (!cond) throw new Error(msg || 'sai'); }

const toastCalls = [];
global.toast = (msg) => { toastCalls.push(String(msg)); };
let openedHtml = null;
global.window = {
  open: () => ({
    document: {
      write(s) { openedHtml = s; },
      close() {},
    },
  }),
};
const state = { invoices: [] };

eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/),
  grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const money = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
  grab(/function invoiceCodeText\(value, invoiceId\) \{[\s\S]*?\n\}/),
  grab(/function invoiceDebt\(invoice\) \{[\s\S]*?\n\}/),
  grab(/function legacyDateTimeText\(value\) \{[\s\S]*?\n\}/),
  grab(/function localDateText\(d\) \{[\s\S]*?\n\}/),
  grab(/function printReceipt\(invoiceId\) \{[\s\S]*?\n\}/),
].join('\n'));

function isoToday(offsetDays) {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

check('J1 invoiceDebt fallback khi thieu debt_vnd: 300k-50k-100k=150k', () => {
  const inv = { status: 'partial', total_vnd: 300000, discount_vnd: 50000, paid_vnd: 100000 };
  assert(invoiceDebt(inv) === 150000, 'debt=' + invoiceDebt(inv));
});

check('J2 invoiceDebt dung debt_vnd chuoi "200000"', () => {
  const inv = { status: 'partial', total_vnd: 300000, discount_vnd: 0, paid_vnd: 100000, debt_vnd: '200000' };
  assert(invoiceDebt(inv) === 200000, 'debt=' + invoiceDebt(inv));
});

check('J3 invoiceDebt hoa don huy ve 0', () => {
  const inv = { status: 'cancelled', total_vnd: 300000, discount_vnd: 0, paid_vnd: 100000, debt_vnd: 200000 };
  assert(invoiceDebt(inv) === 0, 'debt=' + invoiceDebt(inv));
});

check('J4 bien nhan tach giam gia: discount 100k = promo 40k + credit 50k + wipe 10k', () => {
  state.invoices = [{
    id: 1, code: 'HD000001', member_name: 'Test', member_code: 'HV0001',
    plan_name: '1 thang', status: 'partial',
    total_vnd: 300000, discount_vnd: 100000, credit_vnd: 50000,
    cancel_wipe_vnd: 10000, paid_vnd: 100000, debt_vnd: 100000,
    last_paid_at: isoToday(-1) + ' 10:00:00',
  }];
  toastCalls.length = 0; openedHtml = null;
  printReceipt(1);
  assert(openedHtml, 'khong mo cua so in');
  assert(openedHtml.includes('HD000001'), 'thieu ma HD');
  assert(openedHtml.includes('Trừ giá trị gói cũ'), 'thieu dong credit');
  assert(openedHtml.includes('Giảm nợ khi hủy gói'), 'thieu dong wipe');
  // Giam gia hien 40.000d (promo), khong phai 100.000d
  assert(/Giảm giá<\/span><span>40\.000/.test(openedHtml), 'dong giam gia sai: ' + openedHtml.slice(openedHtml.indexOf('Giảm giá'), openedHtml.indexOf('Giảm giá') + 80));
  assert(openedHtml.includes('Ngày thanh toán'), 'thieu ngay thanh toan');
  assert(openedHtml.includes(isoToday(-1)), 'ngay thanh toan sai ngay');
});

check('J5 bien nhan hoa don huy bi chan (toast, khong mo cua so)', () => {
  state.invoices = [{
    id: 2, code: 'HD000002', member_name: 'Test', member_code: 'HV0002',
    plan_name: '1 thang', status: 'cancelled',
    total_vnd: 300000, discount_vnd: 0, credit_vnd: 0,
    cancel_wipe_vnd: 0, paid_vnd: 300000, debt_vnd: 0,
    last_paid_at: isoToday(-1) + ' 10:00:00',
  }];
  toastCalls.length = 0; openedHtml = null;
  printReceipt(2);
  assert(openedHtml === null, 'hoa don huy van mo cua so in');
  assert(toastCalls.some((m) => m.includes('đã hủy')), 'toast: ' + toastCalls.join('|'));
});

check('J6 bien nhan an ngay thanh toan tuong lai', () => {
  state.invoices = [{
    id: 3, code: 'HD000003', member_name: 'Test', member_code: 'HV0003',
    plan_name: '1 thang', status: 'partial',
    total_vnd: 300000, discount_vnd: 0, credit_vnd: 0,
    cancel_wipe_vnd: 0, paid_vnd: 100000, debt_vnd: 200000,
    last_paid_at: isoToday(1) + ' 10:00:00',
  }];
  toastCalls.length = 0; openedHtml = null;
  printReceipt(3);
  assert(openedHtml, 'khong mo cua so in');
  assert(!openedHtml.includes('Ngày thanh toán'), 'hien ngay tuong lai');
});

console.log(`\n${failures.length} FAIL`);
failures.forEach((f) => console.log(' - ' + f));
process.exit(failures.length ? 1 : 0);
