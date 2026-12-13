// Vòng 30: QR nhận một phần chưa được báo "thanh toán thành công"/đóng khung;
// hóa đơn bị hủy thì dừng hỏi và báo rõ thay vì chờ mãi.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const pieces = [
  grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
  'let vietqrTimer = null;',
  'let vietqrSeq = 0; let vietqrRefreshTimer = null;',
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
const state = { invoices: [] };

const boxEl = { innerHTML: '', dataset: {} };
const statusEl = { textContent: '' };
global.document = { querySelector: (sel) => (sel === '#vietqrBox' ? boxEl : sel === '#vietqrStatus' ? statusEl : { textContent: '' }) };
let statusQueue = [];
let closed = 0;
let toasts = [];
async function api(path) {
  if (path.startsWith('/api/vietqr?')) return { url: 'https://img.vietqr.io/image/MB-123-compact.png', code: 'HD000001' };
  if (path.startsWith('/api/vietqr/status')) return statusQueue.length ? statusQueue.shift() : { paid: false };
  throw new Error('unexpected ' + path);
}
function toast(msg) { toasts.push(msg); }
async function loadAll() {}
function closeModal() { closed++; }
const realSetInterval = global.setInterval;
global.setInterval = (fn, ms) => realSetInterval(fn, 30);
eval(pieces);
const select = { value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: '300000' } }) };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  statusQueue = [{ paid: true, amount: 100000, fully_paid: false, debt_vnd: 200000 }];
  await toggleVietqr(select);
  await sleep(120);
  if (closed) throw new Error('nhận một phần đã đóng khung thu tiền');
  if (!statusEl.textContent.includes('200.000')) throw new Error('không hiện phần còn nợ: ' + statusEl.textContent);
  if (toasts.some((t) => t.includes('đã thanh toán') && !t.includes('một phần'))) {
    throw new Error('báo đã thanh toán khi còn nợ: ' + toasts.join('|'));
  }
  // Trả đủ thì mới đóng.
  statusQueue = [{ paid: true, amount: 200000, fully_paid: true, debt_vnd: 0 }];
  await sleep(120);
  if (!closed) throw new Error('trả đủ mà không đóng khung');
  // Hóa đơn hủy: dừng hỏi, báo rõ.
  closed = 0; toasts = []; statusEl.textContent = '';
  statusQueue = [{ paid: false, cancelled: true }];
  await toggleVietqr(select);
  await sleep(120);
  // Vòng 194: hóa đơn hủy thì khung QR bị dỡ hẳn (không còn ảnh cho
  // khách quét), thông báo hủy hiện trong chính khung QR thay vì ô
  // trạng thái cũ đã bị dỡ cùng khung.
  if (!boxEl.innerHTML.includes('hủy')) throw new Error('hóa đơn hủy không báo rõ: ' + boxEl.innerHTML);
  if (boxEl.innerHTML.includes('<img')) throw new Error('hóa đơn hủy mà khung QR vẫn còn ảnh cho khách quét');
  console.log('audit30 OK: QR một phần giữ khung + hiện còn nợ, trả đủ mới đóng, hủy báo rõ');
  process.exit(0);
})().catch((e) => { console.error('audit30 FAIL:', e.message); process.exit(1); });
