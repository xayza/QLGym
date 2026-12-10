// Vòng 60: huy hiệu gói phổ biến hiện số lượt đăng ký, không ghi thành
// số hội viên (một người gia hạn nhiều lần không phải nhiều hội viên).
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}

check('huy hiệu gói phổ biến là lượt đăng ký', () => {
  const popular = src.match(/popularEl\.innerHTML[\s\S]*?\n  \}/);
  if (!popular) throw new Error('không tìm thấy khối gói phổ biến');
  if (popular[0].includes('${p.total} HV')) {
    throw new Error('số lượt đăng ký bị ghi thành số hội viên');
  }
  if (!popular[0].includes('${nonnegativeInt(p.total)} lượt')) {
    throw new Error('huy hiệu chưa ghi lượt đăng ký');
  }
});

if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit60 JS OK');
