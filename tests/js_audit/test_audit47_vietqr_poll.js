// Vòng 47: hỏi SePay chậm hơn chu kỳ 5s không được chồng nhiều lượt hỏi;
// gõ sửa số tiền phải làm mới QR ngay (oninput), không chờ rời ô.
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
  grab(/async function toggleVietqr\(select\) \{[\s\S]*?\n\}/),
].join('\n');

const boxEl = { innerHTML: '', dataset: {} };
const statusEl = { textContent: '' };
global.document = { querySelector: (sel) => (sel === '#vietqrBox' ? boxEl : sel === '#vietqrStatus' ? statusEl : { textContent: '' }) };
let inFlight = 0;
let maxInFlight = 0;
async function api(path) {
  if (path.startsWith('/api/vietqr?')) return { url: 'https://img.vietqr.io/image/MB-123-compact.png', code: 'HD000001' };
  if (path.startsWith('/api/vietqr/status')) {
    inFlight++; maxInFlight = Math.max(maxInFlight, inFlight);
    await new Promise((r) => setTimeout(r, 90));
    inFlight--;
    return { paid: false };
  }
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
  await sleep(250);
  if (maxInFlight > 1) throw new Error('hỏi SePay chồng ' + maxInFlight + ' lượt cùng lúc');
  const fn = grab(/function newPayment\(invoiceId = '', presetMethod = '', presetAmount = 0\) \{[\s\S]*?\n\}/);
  if (!/name="amount_vnd"[^>]*oninput="refreshVietqr\(\)"/.test(fn)) {
    throw new Error('ô số tiền không refresh QR khi đang gõ (oninput)');
  }
  console.log('audit47 OK: poll SePay không chồng lượt, sửa số tiền refresh QR ngay');
  process.exit(0);
})().catch((e) => { console.error('audit47 FAIL:', e.message); process.exit(1); });
