// Vòng 142: benefit/applies dấu phân cách/camelCase là loại thật như
// server, giảm tiền cố định vượt trần hiện đúng trần, khuyến mại đã
// cũ không mở modal lượt dùng rỗng/xóa id 0.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOptional(re) { const m = src.match(re); return m ? m[0] : ''; }

check('khuyến mại biến thể/trần/đã cũ', () => {
  const toasts = [];
  const modals = [];
  const state = {
    user: { role: 'admin' },
    plans: [{ id: 1, name: '1 tháng', price_vnd: 300000, duration_months: 1, is_active: 1 }],
    promotions: [
      { id: 1, name: 'Separator', plan_id: null, benefit_type: 'discount-fixed', discount_value: 100000, bonus_days: 0, applies_to: 'new-member', status: 'active', usage_exhausted: false },
      { id: 2, name: 'Camel', plan_id: null, benefit_type: 'bonusDays', discount_value: 0, bonus_days: 7, applies_to: 'newMember', status: 'active', usage_exhausted: false },
      { id: 3, name: 'Huge', plan_id: null, benefit_type: 'discount_fixed', discount_value: 10000000000000, bonus_days: 0, applies_to: 'all', status: 'inactive', usage_exhausted: false },
    ],
    members: [],
    subscriptions: [],
  };
  function toast(message, isError) { toasts.push([message, isError]); }
  function openModal(title) { modals.push(title); }
  function confirm() { return true; }
  const apiCalls = [];
  function api(path) { apiCalls.push(path); return Promise.resolve({}); }
  function reloadAfterAction() { return Promise.resolve(); }
  function runActionOnce(key, fn) { return fn(); }
  eval([
    grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
    grab(/function legacyBool[\s\S]*?\n\}/),
    grab(/const legacyNumber = [^\n]+/),
    grab(/const money = [^\n]+/),
    grab(/const nonnegativeInt = [^\n]+/),
    grabOptional(/function legacyId\(value\) \{[^\n]+\}/),
    grab(/function esc\(value\) \{[\s\S]*?\n\}/),
    grabOptional(/function promotionEnumKey[^\n]+/),
    grabOptional(/function promotionBenefitType[\s\S]*?\n\}/),
    grabOptional(/function promotionAppliesTo[\s\S]*?\n\}/),
    grabOptional(/function promotionStatusValue[\s\S]*?\n\}/),
    grabOptional(/function promotionDisplayName[\s\S]*?\n\}/),
    grabOptional(/function promotionNumber[\s\S]*?\n\}/),
    grab(/function promotionBenefit\(promotion\) \{[\s\S]*?\n\}/),
    grab(/function promotionAudienceLabel\(promotion\) \{[\s\S]*?\n\}/),
    grab(/function memberIsNew\(memberId\) \{[\s\S]*?\n\}/),
    grab(/function eligiblePromotions\(memberId = '', planId = '', keepPromotionId = ''\) \{[\s\S]*?\n\}/),
    grab(/function openPromotionUsage\(promotionId\) \{[\s\S]*?\n\}/),
    grab(/async function deletePromotion\(id\) \{[^\n]+\}/),
  ].join('\n'));

  const eligibleIds = eligiblePromotions('', 1).map((p) => p.id);
  if (!eligibleIds.includes(1) || !eligibleIds.includes(2)) {
    throw new Error('chương trình biến thể không chọn được: ' + eligibleIds);
  }
  if (promotionBenefit(state.promotions[0]) !== 'Giảm 100.000đ') {
    throw new Error('benefit dấu phân cách hiện sai: ' + promotionBenefit(state.promotions[0]));
  }
  if (promotionAudienceLabel(state.promotions[1]) !== 'thành viên mới') {
    throw new Error('applies camelCase hiện sai: ' + promotionAudienceLabel(state.promotions[1]));
  }
  if (promotionBenefit(state.promotions[2]) !== 'Giảm 1.000.000.000.000đ') {
    throw new Error('giảm cố định vượt trần hiện sai: ' + promotionBenefit(state.promotions[2]));
  }
  openPromotionUsage(99999);
  if (modals.length) {
    throw new Error('khuyến mại đã cũ vẫn mở modal lượt dùng: ' + modals);
  }
  if (!toasts.some(([message]) => String(message).includes('Làm mới'))) {
    throw new Error('khuyến mại đã cũ không báo làm mới: ' + JSON.stringify(toasts));
  }
  deletePromotion(99999);
  if (apiCalls.length) {
    throw new Error('khuyến mại đã cũ vẫn gọi xóa: ' + apiCalls);
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit142 promotion');
