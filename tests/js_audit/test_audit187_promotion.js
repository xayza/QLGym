// Vòng 187: khuyến mại sâu lần mười hai (nhóm 6) — bestPromotionId khi giá
// trị quy đổi làm tròn về 0 thì chương trình đứng trước thắng, sentinel
// 'none' không chọn khuyến mại nào, lựa chọn tường minh promo giá trị 0
// được giữ, plan_id 0/"0" đời cũ là mọi gói, preview hết hạn kẹp cuối
// tháng + ngày tặng, normalizePromotion dọn ô của loại còn lại.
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
  user: { role: 'admin' },
  plans: [
    { id: 1, name: '1 tháng', price_vnd: 10, duration_months: 1, is_active: 1 },
    { id: 2, name: '2 tháng', price_vnd: 300000, duration_months: 2, is_active: 1 },
  ],
  promotions: [],
  members: [],
  subscriptions: [],
};

eval([
  grab(/function cleanLegacyText[\s\S]*?\n\}/),
  grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const money = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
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
  grab(/function promotionValue\(promotion, plan\) \{[\s\S]*?\n\}/),
  grab(/function bestPromotionId\(memberId = '', planId = '', keepPromotionId = ''\) \{[\s\S]*?\n\}/),
  grab(/function promotionOptions\(selected = '', memberId = '', planId = '', keepPromotionId = ''\) \{[\s\S]*?\n\}/),
  grab(/function normalizePromotion\(data\) \{[^\n]+\}/),
  grab(/function localDateText\(d\) \{[\s\S]*?\n\}/),
  grab(/function subscriptionEndDate\(startText, months, bonusDays = 0\) \{[\s\S]*?\n\}/),
].join('\n'));

const bonus0 = { id: 11, name: 'Tang 1 ngay', plan_id: null, benefit_type: 'bonus_days', discount_value: 0, bonus_days: 1, applies_to: 'all', status: 'active', usage_exhausted: false };
const pct0 = { id: 12, name: 'Giam 1%', plan_id: null, benefit_type: 'discount_percent', discount_value: 1, bonus_days: 0, applies_to: 'all', status: 'active', usage_exhausted: false };

check('H1 bestPromotionId gia tri 0: promo dung truoc thang', () => {
  state.promotions = [bonus0, pct0];
  assert(promotionValue(bonus0, state.plans[0]) === 0, 'bonus0 value=' + promotionValue(bonus0, state.plans[0]));
  assert(promotionValue(pct0, state.plans[0]) === 0, 'pct0 value=' + promotionValue(pct0, state.plans[0]));
  assert(bestPromotionId('', 1) === 11, 'best=' + bestPromotionId('', 1));
  state.promotions = [pct0, bonus0];
  assert(bestPromotionId('', 1) === 12, 'best dao thu tu=' + bestPromotionId('', 1));
});

check('H2 promotionOptions sentinel none: khong option nao selected', () => {
  state.promotions = [bonus0, pct0];
  const html = promotionOptions('none', '', 1);
  assert(!html.includes('selected'), html);
  assert(html.includes('Không áp dụng'), 'thieu option Khong ap dung');
});

check('H3 promotionOptions chon tuong minh promo gia tri 0', () => {
  state.promotions = [bonus0, pct0];
  const html = promotionOptions(11, '', 1);
  assert(html.includes('value="11" selected'), html);
});

check('H4 promo plan_id 0 doi cu duoc coi moi goi', () => {
  state.promotions = [{ ...bonus0, plan_id: 0 }];
  assert(eligiblePromotions('', 2).length === 1, 'bi loc mat, len=' + eligiblePromotions('', 2).length);
  assert(eligiblePromotions('', 1).length === 1, 'bi loc mat goi 1');
});

check('H5 promo plan_id "0" chuoi doi cu duoc coi moi goi', () => {
  state.promotions = [{ ...bonus0, plan_id: '0' }];
  assert(eligiblePromotions('', 2).length === 1, 'bi loc mat');
});

check('H6 subscriptionEndDate 31/12 + 1 thang + bonus 7 = 06/02', () => {
  assert(subscriptionEndDate('2026-12-31', 1, 7) === '2027-02-06', subscriptionEndDate('2026-12-31', 1, 7));
});

check('H7 subscriptionEndDate 31/01 + 1 thang = 27/02 (kep cuoi thang - 1)', () => {
  assert(subscriptionEndDate('2026-01-31', 1, 0) === '2026-02-27', subscriptionEndDate('2026-01-31', 1, 0));
});

check('H8 normalizePromotion bonus_days don discount ve 0, usage rong ve null', () => {
  const d = normalizePromotion({ plan_id: '', benefit_type: 'bonus_days', discount_value: '50000', bonus_days: '7', usage_limit: '', applies_to: 'new_member' });
  assert(d.discount_value === 0 && d.bonus_days === 7 && d.usage_limit === null && d.plan_id === null, JSON.stringify(d));
});

check('H9 normalizePromotion discount don bonus ve 0', () => {
  const d = normalizePromotion({ plan_id: '2', benefit_type: 'discount_percent', discount_value: '10', bonus_days: '7', usage_limit: '5', applies_to: 'all' });
  assert(d.bonus_days === 0 && d.discount_value === 10 && d.usage_limit === 5 && d.plan_id === 2, JSON.stringify(d));
});

check('H10 promo het suat khong vao eligible, tru keepPromotionId', () => {
  state.promotions = [{ ...bonus0, usage_exhausted: true }];
  assert(eligiblePromotions('', 1).length === 0, 'het suat van lot');
  assert(eligiblePromotions('', 1, 11).length === 1, 'keepPromotionId khong giu');
  assert(bestPromotionId('', 1, 11) === 11, 'best keep=' + bestPromotionId('', 1, 11));
});

console.log(`\n== ${10 - failures.length} pass, ${failures.length} fail ==`);
failures.forEach((f) => console.log('  FAIL: ' + f));
process.exit(failures.length ? 1 : 0);
