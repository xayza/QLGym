// Vòng 122: form VietQR tài khoản nhóm số hiện đúng số để lưu lại được,
// số tiền 300.000,00 tạo QR đúng số, trạng thái poll số tiền biến thể
// hiện số canonical thay vì nguyên văn toàn giác/nhóm nghìn.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}

check('form VietQR tài khoản nhóm số', () => {
  const els = {
    '#vietqrBank': { value: '', dataset: {} },
    '#vietqrAccount': { value: '', dataset: {} },
    '#vietqrName': { value: '', dataset: {} },
    '#vietqrSepay': { value: '', dataset: {} },
    '#vietqrConfigBadge': { textContent: '', className: '' },
  };
  global.$ = (sel) => els[sel] || null;
  const pieces = [
    grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/function legacyId\(value\) \{[^\n]+\}/),
    grab(/function invoiceStatus\(value\) \{[\s\S]*?\n\}/),
    grab(/function invoiceDebt\(invoice\) \{[\s\S]*?\n\}/),
    grab(/function vietqrAccountText\(value\) \{[\s\S]*?\n\}/),
    grab(/function fillVietqrForm\(\) \{[\s\S]*?\n\}/),
  ].join('\n');
  const state = { vietqrSettings: { bank: 'MB', account: '1234 5678', account_name: 'A', configured: true, version: 2 }, vietqr: null };
  eval(pieces);
  fillVietqrForm();
  if (els['#vietqrAccount'].value !== '12345678') throw new Error('tài khoản hiện ' + els['#vietqrAccount'].value);
  if (!els['#vietqrConfigBadge'].textContent.includes('12345678')) throw new Error('badge ' + els['#vietqrConfigBadge'].textContent);
});

const boxEl = { innerHTML: '', dataset: {} };
const statusEl = { textContent: '' };
global.document = { querySelector: (sel) => (sel === '#vietqrBox' ? boxEl : sel === '#vietqrStatus' ? statusEl : { textContent: '' }) };
const qrUrls = [];
async function api(path) {
  if (path.startsWith('/api/vietqr?')) { qrUrls.push(path); return { url: 'https://img.vietqr.io/x.png', code: 'HD000001' }; }
  return { paid: true, fully_paid: true, cancelled: false, amount: '３００.０００', debt_vnd: 0 };
}
function toast() {}
async function loadAll() {}
function closeModal() {}
const pieces = [
  grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
  'let vietqrTimer = null;',
  'let vietqrSeq = 0; let vietqrRefreshTimer = null;',
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function invoiceStatus\(value\) \{[\s\S]*?\n\}/),
  grab(/function invoiceDebt\(invoice\) \{[\s\S]*?\n\}/),
  grab(/async function toggleVietqr\(select\) \{[\s\S]*?\n\}/),
].join('\n');
const state = { invoices: [] };
eval(pieces);
function selectWith(amount) {
  return { value: 'transfer', closest: () => ({ invoice_id: { value: '1' }, amount_vnd: { value: amount } }) };
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
(async () => {
  await toggleVietqr(selectWith('300.000,00'));
  if (!qrUrls.some((u) => u.includes('amount=300000'))) {
    throw new Error('số tiền 300.000,00 không tạo QR đúng: ' + qrUrls.join(','));
  }
  await sleep(5600);
  if (!statusEl.textContent.includes('300.000đ')) {
    throw new Error('số tiền poll biến thể hiện sai: ' + statusEl.textContent);
  }
  if (failures.length) throw new Error(failures.join('\n'));
  console.log('audit122 JS OK');
  process.exit(0);
})().catch((e) => { console.error('audit122 JS FAIL:', e.message); process.exit(1); });
