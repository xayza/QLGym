// Vòng 80: thêm hội viên chọn cả gói lẫn tập thử thì tập thử bị đốt
// oan (gói bắt đầu ngay thay thế tập thử); nút Check-out trong hồ sơ
// chèn id nguyên văn vào onclick; còn lại âm/rác hiện số âm.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
async function checkAsync(name, fn) {
  try { await fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}

function extract(name, nextName) {
  const start = src.indexOf(`function ${name}`);
  const asyncStart = src.indexOf(`async function ${name}`);
  const from = asyncStart >= 0 && (start < 0 || asyncStart < start) ? asyncStart : start;
  if (from < 0) throw new Error(`không thấy hàm ${name}`);
  const end = src.indexOf(nextName, from);
  if (end < 0) throw new Error(`không thấy mốc kết thúc ${name}`);
  return src.slice(from, end);
}

(async () => {
  await checkAsync('chọn gói thì không đốt tập thử', async () => {
    const fn = extract('createMemberWithPlan', '\nfunction newMemberFromFace');
    let memberPayload = null;
    const state = { invoices: [{ id: 9, subscription_id: 7, debt_vnd: 0 }] };
    async function api(path, options) {
      if (path === '/api/members') {
        memberPayload = JSON.parse(options.body);
        return { id: 5 };
      }
      if (path === '/api/subscriptions') return { id: 7 };
      return {};
    }
    async function loadAll() {}
    function scheduleAfterModal() {}
    function newPayment() {}
    const createFn = eval(`${fn}; createMemberWithPlan`);
    await createFn({
      full_name: 'A', phone: '0901234567', plan_id: '3',
      paid_amount: '0', trial_days: '7',
    });
    if (Number(memberPayload.trial_days || 0) !== 0) {
      throw new Error(`trial_days vẫn gửi ${memberPayload.trial_days} kèm gói`);
    }
  });

  check('nút check-out hồ sơ ép Number id', () => {
    if (!src.includes('checkout(${legacyId(detail.open_checkin.id)})')) {
      throw new Error('detail.open_checkin.id chèn nguyên văn vào onclick');
    }
  });

  check('memberRemaining không hiện số âm', () => {
    const fn = extract('memberRemaining', '\nfunction applyRoleVisibility');
    const helpers = [
      src.match(/function cleanLegacyText[\s\S]*?\n\}/)[0],
      src.match(/const legacyNumber = [^\n]+/)[0],
      src.match(/const nonnegativeInt = [^\n]+/)[0],
    ].join('\n');
    const remainingFn = eval(`${helpers}\n${fn}; memberRemaining`);
    const text = remainingFn({
      status: 'active',
      active_subscription: { days_remaining: -5, total_days: 30 },
      current_subscription: null,
    });
    if (text.includes('-5')) throw new Error(`còn lại âm: ${text}`);
    const sessions = remainingFn({
      status: 'active',
      active_subscription: {
        sessions_total: 10, sessions_remaining: -2,
        days_remaining: 5, total_days: 30,
      },
      current_subscription: null,
    });
    if (sessions.includes('-2')) throw new Error(`buổi còn lại âm: ${sessions}`);
  });

  if (failures.length) { console.error(failures.join('\n')); process.exit(1); }
  console.log('audit80 JS OK');
})();
