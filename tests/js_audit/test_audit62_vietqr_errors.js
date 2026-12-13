// Vòng 62: hỏi SePay lỗi (chưa cấu hình mã/sai mã) phải hiện rõ trên
// khung QR thay vì "Đang chờ tiền về" mãi; QR không tạo được không
// được khẳng định chắc chắn là chưa nhập tài khoản (hóa đơn có thể đã
// hủy/đã trả đủ).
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
let qrUrl = 'https://img.vietqr.io/image/MB-123-compact.png';
async function api(path) {
  if (path.startsWith('/api/vietqr?')) return { url: qrUrl, code: 'HD000001' };
  if (path.startsWith('/api/vietqr/status')) throw new Error('Chưa cấu hình mã SePay, vào trang Thanh toán để nhập');
  throw new Error('unexpected ' + path);
}
function toast() {}
async function loadAll() {}
function closeModal() {}
const realSetInterval = global.setInterval;
global.setInterval = (fn, ms) => realSetInterval(fn, 20);
eval(pieces);
const select = { value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: '300000' } }) };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  await toggleVietqr(select);
  await sleep(120);
  if (!/Chưa cấu hình mã SePay/.test(statusEl.textContent)) {
    throw new Error('lỗi hỏi SePay bị nuốt, khung QR vẫn báo đang chờ: ' + JSON.stringify(statusEl.textContent));
  }
  qrUrl = null;
  await toggleVietqr(select);
  if (/Chưa nhập tài khoản VietQR/.test(boxEl.innerHTML)) {
    throw new Error('QR trống bị khẳng định là chưa nhập tài khoản: ' + boxEl.innerHTML);
  }
  console.log('audit62 OK: lỗi SePay hiện rõ trên khung QR, QR trống không báo sai nguyên nhân');
  process.exit(0);
})().catch((e) => { console.error('audit62 FAIL:', e.message); process.exit(1); });
