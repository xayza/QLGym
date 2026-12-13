// Vòng 107: trạng thái poll SePay đời cũ dạng chữ 'false' không được
// coi là đã nhận tiền/đã hủy rồi đóng khung QR; số tiền gõ toàn giác
// vẫn tạo QR đúng số.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const pieces = [
  grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
  'let vietqrTimer = null;',
  'let vietqrSeq = 0; let vietqrRefreshTimer = null;',
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/async function toggleVietqr\(select\) \{[\s\S]*?\n\}/),
].join('\n');
const boxEl = { innerHTML: '', dataset: {} };
const statusEl = { textContent: '' };
global.document = { querySelector: (sel) => (sel === '#vietqrBox' ? boxEl : sel === '#vietqrStatus' ? statusEl : { textContent: '' }) };
const qrUrls = [];
let closed = 0;
const toasts = [];
let pollStatus = { paid: 'false', fully_paid: 'false', cancelled: 'false', amount: 0, debt_vnd: 300000 };
async function api(path) {
  if (path.startsWith('/api/vietqr?')) { qrUrls.push(path); return { url: 'https://img.vietqr.io/x.png', code: 'HD000001' }; }
  return pollStatus;
}
function toast(message) { toasts.push(message); }
async function loadAll() {}
function closeModal() { closed++; }
eval(pieces);
function selectWith(amount) {
  return { value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: amount } }) };
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
(async () => {
  await toggleVietqr(selectWith('３０００００'));
  if (!qrUrls.some((u) => u.includes('amount=300000'))) {
    throw new Error('số tiền toàn giác không tạo QR đúng: ' + qrUrls.join(','));
  }
  // Chờ một lượt poll (5 giây) với trạng thái 'false' dạng chữ.
  await sleep(5600);
  if (closed) throw new Error("paid/fully_paid 'false' vẫn đóng khung QR như đã nhận tiền");
  if (toasts.length) throw new Error("trạng thái 'false' vẫn toast: " + toasts.join(' | '));
  if (/Đã nhận|đã hủy/.test(statusEl.textContent)) {
    throw new Error("trạng thái 'false' vẫn báo đã nhận/hủy: " + statusEl.textContent);
  }
  console.log('audit107 OK: trạng thái SePay dạng chữ false không đóng QR, tiền toàn giác tạo đúng QR');
  process.exit(0);
})().catch((e) => { console.error('audit107 FAIL:', e.message); process.exit(1); });
