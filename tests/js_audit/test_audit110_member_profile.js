// Vòng 110: hồ sơ/danh sách hội viên đời cũ biến thể toàn giác/vô hình
// (status, result, invoice_status, tên/mã/SĐT/email, avatar scheme lạ,
// công nợ/tập thử) hiện đúng thay vì dòng trống/nhãn nguyên văn.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceCodeText', 'invoiceDebt', 'paymentMethod']) {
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
eval(['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
const failures = [];
function check(name, fn) {
  try { const r = fn(); if (r && r.catch) return r.catch((e) => failures.push(`${name}: ${e.message}`)); }
  catch (e) { failures.push(`${name}: ${e.message}`); }
  return Promise.resolve();
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

(async () => {
  await check('hồ sơ hội viên biến thể đời cũ', async () => {
    const state = {
      token: 'token110',
      user: { role: 'admin' },
      modalSeq: 0,
      members: [],
      memberSearchResults: null,
      memberFilter: 'all',
      checkins: [],
    };
    let memberDetailSeq = 0;
    let detailMember = null;
    const ICONS = { tag: '<svg></svg>', alert: '<svg></svg>' };
    function toast(msg) { throw new Error('toast lỗi: ' + msg); }
    let modalHtml = '';
    function openModal(title, html) { modalHtml = html; }
    global.document = {
      querySelector: () => ({ classList: { add() {} } }),
      querySelectorAll: () => [],
    };
    async function api() {
      return {
        member: {
          id: '１', full_name: '\u200b', code: ' ＨＶ9001 ',
          phone: '０９０１１１１１１１', email: 'ａ＠example.com',
          status: ' Ａｃｔｉｖｅ ', face_status: ' Đã nhận mặt ',
          avatar_path: 'javascript:alert(1)', debt_vnd: '１０００００',
          trial_until: '2999-01-01',
          current_subscription: {
            id: '２', plan_name: '\u200b', promotion_name: '\u200b',
            start_date: '2026-12-01', end_date: '2026-12-31',
            sessions_total: '１０', sessions_remaining: '７',
            bonus_days_applied: '３',
          },
        },
        subscriptions: [{
          id: '２', plan_name: '\u200b', status: ' Ａｃｔｉｖｅ ',
          start_date: '2026-12-01', end_date: '2026-12-31',
          promotion_name: '', missed_promotions: ['\u200b', 'Khai trương'],
          bonus_days_applied: '３',
        }],
        invoices: [{
          id: '３', code: 'ＨＤ000001', total_vnd: '３０００００',
          paid_vnd: '０', debt_vnd: '３０００００',
          status: ' Ｃａｎｃｅｌｌｅｄ ',
        }],
        checkins: [{
          checkin_at: '2026-12-09 10:00:00', checkout_at: null,
          source: ' Ｆａｃｅ ',
        }],
        payments: [{
          paid_at: '2026-12-09 10:00:00', invoice_code: 'ＨＤ000001',
          invoice_status: ' Ｃａｎｃｅｌｌｅｄ ', amount_vnd: '１０００００',
        }],
        face_events: [{
          occurred_at: '2026-12-09 10:00:00', result: ' Ｒｅｊｅｃｔｅｄ ',
        }],
        sales: [{ product_name: '\u200b', quantity: '２', total_vnd: '２００００' }],
        measurements: [
          { measured_on: '2026-12-09', weight_kg: '７０,５', height_cm: '１７０', bmi: '２４,４' },
          { measured_on: '2026-12-01', weight_kg: '７１,５', height_cm: '１７０', bmi: '２４,７' },
        ],
        attendance: {
          total_days: '１', total_visits: '１', days_this_month: '１',
          visits_this_month: '１', current_streak_days: '１',
          last_checkin_at: '2026-12-09 10:00:00',
          dates: [{ day: '2026-12-09', visits: '１', first_in: null, last_out: null, has_open: 'false' }],
        },
        open_checkin: null,
      };
    }
    eval([
      grab(/function cleanLegacyText[\s\S]*?\n\}/), grab(/function cleanLegacyKey\(value\) \{[\s\S]*?\n\}/), grab(/function memberStatusValue\(value\) \{[\s\S]*?\n\}/),
      grab(/function legacyBool[\s\S]*?\n\}/),
      grab(/const legacyNumber = [^\n]+/),
      grab(/const money = [^\n]+/),
      grab(/const nonnegativeInt = [^\n]+/),
      grab(/const finiteNumber = [^\n]+/),
      grab(/const asObjectList = [^\n]+/),
      grab(/const statusText = [^\n]+/),
      grab(/function esc\(value\) \{[\s\S]*?\n\}/),
      grab(/function badge\(status\) \{[\s\S]*?\n\}/),
      grab(/function isInsideNow\(checkin\) \{[\s\S]*?\n\}/),
      grab(/function avatarHtml[\s\S]*?\n\}/),
      grab(/function memberCell\(name[\s\S]*?\n\}/),
      grab(/function memberCellButton[\s\S]*?\n\}/),
      grab(/function memberRemaining\(member\) \{[\s\S]*?\n\}/),
      grab(/function initials\(name\) \{[\s\S]*?\n\}/),
      grab(/function localDateText\(d\) \{[\s\S]*?\n\}/),
      grab(/async function openMemberDetail\(memberId\) \{[\s\S]*?\n\}/),
    ].join('\n'));
    await openMemberDetail(1);
    const bad = [
      'javascript:', 'Ａｃｔｉｖｅ', 'Ｒｅｊｅｃｔｅｄ', 'Ｃａｎｃｅｌｌｅｄ',
      'ＨＶ9001', '０９０', 'ａ＠', '\u200b', 'null', 'NaN',
    ].filter((text) => modalHtml.includes(text));
    if (bad.length) throw new Error('hồ sơ còn nguyên văn biến thể: ' + bad.join(', '));
    for (const text of [
      'Hội viên không tên', 'HV9001', '0901111111', 'a@example.com',
      'Đang tập', 'Bị từ chối', 'hóa đơn đã hủy', 'Quét mặt',
      'Khai trương', '70.5kg', '-1.0kg',
    ]) {
      if (!modalHtml.includes(text)) {
        throw new Error('hồ sơ thiếu "' + text + '": ' + modalHtml.slice(0, 1200));
      }
    }
    if (modalHtml.includes('Thu tiền</button>') && modalHtml.includes('newPayment(3)')) {
      throw new Error('hóa đơn đã hủy biến thể vẫn hiện nút thu tiền trong hồ sơ');
    }
  });

  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit110 member profile');
})();
