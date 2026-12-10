// Vòng 72: nhãn nhật ký cho đăng nhập thành công/đăng xuất/truy cập trái quyền.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

check('nhãn nhật ký auth vòng 72', () => {
  const auditActionText = eval('(' + grab(/const auditActionText = \{[\s\S]*?\n\}/).replace('const auditActionText = ', '') + ')');
  for (const action of ['login_success', 'logout', 'access_denied']) {
    if (!auditActionText[action]) throw new Error('thiếu nhãn ' + action);
  }
});
if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit72 JS OK');
