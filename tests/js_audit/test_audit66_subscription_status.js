// Vòng 66: bảng đăng ký/hồ sơ hiện đúng trạng thái gói xếp hàng, hết
// hạn, đã hủy (không "Đang tập"/"xếp hàng" sai), nút Bảo lưu/Chuyển
// nhượng ẩn khi gói hết hạn/hết buổi, danh sách hội viên dùng gói
// không hiện nút Gia hạn cho gói đã hủy/đổi.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}

check('bảng đăng ký badge xếp hàng/hết hạn', () => {
  const render = src.match(/function renderSubscriptions\(\) \{[\s\S]*?\n\}/);
  if (!render) throw new Error('không thấy renderSubscriptions');
  if (!render[0].includes("'pending'")) {
    throw new Error('gói xếp hàng vẫn hiện badge Đang tập');
  }
  if (!render[0].includes("'expired'")) {
    throw new Error('gói hết hạn vẫn hiện badge Đang tập');
  }
});

check('bảng đăng ký ẩn bảo lưu/chuyển nhượng khi hết hạn/hết buổi', () => {
  const render = src.match(/function renderSubscriptions\(\) \{[\s\S]*?\n\}/);
  if (!render) throw new Error('không thấy renderSubscriptions');
  if (!/exhausted/.test(render[0])) {
    throw new Error('chưa xét hết buổi khi hiện nút bảo lưu/chuyển nhượng');
  }
});

check('hồ sơ nhãn gói đã hủy xếp hàng/hết hạn đúng', () => {
  const list = src.match(/const subscriptionList = [\s\S]*?(?=\n  const invoiceList =)/);
  if (!list) throw new Error('không thấy subscriptionList');
  if (!list[0].includes("status !== 'active'")) {
    throw new Error('gói đã hủy bắt đầu tương lai vẫn hiện xếp hàng');
  }
  if (!list[0].includes('Hết hạn')) {
    throw new Error('gói hết hạn trong hồ sơ vẫn hiện Đang tập');
  }
});

check('hội viên dùng gói không gia hạn gói đã hủy/đổi', () => {
  const fn = src.match(/function openPlanMembers\(planId\) \{[\s\S]*?\n\}/);
  if (!fn) throw new Error('không thấy openPlanMembers');
  if (!fn[0].includes("subscriptionStatus(s.status) === 'active'")) {
    throw new Error('nút Gia hạn hiện cả cho gói đã hủy/đổi');
  }
});

if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
console.log('audit66 JS OK');
