// Vòng 112: khuyến mại đời cũ biến thể toàn giác/vô hình/ngày legacy
// hiện đúng tên/ngày/ưu đãi/đối tượng/trạng thái/nút, form sửa không
// tắt chương trình đang bật, preview Thêm hội viên nhận tặng ngày.
const fs = require('fs');
function manualBonusDays() { return 0; }
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function autofillPayAmount() {}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOptional(re) { const m = src.match(re); return m ? m[0] : ''; }
function localText(date) {
  const p = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())}`;
}
function legacyText(date) {
  const p = (n) => String(n).padStart(2, '0');
  return `${p(date.getDate())}-${p(date.getMonth() + 1)}-${date.getFullYear()}`;
}
const today = new Date();
const end = new Date(today); end.setDate(end.getDate() + 30);

check('khuyến mại biến thể đời cũ', () => {
  const tables = {};
  const state = {
    user: { role: 'admin' },
    plans: [{
      id: '１', name: ' Ｇｏｉ ＶＩＰ ', price_vnd: '300.000',
      duration_months: '１', is_active: 'ｙｅｓ', version: '２',
    }],
    promotions: [{
      id: '１', name: ' Ｋｈａｉ\u200b ｔｒｕｏｎｇ ',
      start_date: legacyText(today), end_date: legacyText(end),
      plan_id: '１', plan_name: ' Ｇｏｉ ＶＩＰ ',
      benefit_type: ' Ｄｉｓｃｏｕｎｔ＿Ｆｉｘｅｄ ',
      discount_value: '100.000', bonus_days: '０',
      applies_to: ' Ａｌｌ ', status: ' Ａｃｔｉｖｅ ',
      usage_limit: '５', used_count: '１', usage_exhausted: 'false',
      is_active: 'ｙｅｓ', version: '３',
    }, {
      id: '２', name: ' Ｔａｎｇ ７ ｎｇａｙ ',
      start_date: legacyText(today), end_date: legacyText(end),
      plan_id: '１', plan_name: 'Goi VIP',
      benefit_type: 'Ｂｏｎｕｓ＿Ｄａｙｓ', discount_value: 0,
      bonus_days: '７', applies_to: 'Ｎｅｗ＿Ｍｅｍｂｅｒ',
      status: 'Ａｃｔｉｖｅ', usage_limit: null, used_count: 0,
      usage_exhausted: false, is_active: 1, version: 1,
    }],
    members: [],
    subscriptions: [],
  };
  function $(selector) {
    if (!tables[selector]) tables[selector] = { innerHTML: '' };
    return tables[selector];
  }
  let modalTitle = '';
  let modalHtml = '';
  function openModal(title, html) { modalTitle = title; modalHtml = html; }
  function toast(msg) { throw new Error('toast lỗi: ' + msg); }
  const document = { querySelector: () => null };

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
    grabOptional(/function subscriptionStatus[\s\S]*?\n\}/),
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
    grab(/function planOptionsWithAll\(selected = '', selectedLabel = ''\) \{[\s\S]*?\n\}/),
    grab(/function togglePaidAmount\(select\) \{[\s\S]*?\n\}/),
    grab(/function updateMemberPromoPreview[\s\S]*?\n\}/),
    grab(/function promotionForm\(promotion = \{\}\) \{[\s\S]*?\n\}/),
    grab(/function togglePromotionFields[\s\S]*?\n\}/),
    grab(/function normalizePromotion\(data\) \{[^\n]+\}/),
    grab(/function editPromotion\(id\) \{[^\n]+\}/),
    grab(/function localDateText\(d\) \{[\s\S]*?\n\}/),
    grab(/function subscriptionEndDate[\s\S]*?\n\}/),
  ].join('\n'));

  renderPromotions();
  const html = tables['#promotionsTable'].innerHTML;
  for (const text of [
    'Khai truong', `${localText(today)} → ${localText(end)}`, 'Goi VIP',
    'Giảm 100.000đ', 'Đã dùng 1/5 suất', 'mọi đăng ký', 'Đang chạy',
    "newSubscription('', 1, 1)", 'openPromotionUsage(1)',
    'editPromotion(1)', 'deletePromotion(1)', 'Tang 7 ngay',
    'Tặng thêm 7 ngày tập', 'thành viên mới',
  ]) {
    if (!html.includes(text)) throw new Error(`bảng thiếu "${text}": ${html.slice(0, 1800)}`);
  }
  for (const bad of ['\u200b', 'Ｋｈａｉ', 'Ｄｉｓｃｏｕｎｔ', 'Ａｃｔｉｖｅ', '(0)', legacyText(today), 'Ưu đãi không hợp lệ', 'đối tượng không hợp lệ']) {
    if (html.includes(bad)) throw new Error(`bảng còn nguyên văn biến thể "${bad}": ${html.slice(0, 1800)}`);
  }

  if (promotionBenefit({ benefit_type: 'gift_plan', bonus_days: 30 }) !== 'Ưu đãi không hợp lệ') {
    throw new Error('benefit rác thật không còn báo không hợp lệ');
  }
  if (promotionAudienceLabel({ applies_to: 'vip' }) !== 'đối tượng không hợp lệ') {
    throw new Error('applies rác thật không còn báo không hợp lệ');
  }

  const options = promotionOptions('', '', '１');
  if (!options.includes('value="1" selected') || !options.includes('Khai truong')) {
    throw new Error('promotion options sai: ' + options);
  }

  editPromotion('１');
  for (const text of [
    'value="3"', 'value="Khai truong"', `value="${localText(today)}"`,
    `value="${localText(end)}"`, 'value="discount_fixed" selected',
    'value="all" selected', 'value="100000"', 'value="5"',
  ]) {
    if (!modalHtml.includes(text)) throw new Error(`form thiếu "${text}": ${modalHtml.slice(0, 1800)}`);
  }
  if (modalHtml.includes('không hợp lệ') || !/name="is_active"[^>]*checked/.test(modalHtml)) {
    throw new Error('form biến thể bị coi lạ/tắt oan: ' + modalHtml.slice(0, 1800));
  }

  const normalized = normalizePromotion({
    plan_id: '１', benefit_type: ' Ｄｉｓｃｏｕｎｔ＿Ｆｉｘｅｄ ',
    discount_value: '100.000', bonus_days: '７', usage_limit: '５',
  });
  if (normalized.plan_id !== 1 || normalized.discount_value !== 100000
      || normalized.bonus_days !== 0 || normalized.usage_limit !== 5) {
    throw new Error('normalizePromotion sai: ' + JSON.stringify(normalized));
  }

  // Preview Thêm hội viên: chỉ còn chương trình tặng ngày biến thể.
  state.promotions = [state.promotions[1]];
  const preview = { style: {}, textContent: '' };
  const field = { style: {} };
  const select = {
    value: '１',
    closest: () => ({
      querySelector: (selector) => (
        selector === '#paidAmountField' ? field : preview),
    }),
  };
  togglePaidAmount(select);
  if (!preview.textContent.includes('Tang 7 ngay')
      || !preview.textContent.includes('Tặng thêm 7 ngày tập')
      || !preview.textContent.includes('Phải thu 300.000đ')
      || preview.textContent.includes('Ｇｉａｍ')) {
    throw new Error('preview tặng ngày sai: ' + preview.textContent);
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit112 promotion');
