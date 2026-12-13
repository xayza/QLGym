// Vòng 84: tồn/số lượng/giá đời cũ dạng chữ chứa HTML không được chèn
// nguyên văn vào bảng POS, form sửa và dropdown bán hàng.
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
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const evil = '"><svg onload=alert(1)>';
const state = {
  products: [
    { id: 1, name: 'Nuoc', price_vnd: evil, stock: evil, is_active: 1, version: 0 },
    { id: 2, name: 'Khan', price_vnd: 20000, stock: 3, is_active: 1, version: 0 },
  ],
  sales: [
    { id: 9, created_at: '2026-12-09 01:00:00', product_name: 'HangCu', quantity: evil, member_id: null, member_name: '', total_vnd: 7777, method: 'cash' },
  ],
  user: { role: 'admin' },
};
let modalHtml = '';
function esc(s) { return String(s ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c])); }
function money(v) { const n = Number(v || 0); return `${Number.isFinite(n) ? n : 0}đ`; }
function fmtUtcToLocal(s) { return String(s || ''); }
function memberOptions() { return ''; }
function memberCell() { return ''; }
function memberCellButton() { return ''; }
function openModal(title, html) { modalHtml = html; }
function toast() {}
let posTables = {};
function table(el, headers, rows) { posTables[el] = rows.join(''); }
function $(sel) { return sel; }
eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function productIsActive\(p\) \{[\s\S]*?\n\}/),
  grab(/function saleMethodLabel\(method\) \{[\s\S]*?\n\}/),
  grab(/function renderPos\(\) \{[\s\S]*?\n\}/),
  grab(/function productForm\(product = \{\}\) \{[\s\S]*?\n\}/),
  grab(/function newSale\(productId = ''\) \{[\s\S]*?\n\}/),
].join('\n'));

check('bảng POS không chèn tồn/số lượng cũ nguyên văn', () => {
  posTables = {};
  renderPos();
  const html = (posTables['#productsTable'] || '') + (posTables['#salesTable'] || '');
  if (html.includes('<svg')) throw new Error('XSS tồn/số lượng: ' + html);
});

check('form sửa sản phẩm không chèn giá/tồn cũ nguyên văn', () => {
  const html = productForm(state.products[0]);
  if (html.includes('<svg')) throw new Error('XSS form sản phẩm: ' + html);
});

check('dropdown bán hàng không chèn tồn cũ nguyên văn', () => {
  modalHtml = '';
  newSale(2);
  if (modalHtml.includes('<svg')) throw new Error('XSS dropdown bán: ' + modalHtml);
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit84 pos legacy');
