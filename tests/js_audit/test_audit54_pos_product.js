// Vòng 54: sản phẩm ngưng bán/hết tồn không được nằm trong dropdown bán
// hàng (chọn vào chỉ bị server từ chối), form sản phẩm có ô Đang bán và
// bảng POS hiện badge Ngưng bán thay vì Sắp hết.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
const pending = [];
function check(name, fn) {
  try {
    const r = fn();
    if (r && r.catch) pending.push(r.catch((e) => failures.push(`${name}: ${e.message}`)));
  } catch (e) { failures.push(`${name}: ${e.message}`); }
}
const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const state = {
  products: [
    { id: 1, name: 'DangBan', price_vnd: 10000, stock: 5, is_active: 1 },
    { id: 2, name: 'NgungBan', price_vnd: 10000, stock: 5, is_active: 0 },
    { id: 3, name: 'HetHang', price_vnd: 10000, stock: 0, is_active: 1 },
  ],
  sales: [],
  user: { role: 'admin' },
};
let modalHtml = '';
let modalSubmit = null;
let apiCall = null;
let toastMsg = '';
function esc(s) { return String(s ?? ''); }
function money(v) { return `${Number(v || 0)}đ`; }
function memberOptions() { return ''; }
function memberCellButton() { return ''; }
function openModal(title, html, onSubmit) { modalHtml = html; modalSubmit = onSubmit; }
function api(path, opts) { apiCall = { path, body: JSON.parse(opts.body) }; return Promise.resolve({}); }
function toast(msg) { toastMsg = msg; }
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
  grab(/function newProduct\(\) \{[^\n]+/),
  grab(/function editProduct\(id\) \{[^\n]+/),
  grab(/function newSale\(productId = ''\) \{[\s\S]*?\n\}/),
].join('\n'));

check('dropdown bán hàng chỉ sản phẩm đang bán còn tồn', () => {
  modalHtml = '';
  newSale();
  if (!modalHtml.includes('DangBan')) throw new Error('thiếu DangBan: ' + modalHtml);
  if (modalHtml.includes('NgungBan')) throw new Error('vẫn có NgungBan');
  if (modalHtml.includes('HetHang')) throw new Error('vẫn có HetHang');
});

check('không còn sản phẩm bán được thì báo rõ, không mở form trống', () => {
  state.products = [
    { id: 2, name: 'NgungBan', price_vnd: 10000, stock: 5, is_active: 0 },
    { id: 3, name: 'HetHang', price_vnd: 10000, stock: 0, is_active: 1 },
  ];
  modalHtml = '';
  toastMsg = '';
  newSale();
  if (modalHtml) throw new Error('vẫn mở form: ' + modalHtml);
  if (!toastMsg) throw new Error('không báo gì');
  state.products = [
    { id: 1, name: 'DangBan', price_vnd: 10000, stock: 5, is_active: 1 },
    { id: 2, name: 'NgungBan', price_vnd: 10000, stock: 5, is_active: 0 },
    { id: 3, name: 'HetHang', price_vnd: 10000, stock: 0, is_active: 1 },
  ];
});

check('form sản phẩm có ô Đang bán và gửi is_active', async () => {
  const html = productForm({ name: 'X', price_vnd: 1000, stock: 2, is_active: 0 });
  if (!html.includes('name="is_active"')) throw new Error('thiếu ô is_active');
  if (/name="is_active"[^>]*checked/.test(html)) throw new Error('ngưng bán mà vẫn checked');
  const html2 = productForm({ name: 'X', price_vnd: 1000, stock: 2, is_active: 1 });
  if (!/name="is_active"[^>]*checked/.test(html2)) throw new Error('đang bán mà không checked');
  editProduct(2);
  await modalSubmit({ name: 'NgungBan', price_vnd: '10000', stock: '5', is_active: true });
  if (!apiCall || apiCall.body.is_active !== true) {
    throw new Error('không gửi is_active: ' + JSON.stringify(apiCall));
  }
});

check('bảng POS: ngưng bán hiện badge Ngưng bán, không nút Bán khả dụng', () => {
  posTables = {};
  renderPos();
  const html = posTables['#productsTable'] || '';
  if (!html.includes('Ngưng bán')) throw new Error('thiếu badge Ngưng bán: ' + html);
  if (html.includes('onclick="newSale(2)"')) throw new Error('ngưng bán vẫn bấm Bán được');
  if (html.includes('onclick="newSale(3)"')) throw new Error('hết hàng vẫn bấm Bán được');
  if (!html.includes('onclick="newSale(1)"')) throw new Error('đang bán mất nút Bán');
});

(async () => {
  await Promise.all(pending);
  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit54 pos product');
})();
