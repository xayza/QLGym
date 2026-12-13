// Vòng 85: mốc poll khởi tạo lấy id lớn nhất (lượt ghi bù giờ cũ nằm sau
// trong danh sách không bị toast lại); gắn mặt cho hội viên đang trong
// phòng không quét lại thành check-out.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}

const nonnegativeInt = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const finiteNumber = (value) => { const n = Number(value || 0); return Number.isFinite(n) ? n : 0; };
const inFlightActions = new Set();
async function runActionOnce(key, action) { if (inFlightActions.has(key)) return undefined; inFlightActions.add(key); try { return await action(); } finally { inFlightActions.delete(key); } }
const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) { const m = src.match(re); if (!m) throw new Error('không tìm thấy: ' + re); return m[0]; }

(async () => {
  check('mốc poll khởi tạo là id lớn nhất', () => {
    const maxPattern = /state\.lastFaceEventId = Math\.max\(0, \.\.\.(?:state\.faceEvents|faceEvents|events)\.map\(\(e\) => (?:Number\(e\.id\) \|\| 0|legacyId\(e\.id\))\)\)/g;
    const matches = src.match(maxPattern) || [];
    if (matches.length < 3) throw new Error('chỉ ' + matches.length + '/3 chỗ lấy id lớn nhất');
    if (src.includes('faceEvents[0]?.id')) throw new Error('loadAll vẫn lấy phần tử đầu');
  });

  {
    const state = {
      faceEvents: [{ id: 5, external_member_id: 'FACE85' }],
      members: [{ id: 7, status: 'active' }],
      checkins: [{ id: 3, member_id: 7, checkout_at: null }],
    };
    const calls = [];
    const $ = () => ({ value: '7' });
    async function api(path) { calls.push(path); return {}; }
    async function reloadAfterAction() {}
    function toast() {}
    function isInsideNow(c) { return !c.checkout_at; }
    eval(grab(/async function assignFaceCode\(eventId\) \{[\s\S]*?\n\}/));
    await assignFaceCode(5);
    check('đang trong phòng thì gắn mặt không quét lại', () => {
      if (calls.some((p) => p === '/api/face-events')) {
        throw new Error('vẫn quét lại thành check-out: ' + JSON.stringify(calls));
      }
      if (!calls.some((p) => p.includes('face-code'))) throw new Error('chưa gắn mã');
    });
  }

  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit85 face poll');
})();
