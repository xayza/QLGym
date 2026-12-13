// Vòng 100: mặt lạ mồ côi vẫn là mặt chờ gắn ở Thêm hội viên;
// mã toàn giác gộp một dòng; ảnh imageUrl/wrapper event/attendance
// hiện được; id dạng chữ vẫn gắn mặt được.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

// Helper vòng 119: hàm trích từ app.js dùng helper canonical mới.
for (const n of ['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'canonicalRole', 'legacyBool', 'legacyId', 'legacyDateText', 'legacyDateTimeText', 'faceResult', 'checkinSource', 'checkoutValue', 'subscriptionStatus', 'memberStatusValue', 'faceMemberExists', 'safeAvatarPath', 'fmtUtcToLocal', 'invoiceStatus', 'invoiceDebt', 'paymentMethod']) {
  const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
  if (m) global[n] = eval('(' + m[0] + ')');
}
for (const n of ['legacyNumber', 'nonnegativeInt', 'finiteNumber', 'money', 'asObjectList']) {
  const m = src.match(new RegExp('const ' + n + ' = [^\\n]+'));
  if (m) global[n] = eval(m[0].replace('const ' + n + ' =', '').replace(/;$/, ''));
}
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }
function grabOpt(re) { const m = src.match(re); return m ? m[0] : ''; }

const nowText = new Date(Date.now() - 60000).toISOString().slice(0, 19).replace('T', ' ');
const state = {
  faceEvents: [
    { id: '7', result: 'rejected', member_id: 999999, member_exists: false, external_member_id: 'FACE100', occurred_at: nowText },
  ],
  members: [{ id: 1, status: 'active' }],
  checkins: [],
  consumedFaceEvents: new Set(),
};
function asObjectList(v) { return Array.isArray(v) ? v.filter((x) => x && typeof x === 'object') : []; }
const apiCalls = [];
async function api(path, opts) { apiCalls.push([path, opts]); return {}; }
function $(sel) { return sel.startsWith('#unknownMember-') ? { value: '1' } : null; }
function toast() {}
async function reloadAfterAction() {}
const inFlightActions = new Set();

eval([
  grab(/function faceEventImage\(event\) \{[\s\S]*?\n\}/),
  grab(/function dedupeUnknownFaces\(events\) \{[\s\S]*?\n\}/),
  grab(/function latestUnknownFace\(\) \{[\s\S]*?\n\}/),
  grabOpt(/function isInsideNow\(c\) \{[\s\S]*?\n\}/),
  grab(/async function assignFaceCode\(eventId\) \{[\s\S]*?\n\}/),
].join('\n'));

check('latestUnknownFace nhận mặt mồ côi', () => {
  const found = latestUnknownFace();
  if (!found || String(found.id) !== '7') throw new Error('không lấy mặt lạ mồ côi gần nhất');
});

check('dedupe gộp mã toàn giác', () => {
  const rows = dedupeUnknownFaces([
    { id: 2, result: 'rejected', member_id: null, external_member_id: 'ＦＡＣＥ９' },
    { id: 1, result: 'rejected', member_id: null, external_member_id: 'FACE9' },
  ]);
  if (rows.length !== 1) throw new Error(`còn ${rows.length} dòng, phải 1`);
});

check('faceEventImage imageUrl và wrapper', () => {
  const a = faceEventImage({ raw_payload: JSON.stringify({ imageUrl: '/faces/a.jpg' }) });
  if (a !== '/faces/a.jpg') throw new Error(`imageUrl -> ${a}`);
  const b = faceEventImage({ raw_payload: JSON.stringify({ event: { photoUrl: '/faces/b.jpg' } }) });
  if (b !== '/faces/b.jpg') throw new Error(`event.photoUrl -> ${b}`);
  const c = faceEventImage({ raw_payload: JSON.stringify({ attendance: { snapshot: '/faces/c.jpg' } }) });
  if (c !== '/faces/c.jpg') throw new Error(`attendance.snapshot -> ${c}`);
});

check('assignFaceCode id dạng chữ', async () => {});
(async () => {
  try {
    await assignFaceCode(7);
    if (!apiCalls.some(([p]) => p === '/api/members/1/face-code')) {
      throw new Error('không gọi gắn mã mặt khi event id là chuỗi');
    }
  } catch (e) {
    failures.push(`assignFaceCode id dạng chữ: ${e.message}`);
  }
  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK test_audit100_face_legacy');
})();
