// Vòng 81: form Đổi gói không mặc định chọn chính gói cũ (server từ
// chối "trùng gói cũ"), bảng đăng ký không hiện bảo lưu/mở bảo lưu cho
// cửa sổ bảo lưu chưa bắt đầu hoặc gói đã hết hạn.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}

check('đổi gói mặc định khác gói cũ', () => {
  const fn = src.match(/function changeSubscription\(id\) \{[\s\S]*?\n\}/);
  if (!fn) throw new Error('không thấy changeSubscription');
  if (!/legacyId\(p\.id\) !== legacyId\(s\.plan_id\)/.test(fn[0])) {
    throw new Error('form Đổi gói vẫn mặc định chọn gói đầu tiên, có thể trùng gói cũ');
  }
});

check('bảng đăng ký bảo lưu xét frozen_from và hết hạn', () => {
  const render = src.match(/function renderSubscriptions\(\) \{[\s\S]*?\n\}/);
  if (!render) throw new Error('không thấy renderSubscriptions');
  if (!render[0].includes('frozen_from')) {
    throw new Error('cửa sổ bảo lưu tương lai vẫn hiện đang bảo lưu + nút Mở bảo lưu');
  }
  if (!/queued \? 'pending' : expired \? 'expired' : frozen/.test(render[0])) {
    throw new Error('gói xếp hàng/hết hạn có frozen_until tương lai vẫn hiện badge bảo lưu');
  }
});

if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit81 JS OK');
