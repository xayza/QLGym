// Vòng 87: nhãn nhật ký cho xuất dữ liệu CSV.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

check('nhãn nhật ký export_data vòng 87', () => {
  const auditActionText = eval('(' + grab(/const auditActionText = \{[\s\S]*?\n\}/).replace('const auditActionText = ', '') + ')');
  if (auditActionText.export_data !== 'Xuất dữ liệu CSV') {
    throw new Error('thiếu/sai nhãn export_data: ' + auditActionText.export_data);
  }
});
if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit87 JS OK');
