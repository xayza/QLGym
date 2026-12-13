// Vòng 172: chọn rõ "Không áp dụng" ở form đăng ký/gia hạn/đổi gói rồi
// đổi gói/hội viên thì không tự chọn lại ưu đãi tốt nhất: lựa chọn
// "không áp dụng" được giữ bằng sentinel 'none' (promotionOptions chỉ
// tự chọn tốt nhất khi selected là ''), còn form khuyến mại chỉ hiện ô
// của loại đã chọn và normalizePromotion dọn ô của loại còn lại.
const fs = require('fs');
function subscriptionEndDate() { return ''; }
function localDateText() { return ''; }
function promotionValue() { return 0; }
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOptional(re) { const m = src.match(re); return m ? m[0] : ''; }

check('không áp dụng dính + form khuyến mại theo loại', () => {
  const state = {
    user: { role: 'admin' },
    plans: [{ id: 1, name: '1 tháng', price_vnd: 300000, duration_months: 1, is_active: 1 }],
    promotions: [
      { id: 1, name: 'Giam 50k', plan_id: null, benefit_type: 'discount_fixed', discount_value: 50000, bonus_days: 0, applies_to: 'all', status: 'active', usage_exhausted: false },
      { id: 2, name: 'Tang 7 ngay', plan_id: null, benefit_type: 'bonus_days', discount_value: 0, bonus_days: 7, applies_to: 'new_member', status: 'active', usage_exhausted: false },
    ],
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
    grab(/function togglePromotionFields\(select, fromUser = false\) \{[\s\S]*?\n\}/),
    grab(/function normalizePromotion\(data\) \{[^\n]+\}/),
  ].join('\n'));

  // Chưa chọn gì (selected '') thì tự chọn ưu đãi tốt nhất như cũ:
  // tặng 7 ngày cho gói 300k/1 tháng quy đổi 70k > giảm 50k.
  const auto = promotionOptions('', '', 1);
  if (!auto.includes('value="2" selected')) {
    throw new Error('tự chọn tốt nhất không còn chọn tặng 7 ngày: ' + auto);
  }
  // Chọn rõ "Không áp dụng" (sentinel 'none') thì không option nào
  // được chọn: trình duyệt hiện option đầu "Không áp dụng".
  const none = promotionOptions('none', '', 1);
  if (none.includes('selected')) {
    throw new Error('sentinel none vẫn chọn một khuyến mại: ' + none);
  }
  if (!none.startsWith('<option value="">Không áp dụng khuyến mại</option>')) {
    throw new Error('sentinel none không hiện Không áp dụng đầu tiên: ' + none);
  }
  // Giữ lựa chọn tường minh khi đổi gói.
  const kept = promotionOptions('1', '', 1);
  if (!kept.includes('value="1" selected')) {
    throw new Error('lựa chọn tường minh không được giữ: ' + kept);
  }

  // Form khuyến mại chỉ hiện ô của loại đã chọn.
  function fakeForm() {
    const fields = {
      '#promoDiscountField': { style: {} },
      '#promoBonusField': { style: {} },
      '#promoDiscountLabel': { textContent: '' },
      'select[name="applies_to"]': { value: 'all', dataset: {} },
    };
    return { querySelector: (sel) => fields[sel] || null, _fields: fields };
  }
  const bonusForm = fakeForm();
  togglePromotionFields({ value: 'bonus_days', closest: () => bonusForm }, true);
  if (bonusForm._fields['#promoDiscountField'].style.display !== 'none') {
    throw new Error('tặng ngày vẫn hiện ô giá trị giảm');
  }
  if (bonusForm._fields['#promoBonusField'].style.display !== '') {
    throw new Error('tặng ngày không hiện ô số ngày tặng');
  }
  if (bonusForm._fields['select[name="applies_to"]'].value !== 'new_member') {
    throw new Error('tặng ngày không mặc định đối tượng thành viên mới');
  }
  const percentForm = fakeForm();
  togglePromotionFields({ value: 'discount_percent', closest: () => percentForm }, true);
  if (percentForm._fields['#promoDiscountField'].style.display !== '') {
    throw new Error('giảm % không hiện ô giá trị giảm');
  }
  if (percentForm._fields['#promoBonusField'].style.display !== 'none') {
    throw new Error('giảm % vẫn hiện ô số ngày tặng');
  }
  if (percentForm._fields['#promoDiscountLabel'].textContent !== 'Giá trị giảm (%)') {
    throw new Error('nhãn giảm % sai: ' + percentForm._fields['#promoDiscountLabel'].textContent);
  }
  const fixedForm = fakeForm();
  togglePromotionFields({ value: 'discount_fixed', closest: () => fixedForm }, true);
  if (fixedForm._fields['#promoDiscountLabel'].textContent !== 'Giá trị giảm (VNĐ)') {
    throw new Error('nhãn giảm tiền sai: ' + fixedForm._fields['#promoDiscountLabel'].textContent);
  }

  // Ô ẩn tự về 0 khi gửi form.
  const bonusData = normalizePromotion({ plan_id: '', benefit_type: 'bonus_days', applies_to: 'new_member', discount_value: '100000', bonus_days: '7', usage_limit: '' });
  if (bonusData.discount_value !== 0 || bonusData.bonus_days !== 7 || bonusData.usage_limit !== null) {
    throw new Error('normalize tặng ngày không dọn ô giảm/suất: ' + JSON.stringify(bonusData));
  }
  const fixedData = normalizePromotion({ plan_id: '', benefit_type: 'discount_fixed', applies_to: 'all', discount_value: '50000', bonus_days: '7', usage_limit: '3' });
  if (fixedData.bonus_days !== 0 || fixedData.discount_value !== 50000 || fixedData.usage_limit !== 3) {
    throw new Error('normalize giảm tiền không dọn ô tặng ngày: ' + JSON.stringify(fixedData));
  }

  // Mã nguồn form đăng ký/gia hạn/đổi gói ghi lại lựa chọn tường minh
  // (kể cả 'none') thay vì để dataset rỗng rồi tự chọn lại tốt nhất.
  for (const fn of ['newSubscription', 'renewSubscription', 'changeSubscription']) {
    const re = new RegExp(`function ${fn}[\\s\\S]*?\\n\\}`);
    const body = grabOptional(re);
    if (!body) throw new Error('không tìm thấy: ' + fn);
    if (!body.includes("=== '' ? 'none' : this.value")) {
      throw new Error(`${fn} không ghi sentinel none khi chọn Không áp dụng`);
    }
  }
  if (!src.includes("promotionOptions(this.form.dataset.promotionId || ''")) {
    throw new Error('gia hạn/đổi gói đổi gói không giữ lựa chọn khuyến mại đã chọn');
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit172 promotion');
