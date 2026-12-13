// Vòng 92: số tiền âm/lẻ gõ vào ô thu tiền không được biến thành QR
// số dương khác (bỏ dấu trừ/dấu phẩy thập phân rồi quét).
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
const qrUrls = [];
async function api(path) {
  if (path.startsWith('/api/vietqr?')) { qrUrls.push(path); return { url: 'https://img.vietqr.io/x.png', code: 'HD000001' }; }
  return { paid: false };
}
function toast() {}
async function loadAll() {}
function closeModal() {}
eval(pieces);
function selectWith(amount) {
  return { value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: amount } }) };
}
(async () => {
  await toggleVietqr(selectWith('-5000'));
  if (qrUrls.length) throw new Error('số tiền âm vẫn tạo QR: ' + qrUrls.join(','));
  await toggleVietqr(selectWith('300,5'));
  if (qrUrls.length) throw new Error('số tiền lẻ vẫn tạo QR: ' + qrUrls.join(','));
  await toggleVietqr(selectWith('300.000'));
  if (!qrUrls.some((u) => u.includes('amount=300000'))) {
    throw new Error('số tiền nhóm nghìn không tạo QR đúng: ' + qrUrls.join(','));
  }
  console.log('audit92 OK: số tiền âm/lẻ không tạo QR, nhóm nghìn vẫn đúng');
  process.exit(0);
})().catch((e) => { console.error('audit92 FAIL:', e.message); process.exit(1); });
