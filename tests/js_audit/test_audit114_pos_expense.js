// Vòng 114: POS/chi phí phía giao diện — sản phẩm/đơn bán/chi phí
// đời cũ toàn giác/nhóm nghìn/vô hình hiện đúng tên/số/nút, hội viên
// member_deleted='false' không bị coi đã xóa, form/dropdown không
// hiện giá/tồn 0 hay nút id 0.
const fs = require('fs');
const src = fs.readFileSync(
  require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}

function canonicalRole(value) {
  const role = String(value ?? '').normalize('NFKC').replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff]/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
  return ['admin', 'staff', 'trainer'].includes(role) ? role : '';
}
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

check('bảng POS/form/dropdown biến thể', () => {
  const tables = {};
  const state = {
    user: { role: 'admin' },
    products: [
      {
        id: '２', name: 'Ｗａｔｅｒ\u200b', price_vnd: '１０.０００',
        stock: '３', is_active: 'ｙｅｓ', version: '３',
      },
      {
        id: '３', name: '\u200b\u202e', price_vnd: '２０.０００',
        stock: '１.０００', is_active: 'ｆａｌｓｅ', version: '１',
      },
    ],
    sales: [{
      id: '９', created_at: '２０２６-１２-１０ １０:００:００',
      product_name: '\u200b\u202e', quantity: '２',
      member_id: '１', member_name: ' Ｈｏｉ\u200b Ｖｉｅｎ ',
      member_code: 'ＨＶ０００１', member_avatar: '',
      member_deleted: 'false', total_vnd: '２０.０００',
      method: 'ＣＡＳＨ',
    }],
    report: {
      from: '2026-12-01', to: '2026-12-10', revenue_vnd: '２０.０００',
      pos_revenue_vnd: '２０.０００', refunds_vnd: 0,
      expenses_vnd: '１００.０００', profit_vnd: -80000,
      new_members: 0, checkins: 0, inside_now: 0,
      by_plan: [], peak_hours: [], at_risk: [],
      expenses: [{
        id: '７', spent_on: '１０-１２-２０２６',
        category: ' Ｄｉｅｎ\u200b ', amount_vnd: '１００.０００',
        note: 'thang\u202e nay',
      }],
    },
  };
  function $(selector) {
    if (!tables[selector]) {
      tables[selector] = { innerHTML: '', elements: { from: {}, to: {} } };
    }
    return tables[selector];
  }
  let modalHtml = '';
  let modalSubmit = null;
  function openModal(title, html, submit) {
    modalHtml = html;
    modalSubmit = submit;
  }
  let toastMessage = '';
  function toast(message) { toastMessage = message; }
  function memberOptions() { return ''; }
  const apiCalls = [];
  function api(path, options) {
    apiCalls.push([path, options]);
    return Promise.resolve({});
  }
  function confirm() { return true; }
  async function runActionOnce(key, action) { return action(); }
  async function reloadAfterAction() {}

  eval([
    grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const money = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/const finiteNumber = [^\n]+/),
    grabOptional(/function legacyId\(value\) \{[^\n]+\}/),
    grabOptional(/function legacyDateText[\s\S]*?\n\}/),
    grabOptional(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
    grab(/function esc\(value\) \{[\s\S]*?\n\}/),
    grab(/function fmtUtcToLocal\(value\) \{[\s\S]*?\n\}/),
    grab(/function table\(el, headers, rows\) \{[\s\S]*?\n\}/),
    grab(/const asObjectList = [^\n]+/),
    grab(/const ICONS = \{[\s\S]*?\n\};/),
    grab(/function initials\(name\) \{[\s\S]*?\n\}/),
    grabOptional(/function avatarHtml[\s\S]*?\n\}/),
    grab(/function memberCell\(name[\s\S]*?\n\}/),
    grab(/function memberCellButton\(name[\s\S]*?\n\}/),
    grab(/function productIsActive\(p\) \{[\s\S]*?\n\}/),
    grab(/function saleMethodLabel\(method\) \{[\s\S]*?\n\}/),
    grab(/function renderPos\(\) \{[\s\S]*?\n\}/),
    grab(/function renderReports\(\) \{[\s\S]*?\n\}/),
    grab(/function productForm\(product = \{\}\) \{[\s\S]*?\n\}/),
    grab(/function editProduct\(id\) \{[^\n]+\}/),
    grab(/async function deleteProduct\(id\) \{[^\n]+\}/),
    grab(/function newSale\(productId = ''\) \{[\s\S]*?\n\}/),
  ].join('\n'));

  renderPos();
  renderReports();
  const html = tables['#productsTable'].innerHTML
    + tables['#salesTable'].innerHTML
    + tables['#expensesTable'].innerHTML;
  for (const text of [
    'Water', '10.000đ', '<strong>3</strong>', 'Sắp hết',
    'Sản phẩm không tên', '20.000đ', '<strong>1000</strong>', 'Ngưng bán',
    'newSale(2)', 'editProduct(2)', 'deleteProduct(2)',
    '2026-12-10 10:00', 'Sản phẩm đã xóa', '×2', 'Hoi Vien',
    'openMemberDetail(1)', 'Tiền mặt',
    '2026-12-10', 'Dien', '100.000đ', 'deleteExpense(7)',
  ]) {
    if (!html.includes(text)) {
      throw new Error(`bảng thiếu "${text}": ${html.slice(0, 2400)}`);
    }
  }
  for (const bad of [
    '\u200b', '\u202e', 'Ｗａｔｅｒ', 'Ｈｏｉ', 'ＣＡＳＨ',
    '(0)', '· đã xóa', '10đ', '20đ', '100đ',
  ]) {
    if (html.includes(bad)) {
      throw new Error(`bảng còn nguyên văn/sai "${bad}": ${html.slice(0, 2400)}`);
    }
  }

  const form = productForm(state.products[0]);
  for (const text of [
    'value="3"', 'value="Water"', 'value="10000"', 'value="3"', 'checked',
  ]) {
    if (!form.includes(text)) throw new Error(`form thiếu "${text}": ${form}`);
  }
  editProduct('２');
  if (!modalHtml.includes('value="Water"')) {
    throw new Error('editProduct id toàn giác không mở đúng form: ' + modalHtml);
  }
  modalSubmit({
    name: 'Water', price_vnd: '10000', stock: '3',
    is_active: true, expected_version: '３',
  });
  if (!apiCalls.length || apiCalls[0][0] !== '/api/products/2') {
    throw new Error('editProduct gọi sai API: ' + JSON.stringify(apiCalls));
  }

  modalHtml = '';
  newSale('２');
  for (const text of [
    'value="2"', 'data-stock="3"', 'selected', 'Water - 10.000đ (còn 3)',
    'max="3"',
  ]) {
    if (!modalHtml.includes(text)) {
      throw new Error(`dropdown thiếu "${text}": ${modalHtml}`);
    }
  }
  if (modalHtml.includes('Sản phẩm không tên')) {
    throw new Error('dropdown còn sản phẩm ngưng bán biến thể: ' + modalHtml);
  }
  modalSubmit({
    product_id: '２', quantity: '２', member_id: '', method: 'cash',
  });
  const saleCall = apiCalls[apiCalls.length - 1];
  const saleBody = JSON.parse(saleCall[1].body);
  if (saleBody.product_id !== 2 || saleBody.quantity !== 2
      || saleBody.expected_price_vnd !== 10000) {
    throw new Error('newSale gửi sai dữ liệu: ' + JSON.stringify(saleBody));
  }
  if (toastMessage) throw new Error('toast lỗi oan: ' + toastMessage);
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit114 pos expense');
