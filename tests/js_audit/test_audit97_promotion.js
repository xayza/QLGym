// Vòng 97: khuyến mại đời cũ phía giao diện — benefit_type/applies_to
// rác không hiện thành tặng ngày/mọi đăng ký, form sửa giữ nguyên giá
// trị lạ để server báo lỗi thay vì lặng lẽ đổi loại ưu đãi/đối tượng,
// is_active dạng chuỗi 'false' không hiện checkbox đang bật.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const state = { plans: [], promotions: [], members: [], subscriptions: [] };
const money = (v) => `${Number(v || 0)}đ`;
const nonnegativeInt = (v) => Math.max(Math.trunc(Number(v) || 0), 0);
eval([
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function promotionEnumKey[^\n]+/),
  grab(/function promotionBenefitType[^\n]+/),
  grab(/function promotionAppliesTo[^\n]+/),
  grab(/function promotionStatusValue[^\n]+/),
  grab(/function promotionDisplayName[^\n]+/),
  grab(/function promotionNumber\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyDateText[\s\S]*?\n\}/),
  grab(/function subscriptionStatus[\s\S]*?\n\}/),
  grab(/function planDisplayName[\s\S]*?\n\}/),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function promotionBenefit\(promotion\) \{[\s\S]*?\n\}/),
  grab(/function promotionAudienceLabel\(promotion\) \{[\s\S]*?\n\}/),
  grab(/function planOptionsWithAll\(selected = '', selectedLabel = ''\) \{[\s\S]*?\n\}/),
  grab(/function promotionForm\(promotion = \{\}\) \{[\s\S]*?\n\}/),
].join('\n'));

check('benefit/applies rác không hiện sai', () => {
  const benefit = promotionBenefit(
    { benefit_type: 'gift_plan', bonus_days: 30, discount_value: 20 });
  if (benefit.includes('Tặng thêm')) {
    throw new Error(`benefit rác hiện tặng ngày: ${benefit}`);
  }
  const audience = promotionAudienceLabel({ applies_to: 'vip' });
  if (audience === 'mọi đăng ký') {
    throw new Error('applies rác hiện mọi đăng ký');
  }
});

check('form sửa giữ giá trị lạ, không lặng lẽ đổi', () => {
  const html = promotionForm({
    name: 'Cu', start_date: '2026-12-01', end_date: '2026-12-31',
    benefit_type: 'gift_plan', applies_to: 'vip', is_active: 'false',
    discount_value: 20, bonus_days: 30, usage_limit: '', version: 1,
  });
  if (!html.includes('value="gift_plan" selected')) {
    throw new Error('form không giữ benefit_type lạ');
  }
  if (!html.includes('value="vip" selected')) {
    throw new Error('form không giữ applies_to lạ');
  }
  if (/name="is_active"[^>]*checked/.test(html)) {
    throw new Error("is_active 'false' vẫn hiện đang bật");
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit97_promotion');
