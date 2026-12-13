// Vòng 69: lịch sử bán hội viên đã xóa không mở hồ sơ, phương thức lạ
// không báo CK, form bán khóa số lượng theo tồn + gửi giá đang thấy,
// xóa sản phẩm xác nhận kèm tên/tồn.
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

const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const finiteNumber = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? n : 0; };
const inFlightActions = new Set();
async function runActionOnce(key, action) { if (inFlightActions.has(key)) return undefined; inFlightActions.add(key); try { return await action(); } finally { inFlightActions.delete(key); } }
const failures = [];
const pending = [];
function check(name, fn) {
  try {
    const r = fn();
    if (r && r.catch) pending.push(r.catch((e) => failures.push(`${name}: ${e.message}`)));
  } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const state = {
  products: [
    { id: 1, name: 'Nuoc', price_vnd: 10000, stock: 5, is_active: 1 },
    { id: 2, name: 'Khan', price_vnd: 20000, stock: 3, is_active: 1 },
  ],
  sales: [
    { id: 9, created_at: '2026-12-09 01:00:00', product_name: 'HangCu', quantity: 1, member_id: 7, member_name: 'DaXoa', member_code: 'HV0007', member_avatar: '', member_deleted: 1, total_vnd: 7777, method: 'card' },
  ],
  user: { role: 'admin' },
};
let modalHtml = '';
let modalSubmit = null;
let apiCall = null;
let confirmMsg = '';
function esc(s) { return String(s ?? ''); }
function money(v) { return `${Number(v || 0)}đ`; }
function fmtUtcToLocal(s) { return String(s || ''); }
function memberOptions() { return ''; }
function memberCell(name, code, avatar, extra = '') { return `${name} ${code} ${extra}`; }
function memberCellButton(name, code, avatar, extra, memberId) { return `<button onclick="openMemberDetail(${memberId})">${name}</button>`; }
function openModal(title, html, onSubmit) { modalHtml = html; modalSubmit = onSubmit; }
function api(path, opts) { apiCall = { path, body: JSON.parse(opts.body) }; return Promise.resolve({}); }
function toast() {}
function confirm(msg) { confirmMsg = msg; return false; }
function reloadAfterAction() { return Promise.resolve(); }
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
  grab(/async function deleteProduct\(id\) \{[^\n]+/),
  grab(/function newSale\(productId = ''\) \{[\s\S]*?\n\}/),
].join('\n'));

check('hội viên đã xóa không còn nút hồ sơ, method lạ không thành CK', () => {
  posTables = {};
  renderPos();
  const html = posTables['#salesTable'] || '';
  if (html.includes('openMemberDetail(7)')) throw new Error('vẫn mở hồ sơ đã xóa: ' + html);
  if (!html.includes('DaXoa')) throw new Error('mất tên khách cũ');
  if (!html.includes('đã xóa')) throw new Error('không ghi đã xóa: ' + html);
  if (html.includes('>CK<')) throw new Error('method card bị báo CK');
  if (!html.includes('card')) throw new Error('không hiện method gốc');
});

check('form bán khóa số lượng theo tồn và gửi giá đang thấy', async () => {
  modalHtml = '';
  newSale(2);
  if (!modalHtml.includes('step="1"')) throw new Error('thiếu step=1: ' + modalHtml);
  if (!modalHtml.includes('data-stock="3"')) throw new Error('thiếu data-stock: ' + modalHtml);
  if (!modalHtml.includes('max="3"')) throw new Error('max không theo sản phẩm chọn: ' + modalHtml);
  await modalSubmit({ product_id: '2', quantity: '1', member_id: '', method: 'cash' });
  if (!apiCall || apiCall.body.expected_price_vnd !== 20000) {
    throw new Error('không gửi expected_price_vnd: ' + JSON.stringify(apiCall));
  }
});

check('xóa sản phẩm xác nhận kèm tên và tồn', async () => {
  confirmMsg = '';
  await deleteProduct(1);
  if (!confirmMsg.includes('Nuoc') || !confirmMsg.includes('5')) {
    throw new Error('confirm thiếu tên/tồn: ' + confirmMsg);
  }
});

(async () => {
  await Promise.all(pending);
  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit69 pos expense');
})();
