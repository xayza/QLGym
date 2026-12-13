// Vòng 152 FB4: QR nhận một phần thì mã QR cũ vẫn mang số nợ ban đầu —
// khách quét lại chuyển thừa phần đã nhận (phần thừa chỉ còn nhật ký
// hoàn tiền). Khung QR phải tạo lại theo số còn nợ ngay khi thấy trả
// một phần, và không gọi lại khi số còn nợ không đổi.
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
    // 2 lượt đầu chưa có tiền, rồi trả một phần còn nợ 200000 (2 lượt),
    // rồi trả đủ để đóng modal.
    if (statusCalls <= 2) return { paid: false };
    if (statusCalls <= 4) return { paid: true, fully_paid: false, debt_vnd: 200000, amount: 100000 };
    return { paid: true, fully_paid: true, debt_vnd: 0, amount: 300000 };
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
  await sleep(400); // đủ lượt poll: chưa tiền -> trả một phần (2 lượt) -> trả đủ
  const partialFetches = qrAmounts.filter((a) => a === 200000);
  if (partialFetches.length !== 1) throw new Error('sau khi trả một phần phải tạo lại QR đúng 1 lần theo số còn nợ 200000, qrAmounts=' + qrAmounts);
  if (imgEl.src !== 'https://img.vietqr.io/QR-200000') throw new Error('img QR sau khi trả một phần vẫn là số cũ: ' + imgEl.src);
  closeModal();
  console.log('152 OK: QR tạo lại theo số còn nợ sau khi trả một phần, không gọi thừa');
  process.exit(0);
})().catch((e) => { console.error('152 FAIL:', e.message); process.exit(1); });
