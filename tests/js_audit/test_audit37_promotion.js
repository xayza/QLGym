// Vòng 37: khuyến mại phía giao diện — suất usage_limit đã hết không được
// tự chọn (server sẽ từ chối đăng ký), gia hạn đổi gói phải làm mới danh
// sách khuyến mại, nhãn tặng ngày không ghi cứng "cho người mới".
const fs = require('fs');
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

const today = new Date();
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const state = {
  promotions: [
    { id: 1, name: 'HetSuat', status: 'active', plan_id: null, applies_to: 'all', benefit_type: 'discount_percent', discount_value: 50, usage_limit: 1, usage_exhausted: true },
    { id: 2, name: 'ConSuat', status: 'active', plan_id: null, applies_to: 'all', benefit_type: 'discount_percent', discount_value: 10, usage_limit: 5, usage_exhausted: false },
    { id: 3, name: 'TangNgayGiaHan', status: 'active', plan_id: null, applies_to: 'renewal', benefit_type: 'bonus_days', bonus_days: 7 },
  ],
  subscriptions: [{ member_id: 9, promotion_id: 1, status: 'active', end_date: iso(new Date(today.getTime() + 86400000)) }],
  plans: [{ id: 5, price_vnd: 300000, duration_months: 1 }],
};
function esc(s) { return String(s ?? ''); }
function money(v) { return `${v}đ`; }
eval([
  grab(/function promotionBenefit\(promotion\) \{[\s\S]*?\n\}/),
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
].join('\n'));

check('khuyến mại hết suất không nằm trong danh sách chọn được', () => {
  const ids = eligiblePromotions(9, 5).map((p) => p.id);
  if (ids.includes(1)) throw new Error('vẫn còn id 1: ' + ids);
});
check('tự chọn ưu đãi tốt nhất bỏ qua khuyến mại hết suất', () => {
  const best = bestPromotionId(9, 5);
  if (best === 1) throw new Error('chọn khuyến mại hết suất');
});
check('nhãn tặng ngày không ghi cứng cho người mới', () => {
  const label = promotionBenefit(state.promotions[2]);
  if (label.includes('người mới')) throw new Error(label);
  if (!label.includes('7')) throw new Error(label);
});
check('gia hạn đổi gói làm mới danh sách khuyến mại', () => {
  const renew = grab(/function renewSubscription\(id\) \{[^\n]+/);
  if (!/onchange="[^"]*promotion_id[^"]*promotionOptions/.test(renew)) {
    throw new Error('select gói gia hạn không refresh khuyến mại');
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit37 promotion');
