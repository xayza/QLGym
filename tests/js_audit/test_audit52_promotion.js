// Vòng 52: khuyến mại phía giao diện — đổi gói giữ được khuyến mại giới
// hạn suất của chính gói cũ, form có ô giới hạn suất, tặng ngày mặc định
// cho thành viên mới khi người làm tự đổi loại ưu đãi.
const fs = require('fs');
function subscriptionEndDate() { return ''; }
function localDateText() { return ''; }
function promotionValue() { return 0; }
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const finiteNumber = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? n : 0; };
const inFlightActions = new Set();
async function runActionOnce(key, action) { if (inFlightActions.has(key)) return undefined; inFlightActions.add(key); try { return await action(); } finally { inFlightActions.delete(key); } }
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const state = {
  promotions: [
    { id: 1, name: 'HetSuatCuaMinh', status: 'active', plan_id: null, applies_to: 'new_member', benefit_type: 'bonus_days', bonus_days: 7, usage_limit: 1, usage_exhausted: true, used_count: 1 },
    { id: 2, name: 'ConSuat', status: 'active', plan_id: null, applies_to: 'all', benefit_type: 'discount_percent', discount_value: 10, usage_limit: 5, usage_exhausted: false, used_count: 1 },
  ],
  subscriptions: [{ member_id: 9, promotion_id: 1, status: 'active' }],
  plans: [{ id: 5, price_vnd: 300000, duration_months: 1 }],
};
function esc(s) { return String(s ?? ''); }
function money(v) { return `${v}đ`; }
function planOptionsWithAll() { return '<option value="">Tất cả gói</option>'; }
eval([
  grab(/function promotionBenefit\(promotion\) \{[\s\S]*?\n\}/),
  grab(/function promotionAudienceLabel\(promotion\) \{[\s\S]*?\n\}/),
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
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
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/function planIsActive\(plan\) \{[\s\S]*?\n\}/),
  grab(/function memberIsNew\(memberId\) \{[\s\S]*?\n\}/),
  grab(/function eligiblePromotions\(memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function promotionValue\(promotion, plan\) \{[\s\S]*?\n\}/),
  grab(/function bestPromotionId\(memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function promotionOptions\(selected = '', memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function promotionForm\(promotion = \{\}\) \{[\s\S]*?\n\}/),
  grab(/function togglePromotionFields\(select[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function normalizePromotion\(data\) \{[^\n]+/),
].join('\n'));

check('đổi gói vẫn chọn được khuyến mại hết suất của chính gói cũ', () => {
  const ids = eligiblePromotions(9, 5, 1).map((p) => p.id);
  if (!ids.includes(1)) throw new Error('thiếu id 1: ' + ids);
  const html = promotionOptions('', 9, 5, 1);
  if (!html.includes('value="1"')) throw new Error('options thiếu id 1');
});
check('không giữ suất thì khuyến mại hết suất vẫn bị loại', () => {
  const ids = eligiblePromotions(9, 5).map((p) => p.id);
  if (ids.includes(1)) throw new Error('vẫn còn id 1: ' + ids);
});
check('form khuyến mại có ô giới hạn suất và normalize gửi đúng', () => {
  const html = promotionForm({ usage_limit: 10 });
  if (!html.includes('name="usage_limit"')) throw new Error('thiếu ô usage_limit');
  if (!html.includes('value="10"')) throw new Error('không hiện giới hạn đã lưu');
  const data = normalizePromotion({ plan_id: '', discount_value: '10', bonus_days: '0', benefit_type: 'discount_percent', usage_limit: '' });
  if (data.usage_limit !== null) throw new Error('trống phải là null: ' + data.usage_limit);
  const data2 = normalizePromotion({ plan_id: '', discount_value: '10', bonus_days: '0', benefit_type: 'discount_percent', usage_limit: '3' });
  if (data2.usage_limit !== 3) throw new Error('phải là 3: ' + data2.usage_limit);
});
check('đổi loại sang tặng ngày thì đối tượng mặc định thành viên mới', () => {
  const applies = { value: 'all', dataset: {} };
  const form = {
    querySelector(sel) {
      if (sel.includes('applies_to')) return applies;
      return { style: {}, textContent: '' };
    },
  };
  togglePromotionFields({ value: 'bonus_days', closest: () => form }, true);
  if (applies.value !== 'new_member') throw new Error('applies_to=' + applies.value);
});
check('mở form sửa không tự đổi đối tượng đã lưu', () => {
  const applies = { value: 'all', dataset: {} };
  const form = {
    querySelector(sel) {
      if (sel.includes('applies_to')) return applies;
      return { style: {}, textContent: '' };
    },
  };
  togglePromotionFields({ value: 'bonus_days', closest: () => form });
  if (applies.value !== 'all') throw new Error('applies_to=' + applies.value);
});
check('nhật ký khuyến mại có nhãn tiếng Việt', () => {
  for (const action of ['create_promotion', 'update_promotion', 'delete_promotion']) {
    if (!src.includes(action + ':')) throw new Error('thiếu nhãn ' + action);
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit52 promotion');
