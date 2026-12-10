// Vòng 76: xuất CSV xong sau đăng xuất không tải file của phiên cũ;
// đăng xuất xóa cả form DAHAHI (domain/app key/mã thiết bị).
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}

check('exportCsv xét token phiên trước khi tải', () => {
  const match = src.match(/async function exportCsv[\s\S]*?\n\}/);
  if (!match) throw new Error('không tìm thấy exportCsv');
  if (!match[0].includes('const token = state.token')
      || !match[0].includes('state.token !== token')) {
    throw new Error('exportCsv không khóa theo token phiên lúc bấm xuất');
  }
});

check('logout xóa form DAHAHI', () => {
  const match = src.match(/function logout\(\) \{[\s\S]*?\n\}/);
  if (!match) throw new Error('không tìm thấy logout');
  if (!match[0].includes('dahahiForm?.reset?.()')
      && !match[0].includes("querySelectorAll('input')")) {
    throw new Error('logout chưa xóa giá trị form DAHAHI');
  }
});

if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit76 JS OK');
