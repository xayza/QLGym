// Vòng 99: POS phía giao diện — is_active đời cũ 'false'/'yes'/2 hiện
// đúng ngưng bán/đang bán ở bảng, form sửa và dropdown bán; phương
// thức bán toàn giác/zero-width hiện đúng tiền mặt/chuyển khoản.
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
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOpt(re) { const m = src.match(re); return m ? m[0] : ''; }

const state = {
  products: [
    { id: 1, name: 'Nước A', price_vnd: 10000, stock: 3, is_active: 'false', version: 1 },
    { id: 2, name: 'Nước B', price_vnd: 10000, stock: 2, is_active: 'yes', version: 1 },
    { id: 3, name: 'Nước C', price_vnd: 10000, stock: 9, is_active: 2, version: 1 },
  ],
  sales: [
    { id: 1, created_at: '2026-12-09 10:00:00', product_name: 'Nước B', quantity: 1, member_name: '', total_vnd: 10000, method: 'ＣＡＳＨ' },
    { id: 2, created_at: '2026-12-09 11:00:00', product_name: 'Nước C', quantity: 1, member_name: '', total_vnd: 10000, method: 'transfer\u200b' },
  ],
};
function esc(s) { return String(s ?? ''); }
function money(v) { return `${Number(v || 0)}đ`; }
function nonnegativeInt(v) { const n = Number(v); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; }
function fmtUtcToLocal(s) { return s; }
function memberCell() { return ''; }
function memberCellButton() { return ''; }
function memberOptions() { return ''; }
function toast() {}
let modalHtml = '';
function openModal(title, html) { modalHtml = html; }

eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grabOpt(/function productIsActive\(p\) \{[\s\S]*?\n\}/),
  grabOpt(/function saleMethodLabel\(method\) \{[\s\S]*?\n\}/),
  grab(/function renderPos\(\) \{[\s\S]*?\n\}/),
  grab(/function productForm\(product = \{\}\) \{[\s\S]*?\n\}/),
  grab(/function newSale\(productId = ''\) \{[\s\S]*?\n\}/),
].join('\n'));

function renderHtml() {
  const tables = [];
  const table = (el, cols, rows) => { tables.push(rows.join('')); };
  const $ = () => ({});
  eval(grab(/function renderPos\(\) \{[\s\S]*?\n\}/));
  renderPos();
  return tables.join('');
}

check('bảng POS is_active đời cũ', () => {
  const html = renderHtml();
  if (!html.includes('Ngưng bán')) throw new Error('thiếu badge Ngưng bán cho is_active=false');
  if (!html.includes('Sắp hết')) throw new Error('thiếu badge Sắp hết cho is_active=yes tồn 2');
  const disabledCount = (html.match(/disabled>Bán/g) || []).length;
  if (disabledCount !== 1) throw new Error(`nút Bán disabled=${disabledCount}, phải đúng 1 (dòng ngưng bán)`);
});

check('form sửa checkbox Đang bán theo is_active đời cũ', () => {
  if (productForm(state.products[0]).includes('checked')) {
    throw new Error("is_active='false' vẫn tick Đang bán");
  }
  if (!productForm(state.products[1]).includes('checked')) {
    throw new Error("is_active='yes' không tick Đang bán");
  }
});

check('dropdown bán chỉ sản phẩm đang bán đời cũ', () => {
  modalHtml = '';
  newSale();
  if (modalHtml.includes('Nước A')) throw new Error("dropdown còn sản phẩm is_active='false'");
  if (!modalHtml.includes('Nước B') || !modalHtml.includes('Nước C')) {
    throw new Error('dropdown thiếu sản phẩm đang bán yes/2');
  }
});

check('phương thức bán biến thể hiện đúng', () => {
  const html = renderHtml();
  if (!html.includes('Tiền mặt')) throw new Error('ＣＡＳＨ không hiện Tiền mặt');
  if (!html.includes('>CK<')) throw new Error('transfer zero-width không hiện CK');
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit99_pos_legacy');
