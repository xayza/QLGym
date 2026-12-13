// Vòng 125: hội viên/hồ sơ sâu lần bảy — form sửa hội viên gộp
// ghi chú nhiều dòng thành một dòng, lưu là mất xuống dòng gốc.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const HELPERS = [
  /function cleanLegacyText\(value\) \{[\s\S]*?\n\}/,
  /function cleanLegacyNote\(value\) \{[\s\S]*?\n\}/,
  /function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/,
  /const legacyNumber = [^\n]+/,
  /const nonnegativeInt = [^\n]+/,
  /function legacyId\(value\) \{[^\n]+\}/,
  /function legacyDateText\(value\) \{[\s\S]*?\n\}/,
  /function safeAvatarPath\(value\) \{[\s\S]*?\n\}/,
];
const helpers = () => HELPERS.map(grab).join('\n');
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));

check('form hội viên giữ ghi chú nhiều dòng', () => {
  function avatarHtml() { return ''; }
  function planOptions() { return ''; }
  eval([helpers(), grab(/function memberForm\(member = \{\}, faceEvent = null\) \{[\s\S]*?\n\}/)].join('\n'));
  const html = memberForm({
    id: 2, version: 3, full_name: 'Nam', phone: '0901234567',
    note: 'Dòng một\nDòng hai\u200b\nDòng ba',
  });
  if (!html.includes('Dòng một\nDòng hai\nDòng ba')) {
    throw new Error('ghi chú bị gộp thành một dòng: ' + html.slice(html.indexOf('name="note"'), html.indexOf('name="note"') + 160));
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit125_member_profile');
