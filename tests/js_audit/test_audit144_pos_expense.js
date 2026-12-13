// Vòng 144: bán/xóa sản phẩm và xóa chi phí đã cũ (không còn trong
// danh sách) báo Làm mới, không rơi sang sản phẩm đầu danh sách và
// không gọi API xóa id không còn tồn tại.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
async function check(name, fn) {
  try { await fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

check('POS/chi phí đã cũ', async () => {
  const toasts = [];
  const modals = [];
  const apiCalls = [];
  let confirms = 0;
  const state = {
    token: 'token144',
    products: [
      { id: 1, name: 'Nước', price_vnd: 10000, stock: 5, is_active: 1 },
      { id: 2, name: 'Trà', price_vnd: 12000, stock: 0, is_active: 1 },
    ],
    members: [],
    report: { expenses: [{ id: 7, category: 'Điện', amount_vnd: 100000 }] },
  };
  function toast(message, isError) { toasts.push([message, isError]); }
  function openModal(title) { modals.push(title); }
  function confirm() { confirms += 1; return true; }
  async function api(path) { apiCalls.push(path); return {}; }
  async function reloadAfterAction() {}
  async function runActionOnce(key, action) { return action(); }
  eval([
    grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/const asObjectList = [^\n]+/).replace('const asObjectList', 'var asObjectList'),
    grab(/const legacyNumber = [^\n]+/).replace('const legacyNumber', 'var legacyNumber'),
    grab(/const money = [^\n]+/).replace('const money', 'var money'),
    grab(/const nonnegativeInt = [^\n]+/).replace('const nonnegativeInt', 'var nonnegativeInt'),
    grab(/function legacyId\(value\) \{[^\n]+\}/),
    grab(/function esc\(value\) \{[\s\S]*?\n\}/),
    grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
    grab(/function productIsActive\(p\) \{[\s\S]*?\n\}/),
    grab(/function memberOptions\(selected = '', members = state\.members\) \{[^\n]+\}/),
    grab(/function newSale\(productId = ''\) \{[\s\S]*?\n\}/),
    grab(/async function deleteProduct\(id\) \{[^\n]+\}/),
    grab(/async function deleteExpense\(id\) \{[^\n]+\}/),
  ].join('\n'));

  // Sản phẩm chỉ định đã cũ/hết tồn: không mở bán sản phẩm đầu danh sách.
  newSale(99999);
  newSale(2);
  if (modals.length) {
    throw new Error('sản phẩm đã cũ vẫn mở modal bán: ' + modals);
  }
  // Không chỉ định vẫn mở bán như cũ.
  newSale();
  if (modals.length !== 1) throw new Error('bán không chỉ định không mở modal');

  await deleteProduct(99999);
  await deleteExpense(99999);
  if (confirms) throw new Error('đối tượng đã cũ vẫn hỏi xác nhận xóa');
  if (apiCalls.length) {
    throw new Error('đối tượng đã cũ vẫn gọi API xóa: ' + apiCalls);
  }
  if (toasts.filter(([message]) => String(message).includes('Làm mới')).length < 4) {
    throw new Error('đối tượng đã cũ không báo làm mới: ' + JSON.stringify(toasts));
  }
  // Đối tượng còn trong danh sách vẫn xóa được.
  await deleteProduct(1);
  await deleteExpense(7);
  if (apiCalls.length !== 2) {
    throw new Error('xóa đối tượng còn tồn tại bị chặn: ' + apiCalls);
  }
});

setTimeout(() => {
  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit144 pos expense');
}, 50);
