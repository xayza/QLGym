// Vòng 89: logic JS sâu lần bốn — hồ sơ có hóa đơn vỡ vì biến chưa
// định nghĩa, số/id đời cũ dạng chữ chèn HTML, bấm đúp thao tác ngoài
// modal, lưu modal/tải sao lưu xong sau đăng xuất, token mồ côi không
// user, camera reset mốc poll nuốt toast, poll trả sai dạng.
const fs = require('fs');
function subscriptionEndDate() { return ''; }
function localDateText() { return ''; }
function promotionValue() { return 0; }
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceCodeText', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}

function canonicalRole(value) {
  const role = String(value ?? '').normalize('NFKC').replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff]/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase();
  return ['admin', 'staff', 'trainer'].includes(role) ? role : '';
}
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const PAYLOAD = '"><img src=x onerror=alert(1)>';
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));
const money = (v) => `${Number(v || 0).toLocaleString('vi-VN')}đ`;

(async () => {
  await check('hồ sơ hội viên có hóa đơn mở được + số đời cũ không chèn HTML', async () => {
    const state = { user: { role: 'admin' } };
    let memberDetailSeq = 0;
    let detailMember = null;
    const statusText = { active: 'Đang tập' };
    const ICONS = { tag: '<svg></svg>' };
    function badge(s) { return `<span>${esc(s)}</span>`; }
    function avatarHtml() { return '<span></span>'; }
    function memberRemaining() { return '10 ngày'; }
    function isInsideNow() { return false; }
    function localDateText() { return '2026-12-09'; }
    function toast(msg) { throw new Error('toast lỗi: ' + msg); }
    let modalHtml = '';
    function openModal(title, html) { modalHtml = html; }
    global.document = { querySelector: () => ({ classList: { add() {} } }) };
    async function api() {
      return {
        member: { id: 1, full_name: 'Nam', code: 'HV1', phone: '0901', status: 'active', face_status: 'Đã nhận', debt_vnd: 200000 },
        subscriptions: [{ id: 2, plan_name: '6 tháng', start_date: '2026-01-01', end_date: '2026-07-01', status: 'active', promotion_name: 'KM', bonus_days_applied: PAYLOAD, missed_promotions: [] }],
        invoices: [{ id: 3, code: 'HD000003', total_vnd: 1500000, paid_vnd: 1300000, debt_vnd: 200000, status: 'partial', last_paid_at: '2026-12-01' }],
        checkins: [], payments: [], face_events: [],
        attendance: { total_days: PAYLOAD, total_visits: PAYLOAD, days_this_month: 2, current_streak_days: 1, dates: [{ day: '2026-12-09', visits: PAYLOAD, first_in: '2026-12-09 08:00:00', has_open: false, last_out: '2026-12-09 09:00:00' }] },
        sales: [{ product_name: 'Nước', quantity: PAYLOAD, total_vnd: 10000 }],
        measurements: [{ measured_on: '2026-12-09', weight_kg: PAYLOAD, bmi: PAYLOAD, body_fat_percent: PAYLOAD }],
        open_checkin: null,
      };
    }
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/const legacyNumber = [^\n]+/), grab(/const nonnegativeInt = [^\n]+/),
      grab(/function legacyId\(value\) \{[^\n]+\}/), grab(/function invoiceStatus\(value\) \{[^\n]+\}/), grab(/function legacyDateText[\s\S]*?\n\}/), grab(/function subscriptionStatus[\s\S]*?\n\}/), grab(/function planDisplayName[\s\S]*?\n\}/),
      grab(/function promotionEnumKey[^\n]+/),
      grab(/function promotionBenefitType[^\n]+/),
      grab(/function promotionAppliesTo[^\n]+/),
      grab(/function promotionStatusValue[^\n]+/),
      grab(/function promotionDisplayName[^\n]+/),
      grab(/function promotionNumber\(value\) \{[\s\S]*?\n\}/),
      grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/), grab(/const finiteNumber = [^\n]+/),
      grab(/const asObjectList = [^\n]+/),
      grab(/async function openMemberDetail\(memberId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await openMemberDetail(1);
    if (!modalHtml.includes('HD000003')) throw new Error('hồ sơ không hiện hóa đơn');
    if (!modalHtml.includes(money(1500000)) || !modalHtml.includes(money(200000))) {
      throw new Error('hồ sơ hiện sai tổng/công nợ hóa đơn');
    }
    if (modalHtml.includes('<img src=x')) throw new Error('số đời cũ trong hồ sơ chèn HTML nguyên văn');
  });

  await check('id trong option + lợi ích khuyến mại ép số', () => {
    const state = {
      members: [{ id: PAYLOAD, full_name: 'Nam', code: 'HV1' }],
      plans: [{ id: PAYLOAD, name: '6 tháng', price_vnd: 100, is_active: 1 }],
      invoices: [{ id: PAYLOAD, code: 'HD1', member_name: 'Nam', debt_vnd: 100 }],
      promotions: [{ id: PAYLOAD, name: 'KM', benefit_type: 'discount_percent', discount_value: PAYLOAD, applies_to: 'all' }],
    };
    function eligiblePromotions() { return state.promotions; }
    function bestPromotionId() { return ''; }
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/const legacyNumber = [^\n]+/), grab(/const nonnegativeInt = [^\n]+/), grab(/const finiteNumber = [^\n]+/),
      grab(/function legacyId\(value\) \{[^\n]+\}/), grab(/function invoiceStatus\(value\) \{[^\n]+\}/), grab(/function legacyDateText[\s\S]*?\n\}/), grab(/function subscriptionStatus[\s\S]*?\n\}/), grab(/function planDisplayName[\s\S]*?\n\}/),
      grab(/function promotionEnumKey[^\n]+/),
      grab(/function promotionBenefitType[^\n]+/),
      grab(/function promotionAppliesTo[^\n]+/),
      grab(/function promotionStatusValue[^\n]+/),
      grab(/function promotionDisplayName[^\n]+/),
      grab(/function promotionNumber\(value\) \{[\s\S]*?\n\}/),
      grab(/function promotionBenefit\(promotion\) \{[\s\S]*?\n\}/),
      grab(/function memberOptions\(selected = ''[^)]*\) \{[^\n]+/),
      grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
      grab(/function planIsActive\(plan\) \{[\s\S]*?\n\}/),
      grab(/function planOptions\(selected = ''\) \{[^\n]+/),
      grab(/function invoiceOptions\(selected = ''\) \{[^\n]+/),
      grab(/function promotionAudienceLabel\(promotion\) \{[\s\S]*?\n\}/),
      grab(/function promotionOptions\(selected = '', memberId = '', planId = '', keepPromotionId = ''\) \{[\s\S]*?\n\}/),
      grab(/function planOptionsWithAll\(selected = '', selectedLabel = ''\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    const html = memberOptions() + planOptions() + invoiceOptions() + promotionOptions() + planOptionsWithAll(PAYLOAD, 'Gói cũ');
    if (html.includes('<img src=x')) throw new Error('id/lợi ích dạng chữ chèn HTML: ' + html.slice(0, 200));
    if (promotionBenefit({ benefit_type: 'bonus_days', bonus_days: PAYLOAD }).includes('<img')) {
      throw new Error('ngày tặng dạng chữ chèn HTML');
    }
  });

  await check('bảng gói/khuyến mại/đăng ký/hội viên ép số đời cũ', () => {
    const state = {
      user: { role: 'admin' }, memberFilter: 'all', memberSearchResults: null,
      members: [{ id: 1, full_name: 'Nam', code: 'HV1', phone: '0901', status: 'active', debt_vnd: 0, workout_days_total: PAYLOAD, current_subscription: { plan_name: '6 tháng', promotion_name: 'KM', bonus_days_applied: PAYLOAD, start_date: '2026-01-01', end_date: '2026-07-01' } }],
      plans: [{ id: 1, name: '6 tháng', price_vnd: 100, duration_months: PAYLOAD, session_limit: PAYLOAD, is_active: 1 }],
      promotions: [{ id: 1, name: 'KM', start_date: '2026-01-01', end_date: '2026-02-01', plan_name: '', benefit_type: 'discount_percent', discount_value: 10, usage_limit: PAYLOAD, used_count: PAYLOAD, applies_to: 'all', status: 'active' }],
      subscriptions: [{ id: 1, member_id: 1, member_name: 'Nam', member_code: 'HV1', plan_name: '6 tháng', start_date: '2026-01-01', end_date: '2026-07-01', sessions_total: PAYLOAD, sessions_used: PAYLOAD, promotion_name: 'KM', bonus_days_applied: PAYLOAD, status: 'active' }],
      checkins: [],
    };
    const ICONS = { tag: '<svg></svg>', pause: '<svg></svg>' };
    let rowsHtml = '';
    function table(el, headers, rows) { rowsHtml += rows.join(''); }
    global.$ = () => ({});
    function badge(s) { return esc(s); }
    function promotionBadge(s) { return esc(s); }
    function promotionBenefit() { return 'Giảm 10%'; }
    function promotionAudienceLabel() { return 'mọi đăng ký'; }
    function memberCellButton(name) { return esc(name); }
    function memberRemaining() { return '10 ngày'; }
    function updateMemberFilterCounts() {}
    function localDateText() { return '2026-12-09'; }
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/const legacyNumber = [^\n]+/), grab(/const nonnegativeInt = [^\n]+/),
      grab(/function legacyId\(value\) \{[^\n]+\}/), grab(/function invoiceStatus\(value\) \{[^\n]+\}/), grab(/function legacyDateText[\s\S]*?\n\}/), grab(/function subscriptionStatus[\s\S]*?\n\}/), grab(/function planDisplayName[\s\S]*?\n\}/),
      grab(/function promotionEnumKey[^\n]+/),
      grab(/function promotionBenefitType[^\n]+/),
      grab(/function promotionAppliesTo[^\n]+/),
      grab(/function promotionStatusValue[^\n]+/),
      grab(/function promotionDisplayName[^\n]+/),
      grab(/function promotionNumber\(value\) \{[\s\S]*?\n\}/),
      grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
      grab(/function planIsActive\(plan\) \{[\s\S]*?\n\}/),
      grab(/function renderMembers\(\) \{[\s\S]*?\n\}/),
      grab(/function renderPlans\(\) \{[\s\S]*?\n\}/),
      grab(/function renderPromotions\(\) \{[\s\S]*?\n\}/),
      grab(/function renderSubscriptions\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    renderMembers(); renderPlans(); renderPromotions(); renderSubscriptions();
    if (rowsHtml.includes('<img src=x')) throw new Error('số đời cũ trong bảng chèn HTML nguyên văn');
  });

  await check('bấm đúp check-out/gắn mặt chỉ gửi một lượt', async () => {
    const state = {
      token: 't',
      faceEvents: [{ id: 4, external_member_id: 'FACE4' }],
      members: [{ id: 7, status: 'active' }],
      checkins: [],
    };
    let calls = 0;
    async function api(path) {
      calls++;
      await new Promise((r) => setTimeout(r, 20));
      return path.includes('checkout')
        ? { member_id: 7, member_code: 'HV7', member_name: 'Nam', checkout_at: '2026-12-09 10:00:00', checkin_at: '2026-12-09 09:00:00' }
        : {};
    }
    async function loadAll() {}
    async function reloadAfterAction() {}
    function toast() {}
    function showScanToast() {}
    function isInsideNow() { return false; }
    global.$ = () => ({ value: '7' });
    eval([
      grab(/const inFlightActions = new Set\(\);/),
      grab(/async function runActionOnce\(key, action\) \{[\s\S]*?\n\}/),
      grab(/async function checkout\(id\) \{[\s\S]*?\n\}/),
      grab(/async function assignFaceCode\(eventId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await Promise.all([checkout(11), checkout(11)]);
    if (calls !== 1) throw new Error(`check-out bấm đúp gửi ${calls} lượt`);
    calls = 0;
    await Promise.all([assignFaceCode(4), assignFaceCode(4)]);
    // Gắn mặt gồm POST face-code + POST quét lại = 2 lượt cho một lần bấm.
    if (calls !== 2) throw new Error(`gắn mặt bấm đúp gửi ${calls} lượt thay vì 2`);
  });

  await check('tải sao lưu bấm đúp một lượt + đăng xuất giữa chừng không tải file', async () => {
    const state = { token: 't' };
    let fetches = 0; let clicks = 0; let logoutMidway = false;
    global.fetch = async () => {
      fetches++;
      return {
        ok: true,
        blob: async () => { if (logoutMidway) state.token = ''; return {}; },
      };
    };
    global.document = { createElement: () => ({ click() { clicks++; } }) };
    global.URL = { createObjectURL: () => 'blob:x', revokeObjectURL() {} };
    function localDateText() { return '2026-12-09'; }
    function toast() {}
    eval([
      grab(/const inFlightActions = new Set\(\);/),
      grab(/async function runActionOnce\(key, action\) \{[\s\S]*?\n\}/),
      grab(/async function downloadBackup\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await Promise.all([downloadBackup(), downloadBackup()]);
    if (fetches !== 1 || clicks !== 1) throw new Error(`bấm đúp tải sao lưu: fetch=${fetches} click=${clicks}`);
    logoutMidway = true;
    await downloadBackup();
    if (clicks !== 1) throw new Error('đăng xuất giữa lúc tải sao lưu vẫn tải file xuống');
  });

  await check('lưu modal xong sau đăng xuất không toast/tải lại', async () => {
    const state = { token: 't', modalSeq: 0 };
    let modalSeq = 0; let modalSaving = false;
    let loadCalls = 0; let closeCalls = 0;
    const toasts = [];
    async function loadAll() { loadCalls++; }
    function closeModal() { closeCalls++; modalSeq++; }
    function toast(msg, err) { toasts.push([msg, err]); }
    const saveButton = { disabled: false, textContent: '' };
    const form = {
      innerHTML: '', onsubmit: null,
      querySelectorAll: () => [],
      querySelector: (sel) => (sel.includes('submit') ? saveButton : { focus() {} }),
    };
    global.$ = (sel) => (sel === '#modalForm' ? form : sel === '#modalTitle' ? { textContent: '' } : { classList: { remove() {} } });
    global.document = { querySelectorAll: () => [] };
    global.FormData = class { entries() { return []; } };
    eval(grab(/function openModal\(title, fieldsHtml, onSubmit, showSubmit = true\) \{[\s\S]*?\n\}/));
    openModal('Sửa', '<input name="x" />', async () => { state.token = ''; });
    await form.onsubmit({ preventDefault() {} });
    if (loadCalls || closeCalls || toasts.length) {
      throw new Error(`lưu xong sau đăng xuất vẫn load=${loadCalls} close=${closeCalls} toast=${JSON.stringify(toasts)}`);
    }
  });

  await check('poll trả sai dạng không vỡ + camera không reset mốc poll', async () => {
    const state = { token: 't', lastFaceEventId: 5, pendingFaceMemberId: null, scanToastQueue: [], scanToastShowing: false };
    async function api() { return { error: 'lạ' }; }
    eval(grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/));
    await pollFaceEventsOnce();
    const camera = grab(/async function showCameraEnroll\(\) \{[\s\S]*?\n\}/);
    if (camera.includes('state.lastFaceEventId = null')) {
      throw new Error('camera chụp xong reset mốc poll: lượt quét mới bị nuốt toast');
    }
  });

  await check('token mồ côi không user không vào app + nút quét/đồng bộ/đóng cửa chống bấm đúp', () => {
    if (!/if \(state\.token && state\.user\) enterApp\(\)/.test(src)) {
      throw new Error('token còn mà user hỏng vẫn enterApp với quyền mặc định staff');
    }
    for (const key of ['lan-scan', 'lan-diagnostics', 'update-check', 'dahahi-sync', 'close-shop']) {
      if (!src.includes(`runActionOnce('${key}'`)) throw new Error(`thiếu chống bấm đúp: ${key}`);
    }
    // Xuất CSV khóa theo từng loại (vòng 123): export-csv-${exportKind}.
    if (!src.includes('runActionOnce(`export-csv-${exportKind}`')) {
      throw new Error('thiếu chống bấm đúp: export-csv');
    }
    if (/result\.closed\}/.test(src)) throw new Error('số đóng cửa chèn nguyên văn vào HTML');
  });

  if (failures.length) {
    console.error('FAIL:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit89 js logic 4');
})().catch((e) => { console.error('FAIL harness:', e); process.exit(1); });
