// Vòng 149: logic JS sâu lần chín — đối tượng đã cũ vẫn xóa/mở
// modal, id biến thể checkout/gắn mặt/quét thử, ô tiền chữ số
// Ả Rập/toàn giác bị xóa sạch, trạng thái chèn vô hình lệch server,
// toast phiên cũ qua reloadAfterAction.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
const failures = [];
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOpt(re) { const m = src.match(re); return m ? m[0] : ''; }
async function check(name, fn) {
  try { await fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
const helpers = [
  grab(/function cleanLegacyText\(value\) \{[\s\S]*?\n\}/),
  grabOpt(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/),
  grab(/function faceCodeText\(value\) \{[\s\S]*?\n\}/),
  grab(/function faceCodeKey\(value\) \{[\s\S]*?\n\}/),
  grab(/const legacyNumber = [^\n]+/),
  grab(/const nonnegativeInt = [^\n]+/),
  grab(/const finiteNumber = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/),
  grab(/function legacyBool\(value, fallback = false\) \{[\s\S]*?\n\}/),
  grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
  grab(/function subscriptionStatus\(value\) \{[\s\S]*?\n\}/),
  grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
  grab(/function faceResult\(event\) \{[\s\S]*?\n\}/),
  grab(/const inFlightActions = new Set\(\);/),
  grab(/async function runActionOnce\(key, action\) \{[\s\S]*?\n\}/),
].join('\n');

(async () => {
  await check('xóa/mở bảo lưu/xem gói đã cũ báo Làm mới', async () => {
    const state = { token: 't', modalSeq: 0, members: [], plans: [], subscriptions: [] };
    let confirms = 0; let apiCalls = 0; let modals = 0;
    const toasts = [];
    global.confirm = () => { confirms++; return true; };
    async function api() { apiCalls++; return { member_id: 1 }; }
    async function reloadAfterAction() {}
    async function loadAll() {}
    function toast(msg, err) { toasts.push([msg, err]); }
    function openModal() { modals++; }
    function openMemberDetail() {}
    function memberCell() { return ''; }
    function planDisplayName(p) { return p ? 'gói' : ''; }
    function legacyDateText(v) { return String(v || ''); }
    function localDateText() { return '2026-12-11'; }
    function esc(v) { return String(v ?? ''); }
    eval([helpers,
      grab(/async function deleteMember\(id\) \{[^\n]+/),
      grab(/async function deletePlan\(id\) \{[^\n]+/),
      grab(/async function resumeSubscription\(id\) \{[^\n]+/),
      grab(/function openPlanMembers\(planId\) \{[\s\S]*?\n\}/),
      grab(/function startTrialPrompt\(memberId\) \{[\s\S]*?\n\}/),
      grab(/function addMeasurementPrompt\(memberId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await deleteMember(9); await deletePlan(9); await resumeSubscription(9);
    openPlanMembers(9); startTrialPrompt(9); addMeasurementPrompt(9);
    if (confirms || apiCalls || modals) {
      throw new Error(`đã cũ vẫn confirm=${confirms} api=${apiCalls} modal=${modals}`);
    }
    if (toasts.filter(([m]) => m.includes('Làm mới')).length < 6) {
      throw new Error('không báo Làm mới đủ: ' + JSON.stringify(toasts));
    }
  });

  await check('checkout/xóa lượt/gắn mặt id biến thể canonical', async () => {
    const state = {
      token: 't',
      faceEvents: [{ id: 4, external_member_id: 'FACE4' }],
      members: [{ id: 7, status: 'act\u200bive' }],
      checkins: [],
    };
    const paths = [];
    async function api(path) {
      paths.push(path);
      await new Promise((r) => setTimeout(r, 10));
      return { member_id: 7, checkout_at: '2026-12-11 10:00:00', checkin_at: '2026-12-11 09:00:00' };
    }
    async function loadAll() {}
    async function reloadAfterAction() {}
    function toast() {}
    function showScanToast() {}
    function isInsideNow() { return false; }
    global.confirm = () => true;
    global.$ = () => ({ value: '7' });
    eval([helpers,
      grab(/async function checkout\(id\) \{[\s\S]*?\n\}/),
      grab(/async function deleteFaceEvent\(eventId\) \{[\s\S]*?\n\}/),
      grab(/async function assignFaceCode\(eventId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await checkout('１１');
    await checkout('abc');
    await deleteFaceEvent('４');
    await Promise.all([assignFaceCode('４'), assignFaceCode(4)]);
    const joined = paths.join(' ');
    if (!joined.includes('/api/checkins/11/checkout')) throw new Error('checkout id biến thể: ' + joined);
    if (joined.includes('abc')) throw new Error('checkout id rác vẫn gọi API: ' + joined);
    if (!joined.includes('/api/face-events/4')) throw new Error('xóa lượt id biến thể: ' + joined);
    const faceCodeCalls = paths.filter((p) => p.includes('/face-code')).length;
    const rescanCalls = paths.filter((p) => p === '/api/face-events').length;
    if (faceCodeCalls !== 1) throw new Error(`gắn mặt bấm đúp biến thể gửi ${faceCodeCalls} lượt`);
    if (rescanCalls !== 1) throw new Error(`trạng thái vô hình không quét lại điểm danh: ${rescanCalls}`);
  });

  await check('quét thử id/mã biến thể và lượt đang trong phòng', async () => {
    const state = {
      token: 't',
      members: [{ id: '７', face_code: ' FACE7\u200b ', code: 'HV7' }],
      checkins: [{ member_id: '7' }],
    };
    const calls = [];
    async function api(path, options) { calls.push([path, options && options.body]); return {}; }
    async function pollFaceEvents() {}
    function toast(msg) { calls.push(['toast', msg]); }
    function isInsideNow() { return true; }
    const handlers = {};
    global.$ = (sel) => ({
      value: '7',
      addEventListener: (ev, fn) => { handlers[sel] = fn; },
    });
    eval([helpers,
      grabOpt(/function simulateMember\(\) \{[\s\S]*?\n\}/),
      grab(/\$\('#simulateScanBtn'\)\.addEventListener\('click',[\s\S]*?\n\}\)\);/),
      grab(/\$\('#simulateCheckoutBtn'\)\?\.addEventListener\('click',[\s\S]*?\n\}\)\);/),
    ].join('\n'));
    await handlers['#simulateScanBtn']();
    await handlers['#simulateCheckoutBtn']();
    const bodies = calls.map((c) => String(c[1] || '')).join(' ');
    if (!bodies.includes('"external_member_id":"FACE7"')) {
      throw new Error('mã quét thử chưa canonical: ' + JSON.stringify(calls));
    }
    if (calls.some((c) => c[0] === '/api/checkins')) {
      throw new Error('đang trong phòng vẫn tạo check-in mới: ' + JSON.stringify(calls));
    }
  });

  await check('ô tiền chữ số Ả Rập/toàn giác và số khổng lồ', () => {
    const state = { token: 't', modalSeq: 0 };
    let modalSeq = 0; let modalSaving = false;
    const input = {
      value: '٣٠٠٠٠٠', name: 'amount_vnd',
      addEventListener() {},
    };
    const form = {
      innerHTML: '', onsubmit: null,
      querySelectorAll: (sel) => (sel.includes('data-money') ? [input] : []),
      querySelector: () => null,
    };
    global.document = { querySelector: () => null, querySelectorAll: () => [] };
    global.$ = (sel) => (sel === '#modalForm' ? form
      : { textContent: '', classList: { remove() {}, add() {} } });
    function toast() {}
    function stopEnrollCamera() {}
    eval([helpers,
      grabOpt(/function moneyDigits\(value\) \{[\s\S]*?\n\}/),
      grab(/function openModal\(title, fieldsHtml, onSubmit, showSubmit = true\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    openModal('Thu tiền', '<input data-money>', async () => {});
    if (input.value !== '300.000') throw new Error('tiền Ả Rập thành: ' + input.value);
    input.value = '９'.repeat(400);
    openModal('Thu tiền', '<input data-money>', async () => {});
    if (!input.value || input.value.includes('∞') || input.value.replace(/\D/g, '').length > 15) {
      throw new Error('tiền khổng lồ hiện: ' + input.value.slice(0, 40));
    }
  });

  await check('trạng thái chèn vô hình canonical', () => {
    eval(helpers);
    if (memberStatusValue({ status: 'act\u200bive' }) !== 'active') throw new Error('member status vô hình');
    if (subscriptionStatus('can\u200bcelled') !== 'cancelled') throw new Error('subscription status vô hình');
    if (invoiceStatus('can\u200bcelled') !== 'cancelled') throw new Error('invoice status vô hình');
    if (faceResult({ result: 'rej\u200bected' }) !== 'rejected') throw new Error('face result vô hình');
  });

  await check('reloadAfterAction phiên cũ không toast phiên mới', async () => {
    const state = { token: 'old' };
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    async function loadAll() { state.token = 'new'; }
    eval([helpers,
      grab(/async function reloadAfterAction\(successMessage = ''\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await reloadAfterAction('Đã xóa');
    if (toasts.length) throw new Error('toast phiên cũ lọt sang phiên mới: ' + JSON.stringify(toasts));
  });

  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK test_audit149_js_logic9');
})();
