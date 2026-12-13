// Vòng 67: khuyến mại phía giao diện — nút Đăng ký/Áp dụng từ thẻ
// khuyến mại phải chọn đúng gói của chương trình và giữ chương trình
// khi đổi hội viên, hết suất/gói ngừng bán thì không hiện nút; form
// thêm hội viên chọn gói phải xem trước khuyến mại tự áp dụng + số
// tiền phải thu; preview đăng ký xếp hàng sau gói cũ phải hiện ngày
// bắt đầu/hết hạn thật; form sửa khuyến mại gắn gói đã xóa phải giữ
// option gói cũ, không lặng lẽ thành mọi gói.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function autofillPayAmount() {}
function manualBonusDays() { return 0; }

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
    { id: 1, name: 'Giam20Goi6', status: 'active', plan_id: 6, applies_to: 'all', benefit_type: 'discount_percent', discount_value: 20, bonus_days: 0, usage_limit: null, usage_exhausted: false, used_count: 0, start_date: '2026-12-01', end_date: '2026-12-31' },
    { id: 2, name: 'HetSuat', status: 'active', plan_id: null, applies_to: 'all', benefit_type: 'discount_percent', discount_value: 50, bonus_days: 0, usage_limit: 1, usage_exhausted: true, used_count: 1, start_date: '2026-12-01', end_date: '2026-12-31' },
    { id: 3, name: 'Tang7', status: 'active', plan_id: null, applies_to: 'new_member', benefit_type: 'bonus_days', discount_value: 0, bonus_days: 7, usage_limit: null, usage_exhausted: false, used_count: 0, start_date: '2026-12-01', end_date: '2026-12-31' },
  ],
  subscriptions: [],
  plans: [
    { id: 1, name: '1 tháng', price_vnd: 300000, duration_months: 1, is_active: 1 },
    { id: 6, name: '6 tháng', price_vnd: 1500000, duration_months: 6, is_active: 1 },
  ],
  members: [{ id: 9, full_name: 'Cu', code: 'HV0009' }],
  user: { role: 'admin' },
};
function esc(s) { return String(s ?? ''); }
function money(v) { return `${Number(v || 0).toLocaleString('vi-VN')}đ`; }
const ICONS = { tag: '' };
eval([
  grab(/function promotionBadge\(status\) \{[\s\S]*?\n\}/),
  grab(/function promotionBenefit\(promotion\) \{[\s\S]*?\n\}/),
  grab(/function memberOptions\(selected = ''[^)]*\) \{[^\n]+/),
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
  grab(/function planOptions\(selected = ''\) \{[^\n]+/),
  grab(/function promotionAudienceLabel\(promotion\) \{[\s\S]*?\n\}/),
  grab(/function memberIsNew\(memberId\) \{[\s\S]*?\n\}/),
  grab(/function eligiblePromotions\(memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function promotionValue\(promotion, plan\) \{[\s\S]*?\n\}/),
  grab(/function bestPromotionId\(memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function promotionOptions\(selected = '', memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function planOptionsWithAll\(selected = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function promotionForm\(promotion = \{\}\) \{[\s\S]*?\n\}/),
  grab(/function localDateText\(d\) \{[\s\S]*?\n\}/),
  grab(/function subscriptionEndDate\(startText, months, bonusDays = 0\) \{[\s\S]*?\n\}/),
].join('\n'));

check('bảng khuyến mại: nút Đăng ký chọn đúng gói, hết suất không hiện nút', () => {
  let html = '';
  const table = (el, cols, rows) => { html = rows.join(''); };
  const $ = () => ({});
  eval(grab(/function renderPromotions\(\) \{[\s\S]*?\n\}/));
  renderPromotions();
  if (!html.includes("newSubscription('', 6, 1)")) throw new Error('nút Đăng ký không truyền gói 6: ' + html);
  if (html.includes("newSubscription('', '', 2)") || html.includes("newSubscription('', null, 2)")) {
    throw new Error('hết suất vẫn hiện nút Đăng ký');
  }
});

check('form sửa khuyến mại gắn gói đã xóa giữ option gói cũ', () => {
  const html = promotionForm({ id: 7, name: 'Cu', plan_id: 99, plan_name: '3 tháng (đã xóa)', start_date: '2026-12-01', end_date: '2026-12-31', benefit_type: 'discount_percent', discount_value: 10, applies_to: 'all', is_active: 1, version: 2 });
  if (!html.includes('value="99" selected')) throw new Error('thiếu option gói đã xóa được chọn: ' + html);
  if (!html.includes('3 tháng (đã xóa)')) throw new Error('không hiện tên gói đã xóa');
});

check('đăng ký từ thẻ khuyến mại giữ chương trình khi đổi hội viên', () => {
  const fn = grab(/function newSubscription\(memberId = '', planId = '', promotionId = ''\) \{[\s\S]*?\n\}/);
  if (!fn.includes('dataset.promotionId')) throw new Error('không lưu chương trình chỉ định vào form');
  if (!fn.includes('updateSubscriptionPreview(true, this.form.dataset.promotionId')) {
    throw new Error('đổi hội viên/gói không giữ chương trình chỉ định');
  }
});

check('form thêm hội viên xem trước khuyến mại tự áp dụng và phải thu', () => {
  const form = grab(/function memberForm\(member = \{\}, faceEvent = null\) \{[\s\S]*?\n\}/);
  if (!form.includes('memberPromoPreview')) throw new Error('thiếu dòng xem trước khuyến mại');
  const toggle = grab(/function togglePaidAmount\(select\) \{[\s\S]*?\n\}/)
    + grab(/function updateMemberPromoPreview[\s\S]*?\n\}/);
  if (!toggle.includes('bestPromotionId')) throw new Error('chọn gói không tính khuyến mại tốt nhất');
  if (!toggle.includes('Phải thu')) throw new Error('không hiện số tiền phải thu');
});

check('preview đăng ký xếp hàng hiện bắt đầu/hết hạn sau gói cũ', () => {
  const today = localDateText(new Date());
  const in30 = localDateText(new Date(Date.now() + 30 * 86400000));
  state.subscriptions = [{ member_id: 9, plan_id: 1, status: 'active', start_date: today, end_date: in30, promotion_id: null }];
  const preview = { innerHTML: '' };
  const form = {
    elements: {
      member_id: { value: '9' },
      plan_id: { value: '1' },
      promotion_id: { value: '', innerHTML: '' },
      start_date: { value: today },
    },
  };
  const $ = (sel) => (sel === '#modalForm' ? form : preview);
  eval(grab(/function updateSubscriptionPreview\(refreshPromotions = false, keepPromotionId = ''\) \{[\s\S]*?\n\}/));
  updateSubscriptionPreview();
  const queuedStart = localDateText(new Date(Date.now() + 31 * 86400000));
  if (!preview.innerHTML.includes(queuedStart)) {
    throw new Error('preview không hiện ngày bắt đầu xếp hàng ' + queuedStart + ': ' + preview.innerHTML);
  }
  state.subscriptions = [];
});

check('lượt dùng khuyến mại hiện trạng thái gói, không lẫn gói đã hủy', () => {
  const fn = grab(/function openPromotionUsage\(promotionId\) \{[\s\S]*?\n\}/);
  if (!fn.includes('statusText')) throw new Error('không hiện trạng thái đăng ký');
  if (!fn.includes('end_date')) throw new Error('không hiện ngày hết hạn');
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit67 promotion');
