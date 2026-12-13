// Vòng 102: tài khoản/nhật ký đời cũ phía giao diện — user lưu trong
// trình duyệt dạng toàn giác/vô hình, bảng tài khoản is_active 'false'
// và role biến thể, nhãn nhật ký action toàn giác, sửa tài khoản id chữ.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOpt(re) { const m = src.match(re); return m ? m[0] : ''; }

let stored = '';
function storedText() { return stored; }
function esc(s) { return String(s ?? ''); }
function fmtUtcToLocal(s) { return s; }
function renderDbHealth() {}
const roleLabel = { admin: 'Quản trị viên', staff: 'Nhân viên', trainer: 'PT' };
const state = {
  users: [
    { id: '2', username: 'ｂｏｓｓ\u200b', full_name: 'Boss\u202e', role: 'ａｄｍｉｎ', is_active: 'false', version: '３' },
    { id: 3, username: 'nv', full_name: 'Nhân Viên', role: 'staff', is_active: 'yes', version: 1 },
  ],
  auditLogs: [
    { id: '9', action: 'ｌｏｇｉｎ＿ｓｕｃｃｅｓｓ', detail: 'Vào\u200b', username: 'ｂｏｓｓ\u200b', created_at: '2026-01-01 00:00:00' },
  ],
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
  grab(/function storedUser\(\) \{[\s\S]*?\n\}/),
  grab(/const auditActionText = \{[\s\S]*?\n\};/),
  grab(/function renderUsers\(\) \{[\s\S]*?\n\}/),
  grab(/function editUser\(id\) \{[\s\S]*?\n\}/),
].join('\n'));

check('storedUser biến thể về dạng chuẩn', () => {
  stored = JSON.stringify({ id: '2', username: 'ｂｏｓｓ\u200b', full_name: 'Boss\u202e', role: ' Admin ', is_active: 'yes' });
  const user = storedUser();
  if (!user) throw new Error('storedUser trả null');
  if (user.username !== 'boss') throw new Error('username=' + user.username);
  if (user.full_name !== 'Boss') throw new Error('full_name=' + user.full_name);
  if (user.role !== 'admin') throw new Error('role=' + user.role);
  if (Number(user.id) !== 2) throw new Error('id=' + user.id);
  stored = JSON.stringify({ username: 'boss', role: 'manager' });
  if (storedUser() !== null) throw new Error('role lạ vẫn được nhận');
});

function renderHtml() {
  const tables = [];
  const table = (el, cols, rows) => { tables.push(rows.join('')); };
  const auditBox = { innerHTML: '' };
  const $ = (sel) => (sel === '#auditList' ? auditBox : {});
  eval(grab(/const auditActionText = \{[\s\S]*?\n\};/) + '\n' + grab(/function renderUsers\(\) \{[\s\S]*?\n\}/));
  renderUsers();
  return tables.join('') + auditBox.innerHTML;
}

check('bảng tài khoản/nhật ký đời cũ', () => {
  const html = renderHtml();
  if (!html.includes('boss')) throw new Error('thiếu username boss đã chuẩn hóa: ' + html);
  if (html.includes('ｂｏｓｓ')) throw new Error('còn username toàn giác');
  if (!html.includes('Quản trị viên')) throw new Error('thiếu nhãn Quản trị viên');
  if (!html.includes('Đã khóa')) throw new Error("is_active='false' không hiện Đã khóa");
  if (!html.includes('Đăng nhập thành công')) throw new Error('action toàn giác không ra nhãn');
  if (html.includes('\u200b') || html.includes('\u202e')) throw new Error('còn ký tự vô hình/bidi');
});

check('sửa tài khoản id dạng chữ', () => {
  modalHtml = ''; modalTitle = '';
  editUser(2);
  if (modalTitle !== 'Sửa tài khoản') throw new Error('không mở form sửa, title=' + modalTitle);
  if (!modalHtml.includes('Boss')) throw new Error('form sửa thiếu họ tên đã làm sạch');
  if (modalHtml.includes('checked')) throw new Error("is_active='false' vẫn tick Đang dùng");
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit102_user_legacy');
