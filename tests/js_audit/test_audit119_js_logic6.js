// Vòng 119: logic JS sâu lần sáu — loadAll API phụ lỗi xóa chuông/
// cài đặt, dashboard/bảng hội viên/hồ sơ/form còn id-số-ngày biến thể
// nguyên văn, mặt lạ tương lai bị lấy làm lượt vừa quét.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const HELPERS = [
  /function cleanLegacyText\(value\) \{[\s\S]*?\n\}/,
  /function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/,
  /function faceCodeText\(value\) \{[\s\S]*?\n\}/,
  /function faceCodeKey\(value\) \{[\s\S]*?\n\}/,
  /function moneyDigits\(value\) \{[\s\S]*?\n\}/,
  /function vietqrAccountText\(value\) \{[\s\S]*?\n\}/,
  /function cleanLegacyNote\(value\) \{[\s\S]*?\n\}/,
  /function canonicalRole\(value\) \{[\s\S]*?\n\}/,
  /function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/,
  /const legacyNumber = [^\n]+/,
  /const money = [^\n]+/,
  /const nonnegativeInt = [^\n]+/,
  /function invoiceStatus\(value\) \{[^\n]+\}/,
  /function invoiceCodeText\(value, invoiceId\) \{[\s\S]*?\n\}/,
  /function invoiceDebt\(invoice\) \{[\s\S]*?\n\}/,
  /function paymentMethod\(value\) \{[\s\S]*?\n\}/,
  /const signedInt = [^\n]+/,
  /const finiteNumber = [^\n]+/,
  /function legacyId\(value\) \{[^\n]+\}/,
  /function legacyDateText\(value\) \{[\s\S]*?\n\}/,
  /function faceResult\(event\) \{[\s\S]*?\n\}/,
  /function checkinSource\(checkin\) \{[\s\S]*?\n\}/,
  /function legacyDateTimeText\(value\) \{[\s\S]*?\n\}/,
  /function checkoutValue\(checkin\) \{[\s\S]*?\n\}/,
  /function subscriptionStatus\(value\) \{[\s\S]*?\n\}/,
  /function memberStatusValue\(value\) \{[\s\S]*?\n\}/,
  /function faceMemberExists\(event\) \{[\s\S]*?\n\}/,
  /function safeAvatarPath\(value\) \{[\s\S]*?\n\}/,
  /function fmtUtcToLocal\(value\) \{[\s\S]*?\n\}/,
  /function planDisplayName\(plan\) \{[\s\S]*?\n\}/,
  /const asObjectList = [^\n]+/,
  /function localDateText\(d\) \{[\s\S]*?\n\}/,
];
const helpers = () => HELPERS.map(grab).join('\n');
const esc = (v) => String(v ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[c]));

