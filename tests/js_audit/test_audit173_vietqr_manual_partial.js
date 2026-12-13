// Vòng 173 F1: QR không tạo lại khi nhận một phần bằng thu tay ở quầy
// khác trong lúc khung QR đang mở — poll SePay trả paid:false (không có
// tiền SePay mới) nhưng debt_vnd đã giảm 300000 -> 200000. Mã QR cũ vẫn
// mang số nợ ban đầu, khách quét lại chuyển thừa phần đã nhận. Khung QR
// phải tạo lại theo số còn nợ ngay khi thấy nợ giảm, và không gọi lại
// khi số còn nợ không đổi.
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
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/),
  grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function invoiceStatus\(value\) \{[\s\S]*?\n\}/),
  grab(/function invoiceDebt\(invoice\) \{[\s\S]*?\n\}/),
  grab(/async function toggleVietqr\(select\) \{[\s\S]*?\n\}/),
].join('\n');

// DOM giả: box giữ img, đổi innerHTML thì img.src đổi theo.
const imgEl = { src: '' };
const boxEl = {
  _html: '',
  set innerHTML(v) {
    this._html = v;
    const m = String(v).match(/<img[^>]*src="([^"]*)"/);
    if (m) imgEl.src = m[1];
  },
  get innerHTML() { return this._html; },
  querySelector(sel) { return sel === 'img' ? imgEl : null; },
};
const statusEl = { textContent: '' };
const modalEl = { classList: { add() {}, remove() {}, contains() { return false; } } };
global.document = {
  querySelector: (sel) => {
    if (sel === '#vietqrBox') return boxEl;
    if (sel === '#vietqrStatus') return statusEl;
    if (sel === '#modal') return modalEl;
    if (sel === '.modal-card') return { classList: { add() {}, remove() {} } };
    return null;
  },
};
const qrAmounts = [];
let statusCalls = 0;
async function api(path) {
  if (path.startsWith('/api/vietqr?')) {
    const amount = Number(new URL('http://x' + path).searchParams.get('amount') || 0);
    qrAmounts.push(amount);
    return { url: 'https://img.vietqr.io/QR-' + amount, code: 'HD000001' };
  }
  if (path.startsWith('/api/vietqr/status')) {
    statusCalls++;
    // 2 lượt đầu nợ chưa đổi (300000) -> không tạo lại QR.
    if (statusCalls <= 2) return { paid: false, debt_vnd: 300000 };
    // Thu tay một phần 100000 ở quầy khác: SePay không thấy tiền mới
    // (paid:false) nhưng số còn nợ đã giảm còn 200000.
    return { paid: false, debt_vnd: 200000 };
  }
  throw new Error('unexpected ' + path);
}
function toast() {}
async function loadAll() {}
function stopEnrollCamera() {}
const state = { pendingFaceMemberId: null };

const realSetInterval = global.setInterval;
global.setInterval = (fn, ms) => realSetInterval(fn, 40);
eval(pieces);

const select = { value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: '300000' } }) };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  await toggleVietqr(select);
  if (qrAmounts[0] !== 300000) throw new Error('QR đầu phải theo số nợ 300000, got ' + qrAmounts);
  if (imgEl.src !== 'https://img.vietqr.io/QR-300000') throw new Error('img QR đầu sai: ' + imgEl.src);
  await sleep(400); // đủ lượt poll: nợ chưa đổi -> thu tay một phần -> nợ giảm
  const partialFetches = qrAmounts.filter((a) => a === 200000);
  if (partialFetches.length !== 1) throw new Error('sau khi thu tay một phần phải tạo lại QR đúng 1 lần theo số còn nợ 200000, qrAmounts=' + qrAmounts);
  if (imgEl.src !== 'https://img.vietqr.io/QR-200000') throw new Error('img QR sau khi thu tay một phần vẫn là số cũ: ' + imgEl.src);
  if (!String(statusEl.textContent).includes('200.000')) throw new Error('dòng trạng thái phải hiện số còn nợ 200.000, got ' + JSON.stringify(statusEl.textContent));
  closeModal();
  console.log('173 OK: QR tạo lại theo số còn nợ sau khi thu tay một phần ở quầy khác, không gọi thừa');
  process.exit(0);
})().catch((e) => { console.error('173 FAIL:', e.message); process.exit(1); });
