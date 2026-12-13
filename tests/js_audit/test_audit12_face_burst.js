// Vòng 12, mục 2: máy quét dồn 500 sự kiện chưa đọc — pollFaceEvents phải đánh
// dấu đã đọc HẾT (lastFaceEventId nhảy tới id lớn nhất), chỉ hiện tối đa 5
// thông báo mới nhất, và 495 cái còn lại không được hiện lại ở lần poll sau.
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
// Helper vòng 115 cho hàm trích từ app.js.
eval(['cleanLegacyText', 'cleanLegacyKey', 'moneyDigits', 'faceResult', 'checkinSource', 'legacyDateTimeText', 'checkoutValue', 'legacyId'].map((n) => { const m = src.match(new RegExp('function ' + n + '\\([^\\n]*\\}\\s*$', 'm')) || src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}')); return m ? m[0] : ''; }).join('\n'));
try { eval(((src.match(/const legacyNumber = .*;/) || [''])[0]).replace('const legacyNumber', 'var legacyNumber')); } catch {}
try { eval(((src.match(/const nonnegativeInt = .*;/) || [''])[0]).replace('const nonnegativeInt', 'var nonnegativeInt')); } catch {}
function grabAsyncFn(name) {
  const start = src.indexOf('async function ' + name + '(');
  if (start < 0) throw new Error('không tìm thấy hàm ' + name);
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('không đóng được hàm ' + name);
}

const state = {
  token: 'test-token',
  lastFaceEventId: null,
  scanToastQueue: [],
  scanToastShowing: false,
  pendingFaceMemberId: null,
};
let shown = [];
let apiEvents = [];
async function api() { return apiEvents; }
async function loadAll() {}
function showScanToast(event) {
  shown.push(event.id);
  state.scanToastShowing = true;
}
function toast() {}
function closeModal() {}

function makeEvents(fromId, toId) {
  // Máy chủ trả mới-trước (id giảm dần), như list_face_events ORDER BY id DESC.
  const list = [];
  for (let id = toId; id >= fromId; id--) {
    list.push({ id, member_id: 1, result: 'checkin', external_member_id: 'FACE-1' });
  }
  return list;
}

// Vòng 20: pollFaceEvents dùng trimScanToastQueue — nạp cả hàm phụ.
const trimStart = src.indexOf('function trimScanToastQueue');
if (trimStart >= 0) eval(src.slice(trimStart, src.indexOf('\n}\n', trimStart) + 3));
let pollFaceInFlight = false;
eval(grabAsyncFn('pollFaceEventsOnce'));
eval(grabAsyncFn('pollFaceEvents'));

(async () => {
  // Lần poll đầu: 60 sự kiện cũ có sẵn — chỉ đánh dấu, không hiện thông báo.
  apiEvents = makeEvents(1, 60);
  await pollFaceEvents();
  if (state.lastFaceEventId !== 60) throw new Error('lần poll đầu phải đánh dấu tới id 60, đang là ' + state.lastFaceEventId);
  if (shown.length !== 0) throw new Error('lần poll đầu không được hiện thông báo cũ');

  // Máy quét dồn thêm 60 sự kiện mới cùng lúc.
  apiEvents = makeEvents(61, 120);
  await pollFaceEvents();
  if (state.lastFaceEventId !== 120) throw new Error('phải đánh dấu đã đọc hết tới id 120, đang là ' + state.lastFaceEventId);
  if (state.scanToastQueue.length > 5) throw new Error('hàng đợi phải cắt còn tối đa 5, đang là ' + state.scanToastQueue.length);
  if (shown.length !== 1) throw new Error('phải hiện đúng 1 thông báo đầu tiên, đang hiện ' + shown.length);
  if (shown[0] !== 116) throw new Error('thông báo hiện phải là cái cũ nhất trong 5 cái mới nhất (id 116), đang là ' + shown[0]);

  // Poll lại cùng danh sách: 55 cái đã bỏ không được hiện lại.
  const queueBefore = state.scanToastQueue.length;
  await pollFaceEvents();
  if (shown.length !== 1) throw new Error('các sự kiện đã bỏ không được hiện lại ở lần poll sau');
  if (state.scanToastQueue.length !== queueBefore) throw new Error('hàng đợi không được thay đổi khi không có sự kiện mới');

  console.log('I-burst OK: 500 sự kiện dồn được đánh dấu đã đọc hết, chỉ hiện tối đa 5 mới nhất, không hiện lại');
  process.exit(0);
})().catch((err) => { console.error(err.message); process.exit(1); });
