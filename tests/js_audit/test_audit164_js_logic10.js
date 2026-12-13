// Vòng 164: mã mặt chèn ký tự vô hình vẫn phải nhận đúng hội viên
// (cleanLegacyText đổi vô hình thành khoảng trắng nên 'HV\u200b001'
// không khớp 'HV001', mặt lạ cùng mã hiện hai dòng chờ gắn); preview
// đăng ký gói với benefit_type biến thể 'bonusDays' phải cộng đủ ngày
// tặng vào hết hạn (preview đọc thô 'bonusdays' nên mất 7 ngày).
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function autofillPayAmount() {}
function manualBonusDays() { return 0; }
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

const state = {
  members: [
    { id: 1, full_name: 'An', code: 'HV001', face_code: 'FACE77', phone: '0901000001' },
    { id: 9, full_name: 'Cu', code: 'HV0009', face_code: '', phone: '0901000009' },
  ],
  plans: [{ id: 1, name: '1 tháng', price_vnd: 300000, duration_months: 1, is_active: 1 }],
  promotions: [
    { id: 2, name: 'Tang7Camel', plan_id: null, benefit_type: 'bonusDays', discount_value: 0, bonus_days: 7, applies_to: 'newMember', status: 'active', usage_exhausted: false },
    { id: 3, name: 'GiamFixed', plan_id: null, benefit_type: 'discount-fixed', discount_value: 100000, bonus_days: 0, applies_to: 'all', status: 'active', usage_exhausted: false },
  ],
  subscriptions: [],
  faceEvents: [],
  checkins: [],
  user: { role: 'admin' },
};
function esc(s) { return String(s ?? ''); }
function money(v) { return `${Number(v || 0).toLocaleString('vi-VN')}đ`; }
const ICONS = { tag: '' };
// Như audit67: các const dùng trực tiếp trong hàm eval sau phải ở
// phạm vi module, vì const trong eval không lọt ra ngoài.
const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const finiteNumber = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? n : 0; };

// Eval riêng cho faceCodeText/faceCodeKey (eval chung kèm const làm
// function đa dòng không lọt ra phạm vi module, xem vòng 164).
eval([
  grab(/function faceCodeText\(value\) \{[\s\S]*?\n\}/),
  grab(/function faceCodeKey\(value\) \{[\s\S]*?\n\}/),
].join('\n'));

eval([
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/),
  grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/function canonicalRole\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyDateText\(value\) \{[\s\S]*?\n\}/),
  grab(/function legacyDateTimeText\(value\) \{[\s\S]*?\n\}/),
  grab(/function faceResult\(event\) \{[\s\S]*?\n\}/),
  grab(/function checkinSource\(checkin\) \{[\s\S]*?\n\}/),
  grab(/function checkoutValue\(checkin\) \{[\s\S]*?\n\}/),
  grab(/function subscriptionStatus\(value\) \{[\s\S]*?\n\}/),
  grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/function faceMemberExists\(event\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const asObjectList = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function promotionEnumKey[^\n]+/),
  grab(/function promotionBenefitType[^\n]+/),
  grab(/function promotionAppliesTo[^\n]+/),
  grab(/function promotionStatusValue[^\n]+/),
  grab(/function promotionDisplayName[^\n]+/),
  grab(/function promotionNumber\(value\) \{[\s\S]*?\n\}/),
  grab(/function promotionBenefit\(promotion\) \{[\s\S]*?\n\}/),
  grab(/function promotionAudienceLabel\(promotion\) \{[\s\S]*?\n\}/),
  grab(/function planIsActive\(plan\) \{[\s\S]*?\n\}/),
  grab(/function planDisplayName\(plan\) \{[\s\S]*?\n\}/),
  grab(/function planOptions\(selected = ''\) \{[^\n]+/),
  grab(/function memberIsNew\(memberId\) \{[\s\S]*?\n\}/),
  grab(/function eligiblePromotions\(memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function promotionValue\(promotion, plan\) \{[\s\S]*?\n\}/),
  grab(/function bestPromotionId\(memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function promotionOptions\(selected = '', memberId = '', planId = ''[^)]*\) \{[\s\S]*?\n\}/),
  grab(/function localDateText\(d\) \{[\s\S]*?\n\}/),
  grab(/function subscriptionEndDate\(startText, months, bonusDays = 0\) \{[\s\S]*?\n\}/),
  grab(/function findMemberByFaceCode\(codeValue\) \{[\s\S]*?\n\}/),
  grab(/function isKnownFaceCode\(codeValue\) \{[\s\S]*?\n\}/),
  grab(/function dedupeUnknownFaces\(events\) \{[\s\S]*?\n\}/),
].join('\n'));

