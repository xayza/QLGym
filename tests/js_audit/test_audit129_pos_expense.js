// Vòng 129: POS phía giao diện — số lượng đơn bán rác/âm/0 hiện
// x1 như server (đơn bán thật ít nhất 1), form sản phẩm giữ nguyên
// giá/tồn cũ vượt trần nhập để sửa tên/tắt bán không bị mất số.
const fs = require('fs');
const src = fs.readFileSync(
  require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) {
  const m = src.match(re);
  if (!m) throw new Error('không tìm thấy: ' + re);
  return m[0];
}
function grabOptional(re) {
  const m = src.match(re);
  return m ? m[0] : '';
}

check('bảng POS số lượng rác và form vượt trần', () => {
  const tables = {};
  const state = {
    user: { role: 'admin' },
    products: [{
      id: 2, name: 'Nước khoáng', price_vnd: 2000000000000,
      stock: 2000000, is_active: 1, version: 3,
    }],
    sales: [
      {
        id: 9, created_at: '2026-12-10 10:00:00',
        product_name: 'Nước khoáng', quantity: 'abc',
        member_id: null, member_name: null, member_code: null,
        member_avatar: null, member_deleted: false,
        total_vnd: 10000, method: 'cash',
      },
      {
        id: 10, created_at: '2026-12-10 11:00:00',
        product_name: 'Nước khoáng', quantity: -2,
        member_id: null, member_name: null, member_code: null,
        member_avatar: null, member_deleted: false,
        total_vnd: 10000, method: 'transfer',
      },
    ],
  };
  function $(selector) {
    if (!tables[selector]) tables[selector] = { innerHTML: '' };
    return tables[selector];
  }

  eval([
    grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const money = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grabOptional(/function legacyId\(value\) \{[^\n]+\}/),
    grabOptional(/function legacyDateText[\s\S]*?\n\}/),
    grabOptional(/function legacyDateTimeText[\s\S]*?\n\}/),
    grabOptional(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
    grab(/function esc\(value\) \{[\s\S]*?\n\}/),
    grab(/function fmtUtcToLocal\(value\) \{[\s\S]*?\n\}/),
    grab(/function table\(el, headers, rows\) \{[\s\S]*?\n\}/),
    grab(/function initials\(name\) \{[\s\S]*?\n\}/),
    grabOptional(/function avatarHtml[\s\S]*?\n\}/),
    grab(/function memberCell\(name[\s\S]*?\n\}/),
    grab(/function memberCellButton\(name[\s\S]*?\n\}/),
    grab(/function productIsActive\(p\) \{[\s\S]*?\n\}/),
    grabOptional(/function paymentMethod\(value\) \{[\s\S]*?\n\}/),
    grab(/function saleMethodLabel\(method\) \{[\s\S]*?\n\}/),
    grab(/function renderPos\(\) \{[\s\S]*?\n\}/),
    grab(/function productForm\(product = \{\}\) \{[\s\S]*?\n\}/),
  ].join('\n'));

  renderPos();
  const html = tables['#productsTable'].innerHTML
    + tables['#salesTable'].innerHTML;
  if ((html.match(/×1/g) || []).length !== 2) {
    throw new Error('số lượng rác/âm không hiện x1: ' + html.slice(0, 2000));
  }
  if (html.includes('×0')) {
    throw new Error('bảng POS còn hiện x0: ' + html.slice(0, 2000));
  }
  const form = productForm(state.products[0]);
  for (const text of [
    'value="2000000000000"', 'value="2000000"', 'value="3"',
  ]) {
    if (!form.includes(text)) {
      throw new Error(`form vượt trần thiếu "${text}": ${form}`);
    }
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit129 pos expense');
