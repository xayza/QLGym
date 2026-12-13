// Vòng 189: form POS JS — dropdown chỉ sản phẩm đang bán còn tồn,
// checkbox Đang bán mặc định tick khi thêm mới (không tick khi sửa
// sản phẩm ngưng bán), ô số lượng rỗng/0 gửi 1 (fallback như mặc
// định form, server vẫn chặn 0 nếu gửi thẳng).
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); console.log('PASS ' + name); }
  catch (e) { failures.push(name + ': ' + e.message); console.log('FAIL ' + name + ' :: ' + e.message); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('khong tim thay: ' + re); return m[0]; }
function assert(cond, msg) { if (!cond) throw new Error(msg || 'sai'); }

const toastCalls = [];
global.toast = (msg) => { toastCalls.push(String(msg)); };
let apiBodies = [];
global.api = async (url, opts) => {
  apiBodies.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
  return {};
};
let captured = null;
global.openModal = (title, html, onSubmit) => { captured = { title, html, onSubmit }; };
global.memberOptions = () => '';
const state = { products: [], members: [] };

eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/),
  grab(/function legacyBool[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const money = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function productIsActive\(p\) \{[\s\S]*?\n\}/),
  grab(/function productForm\(product = \{\}\) \{[\s\S]*?\n\}/),
  grab(/function newSale\(productId = ''\) \{[\s\S]*?\n\}/),
].join('\n'));

state.products = [
  { id: 1, name: 'Nuoc suoi', price_vnd: 50000, stock: 5, is_active: 1 },
  { id: 2, name: 'Keo ngam', price_vnd: 10000, stock: 10, is_active: 0 },
  { id: 3, name: 'Banh mi', price_vnd: 20000, stock: 0, is_active: 1 },
  { id: 4, name: 'Tra sua', price_vnd: 30000, stock: '3', is_active: 'false' },
];

function submitSale(data) {
  captured = null; apiBodies = [];
  newSale();
  assert(captured, 'khong mo modal');
  const p = captured.onSubmit(data);
  if (p && p.then) p.catch(() => {});
  return apiBodies[0] && apiBodies[0].body;
}

check('J1 dropdown chi co san pham dang ban con ton', () => {
  toastCalls.length = 0; captured = null;
  newSale();
  assert(captured, 'khong mo modal');
  assert(captured.html.includes('Nuoc suoi'), 'thieu Nuoc suoi');
  assert(!captured.html.includes('Keo ngam'), 'Keo ngam (ngung ban) lot dropdown');
  assert(!captured.html.includes('Banh mi'), 'Banh mi (het ton) lot dropdown');
  assert(!captured.html.includes('Tra sua'), "Tra sua (is_active 'false') lot dropdown");
});

check('J2 checkbox Dang ban mac dinh tick khi them moi', () => {
  const html = productForm();
  assert(html.includes('checked'), 'form them moi khong tick Dang ban: ' + html);
});

check('J3 checkbox Dang ban khong tick khi sua san pham ngung ban', () => {
  const html = productForm({ id: 2, name: 'Keo', price_vnd: 10000, stock: 10, is_active: 0, version: 3 });
  assert(!html.includes('checked'), 'form sua san pham ngung ban lai tick');
});

check('J4 o so luong rong gui 1 (fallback mac dinh form)', () => {
  const body = submitSale({ product_id: '1', quantity: '', member_id: '', method: 'cash' });
  assert(body && body.quantity === 1, 'so luong rong khong ve 1: ' + JSON.stringify(body));
});

check('J5 so luong 0 gui 1 (fallback mac dinh form)', () => {
  const body = submitSale({ product_id: '1', quantity: '0', member_id: '', method: 'cash' });
  assert(body && body.quantity === 1, 'so luong 0 khong ve 1: ' + JSON.stringify(body));
});

check('J6 so luong 3 gui dung 3 + expected_price 50000 + method transfer', () => {
  const body = submitSale({ product_id: '1', quantity: '3', member_id: '', method: 'transfer' });
  assert(body && body.quantity === 3, 'quantity=' + JSON.stringify(body));
  assert(body.expected_price_vnd === 50000, 'expected_price=' + JSON.stringify(body));
  assert(body.method === 'transfer', 'method=' + JSON.stringify(body));
});

if (failures.length) { console.log('FAILURES: ' + failures.length); process.exit(1); }
console.log('DONE');