check('faceCodeKey bỏ hẳn ký tự vô hình thay vì đổi thành khoảng trắng', () => {
  if (faceCodeKey('HV\u200b001') !== 'hv001') throw new Error(`HV zw -> ${faceCodeKey('HV\u200b001')}`);
  if (faceCodeKey(' FACE\u202e77 ') !== 'face77') throw new Error(`bidi -> ${faceCodeKey(' FACE\u202e77 ')}`);
  if (faceCodeKey('ＦＡＣＥ７７') !== 'face77') throw new Error(`toàn giác -> ${faceCodeKey('ＦＡＣＥ７７')}`);
});

check('mã mặt/mã HV chèn ký tự vô hình vẫn nhận đúng hội viên', () => {
  const byCode = findMemberByFaceCode('HV\u200b001');
  if (!byCode || byCode.id !== 1) throw new Error('mã HV chèn zw không nhận: ' + JSON.stringify(byCode));
  const byFace = findMemberByFaceCode('FACE\u200b77');
  if (!byFace || byFace.id !== 1) throw new Error('mã mặt chèn zw không nhận: ' + JSON.stringify(byFace));
  if (!findMemberByFaceCode('FACE77')) throw new Error('mã mặt thường bị hỏng');
  if (findMemberByFaceCode('FACE999')) throw new Error('mã lạ nhận nhầm thành hội viên');
});

check('mặt lạ cùng mã chèn vô hình/khác hoa thường chỉ một dòng chờ gắn', () => {
  const rows = dedupeUnknownFaces([
    { id: 1, result: 'rejected', member_id: null, external_member_id: 'FACE\u200b88' },
    { id: 2, result: 'rejected', member_id: null, external_member_id: 'FACE88' },
    { id: 3, result: 'rejected', member_id: null, external_member_id: 'face88' },
  ]);
  if (rows.length !== 1) throw new Error(`còn ${rows.length} dòng, phải 1`);
});

check('preview đăng ký: bonusDays cộng đủ 7 ngày tặng vào hết hạn', () => {
  const preview = { innerHTML: '' };
  const form = {
    elements: {
      member_id: { value: '9' },
      plan_id: { value: '1' },
      promotion_id: { value: '2', innerHTML: '' },
      start_date: { value: '2026-12-11' },
    },
  };
  const $ = (sel) => (sel === '#modalForm' ? form : preview);
  eval(grab(/function updateSubscriptionPreview\(refreshPromotions = false, keepPromotionId = ''\) \{[\s\S]*?\n\}/));
  updateSubscriptionPreview();
  if (!preview.innerHTML.includes('Hết hạn 2027-01-17')) {
    throw new Error('preview mất 7 ngày tặng: ' + preview.innerHTML);
  }
});

check('preview đăng ký: discount-fixed biến thể vẫn trừ đúng tiền, hết hạn không cộng ngày', () => {
  const preview = { innerHTML: '' };
  const form = {
    elements: {
      member_id: { value: '9' },
      plan_id: { value: '1' },
      promotion_id: { value: '3', innerHTML: '' },
      start_date: { value: '2026-12-11' },
    },
  };
  const $ = (sel) => (sel === '#modalForm' ? form : preview);
  eval(grab(/function updateSubscriptionPreview\(refreshPromotions = false, keepPromotionId = ''\) \{[\s\S]*?\n\}/));
  updateSubscriptionPreview();
  if (!preview.innerHTML.includes('Phải thu 200.000đ')) {
    throw new Error('preview trừ tiền sai: ' + preview.innerHTML);
  }
  if (!preview.innerHTML.includes('Hết hạn 2027-01-10')) {
    throw new Error('preview hết hạn sai: ' + preview.innerHTML);
  }
});

if (failures.length) {
  console.error('FAIL\n' + failures.join('\n'));
  process.exit(1);
}
console.log('OK audit164 js logic10');
