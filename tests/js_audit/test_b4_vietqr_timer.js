// B4: đóng khung Thu tiền thì dừng hỏi SePay; mở QR mới thì timer cũ bị thay, không chạy chồng.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const pieces = [
  grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
  'let vietqrTimer = null;',
  'let vietqrSeq = 0; let vietqrRefreshTimer = null;',
  'let modalSeq = 0;',
  grab(/function closeModal\(\) \{[\s\S]*?\n\}/),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function invoiceStatus\(value\) \{[\s\S]*?\n\}/),
  grab(/function invoiceDebt\(invoice\) \{[\s\S]*?\n\}/),
  grab(/async function toggleVietqr\(select\) \{[\s\S]*?\n\}/),
].join('\n');

// DOM giả tối thiểu.
const boxEl = { innerHTML: '', dataset: {} };
const modalEl = { classList: { add() {}, remove() {} } };
global.document = { querySelector: (sel) => (sel === '#vietqrBox' ? boxEl : sel === '#modal' ? modalEl : { classList: { add() {}, remove() {} }, textContent: '' }) };
let statusCalls = 0;
async function api(path) {
  if (path.startsWith('/api/vietqr?')) return { url: 'https://img.vietqr.io/image/MB-123-compact.png', code: 'HD000001' };
  if (path.startsWith('/api/vietqr/status')) { statusCalls++; return { paid: false }; }
  throw new Error('unexpected ' + path);
}
function toast() {}
async function loadAll() {}
function stopEnrollCamera() {}
const state = { pendingFaceMemberId: null };

// Rút ngắn 5000ms -> 40ms để test nhanh.
const realSetInterval = global.setInterval;
global.setInterval = (fn, ms) => realSetInterval(fn, 40);
eval(pieces);

const select = { value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: '300000' } }) };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  await toggleVietqr(select);
  await sleep(150);
  const afterOpen = statusCalls;
  if (afterOpen < 2) throw new Error('timer không chạy khi mở QR (calls=' + afterOpen + ')');
  closeModal(); // đóng khung khi chưa có tiền về
  await sleep(200);
  if (statusCalls !== afterOpen) throw new Error(`đóng modal rồi mà vẫn hỏi SePay: ${afterOpen} -> ${statusCalls}`);
  // Mở QR lần nữa: chỉ một timer chạy.
  await toggleVietqr(select);
  statusCalls = 0;
  await sleep(150);
  if (statusCalls < 2 || statusCalls > 4) throw new Error('timer chạy chồng hoặc không chạy sau khi mở lại: ' + statusCalls);
  closeModal();
  console.log('B4 OK: đóng modal dừng hỏi SePay; mở lại không chạy chồng timer');
  process.exit(0);
})().catch((e) => { console.error('B4 FAIL:', e.message); process.exit(1); });