(async () => {
  await check('loadAll: chuông/VietQR/tài khoản/nhật ký lỗi không xóa dữ liệu cũ', async () => {
    const state = {
      user: { role: 'admin' }, lastFaceEventId: 0,
      notifications: [{ title: 'chuông cũ' }],
      vietqrSettings: { bank: 'MB', account: '123' },
      users: [{ id: 1 }], auditLogs: [{ action: 'cu' }],
      dahahiSettings: null, deviceInfo: null, trainers: [], ptSessions: [], classes: [],
    };
    let loadAllSeq = 0;
    global.$ = () => null;
    let rendered = 0;
    function renderAll() { rendered++; }
    async function loadReport() { return true; }
    async function api(path) {
      if (['/api/notifications', '/api/settings/vietqr', '/api/users', '/api/audit-logs'].includes(path)) {
        throw new Error('API phụ lỗi');
      }
      return [];
    }
    eval([helpers(), grab(/async function loadAll\(scanOnly = false\) \{[\s\S]*?\n\}/)].join('\n'));
    await loadAll();
    if (!rendered) throw new Error('loadAll không render khi API phụ lỗi');
    if (state.notifications[0]?.title !== 'chuông cũ') throw new Error('lỗi chuông làm mất chuông cũ');
    if (state.vietqrSettings?.bank !== 'MB') throw new Error('lỗi VietQR làm mất cài đặt cũ (badge/form trắng)');
    if (state.users.length !== 1 || state.auditLogs.length !== 1) throw new Error('lỗi tài khoản/nhật ký làm mất dữ liệu cũ');
  });

  await check('dashboard: id/số/ngày biến thể hiện đúng, nút bấm đúng người', async () => {
    const state = { user: { role: 'staff' }, plans: [], checkins: [] };
    let dashboardSeq = 0;
    const ICONS = { users: '', activity: '', scan: '', clock: '', wallet: '', trend: '', tag: '', box: '' };
    const els = {};
    global.$ = (sel) => (els[sel] ||= { innerHTML: '' });
    function memberCellButton(name, code, avatar, extra, id) { return `<button onclick="openMemberDetail(${id})">${esc(name)} ${esc(extra)}</button>`; }
    function promotionDisplayName() { return ''; }
    function promotionBenefit() { return ''; }
    function planIsActive() { return true; }
    async function api() {
      return {
        active_members: '５', total_members: 5, new_members_month: 1, inside_now: '１',
        checkins_today: 1, frozen_members: 0, expired_members: 0,
        revenue_today_vnd: 0, revenue_month_vnd: 0, revenue_year_vnd: 0,
        expiring_soon: [{ id: '２', member_id: '３', member_name: 'Nam', member_code: 'HV3', plan_name: '6 tháng', reminder_tier: '7 ngày', days_remaining: '２', end_date: '17-12-2026', bonus_days_applied: '７' }],
        inside_list: [{ id: '４', member_id: '３', member_name: 'Nam', member_code: 'HV3', plan_name: '6 tháng', checkin_at: '10-12-2026 08:05:00', source: 'face' }],
        popular_plans: [{ id: '５', name: '6 tháng', total: '１２' }],
        active_promotions: [],
        birthdays: [{ id: '６', full_name: 'Lan', code: 'HV6', in_days: '0', birthday: '10-12-2026' }],
        trials: [{ id: '７', full_name: 'Huy', code: 'HV7', trial_until: '12-12-2026' }],
        low_stock_products: [{ name: '\u200b\u202e', stock: '２' }],
      };
    }
    eval([helpers(), grab(/async function renderDashboard\(\) \{[\s\S]*?\n\}/)].join('\n'));
    await renderDashboard();
    const html = Object.values(els).map((el) => el.innerHTML).join('\n');
    for (const needle of ['renewSubscription(2)', 'openMemberDetail(3)', 'checkout(4)',
      'openPlanMembers(5)', 'openMemberDetail(6)', 'newSubscription(7)',
      'Hết 2026-12-17', 'Vào lúc 08:05', 'Sinh nhật hôm nay', 'Tập thử đến 2026-12-12',
      'Sản phẩm không tên']) {
      if (!html.includes(needle)) throw new Error(`dashboard thiếu "${needle}"`);
    }
    if (html.includes('NaN') || html.includes('(0)') || html.includes('17-12-2026')) {
      throw new Error('dashboard còn NaN/id 0/ngày nguyên văn biến thể');
    }
  });

  await check('bảng hội viên + bộ lọc + chọn hội viên: trạng thái/nợ/mặt/id biến thể', () => {
    const sub = {
      plan_name: '\u200b', promotion_name: 'ＫＭ ２０％', bonus_days_applied: '７',
      start_date: '01-12-2026', end_date: '31-05-2027',
      sessions_total: 0, days_remaining: '１０', total_days: '１８０',
    };
    const state = {
      user: { role: 'staff' }, memberFilter: 'active', memberSearchResults: null,
      members: [{
        id: '２', full_name: 'Ｎａｍ', code: 'ＨＶ２', phone: '０９０１２３４５６７',
        email: 'ｎａｍ＠example.com', status: ' Ａｃｔｉｖｅ ', debt_vnd: '300.000',
        face_seen: 'false', face_code: '\u200b', face_status: 'Ｃｈờ quét',
        workout_days_total: '３', last_checkin_at: '09-12-2026 08:00:00',
        current_subscription: sub, active_subscription: sub,
      }],
      checkins: [{ id: '９', member_id: '２' }],
    };
    const buttons = ['all', 'active', 'debt', 'face_pending', 'face_seen'].map((filter) => ({
      dataset: { filter, label: filter }, innerHTML: '', textContent: filter,
    }));
    global.document = { querySelectorAll: () => buttons };
    global.$ = () => ({});
    const ICONS = { tag: '' };
    let rowsHtml = '';
    function table(el, headers, rows) { rowsHtml = rows.join(''); }
    function memberCellButton(name, code, avatar, extra, id) {
      return `<button onclick="openMemberDetail(${id})">${esc(name)} ${esc(code)} ${esc(extra)}</button>`;
    }
    function badge(s) { return esc(s); }
    function isInsideNow() { return true; }
    let checkedOut = null;
    function checkout(id) { checkedOut = id; }
    function newCheckin() { throw new Error('đang trong phòng mà check-in lại'); }
    function newSubscription() {}
    function openMemberDetail() {}
    function toast(msg) { throw new Error('toast: ' + msg); }
    eval([
      helpers(),
      grab(/function memberRemaining\(member\) \{[\s\S]*?\n\}/),
      grab(/function updateMemberFilterCounts\(\) \{[\s\S]*?\n\}/),
      grab(/function renderMembers\(\) \{[\s\S]*?\n\}/),
      grab(/function memberOptions\(selected = ''[^)]*\) \{[^\n]+/),
      grab(/function quickCheckinMember\(memberId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    renderMembers();
    const counts = Object.fromEntries(buttons.map((b) => [b.dataset.filter, b.innerHTML]));
    if (!counts.active.includes('>1<') || !counts.debt.includes('>1<')
        || !counts.face_pending.includes('>1<') || !counts.face_seen.includes('>0<')) {
      throw new Error(`đếm bộ lọc sai: ${JSON.stringify(counts)}`);
    }
    for (const needle of ['openMemberDetail(2)', 'newSubscription(2)', 'quickPayMember(2)',
      'quickCheckinMember(2)', 'editMember(2)', 'deleteMember(2)', '0901234567',
      'nam@example.com', '2026-12-01 → 2027-05-31', 'Cuối: 2026-12-09', 'Check-out',
      'Không rõ gói', 'KM 20%']) {
      if (!rowsHtml.includes(needle)) throw new Error(`bảng hội viên thiếu "${needle}": ${rowsHtml.slice(0, 400)}`);
    }
    const options = memberOptions('２');
    if (!options.includes('value="2"') || !options.includes('selected') || !options.includes('Nam (HV2)')) {
      throw new Error(`memberOptions sai: ${options}`);
    }
    quickCheckinMember('２');
    if (checkedOut !== 9) throw new Error(`quickCheckin không check-out đúng lượt: ${checkedOut}`);
    if (memberRemaining({ status: 'trial', trial_until: '12-12-2026' }) !== 'Tập thử đến 2026-12-12') {
      throw new Error('memberRemaining ngày tập thử nguyên văn');
    }
  });

  await check('hồ sơ hội viên: ngày/id/checkout biến thể hiện đúng', async () => {
    const state = { token: 't', user: { role: 'staff' }, modalSeq: 0 };
    let memberDetailSeq = 0;
    let detailMember = null;
    const statusText = { active: 'Đang tập' };
    const ICONS = { tag: '', alert: '' };
    function badge(s) { return esc(s); }
    function avatarHtml() { return ''; }
    function memberRemaining() { return '10 ngày'; }
    function isInsideNow() { return true; }
    function toast(msg) { throw new Error('toast: ' + msg); }
    let modalHtml = '';
    function openModal(title, html) { modalHtml = html; }
    global.document = { querySelector: () => ({ classList: { add() {} } }) };
    let apiPath = '';
    async function api(path) {
      apiPath = path;
      return {
        member: {
          id: '２', full_name: 'Nam', code: 'HV2', phone: '0901', status: 'active',
          debt_vnd: '300.000', trial_until: '',
          current_subscription: { plan_name: '6 tháng', end_date: '31-05-2027' },
        },
        subscriptions: [{ id: '３', status: 'active', start_date: '01-12-2026', end_date: '31-05-2027', plan_name: '6 tháng', promotion_name: '', missed_promotions: [] }],
        invoices: [{ id: '４', code: 'HD000004', status: 'partial', total_vnd: 500000, paid_vnd: 200000, debt_vnd: '300.000', last_paid_at: '09-12-2026 09:00:00' }],
        checkins: [{ checkin_at: '10-12-2026 08:00:00', checkout_at: 'false', source: 'face' }],
        payments: [{ paid_at: '09-12-2026 09:00:00', invoice_code: 'HD000004', invoice_status: 'partial', amount_vnd: 200000 }],
        face_events: [{ occurred_at: '10-12-2026 08:00:00', result: 'checkin' }],
        attendance: {
          total_days: 1, total_visits: 1, days_this_month: 1, current_streak_days: 1,
          last_checkin_at: '10-12-2026 08:00:00',
          dates: [{ day: '09-12-2026', visits: 1, first_in: '09-12-2026 08:00:00', last_out: '09-12-2026 09:30:00', has_open: 'false' }],
        },
        sales: [],
        measurements: [{ measured_on: '09-12-2026', weight_kg: 70 }],
        open_checkin: { id: '５' },
      };
    }
    eval([helpers(), grab(/async function openMemberDetail\(memberId\) \{[\s\S]*?\n\}/)].join('\n'));
    await openMemberDetail('２');
    if (apiPath !== '/api/members/2/detail') throw new Error(`hồ sơ gọi sai đường id biến thể: ${apiPath}`);
    for (const needle of ['renewSubscription(3)', 'changeSubscription(3)', 'newPayment(4)',
      'checkout(5)', 'newSubscription(2)', 'editMember(2)', '2026-12-01 → 2027-05-31',
      '2026-12-10 08:00:00', 'Đang trong phòng', '2026-12-09', 'ra 09:30']) {
      if (!modalHtml.includes(needle)) throw new Error(`hồ sơ thiếu "${needle}"`);
    }
    if (modalHtml.includes('false') || modalHtml.includes('09-12-2026') || modalHtml.includes('(0)')) {
      throw new Error('hồ sơ còn checkout false/ngày nguyên văn/id 0');
    }
  });

  await check('form hội viên/VietQR/chuông/thu tiền: biến thể canonical, avatar rác bị bỏ', () => {
    const state = {
      vietqrSettings: { bank: 'ｍｂ', account: '１２３４５６', account_name: '\u200bNguyen Van A', configured: 'ｔｒｕｅ', version: '４' },
      notifications: [{ member_id: '５', title: 'Nợ', detail: 'x', page: 'members' }],
      invoices: [{ id: '６', debt_vnd: '300.000' }],
    };
    const pageMeta = { members: ['Hội viên', ''], dashboard: ['Tổng quan', ''] };
    const els = {
      '#vietqrBank': { value: '', dataset: {} },
      '#vietqrAccount': { value: '', dataset: {} },
      '#vietqrName': { value: '', dataset: {} },
      '#vietqrSepay': { value: '', dataset: {} },
      '#vietqrConfigBadge': { textContent: '', className: '' },
      '#bellBadge': { textContent: '', classList: { toggle() {} } },
      '#bellPanel': { innerHTML: '' },
    };
    global.$ = (sel) => els[sel] || null;
    function avatarHtml() { return ''; }
    function planOptions() { return ''; }
    eval([
      helpers(),
      grab(/function memberForm\(member = \{\}, faceEvent = null\) \{[\s\S]*?\n\}/),
      grab(/function fillVietqrForm\(\) \{[\s\S]*?\n\}/),
      grab(/function renderBell\(\) \{[\s\S]*?\n\}/),
      grab(/function syncPaymentAmount\(select\) \{[\s\S]*?\n\}/),
      grab(/function faceEventImage\(event\) \{[\s\S]*?\n\}/),
      grab(/function workoutDurationText\(inAt, outAt\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    const form = memberForm({
      id: '２', version: '３', full_name: 'Ｎａｍ', phone: '０９０１',
      birth_date: '09/12/1990', avatar_path: 'javascript:alert(1)',
      email: 'ｎａｍ＠example.com', gender: 'Ｎａｍ', address: '\u200bHa Noi', note: '\u202eGhi chu',
    });
    for (const needle of ['name="expected_version" value="3"', 'value="Nam"', 'value="0901"',
      'value="1990-12-09"', 'value="nam@example.com"']) {
      if (!form.includes(needle)) throw new Error(`form hội viên thiếu "${needle}"`);
    }
    if (form.includes('javascript:')) throw new Error('form hội viên giữ avatar javascript: gửi lại server');
    fillVietqrForm();
    if (els['#vietqrBank'].value !== 'mb' || els['#vietqrAccount'].value !== '123456'
        || els['#vietqrName'].value !== 'Nguyen Van A'
        || String(els['#vietqrBank'].dataset.version) !== '4'
        || els['#vietqrConfigBadge'].textContent !== 'mb · 123456') {
      throw new Error(`form VietQR chưa canonical: ${JSON.stringify(els['#vietqrBank'])} badge=${els['#vietqrConfigBadge'].textContent}`);
    }
    renderBell();
    if (!els['#bellPanel'].innerHTML.includes('openNotification(5,')) {
      throw new Error(`chuông mở sai hồ sơ id biến thể: ${els['#bellPanel'].innerHTML}`);
    }
    const amount = { value: '' };
    syncPaymentAmount({ value: '６', form: { amount_vnd: amount } });
    if (amount.value !== '300.000') throw new Error(`đổi hóa đơn không đồng bộ số tiền nợ biến thể: ${amount.value}`);
    if (faceEventImage({ image_url: 'data:image/svg+xml,<svg onload=alert(1)>' })) {
      throw new Error('ảnh mặt nhận data:image/svg+xml');
    }
    const raw = JSON.stringify({ 'ｉｍａｇｅＵｒｌ': '/faces/a.jpg' });
    if (faceEventImage({ raw_payload: raw }) !== '/faces/a.jpg') {
      throw new Error('ảnh mặt khóa toàn giác không đọc được');
    }
    if (workoutDurationText('10-12-2026 08:00:00', '10-12-2026 09:30:00') !== '1 giờ 30 phút') {
      throw new Error('thời lượng buổi tập ngày dd-mm-yyyy không tính được');
    }
  });

  await check('mặt lạ tương lai không bị lấy + tạo hội viên thu tiền hóa đơn biến thể', async () => {
    const now = Date.now();
    const iso = (t) => new Date(t).toISOString().slice(0, 19).replace('T', ' ');
    const state = {
      faceEvents: [
        { id: 2, result: 'rejected', external_member_id: 'FUTURE', member_id: null, occurred_at: iso(now + 86400000) },
        { id: 1, result: 'rejected', external_member_id: 'RECENT', member_id: '８', member_exists: '0', occurred_at: iso(now - 60000) },
      ],
      invoices: [{ id: '４', subscription_id: '９', debt_vnd: '300.000' }],
    };
    eval([helpers(), grab(/function latestUnknownFace\(\) \{[\s\S]*?\n\}/)].join('\n'));
    const found = latestUnknownFace();
    if (!found || found.external_member_id !== 'RECENT') {
      throw new Error(`latestUnknownFace lấy sai lượt: ${found?.external_member_id}`);
    }
    const calls = [];
    async function api(path, options = {}) {
      calls.push([path, options.body ? JSON.parse(options.body) : null]);
      if (path === '/api/members') return { id: 2 };
      if (path === '/api/subscriptions') return { id: 9 };
      if (path === '/api/invoices') return state.invoices;
      return {};
    }
    async function loadAll() {}
    function scheduleAfterModal() {}
    function toast() {}
    function newPayment() { throw new Error('còn tiền thu ngay mà mở QR thay vì thu'); }
    eval([helpers(), grab(/async function settleInvoicePayment\(subscriptionId, data, amountName = 'paid_amount'\) \{[\s\S]*?\n\}/), grab(/async function createMemberWithPlan\(data\) \{[\s\S]*?\n\}/)].join('\n'));
    await createMemberWithPlan({ full_name: 'Nam', plan_id: '3', paid_amount: '100.000' });
    const payment = calls.find(([path]) => path === '/api/payments');
    if (!payment || payment[1].invoice_id !== 4 || payment[1].amount_vnd !== 100000) {
      throw new Error(`thu tiền ngay không khớp hóa đơn biến thể: ${JSON.stringify(calls)}`);
    }
  });

  if (failures.length) {
    console.error('FAIL:\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit119 js logic 6');
})().catch((e) => { console.error('FAIL harness:', e); process.exit(1); });
