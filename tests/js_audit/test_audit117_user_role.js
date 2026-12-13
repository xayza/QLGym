// Vòng 117: tài khoản/vai trò đời cũ phía giao diện — id/version
// toàn giác/nhóm nghìn sửa tài khoản không mở form hoặc gửi sai
// expected_version, vai trò PT biến thể vẫn hiện nút tài chính/Đóng
// cửa, nhật ký giờ dd-mm-yyyy hiện nguyên văn.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOpt(re) { const m = src.match(re); return m ? m[0] : ''; }
function esc(s) { return String(s ?? ''); }
function renderDbHealth() {}
const roleLabel = { admin: 'Quản trị viên', staff: 'Nhân viên', trainer: 'PT' };
const state = {
  user: { id: 9, username: 'pt', full_name: 'PT', role: ' Ｔｒａｉｎｅｒ ' },
  users: [
    { id: '２', username: 'ｂｏｓｓ', full_name: 'Boss', role: 'ａｄｍｉｎ', is_active: 'yes', version: '1.000.000' },
    { id: '1.000', username: 'nv', full_name: 'Nhân Viên', role: 'staff', is_active: 1, version: '３' },
  ],
  auditLogs: [
    { id: '9', action: 'login_success', detail: 'Vào', username: 'boss', created_at: '10-12-2026 09:00:00' },
  ],
};
let modalHtml = '';
let modalTitle = '';
function openModal(title, html) { modalTitle = title; modalHtml = html; }
function toast() {}
function applyRoleVisibility() {}
function renderBell() {}
function fillVietqrForm() {}
function renderActivePage() {}
const closeBtn = { classList: { hidden: false, toggle(cls, on) { if (cls === 'hidden') this.hidden = !!on; } } };
const document = { querySelector: (sel) => (sel === '#closeShopBtn' ? closeBtn : null) };

eval([
  grabOpt(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/function canonicalRole\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grabOpt(/function userIsActive\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/const legacyNumber = .*;/),
  grabOpt(/const nonnegativeInt = .*;/),
  grabOpt(/function legacyId\(value\) \{.*\}/),
  grabOpt(/function legacyDateTimeText\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/function fmtUtcToLocal\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/function normalizeStoredUser\(user\) \{[\s\S]*?\n\}/),
  grab(/const auditActionText = \{[\s\S]*?\n\};/),
  grab(/function renderUsers\(\) \{[\s\S]*?\n\}/),
  grab(/function editUser\(id\) \{[\s\S]*?\n\}/),
  grab(/function renderAll\(\) \{[\s\S]*?\n\}/),
].join('\n'));

check('normalizeStoredUser id/version nhóm nghìn', () => {
  const user = normalizeStoredUser(state.users[1]);
  if (!user || user.id !== 1000) throw new Error('id=' + (user && user.id));
  if (user.version !== 3) throw new Error('version=' + user.version);
  const boss = normalizeStoredUser(state.users[0]);
  if (!boss || boss.id !== 2) throw new Error('boss id=' + (boss && boss.id));
  if (boss.version !== 1000000) throw new Error('boss version=' + boss.version);
});

check('bảng tài khoản nút sửa id thật + nhật ký giờ canonical', () => {
  const tables = [];
  const table = (el, cols, rows) => { tables.push(rows.join('')); };
  const auditBox = { innerHTML: '' };
  const $ = (sel) => (sel === '#auditList' ? auditBox : {});
  eval(grab(/const auditActionText = \{[\s\S]*?\n\};/) + '\n' + grab(/function renderUsers\(\) \{[\s\S]*?\n\}/));
  renderUsers();
  const html = tables.join('') + auditBox.innerHTML;
  if (!html.includes('editUser(2)')) throw new Error('thiếu editUser(2): ' + html);
  if (!html.includes('editUser(1000)')) throw new Error('thiếu editUser(1000): ' + html);
  if (html.includes('10-12-2026')) throw new Error('nhật ký còn giờ dd-mm-yyyy: ' + html);
  if (!html.includes('2026-12-10')) throw new Error('nhật ký thiếu giờ canonical: ' + html);
});

check('sửa tài khoản id toàn giác/nhóm nghìn + expected_version', () => {
  modalHtml = ''; modalTitle = '';
  editUser(2);
  if (modalTitle !== 'Sửa tài khoản') throw new Error('không mở form boss, title=' + modalTitle);
  if (!modalHtml.includes('value="1000000"')) throw new Error('expected_version sai: ' + modalHtml);
  modalHtml = ''; modalTitle = '';
  editUser(1000);
  if (modalTitle !== 'Sửa tài khoản') throw new Error('không mở form nv, title=' + modalTitle);
  if (!modalHtml.includes('Nhân Viên')) throw new Error('form nv thiếu họ tên');
});

check('vai trò PT biến thể ẩn nút Đóng cửa', () => {
  closeBtn.classList.hidden = false;
  renderAll();
  if (!closeBtn.classList.hidden) throw new Error('PT biến thể vẫn thấy nút Đóng cửa');
});

check('không còn so vai trò nguyên văn', () => {
  if (/state\.user\?\.role === '(trainer|admin)'/.test(src)) {
    throw new Error('còn state.user?.role === nguyên văn');
  }
  if (/roleLabel\[state\.user\.role\]/.test(src)) {
    throw new Error('enterApp còn roleLabel[state.user.role] nguyên văn');
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit117_user_role');
