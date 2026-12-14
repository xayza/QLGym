// Vòng 232 — khuyến mại: enum/nhãn tiếng Việt mới, số kèm đơn vị,
// is_active còn hiệu lực, preview gia hạn tính từ ngày sau hạn gói
// cũ còn chạy (không phải hôm nay), trần ngày tặng preview gồm cả
// tặng tay, form đổi gói có ô tặng thêm ngày như 3 form còn lại.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
const nonnegativeInt = (v) => Math.max(Math.trunc(Number(v)) || 0, 0);
const finiteNumber = (v) => Number(v) || 0;
const money = (v) => `${v}đ`;
const legacyNumber = (v) => Number(String(v ?? '').replace(/\s+/g, '').replace(',', '.')) || 0;
const state = { plans: [], promotions: [], subscriptions: [], members: [] };
let previewEl = { textContent: '', innerHTML: '', style: {} };
let formEl = null;
const $ = (s) => (s === '#modalForm' ? formEl : s === '#renewPreview' ? previewEl : null);
function eligiblePromotions() { return state.promotions; }
function promotionValue() { return 0; }
function promotionBenefit(p) { return `Tặng ${p.bonus_days} ngày`; }
function autofillPayAmount() {}
eval(['cleanLegacyText', 'cleanLegacyKey', 'legacyBool', 'legacyId',
  'legacyDateText', 'subscriptionStatus', 'promotionEnumKey',
  'promotionBenefitType', 'promotionAppliesTo', 'promotionNumber',
  'localDateText', 'subscriptionEndDate', 'manualBonusDays',
  'renewStartDate', 'updateRenewPreview']
  .map((n) => { const m = src.match(new RegExp('(async )?function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));

let failed = 0;
function check(name, got, want) {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

// C/D: enum + nhãn mới canonical như server.
check('benefit giam gia phan tram', promotionBenefitType({ benefit_type: 'giảm giá phần trăm' }), 'discount_percent');
check('benefit giam truc tiep', promotionBenefitType({ benefit_type: 'giảm trực tiếp' }), 'discount_fixed');
check('benefit cong them ngay', promotionBenefitType({ benefit_type: 'cộng thêm ngày' }), 'bonus_days');
check('applies khach hang moi', promotionAppliesTo({ applies_to: 'khách hàng mới' }), 'new_member');
check('applies hoi vien cu', promotionAppliesTo({ applies_to: 'hội viên cũ' }), 'renewal');
check('applies moi nguoi', promotionAppliesTo({ applies_to: 'mọi người' }), 'all');
check('active con hieu luc', legacyBool('còn hiệu lực'), true);
check('active dang mo chuong trinh', legacyBool('đang mở chương trình'), true);
check('active het hieu luc', legacyBool('hết hiệu lực'), false);

// B: số kèm đơn vị đọc đúng giá trị.
check('number 10%', promotionNumber('10%'), 10);
check('number 100k', promotionNumber('100k'), 100000);
check('number 1 tuan', promotionNumber('1 tuần'), 7);
check('number 50 suat', promotionNumber('50 suất'), 50);
check('number plain', promotionNumber('400.000'), 400000);

// F: trần preview gồm tặng khuyến mại 3650 + tặng tay 365.
const today = localDateText(new Date());
check('end cap 4015', subscriptionEndDate(today, 1, 4015) !== '', true);

// F: gia hạn gói còn hạn 20 ngày: bắt đầu ngày sau hạn cũ, hết hạn
// preview theo ngày bắt đầu đó + tặng khuyến mại 7 + tặng tay 3.
const oldEndDate = new Date(); oldEndDate.setDate(oldEndDate.getDate() + 20);
const oldEnd = localDateText(oldEndDate);
const startDate = new Date(oldEndDate); startDate.setDate(startDate.getDate() + 1);
const renewStart = localDateText(startDate);
state.plans = [{ id: 1, price_vnd: 400000, duration_months: 1 }];
state.promotions = [{ id: 9, name: 'Tặng 7', benefit_type: 'bonus_days', bonus_days: 7 }];
state.subscriptions = [{ id: 5, member_id: 3, plan_id: 1, status: 'active', end_date: oldEnd }];
check('renew start after old end', typeof renewStartDate === 'function' ? renewStartDate(5) : '', renewStart);
formEl = {
  elements: {
    plan_id: { value: '1' }, promotion_id: { value: '9' },
    manual_bonus_days: { value: '3' },
  },
  querySelector: () => ({ style: {} }),
  dataset: { renewMemberId: '3', renewSubscriptionId: '5' },
};
updateRenewPreview(3, 5);
const wantEnd = subscriptionEndDate(renewStart, 1, 10);
check('renew preview end', previewEl.textContent.includes(`Hết hạn ${wantEnd}`), true);
check('renew preview not from today',
  previewEl.textContent.includes(`Hết hạn ${subscriptionEndDate(today, 1, 10)}`), false);

// E: form đổi gói có ô tặng ngày + gửi manual_bonus_days.
const changeFn = src.slice(src.indexOf('function changeSubscription'));
check('change manual field', changeFn.includes('manualBonusField()'), true);
check('change sends manual', /manual_bonus_days: Number\(data\.manual_bonus_days/.test(changeFn), true);

if (failed) { console.log(failed + ' FAIL'); process.exit(1); }
console.log('audit232 promotion OK');
