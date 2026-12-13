// Vòng 132: vai trò lạ trong bảng/form sửa tài khoản mặc định thành
// Nhân viên, admin chỉ sửa họ tên là vô tình nâng quyền; is_active
// dạng chuỗi số '2' phải hiện Đang dùng như server sau sửa.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOpt(re) { const m = src.match(re); return m ? m[0] : ''; }
function esc(s) { return String(s ?? ''); }
function fmtUtcToLocal(s) { return s; }
function renderDbHealth() {}
const roleLabel = { admin: 'Quản trị viên', staff: 'Nhân viên', trainer: 'PT' };
const state = {
  users: [
    { id: 2, username: 'ptla', full_name: 'PT Lạ', role: 'manager', is_active: '2', version: 3 },
    { id: 3, username: 'pttrong', full_name: 'PT Trống', role: '', is_active: '２', version: 4 },
  ],
  auditLogs: [],
};
let modalHtml = '';
let modalTitle = '';
function openModal(title, html) { modalTitle = title; modalHtml = html; }
function toast() {}

eval([
  grabOpt(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/function canonicalRole\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grabOpt(/function userIsActive\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/const legacyNumber = .*;/),
  grabOpt(/const nonnegativeInt = .*;/),
  grabOpt(/function legacyId\(value\) \{.*\}/),
  grabOpt(/function legacyDateTimeText\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/function normalizeStoredUser\(user\) \{[\s\S]*?\n\}/),
  grab(/const auditActionText = \{[\s\S]*?\n\};/),
  grab(/function renderUsers\(\) \{[\s\S]*?\n\}/),
  grab(/function editUser\(id\) \{[\s\S]*?\n\}/),
].join('\n'));

check('bảng tài khoản vai trò lạ hiện PT + đang dùng', () => {
  const tables = [];
  const table = (el, cols, rows) => { tables.push(rows.join('')); };
  const auditBox = { innerHTML: '' };
  const $ = (sel) => (sel === '#auditList' ? auditBox : {});
  eval(grab(/const auditActionText = \{[\s\S]*?\n\};/) + '\n' + grab(/function renderUsers\(\) \{[\s\S]*?\n\}/));
  renderUsers();
  const html = tables.join('');
  if (html.includes('manager')) throw new Error('bảng còn hiện vai trò lạ manager: ' + html);
  if ((html.match(/>PT</g) || []).length !== 2) throw new Error('vai trò lạ/trống không hiện PT: ' + html);
  if ((html.match(/Đang dùng/g) || []).length !== 2) throw new Error("is_active '2'/'２' không hiện Đang dùng: " + html);
});

check('form sửa vai trò lạ chọn PT, không mặc định Nhân viên', () => {
  for (const id of [2, 3]) {
    modalHtml = ''; modalTitle = '';
    editUser(id);
    if (modalTitle !== 'Sửa tài khoản') throw new Error('không mở form id=' + id);
    if (!modalHtml.includes('<option value="trainer" selected>PT</option>')) {
      throw new Error('form id=' + id + ' không chọn PT: ' + modalHtml);
    }
    if (modalHtml.includes('<option value="staff" selected>')) {
      throw new Error('form id=' + id + ' mặc định Nhân viên: ' + modalHtml);
    }
    if (!modalHtml.includes('checked')) throw new Error('form id=' + id + ' không tick Đang dùng');
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit132_user_role');
