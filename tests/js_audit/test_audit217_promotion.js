// Vòng 217 — khuyến mại: enum/status/is_active tiếng Việt và dấu tổ
// hợp khớp server, tên ký hiệu giữ nguyên.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) {
  const m = src.match(re);
  if (!m) throw new Error('missing ' + re);
  return m[0];
}
const state = {
  plans: [{ id: 1, name: '1 tháng', price_vnd: 300000, duration_months: 1, is_active: 1 }],
  promotions: [], members: [], subscriptions: [],
};
eval([
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/),
  grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = \(value\) => \{[^\n]+\};/)
    .replace('const legacyNumber', 'var legacyNumber'),
  grab(/const nonnegativeInt = \(value\) => \{[^\n]+\};/)
    .replace('const nonnegativeInt', 'var nonnegativeInt'),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function esc\(value\) \{[\s\S]*?\n\}/),
  grab(/function promotionEnumKey\(value\) \{[^\n]+\}/),
  grab(/function promotionBenefitType\(promotion\) \{[^\n]+\}/),
  grab(/function promotionAppliesTo\(promotion\) \{[^\n]+\}/),
  grab(/function promotionStatusValue\(promotion\) \{[^\n]+\}/),
  grab(/function promotionDisplayName\(promotion\) \{[^\n]+\}/),
  grab(/function promotionNumber\(value\) \{[\s\S]*?\n\}/),
  grab(/function promotionBadge\(status\) \{[\s\S]*?\n\}/),
  grab(/function promotionBenefit\(promotion\) \{[\s\S]*?\n\}/),
  grab(/function memberIsNew\(memberId\) \{[\s\S]*?\n\}/),
  grab(/function eligiblePromotions\(memberId = '', planId = '', keepPromotionId = ''\) \{[\s\S]*?\n\}/),
  grab(/function promotionValue\(promotion, plan\) \{[\s\S]*?\n\}/),
  grab(/function bestPromotionId\(memberId = '', planId = '', keepPromotionId = ''\) \{[\s\S]*?\n\}/),
].join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

check('symbol name', promotionDisplayName({ name: '⭐' }), '⭐');
check('benefit vn percent', promotionBenefitType({ benefit_type: 'giảm phần trăm' }), 'discount_percent');
check('benefit vn label', promotionBenefitType({ benefit_type: 'Giảm theo %' }), 'discount_percent');
check('benefit vn fixed', promotionBenefitType({ benefit_type: 'giảm tiền cố định' }), 'discount_fixed');
check('benefit vn bonus', promotionBenefitType({ benefit_type: 'tặng thêm ngày tập' }), 'bonus_days');
check('benefit combining', promotionBenefitType({ benefit_type: 'discount_perce\u0301nt' }), 'discount_percent');
check('applies all vn', promotionAppliesTo({ applies_to: 'mọi đăng ký' }), 'all');
check('applies new vn', promotionAppliesTo({ applies_to: 'hội viên mới' }), 'new_member');
check('applies renewal vn', promotionAppliesTo({ applies_to: 'chỉ thành viên gia hạn' }), 'renewal');
check('applies combining', promotionAppliesTo({ applies_to: 'rene\u0301wal' }), 'renewal');
check('benefit garbage guard', promotionBenefitType({ benefit_type: 'giảm gì đó' }), 'giảm gì đó');
check('status dang chay', promotionStatusValue({ status: 'đang chạy' }), 'active');
check('status sap chay', promotionStatusValue({ status: 'sắp chạy' }), 'upcoming');
check('status het han', promotionStatusValue({ status: 'hết hạn' }), 'expired');
check('status tam dung', promotionStatusValue({ status: 'tạm dừng' }), 'inactive');
check('status unknown guard', promotionStatusValue({ status: 'lạ' }), 'la');
check('badge dang chay', promotionBadge('đang chạy').includes('Đang chạy'), true);
check('legacyBool dang chay', legacyBool('đang chạy'), true);
check('legacyBool dang ap dung', legacyBool('đang áp dụng'), true);
check('legacyBool da ket thuc', legacyBool('đã kết thúc'), false);
check('benefit text vn', promotionBenefit({ benefit_type: 'giảm phần trăm', discount_value: 10 }), 'Giảm 10%');

state.promotions = [{
  id: 9, name: '⭐', status: 'đang chạy', benefit_type: 'tặng thêm ngày tập',
  bonus_days: 7, applies_to: 'hội viên mới', plan_id: null,
  usage_exhausted: false,
}];
check('eligible vn promo', eligiblePromotions('', 1).length, 1);
check('best vn promo', bestPromotionId('', 1), 9);

if (failed) process.exit(1);
console.log('audit217 promotion OK');
