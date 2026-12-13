// Vòng 82: khuyến mại phía giao diện — người bán đã chuyển nhượng gói
// không còn là thành viên mới (API cờ has_previous_subscription) nên
// preview không hiện khuyến mại người mới mà server từ chối; giá trị
// khuyến mại đời cũ vượt trần/âm không làm preview phải thu âm.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const state = {
  promotions: [
    { id: 1, name: 'NguoiMoi', status: 'active', plan_id: null, applies_to: 'new_member', benefit_type: 'discount_percent', discount_value: 20, bonus_days: 0, usage_limit: null, usage_exhausted: false },
    { id: 2, name: 'GiaHan', status: 'active', plan_id: null, applies_to: 'renewal', benefit_type: 'discount_percent', discount_value: 10, bonus_days: 0, usage_limit: null, usage_exhausted: false },
  ],
  subscriptions: [],
  plans: [{ id: 1, name: '1 tháng', price_vnd: 300000, duration_months: 1, is_active: 1 }],
  members: [
    { id: 9, full_name: 'BanGoi', code: 'HV0009', has_previous_subscription: true },
    { id: 10, full_name: 'Moi', code: 'HV0010', has_previous_subscription: false },
  ],
};
eval([
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/const finiteNumber = [^\n]+/),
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
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/function planIsActive\(plan\) \{[\s\S]*?\n\}/),
  grab(/function memberIsNew\(memberId\) \{[\s\S]*?\n\}/),
  grab(/function eligiblePromotions\(memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function promotionValue\(promotion, plan\) \{[\s\S]*?\n\}/),
  grab(/function bestPromotionId\(memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
].join('\n'));

check('người bán chuyển nhượng không còn là thành viên mới', () => {
  if (memberIsNew(9)) throw new Error('seller vẫn bị coi là người mới');
  if (!memberIsNew(10)) throw new Error('hội viên mới bị coi là đã đăng ký');
  const eligible = eligiblePromotions(9, 1).map((p) => p.id);
  if (eligible.includes(1)) throw new Error('preview hiện KM người mới cho seller');
  if (!eligible.includes(2)) throw new Error('preview thiếu KM gia hạn cho seller');
});

check('giá trị khuyến mại đời cũ không làm phải thu âm', () => {
  const plan = state.plans[0];
  const over = promotionValue(
    { benefit_type: 'discount_percent', discount_value: 150 }, plan);
  if (over > plan.price_vnd) throw new Error(`giảm 150% = ${over}`);
  const negative = promotionValue(
    { benefit_type: 'bonus_days', bonus_days: -7 }, plan);
  if (negative < 0) throw new Error(`tặng ngày âm = ${negative}`);
  const fixed = promotionValue(
    { benefit_type: 'discount_fixed', discount_value: -5000 }, plan);
  if (fixed < 0) throw new Error(`giảm cố định âm = ${fixed}`);
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK test_audit82_promotion');
