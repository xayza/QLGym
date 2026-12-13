// B3: "Thu tiền ngay" vượt công nợ (do khuyến mại giảm giá) thì chỉ thu đúng phần còn nợ.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
const fnSrc = src.match(/async function createMemberWithPlan\(data\) \{[\s\S]*?\n\}/)[0];
const settleSrc = src.match(/async function settleInvoicePayment\(subscriptionId, data, amountName = 'paid_amount'\) \{[\s\S]*?\n\}/)[0];
function scheduleAfterModal() {}
function toast() {}
eval(settleSrc);
eval(fnSrc);

// Stub: tạo hội viên + gói 1.500.000đ, khuyến mại giảm 20% -> công nợ 1.200.000đ.
const state = { invoices: [] };
const calls = [];
async function api(path, options = {}) {
  const body = options.body ? JSON.parse(options.body) : {};
  if (path === '/api/members') return { id: 1 };
  if (path === '/api/subscriptions') return { id: 10, member_id: 1 };
  if (path === '/api/payments') {
    calls.push(body);
    if (body.amount_vnd > 1200000) throw new Error('Số tiền thanh toán phải lớn hơn 0 và không vượt quá công nợ');
    return { id: 5 };
  }
  throw new Error('unexpected ' + path);
}
async function loadAll() { state.invoices = [{ id: 7, subscription_id: 10, debt_vnd: 1200000 }]; }
function newPayment() { throw new Error('không được mở khung thu tiền khi đã thu đủ'); }

(async () => {
  const member = await createMemberWithPlan({ full_name: 'Test', phone: '0900000001', plan_id: '3', paid_amount: '1.500.000' });
  if (member.id !== 1) throw new Error('không tạo được hội viên');
  if (calls.length !== 1 || calls[0].amount_vnd !== 1200000) throw new Error('số tiền thu sai: ' + JSON.stringify(calls));
  console.log('B3 OK: thu đúng 1200000đ thay vì 1500000đ, không lỗi');
})().catch((e) => { console.error('B3 FAIL:', e.message); process.exit(1); });
