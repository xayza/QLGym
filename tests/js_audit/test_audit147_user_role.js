// Vòng 147: vai trò chèn ký tự vô hình bị JS coi vai trò lạ lệch
// server (server bỏ ký tự vô hình nên ad\u200bmin là admin,
// train\u200ber là PT); user lưu trình duyệt username/họ tên dạng
// số bị đá phiên dù server trả dạng chữ tương đương.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOpt(re) { const m = src.match(re); return m ? m[0] : ''; }

eval([
  grabOpt(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/function canonicalRole\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grabOpt(/function userIsActive\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/const legacyNumber = .*;/),
  grabOpt(/const nonnegativeInt = .*;/),
  grabOpt(/function legacyId\(value\) \{.*\}/),
  grabOpt(/function normalizeStoredUser\(user\) \{[\s\S]*?\n\}/),
].join('\n'));

check('vai trò vô hình canonical như server', () => {
  if (canonicalRole('ad\u200bmin') !== 'admin') throw new Error('ad\\u200bmin không thành admin');
  if (canonicalRole('train\u200ber') !== 'trainer') throw new Error('train\\u200ber không thành trainer');
  if (canonicalRole('st\ufeffaff') !== 'staff') throw new Error('st\\ufeffaff không thành staff');
  if (canonicalRole('manager') !== '') throw new Error('vai trò lạ vẫn phải rỗng');
});

check('user lưu dạng số không bị đá phiên', () => {
  const user = normalizeStoredUser({
    id: 7, username: 12345, full_name: 678, role: 'staff',
    is_active: 'enabled', version: 2,
  });
  if (!user) throw new Error('normalizeStoredUser trả null cho username số');
  if (user.username !== '12345') throw new Error('username số không thành chữ: ' + user.username);
  if (user.full_name !== '678') throw new Error('họ tên số không thành chữ: ' + user.full_name);
  if (user.is_active !== 1) throw new Error("is_active 'enabled' không thành 1");
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit147_user_role');
