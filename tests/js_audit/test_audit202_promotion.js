// Vòng 202: form sửa khuyến mại số liệu rác/gói không hợp lệ không được
// lặng lẽ bật lại chương trình với số đã kẹp trần/mọi gói khi chỉ sửa
// tên: form phải cảnh báo và bỏ tick sẵn "Bật chương trình", quản trị
// viên kiểm tra số liệu/gói rồi tự tick mới chạy lại. Chương trình
// thường/form thêm mới vẫn tick sẵn như cũ.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); console.log('PASS ' + name); } catch (e) { failures.push(name + ': ' + e.message); console.log('FAIL ' + name + ' :: ' + e.message); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOptional(re) { const m = src.match(re); return m ? m[0] : ''; }
function assert(cond, msg) { if (!cond) throw new Error(msg || 'sai'); }

const state = {
  plans: [
    { id: 1, name: '1 tháng', price_vnd: 300000, duration_months: 1, is_active: 1 },
    { id: 2, name: '3 tháng', price_vnd: 600000, duration_months: 3, is_active: 1 },
  ],
  promotions: [], members: [], subscriptions: [],
};

eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/),
  grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^}]+\}/),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grabOptional(/function promotionEnumKey[^]+?\n\}/),
  grabOptional(/function promotionBenefitType[\s\S]*?\n\}/),
  grabOptional(/function promotionAppliesTo[\s\S]*?\n\}/),
  grabOptional(/function promotionNumber[\s\S]*?\n\}/),
  grab(/function legacyDateText\(value\) \{[\s\S]*?\n\}/),
  grab(/function planDisplayName\(plan\) \{[\s\S]*?\n\}/),
  grab(/function planOptionsWithAll\(selected = '', selectedLabel = ''\) \{[\s\S]*?\n\}/),
  grab(/function promotionForm\(promotion = \{\}\) \{[\s\S]*?\n\}/),
].join('\n'));

const base = {
  id: 5, name: 'KM', start_date: '2026-12-01', end_date: '2026-12-31',
  plan_id: null, plan_name: null, plan_usable: true,
  benefit_type: 'discount_percent', discount_value: 10, bonus_days: 0,
  applies_to: 'all', usage_limit: null, is_active: 1,
  values_valid: true, status: 'active', version: 1,
};
function activeChecked(html) {
  const m = html.match(/<input name="is_active"[^>]*>/);
  assert(m, 'không thấy ô is_active');
  return /checked/.test(m[0]);
}

check('J1 chuong trinh thuong van tick san, khong canh bao', () => {
  const html = promotionForm({ ...base });
  assert(activeChecked(html), 'phải tick sẵn');
  assert(!html.includes('không hợp lệ nên đang tạm tắt'), 'không cảnh báo oan');
});

check('J2 form them moi tick san', () => {
  const html = promotionForm();
  assert(activeChecked(html), 'form mới phải tick sẵn');
});

check('J3 so lieu rac values_valid=false: bo tick + canh bao', () => {
  const html = promotionForm({ ...base, discount_value: 100, values_valid: false, status: 'inactive' });
  assert(!activeChecked(html), 'không được tick sẵn chương trình rác');
  assert(html.includes('không hợp lệ nên đang tạm tắt'), 'phải có cảnh báo');
});

check('J4 goi khong hop le plan_usable=false plan_id null: bo tick + canh bao', () => {
  const html = promotionForm({ ...base, plan_name: '(gói không hợp lệ)', plan_usable: false, values_valid: false, status: 'inactive' });
  assert(!activeChecked(html), 'không được tick sẵn');
  assert(html.includes('không hợp lệ nên đang tạm tắt'), 'phải có cảnh báo');
});

check('J5 goi da xoa cung khong con trong danh sach: bo tick + canh bao', () => {
  const html = promotionForm({ ...base, plan_id: 99, plan_name: '(gói đã xóa)', plan_usable: false });
  assert(!activeChecked(html), 'không được tick sẵn khi gói đã mất');
  assert(html.includes('không hợp lệ nên đang tạm tắt'), 'phải có cảnh báo');
  assert(html.includes('value="99" selected'), 'vẫn giữ option gói cũ để không lặng lẽ thành mọi gói');
});

check('J6 chuong trinh tat san van khong tick', () => {
  const html = promotionForm({ ...base, is_active: 0, status: 'inactive' });
  assert(!activeChecked(html), 'đã tắt thì không tick');
});

if (failures.length) { console.log('FAILURES: ' + failures.join(' | ')); process.exit(1); }
console.log('ALL PASS');
