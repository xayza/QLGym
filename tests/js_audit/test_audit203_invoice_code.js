// Vòng 203: mã hóa đơn JS chuẩn hóa như server (thường/nhóm gạch/
// chữ số Ả Rập/mã 7+ số đầu khác 0), mã sai dạng rơi về HD theo id.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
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
  grab(/function invoiceOptions\(selected = ''\) \{[^\n]+\}/),
].join('\n'));

check('J1 invoiceCodeText thuong/nhom gach ve HD chuan', () => {
  assert(invoiceCodeText('hd 000 001', 9) === 'HD000001', invoiceCodeText('hd 000 001', 9));
  assert(invoiceCodeText('HD-000-002', 9) === 'HD000002');
});

check('J2 invoiceCodeText chu so A Rap/Devanagari', () => {
  assert(invoiceCodeText('HD٠٠٠٧٨١', 5) === 'HD000781', invoiceCodeText('HD٠٠٠٧٨١', 5));
  assert(invoiceCodeText('HD०००७८१', 5) === 'HD000781');
});

check('J3 invoiceCodeText ma 7 so dau khac 0, 7 so so 0 dan dau roi ve id', () => {
  assert(invoiceCodeText('HD1000000', 5) === 'HD1000000');
  assert(invoiceCodeText('hd-1-000-000', 5) === 'HD1000000');
  assert(invoiceCodeText('HD0000012', 1) === 'HD000001');
  assert(invoiceCodeText('', 1000000) === 'HD1000000');
});

check('J4 bien nhan in ma chuan tu ma bien the', () => {
  state.invoices = [{
    id: 5, code: 'hd ٠٠٠ ٧٨٢', member_name: 'Test', member_code: 'HV0001',
    plan_name: '1 thang', status: 'partial',
    total_vnd: 300000, discount_vnd: 0, credit_vnd: 0,
    cancel_wipe_vnd: 0, paid_vnd: 100000, debt_vnd: 200000,
    last_paid_at: '',
  }];
  openedHtml = null;
  printReceipt(5);
  assert(openedHtml && openedHtml.includes('HD000782'),
    'bien nhan khong co ma chuan: ' + String(openedHtml).slice(0, 200));
});

check('J5 invoiceOptions hien ma chuan', () => {
  state.invoices = [{
    id: 1000000, code: 'hd1000000', member_name: 'Test',
    status: 'unpaid', total_vnd: 300000, discount_vnd: 0,
    paid_vnd: 0, debt_vnd: 300000,
  }];
  const html = invoiceOptions(1000000);
  assert(html.includes('HD1000000'), html);
});

console.log(`\n${failures.length} FAIL`);
failures.forEach((f) => console.log(' - ' + f));
process.exit(failures.length ? 1 : 0);
