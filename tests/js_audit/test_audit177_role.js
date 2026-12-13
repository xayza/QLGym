// Vòng 177: vai trò biến thể dấu tổ hợp (tra\u0301iner) phải canonical
// về trainer như toàn giác đã làm, để các chỗ ẩn theo vai trò ở giao
// diện (nút Thu tiền, menu tài chính...) không hiện nhầm cho PT.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/),
  grab(/function canonicalRole\(value\) \{[\s\S]*?\n\}/),
].join('\n'));

check('canonicalRole dấu tổ hợp', () => {
  if (canonicalRole('tra\u0301iner') !== 'trainer') throw new Error('tra\u0301iner không về trainer: ' + canonicalRole('tra\u0301iner'));
  if (canonicalRole('adm\u0301in') !== 'admin') throw new Error('adm\u0301in không về admin');
  if (canonicalRole('ＴＲＡＩＮＥＲ') !== 'trainer') throw new Error('toàn giác không về trainer');
  if (canonicalRole('trainer\u200b') !== 'trainer') throw new Error('zero-width không về trainer');
  if (canonicalRole('manager') !== '') throw new Error('vai trò lạ phải về rỗng');
  if (canonicalRole('staff') !== 'staff') throw new Error('staff đổi oan');
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK');
