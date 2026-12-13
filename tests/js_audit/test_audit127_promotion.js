// Vòng 127: khuyến mại benefit/applies lạ không vào danh sách chọn,
// chương trình gắn gói không tồn tại không hiện "Tất cả gói", mức
// ưu đãi hiện đúng trần như server.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOptional(re) { const m = src.match(re); return m ? m[0] : ''; }

check('khuyến mại lạ/gói mất/trần ưu đãi', () => {
  const tables = {};
  const state = {
    user: { role: 'admin' },
    plans: [{ id: 1, name: '1 tháng', price_vnd: 300000, duration_months: 1, is_active: 1 }],
    promotions: [
      { id: 1, name: 'Benefit lạ', plan_id: null, plan_name: null, benefit_type: 'gift_plan', discount_value: 0, bonus_days: 30, applies_to: 'all', status: 'active', usage_exhausted: false },
      { id: 2, name: 'Applies lạ', plan_id: null, plan_name: null, benefit_type: 'discount_percent', discount_value: 10, bonus_days: 0, applies_to: 'vip', status: 'active', usage_exhausted: false },
      { id: 3, name: 'Gói mất', plan_id: 99999, plan_name: null, benefit_type: 'bonus_days', discount_value: 0, bonus_days: 99999, applies_to: 'all', status: 'active', usage_exhausted: false, start_date: '2026-01-01', end_date: '2026-12-31' },
      { id: 4, name: 'Giảm âm', plan_id: null, plan_name: null, benefit_type: 'discount_fixed', discount_value: -50000, bonus_days: 0, applies_to: 'all', status: 'active', usage_exhausted: false },
    ],
    members: [],
    subscriptions: [],
  };
  function $(selector) {
    if (!tables[selector]) tables[selector] = { innerHTML: '' };
    return tables[selector];
  }
  eval([
    grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/function legacyBool[\s\S]*?\n\}/),
    grab(/function planIsActive[\s\S]*?\n\}/),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const money = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grab(/const finiteNumber = [^\n]+/),
    grabOptional(/function legacyId\(value\) \{[^\n]+\}/),
    grabOptional(/function legacyDateText[\s\S]*?\n\}/),
    grabOptional(/function planDisplayName[\s\S]*?\n\}/),
    grab(/function esc\(value\) \{[\s\S]*?\n\}/),
    grabOptional(/function promotionEnumKey[^\n]+/),
    grabOptional(/function promotionBenefitType[\s\S]*?\n\}/),
    grabOptional(/function promotionAppliesTo[\s\S]*?\n\}/),
    grabOptional(/function promotionStatusValue[\s\S]*?\n\}/),
    grabOptional(/function promotionDisplayName[\s\S]*?\n\}/),
    grabOptional(/function promotionNumber[\s\S]*?\n\}/),
    grab(/function promotionBadge\(status\) \{[\s\S]*?\n\}/),
    grab(/function promotionBenefit\(promotion\) \{[\s\S]*?\n\}/),
    grab(/function table\(el, headers, rows\) \{[\s\S]*?\n\}/),
    grab(/function renderPromotions\(\) \{[\s\S]*?\n\}/),
    grab(/function promotionAudienceLabel\(promotion\) \{[\s\S]*?\n\}/),
    grab(/function memberIsNew\(memberId\) \{[\s\S]*?\n\}/),
    grab(/function eligiblePromotions\(memberId = '', planId = '', keepPromotionId = ''\) \{[\s\S]*?\n\}/),
    grab(/function promotionValue\(promotion, plan\) \{[\s\S]*?\n\}/),
    grab(/function bestPromotionId\(memberId = '', planId = '', keepPromotionId = ''\) \{[\s\S]*?\n\}/),
    grab(/function promotionOptions\(selected = '', memberId = '', planId = '', keepPromotionId = ''\) \{[\s\S]*?\n\}/),
  ].join('\n'));

  const eligibleIds = eligiblePromotions('', 1).map((p) => p.id);
  if (eligibleIds.includes(1) || eligibleIds.includes(2)) {
    throw new Error('chương trình lạ vẫn chọn được: ' + eligibleIds);
  }
  renderPromotions();
  const html = tables['#promotionsTable'].innerHTML;
  if (!html.includes('(gói đã xóa)')) {
    throw new Error('gói áp dụng không tồn tại không báo đã xóa: ' + html.slice(0, 1800));
  }
  if (promotionBenefit(state.promotions[2]) !== 'Tặng thêm 3650 ngày tập') {
    throw new Error('bonus vượt trần hiện sai: ' + promotionBenefit(state.promotions[2]));
  }
  if (promotionBenefit(state.promotions[3]) !== 'Giảm 0đ') {
    throw new Error('giảm âm hiện sai: ' + promotionBenefit(state.promotions[3]));
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit127 promotion');
