// Chọn khuyến mại (phải thu + hết hạn từng chương trình, mặc định
// tốt nhất, có Không áp dụng), tặng thêm ngày tùy ý, nút Xóa ảnh
// mặt cũ trong form Thêm hội viên.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
const nonnegativeInt = (v) => Math.max(Math.trunc(Number(v)) || 0, 0);
const legacyId = (v) => Math.trunc(Number(v)) || 0;
const esc = (v) => String(v ?? '');
const money = (v) => `${String(v).replace(/\B(?=(\d{3})+(?!\d))/g, '.')}đ`;
const state = {
  plans: [{ id: 1, price_vnd: 400000, duration_months: 1 }],
  promotions: [], modalSeq: 5, pendingNewMemberFaceSeq: null,
  pendingFaceEventId: 9, consumedFaceEvents: null, faceDiscarded: false,
};
const promos = [
  { id: 11, name: 'Giảm 10%', benefit_type: 'discount_percent', discount_value: 10 },
  { id: 12, name: 'Tặng 7 ngày', benefit_type: 'bonus_days', bonus_days: 7 },
];
function eligiblePromotions() { return promos; }
function bestPromotionId() { return 11; }
function promotionDisplayName(p) { return p.name; }
function promotionBenefit(p) { return p.benefit_type === 'bonus_days' ? 'Tặng 7 ngày' : 'Giảm 10%'; }
function promotionBenefitType(p) { return p.benefit_type; }
function promotionNumber(v) { return Number(v) || 0; }
function promotionValue(p, plan) { return Math.round(plan.price_vnd * p.discount_value / 100); }
function subscriptionEndDate(start, months, bonus) { return `end+${months}m+${bonus}d`; }
function localDateText() { return '2026-12-13'; }
function avatarHtml() { return '<span>avatar</span>'; }
let toastMsg = '';
function toast(m) { toastMsg = m; }
const els = {
  '#modalForm': { elements: { avatar_path: { value: 'old.jpg' } } },
  '#memberAvatarPreview': { innerHTML: 'old' },
  '#memberAvatarHint': { textContent: '' },
  '#discardFaceBtn': { removed: false, remove() { this.removed = true; } },
};
const $ = (s) => els[s] || null;
eval(['promotionOptions', 'manualBonusField', 'manualBonusDays', 'discardPendingFace']
  .map((n) => { const m = src.match(new RegExp('(async )?function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));

let failed = 0;
function check(name, got, want) {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

const options = promotionOptions('', '', 1);
check('none option', options.includes('Không áp dụng khuyến mại'), true);
check('promo A pay', options.includes('Phải thu 360.000đ'), true);
check('promo B pay+end', options.includes('Phải thu 400.000đ') && options.includes('Hết hạn end+1m+7d'), true);
check('default best selected', /value="11" selected/.test(options), true);
check('manual field', manualBonusField().includes('Tặng thêm ngày (tùy ý)')
  && manualBonusField().includes('max="365"'), true);
check('manual days clamp', manualBonusDays({ elements: { manual_bonus_days: { value: '999' } } }), 365);
check('manual days zero', manualBonusDays({ elements: { manual_bonus_days: { value: '0' } } }), 0);

// Wiring: 3 form có ô tặng ngày + gửi manual_bonus_days/promotion_id.
check('member promo select', src.includes('id="memberPromotionField"'), true);
check('sub promo field', src.includes('id="subscriptionPromotionField"'), true);
check('renew promo field', src.includes('id="renewPromotionField"'), true);
check('send manual bonus x3', (src.match(/manual_bonus_days: (Number\(data\.manual_bonus_days|manualBonus)/g) || []).length >= 3, true);
check('scanned at label', src.includes('Ảnh quét lúc'), true);
check('discard button', src.includes('Không phải người này — Xóa ảnh'), true);

// Xóa ảnh: bỏ avatar/mã chờ, chờ quét lại, không hiện lại lần sau.
discardPendingFace(9);
check('avatar cleared', els['#modalForm'].elements.avatar_path.value, '');
check('consumed', state.consumedFaceEvents.has(9), true);
check('waiting rescan', state.pendingNewMemberFaceSeq, 5);
check('pending cleared', state.pendingFaceEventId, null);
check('hint waiting', els['#memberAvatarHint'].textContent.includes('khách thật'), true);

if (failed) { console.log(failed + ' FAIL'); process.exit(1); }
console.log('promotion/bonus/face harness OK');
