// Vòng 31: race logic JS — poll quét mặt chồng nhau, QR cũ ghi đè khi đã
// đổi phương thức, form cài đặt bị poll ghi đè lúc đang gõ, hiển thị
// tiền/ngày/tên biên, popup in bị chặn, camera/modal/tìm kiếm race.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'vietqrAccountText', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'vietqrAccountText', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  // --- Hiển thị biên: money / fmtUtcToLocal / initials ---
  {
    const pieces = [
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/), grab(/const legacyNumber = [^\n]+/), grab(/const money = [^\n]+/),
      grab(/function fmtUtcToLocal\(value\) \{[\s\S]*?\n\}/),
      grab(/function initials\(name\) \{[\s\S]*?\n\}/),
    ].join('\n');
    eval(pieces.replace('const money', 'var money'));
    check('money NaN', () => { if (money(NaN) !== '0đ') throw new Error(money(NaN)); });
    check('money Infinity', () => { if (money(Infinity) !== '0đ') throw new Error(money(Infinity)); });
    check('money âm', () => { if (!money(-1500).includes('1.500')) throw new Error(money(-1500)); });
    check('money rất lớn', () => { if (!money(123456789012).includes('123.456.789.012')) throw new Error(money(123456789012)); });
    check('fmt ngày không tồn tại 30/02', () => {
      const out = fmtUtcToLocal('2026-02-30 10:00:00');
      if (out !== '2026-02-30 10:00:00') throw new Error('bị đổi thành ' + out);
    });
    check('fmt giờ 99', () => {
      const out = fmtUtcToLocal('2026-01-01 99:00:00');
      if (out !== '2026-01-01 99:00:00') throw new Error('bị đổi thành ' + out);
    });
    check('fmt hợp lệ', () => {
      if (!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(fmtUtcToLocal('2026-01-01 00:30:00'))) throw new Error('sai định dạng');
    });
    check('initials rỗng', () => { if (initials('') !== '?') throw new Error(JSON.stringify(initials(''))); });
    check('initials emoji', () => { if (initials('😀 An') !== '😀A') throw new Error(JSON.stringify(initials('😀 An'))); });
  }

  // --- Poll quét mặt chồng nhau không được nhân đôi toast ---
  {
    let faceCalls = 0;
    const state = { token: 't', lastFaceEventId: 0, pendingFaceMemberId: null, scanToastQueue: [], scanToastShowing: false };
    async function api(path) {
      if (path.startsWith('/api/face-events')) { faceCalls++; await sleep(60); return [{ id: 1, result: 'checkin', member_id: 1 }]; }
      throw new Error('unexpected ' + path);
    }
    async function loadAll() {}
    function toast() {}
    function closeModal() {}
    let shown = 0;
    function showScanToast() { shown++; state.scanToastShowing = true; }
    let pollFaceInFlight = false;
    eval([
      grab(/function trimScanToastQueue\(queue\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEventsOnce\(\) \{[\s\S]*?\n\}/),
      grab(/async function pollFaceEvents\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await Promise.all([pollFaceEvents(), pollFaceEvents(), pollFaceEvents()]);
    check('poll chồng nhau', () => {
      if (faceCalls !== 1) throw new Error(`gọi face-events ${faceCalls} lần`);
      if (shown !== 1) throw new Error(`hiện toast ${shown} lần`);
    });
  }

  // --- QR cũ không ghi đè khi đã chuyển về tiền mặt ---
  {
    const boxEl = { innerHTML: '' };
    global.document = { querySelector: (sel) => (sel === '#vietqrBox' ? boxEl : { textContent: '' }) };
    let resolveQr;
    async function api(path) {
      if (path.startsWith('/api/vietqr?')) return new Promise((r) => { resolveQr = () => r({ url: 'https://img.vietqr.io/x.png', code: 'HD000001' }); });
      return { paid: false };
    }
    function toast() {}
    async function loadAll() {}
    function closeModal() {}
    let vietqrTimer = null;
    let vietqrSeq = 0; let vietqrRefreshTimer = null;
    eval([
      grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
      grab(/function esc\(value\) \{[\s\S]*?\n\}/),
      grab(/async function toggleVietqr\(select\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    const form = { invoice_id: { value: '1' }, amount_vnd: { value: '300000' } };
    const select = { value: 'transfer', closest: () => form };
    const pending = toggleVietqr(select);
    select.value = 'cash';
    await toggleVietqr(select);
    resolveQr();
    await pending;
    await sleep(20);
    check('QR cũ ghi đè tiền mặt', () => {
      if (boxEl.innerHTML.includes('img.vietqr.io')) throw new Error('QR vẫn hiện sau khi đổi sang tiền mặt');
      if (vietqrTimer) throw new Error('timer QR cũ vẫn chạy');
    });
    check('đổi hóa đơn/số tiền phải tạo lại QR', () => {
      const fn = grab(/function newPayment\(invoiceId = '', presetMethod = ''\) \{[\s\S]*?\n\}/);
      if (!/name="invoice_id" onchange="syncPaymentAmount\(this\); refreshVietqr\(\)"/.test(fn)) throw new Error('select hóa đơn không refresh QR');
      if (!/name="amount_vnd"[^>]*onchange="refreshVietqr\(\)"/.test(fn)) throw new Error('ô số tiền không refresh QR');
    });
  }

  // --- Form cài đặt đang gõ không bị poll/render ghi đè ---
  {
    const fields = {
      '#vietqrBank': { value: '', dataset: {} },
      '#vietqrAccount': { value: '999888', dataset: { dirty: '1' } },
      '#vietqrName': { value: '', dataset: {} },
      '#vietqrSepay': { value: '', dataset: {} },
      '#vietqrConfigBadge': { textContent: '', className: '' },
    };
    global.document = { querySelector: (sel) => fields[sel] || null };
    const state = { vietqrSettings: { bank: 'MB', account: '111222', account_name: 'A' } };
    eval([
      grab(/const \$ = \(selector\) => document\.querySelector\(selector\);/),
      grab(/function fillVietqrForm\(\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    fillVietqrForm();
    check('fillVietqrForm ghi đè đang gõ', () => {
      if (fields['#vietqrAccount'].value !== '999888') throw new Error('số tài khoản đang gõ bị ghi đè thành ' + fields['#vietqrAccount'].value);
    });
    check('renderKiosk giữ form DAHAHI đang gõ', () => {
      const fn = grab(/function renderKiosk\(\) \{[\s\S]*?\n\}/);
      if (!/dataset\.dirty/.test(fn)) throw new Error('renderKiosk không xét dirty');
    });
  }

  // --- In biên nhận khi popup bị chặn không được vỡ ---
  {
    const state = { invoices: [{ id: 1, status: 'paid', code: 'HD000001', member_name: 'A', member_code: 'HV1', plan_name: '1 tháng', total_vnd: 1, discount_vnd: 0, paid_vnd: 1, debt_vnd: 0 }] };
    const toasts = [];
    function toast(msg, err) { toasts.push([msg, err]); }
    const money = (v) => `${v}đ`;
    global.window = { open: () => null };
    eval([
      grab(/function esc\(value\) \{[\s\S]*?\n\}/),
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/const legacyNumber = [^\n]+/),
      grab(/const nonnegativeInt = [^\n]+/),
      grab(/function legacyId\(value\) \{[^\n]+\}/),
      grab(/function invoiceStatus\(value\) \{[^\n]+\}/),
      grab(/function printReceipt\(invoiceId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    check('printReceipt popup bị chặn', () => {
      printReceipt(1);
      if (!toasts.length || !toasts[0][1]) throw new Error('không báo lỗi popup bị chặn');
    });
  }

  // --- Race còn lại: camera hủy lúc đang xin quyền, modal đóng/mở lại
  // lúc đang lưu, tìm kiếm toàn app trả về sai thứ tự, localStorage hỏng ---
  check('camera enroll hủy lúc chờ quyền', () => {
    const fn = grab(/async function showCameraEnroll\(\) \{[\s\S]*?\n\}/);
    if (!/enrollGen/.test(fn)) throw new Error('showCameraEnroll không có generation chống stream mồ côi');
  });
  check('modal lưu xong không đóng modal mới', () => {
    const fn = grab(/function openModal\(title, fieldsHtml, onSubmit, showSubmit = true\) \{[\s\S]*?\n\}/);
    if (!/modalSeq/.test(fn)) throw new Error('openModal không có modalSeq');
  });
  check('tìm kiếm toàn app sai thứ tự', () => {
    if (!/globalSearchSeq/.test(src)) throw new Error('không có globalSearchSeq chống kết quả cũ ghi đè');
  });
  check('localStorage hỏng không sập app', () => {
    if (/JSON\.parse\(localStorage\.getItem\('qlgym_user'\)/.test(src)) throw new Error('state init parse trực tiếp localStorage');
  });

  if (failures.length) {
    console.error('audit31 FAIL:\n- ' + failures.join('\n- '));
    process.exit(1);
  }
  console.log('audit31 OK: poll/QR/camera/modal/tìm kiếm không race, form cài đặt không bị ghi đè, hiển thị biên đúng');
  process.exit(0);
})().catch((e) => { console.error('audit31 FAIL:', e.stack || e.message); process.exit(1); });
