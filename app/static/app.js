function storedText(key) { try { return localStorage.getItem(key) || ''; } catch { return ''; } }
function storeText(key, value) { try { localStorage.setItem(key, value); } catch { /* trình duyệt chặn lưu trữ: phiên vẫn dùng trong bộ nhớ */ } }
function removeStored(key) { try { localStorage.removeItem(key); } catch { /* bỏ qua */ } }
function cleanLegacyText(value) {
  // Chữ đời cũ toàn giác/vô hình/bidi về dạng nhìn thấy chuẩn như server.
  return String(value ?? '').normalize('NFKC')
    .replace(/[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\u034f\u17b4\u17b5\u115f\u1160\u3164\uffa0\u2800\ufe00-\ufe0f\u0000-\u001f\u007f]|\udb40[\udc00-\uddef]/g, ' ')
    .replace(/\s+/g, ' ').trim();
}
function cleanLegacyKey(value) {
  // Khóa trạng thái chèn ký tự vô hình (act\u200bive) bị
  // cleanLegacyText đổi thành khoảng trắng nên lệch server: bỏ hẳn
  // vô hình trước như canonicalRole/legacyDateText. Dấu tổ hợp
  // (che\u0301ckins/act\u0301ive) cũng là cùng khóa như server:
  // NFKC gộp dấu vào chữ đứng trước (é) nên phải tách NFD rồi bỏ
  // Mn/Me trước khi làm sạch, không thì kind xuất thành chckins
  // bị server từ chối (vòng 211).
  return cleanLegacyText(String(value ?? '').normalize('NFKC')
    .replace(/[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\u034f\u17b4\u17b5\u115f\u1160\u3164\uffa0\u2800\ufe00-\ufe0f\u0000-\u001f\u007f]|\udb40[\udc00-\uddef]/g, '')
    .normalize('NFD').replace(/\p{Mn}|\p{Me}/gu, ''))
    .toLowerCase();
}
function faceCodeText(value) {
  // Mã mặt/mã HV chèn ký tự vô hình: cleanLegacyText đổi vô hình
  // thành khoảng trắng ('HV\u200b001' -> 'HV 001') nên so mã không
  // khớp hội viên thật, mặt lạ cùng mã hiện hai dòng chờ gắn, gửi
  // mã đi cũng mang khoảng trắng lạ. Bỏ hẳn vô hình/ký tự điều
  // khiển như server, giữ nguyên chữ và khoảng trắng thật.
  return String(value ?? '').normalize('NFKC')
    .replace(/[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\u034f\u17b4\u17b5\u115f\u1160\u3164\uffa0\u2800\ufe00-\ufe0f\u0000-\u001f\u007f]|\udb40[\udc00-\uddef]/g, '')
    .replace(/\s+/g, ' ').trim();
}
function faceCodeKey(value) {
  // Mã mặt chữ số Ả Rập (FACE١٢٣) và dấu tổ hợp (COMB\u0301INE) là
  // cùng mã với FACE123/COMBINE như _identity_key server: giữ nguyên
  // thì mặt lạ cùng mã hiện hai dòng chờ gắn, mã quen thành mặt lạ.
  return faceCodeText(value).normalize('NFD')
    .replace(/\p{Mn}|\p{Me}/gu, '')
    .replace(/\p{Nd}/gu, (ch) => {
      const cp = ch.codePointAt(0);
      const start = [0x660, 0x6F0, 0x7C0, 0x966, 0x9E6, 0xA66, 0xAE6, 0xB66, 0xBE6, 0xC66, 0xCE6, 0xD66, 0xDE6, 0xE50, 0xED0, 0xF20, 0x1040, 0x1090, 0x17E0, 0x1810, 0x1946, 0x19D0, 0x1A80, 0x1A90, 0x1B50, 0x1BB0, 0x1C40, 0x1C50, 0xA620, 0xA8D0, 0xA900, 0xA9D0, 0xA9F0, 0xAA50, 0xABF0, 0xFF10, 0x104A0, 0x10D30, 0x11066, 0x110F0, 0x11136, 0x111D0, 0x112F0, 0x11450, 0x114D0, 0x11650, 0x116C0, 0x11730, 0x118E0, 0x11950, 0x11C50, 0x11D50, 0x11DA0, 0x11F50, 0x16A60, 0x16AC0, 0x16B50, 0x1D7CE, 0x1D7D8, 0x1D7E2, 0x1D7EC, 0x1D7F6, 0x1E140, 0x1E2F0].find((base) => cp >= base && cp < base + 10);
      return start === undefined ? ch : String(cp - start);
    }).toLowerCase();
}
function isPlaceholderFaceCode(value) {
  // Mã placeholder máy quét gửi chung mọi lượt (unknown/0/N/A/---):
  // server bỏ qua như không có mã nên không hiện chờ gắn/tự gắn cho
  // hội viên mới, gắn vào cũng không bao giờ quét nhận được.
  const key = faceCodeKey(value);
  if (!key) return true;
  const squashed = key.replace(/[\s._\-/]+/g, '');
  if (!squashed) return true;
  if (['na', 'null', 'none', 'nil', 'unknown'].includes(squashed)) return true;
  if (/^0+$/.test(squashed)) return true;
  if (/[\s._\-/]/.test(key)) {
    for (const base of ['na', 'null', 'none', 'nil', 'unknown']) {
      if (squashed.length % base.length === 0
        && squashed === base.repeat(squashed.length / base.length)) return true;
    }
  }
  return false;
}
function cleanLegacyNote(value) {
  // Ghi chú hội viên được xuống dòng: cleanLegacyText gộp mọi khoảng
  // trắng thành một dòng, mở form sửa rồi lưu là mất định dạng gốc.
  return String(value ?? '').normalize('NFKC').replace(/\r\n?/g, '\n')
    .replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, '')
    .trim();
}
function canonicalRole(value) {
  // Ký tự vô hình chèn giữa vai trò bị cleanLegacyText đổi thành
  // khoảng trắng (ad\u200bmin -> 'ad min') trong khi server bỏ hẳn
  // nên là admin: bỏ vô hình trước như legacyDateText. Dấu tổ hợp
  // (tra\u0301iner) cũng là cùng vai trò như server vòng 177: tách
  // dấu rồi bỏ trước khi so.
  const role = cleanLegacyText(String(value ?? '').normalize('NFKC')
    .replace(/[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\u034f\u17b4\u17b5\u115f\u1160\u3164\uffa0\u2800\ufe00-\ufe0f\u0000-\u001f\u007f]|\udb40[\udc00-\uddef]/g, '')
    .normalize('NFD').replace(/\p{Mn}|\p{Me}/gu, ''))
    .toLowerCase();
  return ['admin', 'staff', 'trainer'].includes(role) ? role : '';
}
function legacyBool(value, fallback = false) {
  // Boolean đời cũ dạng chữ 'false' là truthy: tick nhầm Tạm khóa/Bật
  // DAHAHI/Đang bán rồi lưu là đổi trạng thái oan.
  if (value === null || value === undefined) return fallback;
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number') return value >= 1;
  const text = (typeof cleanLegacyKey === 'function' ? cleanLegacyKey(value) : cleanLegacyText(value).toLowerCase())
    .replace(/[\u0660-\u0669\u06f0-\u06f9]/g,
      (ch) => String(ch.codePointAt(0) % 16));
  // Bật/mở tiếng Việt (kể cả không dấu) là bật như server DAHAHI
  // vòng 206/211: đọc thành tắt thì checkbox Bật DAHAHI bỏ tick oan.
  // is_active gói 'đang bán'/'mở bán' là đang bán như server vòng
  // 216 (cleanLegacyKey đã bỏ dấu thanh): đọc thành ngưng bán thì
  // gói biến mất khỏi dropdown đăng ký/gia hạn.
  // is_active khuyến mại 'đang chạy'/'đang áp dụng' là đang chạy như
  // server vòng 217 (cleanLegacyKey đã bỏ dấu thanh).
  if (['1', 'true', 'yes', 'on', 'enabled', 'active', 'bật', 'bat', 'mở', 'mo', 'đang bật', 'dang bat', 'đang bat', 'đang ban', 'dang ban', 'mo ban', 'đang mo ban', 'dang mo ban', 'đang chay', 'dang chay', 'đang ap dung', 'dang ap dung', 'đang dien ra', 'dang dien ra', 'đang hoat đong', 'dang hoat dong', 'con ban', 'đang kinh doanh', 'dang kinh doanh', 'đang mo', 'dang mo', 'con mo ban', 'hoat đong', 'hoat dong', 'con hieu luc', 'đang con hieu luc', 'dang con hieu luc', 'đang mo chuong trinh', 'dang mo chuong trinh'].includes(text)) return true;
  const num = Number(text);
  return text !== '' && Number.isFinite(num) && num >= 1;
}
function memberLockedBool(value) {
  // is_locked đời cũ ghi chữ tiếng Việt ('khóa'/'tạm khóa'/'locked')
  // là đang khóa như server: legacyBool chung chỉ biết bật/tắt nên
  // checkbox Tạm khóa không tick, lưu form là mở khóa oan. 'mở khóa'
  // là chưa khóa, khác 'mở' trần = bật khóa như legacyBool.
  const text = cleanLegacyKey(value)
    .normalize('NFD').replace(/\p{Mn}|\p{Me}/gu, '').replace(/đ/g, 'd');
  if (['khoa', 'locked', 'lock', 'tam khoa', 'dang khoa'].includes(text)) return true;
  if (['mo khoa', 'unlocked', 'unlock', 'khong khoa'].includes(text)) return false;
  return legacyBool(value);
}
function leadStatusKey(value) {
  // Nhãn chăm sóc tiếng Việt là cùng trạng thái như server vòng 230:
  // giữ nguyên thì select về Chưa liên hệ, lưu là xóa dấu đã liên hệ.
  const key = cleanLegacyKey(value).replace(/đ/g, 'd').replace(/[^a-z0-9]+/g, ' ').trim();
  if (['contacted', 'da lien he', 'lien he roi', 'da goi', 'da tu van'].includes(key)) return 'contacted';
  if (['not interested', 'khong quan tam', 'khong co nhu cau', 'tu choi'].includes(key)) return 'not_interested';
  return '';
}
function memberKindKey(value) {
  const key = cleanLegacyKey(value).replace(/đ/g, 'd').replace(/[^a-z0-9]+/g, ' ').trim();
  return ['lead', 'potential', 'potential customer', 'customer lead', 'khach ve ngay', 'khach tiem nang', 'khach hang tiem nang', 'tiem nang', 'khach ve', 'khach chua dang ky', 'khach chua dang ky goi', 'chua dang ky', 'chua dang ky goi', 'day ticket', 'day ticket customer'].includes(key) ? 'lead' : 'member';
}
function measurementNumber(value, key) {
  // Chỉ số kèm đơn vị đúng trường là cùng số như server vòng 230.
  if (typeof value === 'number') return Number.isFinite(value) ? value : 0;
  let text = cleanLegacyText(value).normalize('NFD').replace(/\p{Mn}|\p{Me}/gu, '').replace(/đ/g, 'd').toLowerCase().replace(/\s+/g, ' ').trim();
  text = text.replace(/[\u0660-\u0669\u06f0-\u06f9]/g, (ch) => String(ch.codePointAt(0) % 16)).replace(/\u066b/g, '.');
  if (key === 'height_cm') {
    const m = text.match(/^(\d+)\s*m\s*(\d{1,2})\s*(?:cm)?$/);
    if (m) return Number(m[1]) * 100 + Number(m[2]) * (m[2].length === 1 ? 10 : 1);
  }
  const units = { weight_kg: [['kg', 1], ['kgs', 1], ['kilogram', 1], ['kilograms', 1], ['can', 1], ['g', 0.001], ['gram', 0.001], ['grams', 0.001]], height_cm: [['cm', 1], ['centimeter', 1], ['centimeters', 1], ['m', 100], ['met', 100], ['meter', 100], ['meters', 100]], body_fat_percent: [['%', 1], ['percent', 1], ['phan tram', 1], ['pct', 1]] }[key] || [];
  let factor = 1;
  let matched = false;
  for (const [unit, unitFactor] of [...units].sort((a, b) => b[0].length - a[0].length)) {
    if (text.endsWith(unit)) { factor = unitFactor; text = text.slice(0, -unit.length).trim(); matched = true; break; }
  }
  if (!matched && /[a-z%]/.test(text)) return 0;
  if (!/^([0-9]+([.,][0-9]*)?|[.,][0-9]+)$/.test(text)) return 0;
  return Number(text.replace(',', '.')) * factor;
}
function cleanEmailText(value) {
  // Email dán mailto:/ngoặc/khoảng trắng/filler như server vòng 230.
  let text = cleanLegacyText(value).replace(/\s*@\s*/g, '@').trim();
  if (/^mailto:/i.test(text)) text = text.slice('mailto:'.length);
  return text.replace(/^[<>()[\]"']+|[<>()[\]"']+$/g, '').replace(/[.,;:]+$/, '');
}
function dayTicketStatusText(ticket) {
  // Vé đã hủy không phải chưa thanh toán (vòng 230).
  if (cleanLegacyKey(ticket?.status) === 'cancelled' || cleanLegacyKey(ticket?.status) === 'canceled') return 'đã hủy';
  return (typeof legacyBool === 'function' ? legacyBool(ticket?.is_paid) : ticket?.is_paid === true) ? 'đã thanh toán' : 'chưa thanh toán';
}
function userIsActive(value) {
  return legacyBool(value, true);
}
function planIsActive(plan) {
  return legacyBool(plan?.is_active, true);
}
function normalizeStoredUser(user) {
  if (!user || typeof user !== 'object' || Array.isArray(user)) return null;
  // Username/họ tên đời cũ dạng số là cùng chữ với dạng chuỗi server
  // trả: đá phiên vì typeof thì token còn tốt vẫn bị đăng xuất oan.
  if ((typeof user.username !== 'string' && typeof user.username !== 'number')
    || typeof user.role !== 'string') return null;
  const username = cleanLegacyText(user.username);
  const role = canonicalRole(user.role);
  if (!username || !role) return null;
  const id = legacyId(user.id);
  return {
    ...user,
    id: id > 0 ? id : user.id,
    version: nonnegativeInt(user.version),
    username,
    full_name: (typeof user.full_name === 'string' || typeof user.full_name === 'number')
      ? cleanLegacyText(user.full_name) : '',
    role,
    is_active: userIsActive(user.is_active) ? 1 : 0,
  };
}
function storedUser() {
  // User lưu trong trình duyệt bị sửa/hỏng dạng (chuỗi, mảng, role lạ)
  // thì coi như chưa có user: giao diện không hiện tên/quyền rác, server
  // vẫn là nơi quyết quyền thật theo token. Dạng biến thể toàn giác/
  // vô hình của bản cũ thì chuẩn hóa thay vì đá phiên hợp lệ.
  try {
    return normalizeStoredUser(JSON.parse(storedText('qlgym_user') || 'null'));
  } catch { return null; }
}
const state = {
  token: storedText('qlgym_token'),
  user: storedUser(),
  page: 'dashboard',
  members: [],
  plans: [],
  promotions: [],
  subscriptions: [],
  invoices: [],
  payments: [],
  checkins: [],
  dayTickets: { price_vnd: 0, today_tickets: [], leads: [] },
  faceEvents: [],
  trainers: [],
  ptSessions: [],
  classes: [],
  products: [],
  sales: [],
  report: null,
  users: [],
  auditLogs: [],
  deviceInfo: null,
  dahahiSettings: null,
  lanDevice: null,
  memberFilter: 'all',
  checkinFilter: 'all',
  memberSearchResults: null,
  checkinSearchResults: null,
  pendingFaceMemberId: null,
  pendingFaceModalSeq: null,
  pendingNewMemberFaceSeq: null,
  scannerLive: null,
  modalSeq: 0,
  lastFaceEventId: null,
  scanToastTimer: null,
  scanToastQueue: [],
  scanToastShowing: false,
  dbHealth: null,
};

const $ = (selector) => document.querySelector(selector);
let vietqrTimer = null;
let vietqrSeq = 0;
let vietqrRefreshTimer = null;
let vietqrSaving = false;
let dahahiSaving = false;
let toastHideTimer = null;
const legacyNumber = (value) => { let text = typeof value === 'number' ? value : cleanLegacyText(value).normalize('NFD').replace(/\p{Mn}|\p{Me}/gu, '').replace(/\s+/g, '').replace(/\p{Nd}/gu, (ch) => { const cp = ch.codePointAt(0); const start = [0x660, 0x6F0, 0x7C0, 0x966, 0x9E6, 0xA66, 0xAE6, 0xB66, 0xBE6, 0xC66, 0xCE6, 0xD66, 0xDE6, 0xE50, 0xED0, 0xF20, 0x1040, 0x1090, 0x17E0, 0x1810, 0x1946, 0x19D0, 0x1A80, 0x1A90, 0x1B50, 0x1BB0, 0x1C40, 0x1C50, 0xA620, 0xA8D0, 0xA900, 0xA9D0, 0xA9F0, 0xAA50, 0xABF0, 0xFF10, 0x104A0, 0x10D30, 0x11066, 0x110F0, 0x11136, 0x111D0, 0x112F0, 0x11450, 0x114D0, 0x11650, 0x116C0, 0x11730, 0x118E0, 0x11950, 0x11C50, 0x11D50, 0x11DA0, 0x11F50, 0x16A60, 0x16AC0, 0x16B50, 0x1D7CE, 0x1D7D8, 0x1D7E2, 0x1D7EC, 0x1D7F6, 0x1E140, 0x1E2F0].find((base) => cp >= base && cp < base + 10); return start === undefined ? ch : String(cp - start); }); if (typeof text === 'number') return text; let factor = 1; const folded = text.toLowerCase(); for (const [unit, unitFactor] of [['trieu', 1000000], ['nghin', 1000], ['ngan', 1000], ['dong', 1], ['vnd', 1], ['vnđ', 1], ['tr', 1000000], ['k', 1000], ['₫', 1], ['đ', 1]]) { if (folded.endsWith(unit) && folded.length > unit.length) { factor = unitFactor; text = text.slice(0, -unit.length); break; } } if (/^[+-]?\d{1,3}(?:[.,]\d{3})+$/.test(text)) return Number(text.replace(/[.,]/g, '')) * factor; if (/^[+-]?\d{1,3}(?:[.,]\d{3})+[.,]0+$/.test(text)) return Number(text.slice(0, Math.max(text.lastIndexOf('.'), text.lastIndexOf(','))).replace(/[.,]/g, '')) * factor; return Number(/^-?\d+,\d+$/.test(text) ? text.replace(',', '.') : (text || 0)) * factor; };
function invoiceStatus(value) { const status = cleanLegacyKey(value); if (status === 'canceled' || status === 'void' || status === 'voided') return 'cancelled'; const vietnamese = { 'đa huy': 'cancelled', 'da huy': 'cancelled', 'đa thanh toan': 'paid', 'da thanh toan': 'paid', 'chua thanh toan': 'unpaid', 'thanh toan mot phan': 'partial', 'đa huy hoa đon': 'cancelled', 'da huy hoa don': 'cancelled', 'huy roi': 'cancelled', 'đa tra đu': 'paid', 'da tra du': 'paid', 'đa tra': 'paid', 'da tra': 'paid', 'chua tra': 'unpaid', 'tra mot phan': 'partial' }; return vietnamese[status] || status; }
function invoiceCodeText(value, invoiceId) {
  // Mã hóa đơn biến thể thường/nhóm gạch/chữ số Ả Rập hiện nguyên văn
  // thì biên nhận/bảng lệch mã HD chuẩn server/QR dùng để đối chiếu
  // tiền về. Chuẩn hóa như _canonical_invoice_code phía server: mã
  // 6 số, hoặc 7+ số đầu khác 0 (HD1000000 của hóa đơn id lớn); mã
  // 7 số 0 dẫn đầu/sai dạng rơi về HD theo id.
  // Mã chèn dấu tổ hợp (H\u0301D000781)/viết HĐ là cùng mã HD như
  // server vòng 218: tách NFKD rồi bỏ Mn/Me trước khi so.
  const text = cleanLegacyText(String(value ?? '').normalize('NFKD')
    .replace(/\p{Mn}|\p{Me}/gu, '').replace(/[đĐ]/g, 'D')
    .replace(/[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\u034f\u17b4\u17b5\u115f\u1160\u3164\uffa0\u2800\ufe00-\ufe0f\u0000-\u001f\u007f]|\udb40[\udc00-\uddef]/g, ''))
    .replace(/\p{Nd}/gu, (ch) => String(nonnegativeInt(ch)))
    .toUpperCase();
  const match = text.match(/HD[\s\-._/:]*((?:[0-9][\s\-._/:]*){5}[0-9]|[1-9](?:[\s\-._/:]*[0-9]){6,})(?![0-9])/);
  if (match) return 'HD' + match[1].replace(/[^0-9]/g, '');
  const id = legacyId(invoiceId);
  return id > 0 ? 'HD' + String(id).padStart(6, '0') : cleanLegacyText(value);
}
function formatMoneyInput(input) {
  // Định dạng nghìn khi gõ mà giữ nguyên vị trí con trỏ theo số chữ
  // số đứng trước: ghi đè input.value làm con trỏ nhảy, gõ tiếp là
  // chèn số vào giữa/sau dấu chấm, giá 400000 thành 440000.
  const caret = typeof input.selectionStart === 'number' ? input.selectionStart : null;
  const digitsBefore = caret === null ? null
    : moneyDigits(String(input.value || '').slice(0, caret)).length;
  const digits = moneyDigits(input.value);
  input.value = digits ? Number(digits).toLocaleString('vi-VN') : '';
  if (digitsBefore !== null && typeof input.setSelectionRange === 'function') {
    let pos = 0;
    let seen = 0;
    while (pos < input.value.length && seen < digitsBefore) {
      if (/[0-9]/.test(input.value[pos])) seen += 1;
      pos += 1;
    }
    try { input.setSelectionRange(pos, pos); } catch { /* ô không đặt được con trỏ */ }
  }
}
function moneyDigits(value) {
  // Ô tiền gõ chữ số Ả Rập/toàn giác bị replace(/\D/g,'') xóa sạch;
  // số khổng lồ Number() thành Infinity hiện ∞. Chuẩn hóa chữ số
  // thập phân Unicode về ASCII và kẹp 15 chữ số như trần server.
  return cleanLegacyText(value)
    .replace(/\p{Nd}/gu, (ch) => String(nonnegativeInt(ch)))
    .replace(/\D/g, '').slice(0, 15);
}
function vietqrAccountText(value) {
  // Tài khoản chữ số Ả Rập/nhóm gạch dưới/gạch chéo là cùng tài khoản
  // với dạng số liền như server: hiện nguyên văn thì bấm lưu bị từ
  // chối, badge lệch QR sinh được. Dấu chấm/phẩy cuối quyết định như
  // _vietqr_account_text phía server (vòng 181/211): thập phân toàn 0
  // ("123456.00") bỏ dấu, nhóm nghìn ("123,456") bỏ dấu ngăn, thập
  // phân lẻ thật ("123456.50") giữ nguyên để server từ chối thay vì
  // đoán thành tài khoản khác rồi lưu sai tài khoản nhận tiền.
  const text = cleanLegacyText(value)
    .replace(/\p{Nd}/gu, (ch) => String(nonnegativeInt(ch)))
    .replace(/\u066c/g, ',').replace(/\u066b/g, '.')
    .replace(/[\s\-_/]+/g, '');
  if (!text.includes('.') && !text.includes(',')) return text;
  const sepAt = Math.max(text.lastIndexOf('.'), text.lastIndexOf(','));
  const head = text.slice(0, sepAt);
  const tail = text.slice(sepAt + 1);
  // Nhóm nghìn đuôi 000 (123.456.000) giữ đủ như server vòng 212:
  // cắt đuôi là lưu sai tài khoản 123456.
  if (tail === '000' && new RegExp('^[0-9]{1,3}(?:\\' + text[sepAt] + '[0-9]{3})+$').test(head)) {
    return text.replace(/[.,]/g, '');
  }
  if (tail === '' || /^0+$/.test(tail)) return head.replace(/[.,]/g, '');
  if (tail.length <= 2) return text;
  return text.replace(/[.,]/g, '');
}
const money = (value) => { const n = legacyNumber(value); return `${(Number.isFinite(n) ? n : 0).toLocaleString('vi-VN')}đ`; };
// Số đếm đời cũ dạng chữ (TEXT affinity) không được chèn nguyên văn vào
// HTML: ép về số nguyên không âm trước khi hiện.
const nonnegativeInt = (value) => { const n = legacyNumber(value); return Number.isFinite(n) ? Math.max(Math.trunc(n), 0) : 0; };
const signedInt = (value) => { const n = legacyNumber(value); return Number.isFinite(n) ? Math.trunc(n) : 0; };
const finiteNumber = (value) => { const n = legacyNumber(value); return Number.isFinite(n) ? n : 0; };
function invoiceDebt(invoice) {
  if (!invoice || invoiceStatus(invoice.status) === 'cancelled') return 0;
  const raw = invoice.debt_vnd;
  if (raw !== null && raw !== undefined && cleanLegacyText(raw) !== ''
      && Number.isFinite(legacyNumber(raw))) {
    return Math.max(Math.trunc(legacyNumber(raw)), 0);
  }
  // Hóa đơn đời cũ thiếu/rác debt_vnd: suy từ tổng - giảm - đã thu
  // như server, không hiện nợ 0 và mất nút thu tiền.
  const total = nonnegativeInt(invoice.total_vnd);
  const discount = Math.min(nonnegativeInt(invoice.discount_vnd), total);
  return Math.max(total - discount - nonnegativeInt(invoice.paid_vnd), 0);
}
function paymentMethod(value) {
  const folded = cleanLegacyText(value).toLowerCase().normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd')
    .replace(/[^a-z0-9]/g, '');
  if (['cash', 'tienmat', 'cashpayment', 'cod', 'cashondelivery', 'thanhtoantienmat', 'tienmattaiquay', 'tratienmat', 'noptienmat', 'thutienmat', 'tienmattaiphong', 'trabangtienmat', 'thanhtoanbangtienmat'].includes(folded)) return 'cash';
  if (['transfer', 'chuyenkhoan', 'banktransfer', 'vietqr', 'qr', 'qrcode', 'sepay', 'transferpayment', 'paymenttransfer', 'chuyenkhoanquetqr', 'quetqr', 'chuyenkhoannganhang', 'ck', 'thanhtoanchuyenkhoan', 'chuyenkhoanquanganhang', 'quetmaqr', 'maqr', 'chuyenkhoanqr', 'thanhtoanqr', 'internetbanking', 'mobilebanking', 'chuyentien', 'trachuyenkhoan', 'thanhtoanbangchuyenkhoan', 'chuyenkhoanvietqr', 'quetvietqr', 'banking', 'ebanking', 'chuyenkhoanquaappnganhang'].includes(folded)) return 'transfer';
  return cleanLegacyText(value);
}
function legacyId(value) { return nonnegativeInt(value); }
function legacyDateText(value) {
  // Ký tự vô hình chèn giữa ngày bị cleanLegacyText đổi thành khoảng
  // trắng làm ngày thật thành rác: bỏ hẳn trước khi làm sạch.
  // Dấu tổ hợp chèn vào ngày và dấu ngăn gạch dài/chấm giữa dán từ
  // Word là cùng ngày như server vòng 216: giữ nguyên thì ô ngày
  // trống/hạn gói hiện nguyên văn rác.
  const rawText0 = cleanLegacyText(String(value ?? '').normalize('NFKC')
    .replace(/[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\u034f\u17b4\u17b5\u115f\u1160\u3164\uffa0\u2800\ufe00-\ufe0f\u0000-\u001f\u007f]|\udb40[\udc00-\uddef]/g, ''));
  const text0 = rawText0.normalize('NFD').replace(/\p{Mn}|\p{Me}/gu, '')
    .replace(/(?<=\d)[\u2013\u2014\u2212\u00b7\u2022](?=\d)/g, '-');
  // Ngày dạng tên tháng ("15 Dec 2030", "December 15, 2030") từng
  // giữ nguyên văn: ô date trong form sửa hội viên trống, lưu là xóa
  // ngày sinh đã lưu. legacyDateTimeText đã đọc tên tháng, ô ngày
  // chỉ nhận số nên form vẫn mất ngày.
  // Ngày dạng Việt ("09 tháng 12 năm 2026", "ngày 09 tháng 12 năm
  // 2026", không dấu "09 thang 12 nam 2026") là cùng ngày với ISO:
  // đổi về ISO trước khi thử các dạng số; tiền tố "ngày" cũng bỏ
  // để ngày tên tháng tiếng Anh sau nó đọc được. Chỉ đổi khi mẫu
  // Việt khớp, còn không giữ nguyên văn để đuôi rác không thành
  // ngày thật.
  // Tien to thu trong tuan (Wed/Wednesday/Thu Tu) nhu server vong 214.
  const weekdayPattern = /^(?:thứ\s+(?:hai|ba|tư|năm|sáu|bảy)|chủ\s+nhật|thu\s+(?:hai|ba|tu|nam|sau|bay)|chu\s+nhat|(?:mon|tues?|wed(?:nes)?|thur?s?|fri|sat|sun)(?:day)?\.?|t[2-7]|cn)\s*,?\s+/i;
  const text1 = text0.replace(weekdayPattern, '');
  const rawText1 = rawText0.replace(weekdayPattern, '');
  const folded = text1.normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd').replace(/Đ/g, 'D');
  const vietnamese = folded.replace(/^(?:ngay\s+)?(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(\d{4})\b/i,
    (m, day, month, year) => `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`);
  let text = vietnamese !== folded ? vietnamese : text1;
  text = text.replace(/^(?:ng[aà]y|ngay)\s+/i, '');
  const monthNames = { jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6, jul: 7, aug: 8, sep: 9, oct: 10, nov: 11, dec: 12 };
  const monthPattern = '(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t\\.?|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)';
  // Ngày thứ tự ('9th Dec 2026') và tên tháng gạch nối/chéo/chấm
  // ('09-Dec-2026') là cùng ngày như server vòng 199.
  const monthSep = '[\\s\\-/.,]+';
  text = text.replace(
    new RegExp(`^(\\d{1,2})(?:st|nd|rd|th)?${monthSep}${monthPattern}${monthSep}(\\d{4})\\b`, 'i'),
    (m, day, month, year) => `${year}-${String(monthNames[month.slice(0, 3).toLowerCase()]).padStart(2, '0')}-${String(day).padStart(2, '0')}`);
  text = text.replace(
    new RegExp(`^${monthPattern}${monthSep}(\\d{1,2})(?:st|nd|rd|th)?${monthSep}(\\d{4})\\b`, 'i'),
    (m, month, day, year) => `${year}-${String(monthNames[month.slice(0, 3).toLowerCase()]).padStart(2, '0')}-${String(day).padStart(2, '0')}`);
  text = text.replace(
    new RegExp(`^(\\d{4})${monthSep}${monthPattern}${monthSep}(\\d{1,2})(?:st|nd|rd|th)?\\b`, 'i'),
    (m, year, month, day) => `${year}-${String(monthNames[month.slice(0, 3).toLowerCase()]).padStart(2, '0')}-${String(day).padStart(2, '0')}`);
  // Tuần ISO thuần ('2026-W50-3') là ngày thật như server.
  const weekMatch = text.match(/^(\d{4})-?[Ww](\d{2})(?:-?(\d))?$/);
  if (weekMatch) {
    const weekYear = Number(weekMatch[1]);
    const weekNo = Number(weekMatch[2]);
    const weekDay = Number(weekMatch[3] || 1);
    const jan4 = new Date(Date.UTC(weekYear, 0, 4));
    jan4.setUTCFullYear(weekYear);
    const monday = new Date(jan4.getTime()
      - ((jan4.getUTCDay() + 6) % 7) * 86400000);
    const result = new Date(monday.getTime()
      + ((weekNo - 1) * 7 + weekDay - 1) * 86400000);
    const thursday = new Date(result.getTime()
      + (4 - ((result.getUTCDay() + 6) % 7) - 1) * 86400000);
    const isoYear = thursday.getUTCFullYear();
    const isoJan4 = new Date(Date.UTC(isoYear, 0, 4));
    isoJan4.setUTCFullYear(isoYear);
    const isoMonday = new Date(isoJan4.getTime()
      - ((isoJan4.getUTCDay() + 6) % 7) * 86400000);
    const isoWeek = Math.round((result.getTime() - isoMonday.getTime())
      / (7 * 86400000)) + 1;
    if (weekNo >= 1 && weekDay >= 1 && weekDay <= 7
        && isoYear === weekYear && isoWeek === weekNo) {
      const pad = (n) => String(n).padStart(2, '0');
      return `${String(result.getUTCFullYear()).padStart(4, '0')}-${pad(result.getUTCMonth() + 1)}-${pad(result.getUTCDate())}`;
    }
    return text;
  }
  // Ngay ordinal ISO thuan ('2026-343'/'2026343') va ngay epoch o
  // cot ngay nhu server vong 229; ordinal rac giu nguyen van.
  const ordinalMatch = text.match(/^(\d{4})-(\d{3})$/) || text.match(/^(\d{4})(\d{3})$/);
  if (ordinalMatch) {
    const ordYear = Number(ordinalMatch[1]);
    const ordDay = Number(ordinalMatch[2]);
    const leap = ordYear % 4 === 0 && (ordYear % 100 !== 0 || ordYear % 400 === 0);
    if (ordDay < 1 || ordDay > 365 + (leap ? 1 : 0)) return text;
    const ordDate = new Date(Date.UTC(ordYear, 0, ordDay));
    ordDate.setUTCFullYear(ordYear);
    const padOrd = (n) => String(n).padStart(2, '0');
    return `${String(ordDate.getUTCFullYear()).padStart(4, '0')}-${padOrd(ordDate.getUTCMonth() + 1)}-${padOrd(ordDate.getUTCDate())}`;
  }
  if (/^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(text)) {
    let epochTs = Number(text);
    if (Number.isFinite(epochTs) && epochTs > 0) {
      while (epochTs > 10000000000) epochTs /= 1000;
      if (epochTs >= 946684800 && epochTs <= 4102444800) {
        const epochDate = new Date(epochTs * 1000);
        const padEpoch = (n) => String(n).padStart(2, '0');
        return `${String(epochDate.getFullYear()).padStart(4, '0')}-${padEpoch(epochDate.getMonth() + 1)}-${padEpoch(epochDate.getDate())}`;
      }
    }
  }
  const patterns = [
    [/^(\d{4})-(\d{1,2})-(\d{1,2})$/, [0, 1, 2]],
    [/^(\d{4})(\d{2})(\d{2})$/, [0, 1, 2]],
    [/^(\d{4})\/(\d{1,2})\/(\d{1,2})$/, [0, 1, 2]],
    [/^(\d{1,2})\/(\d{1,2})\/(\d{4})$/, [2, 1, 0]],
    [/^(\d{1,2})-(\d{1,2})-(\d{4})$/, [2, 1, 0]],
    [/^(\d{4})\.(\d{1,2})\.(\d{1,2})$/, [0, 1, 2]],
    [/^(\d{1,2})\.(\d{1,2})\.(\d{4})$/, [2, 1, 0]],
  ];
  for (const [pattern, order] of patterns) {
    const match = text.match(pattern);
    if (!match) continue;
    const parts = order.map((index) => Number(match[index + 1]));
    const date = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    date.setUTCFullYear(parts[0]);
    if (date.getUTCFullYear() !== parts[0]
        || date.getUTCMonth() !== parts[1] - 1
        || date.getUTCDate() !== parts[2]) return text;
    const pad = (n) => String(n).padStart(2, '0');
    return `${String(parts[0]).padStart(4, '0')}-${pad(parts[1])}-${pad(parts[2])}`;
  }
  // Ngày kèm giờ thật đời cũ (2026-12-09 10:00:00) trích đúng ngày
  // cho ô ngày sinh/hạn; đuôi giờ rác legacyDateTimeText giữ nguyên
  // văn nên không bị cắt thành ngày hợp lệ.
  if (/[ T]/.test(text)) {
    const dateTime = legacyDateTimeText(text);
    const canonical = dateTime.match(
      /^(\d{4}-\d{2}-\d{2}) (\d{2}):(\d{2}):(\d{2})$/);
    if (canonical && Number(canonical[2]) <= 23
        && Number(canonical[3]) <= 59 && Number(canonical[4]) <= 59
        && legacyDateText(canonical[1]) === canonical[1]) {
      // Ngày tường ghi trong chuỗi gốc, không phải ngày địa phương của
      // instant khi kèm offset: 10:00+07:00 là 22:00 hôm trước ở New
      // York nhưng ngày sinh vẫn là ngày 10 như server
      // (_member_date_value chỉ trích ngày tường). Chỉ trích khi giờ
      // đã parse được ở trên nên giờ rác không thành ngày hợp lệ.
      const wallDate = legacyDateText(text.split(/[ T]/)[0]);
      if (/^\d{4}-\d{2}-\d{2}$/.test(wallDate)) return wallDate;
      return canonical[1];
    }
  }
  // Ngày rác không qua được mẫu nào giữ nguyên văn có dấu tiếng
  // Việt ('09 tháng 12 năm 26'), không hiện bản đã bỏ dấu thanh
  // dùng để thử parse ở trên.
  return text === text1 ? rawText1 : text;
}
function faceResult(event) {
  return cleanLegacyKey(event?.result);
}
function checkinSource(checkin) {
  const key = cleanLegacyKey(checkin?.source);
  const compact = key.replace(/[\s_\-./]+/g, '').replace(/đ/g, 'd');
  // Nhãn tiếng Việt/nhãn ghép như server vòng 220.
  if (['face', 'facescan', 'scanface', 'quetmat', 'quetkhuonmat', 'facecheckin', 'faceattendance'].includes(compact)) return 'face';
  if (['manual', 'manualentry', 'taiquay', 'thucong', 'diemdanhtay', 'checkintay', 'manualcheckin', 'manualattendance'].includes(compact)) return 'manual';
  return key;
}
function legacyDateTimeText(value) {
  // Giờ biến thể dd-mm-yyyy/AM-PM/toàn giác/compact/epoch/offset về
  // chuỗi địa phương canonical để cắt ngày/giờ và so hôm nay không
  // trượt. Đuôi rác/AM-PM/offset không hợp lệ giữ nguyên văn, không
  // cắt thành giờ thật.
  let text = cleanLegacyText(String(value ?? '').normalize('NFKC')
    .replace(/[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\u034f\u17b4\u17b5\u115f\u1160\u3164\uffa0\u2800\ufe00-\ufe0f\u0000-\u001f\u007f]|\udb40[\udc00-\uddef]/g, ''));
  if (!text) return '';
  const originalText = text;
  // Tên tháng/hậu tố ICT-GMT-UTC và lẻ giây phẩy là cùng mốc với
  // dạng ISO/offset số server đã chuẩn hóa.
  text = text.replace(/^(?:thứ\s+(?:hai|ba|tư|năm|sáu|bảy)|chủ\s+nhật|thu\s+(?:hai|ba|tu|nam|sau|bay)|chu\s+nhat|(?:mon|tues?|wed(?:nes)?|thur?s?|fri|sat|sun)(?:day)?\.?|t[2-7]|cn)\s*,?\s+/i, '');
  // Hau to IANA (Asia/Bangkok/[Asia/Bangkok]/(Asia/Bangkok), bracket
  // fold kem offset) nhu server vong 229: Intl co san tz database
  // trong trinh duyet, ten mui la thi giu nguyen van.
  const ianaMatch = text.match(/\[([A-Za-z][\w+\-]*(?:\/[\w+\-]+)+)\]\s*$/)
    || text.match(/\s*\(([A-Za-z][\w+\-]*(?:\/[\w+\-]+)+)\)\s*$/)
    || text.match(/\s+([A-Za-z][\w+\-]*(?:\/[\w+\-]+)+)\s*$/);
  if (ianaMatch) {
    const zone = ianaMatch[1];
    let wall = text.slice(0, ianaMatch.index).trim();
    wall = wall.replace(/([+-]\d{1,2})\.(\d{2})(?::(\d{2}))?$/,
      (m, signHour, minute, second) => `${signHour}:${minute}${second ? `:${second}` : ''}`);
    let explicitMs = null;
    const offsetMatch = wall.match(/([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)$/);
    if (offsetMatch && /\d{1,2}:\d{2}|\d{6}$|[T ]\d{1,2}$/.test(wall)) {
      const rawOffset = offsetMatch[1];
      if (rawOffset === 'Z' || rawOffset === 'z') explicitMs = 0;
      else {
        const body = rawOffset.slice(1);
        let oh; let om2 = 0; let os2 = 0;
        if (body.includes(':')) {
          const parts = body.split(':');
          if (parts.length > 3 || parts.some((part) => !/^\d{1,2}$/.test(part))) return originalText;
          [oh, om2, os2] = parts.map(Number);
          om2 = om2 || 0; os2 = os2 || 0;
        } else {
          if (!/^\d{1,6}$/.test(body)) return originalText;
          const hourWidth = body.length % 2 === 1 ? 1 : 2;
          oh = Number(body.slice(0, hourWidth));
          om2 = Number(body.slice(hourWidth, hourWidth + 2) || 0);
          os2 = Number(body.slice(hourWidth + 2, hourWidth + 4) || 0);
        }
        if (oh > 23 || om2 >= 60 || os2 >= 60) return originalText;
        explicitMs = (rawOffset[0] === '+' ? 1 : -1) * ((oh * 3600 + om2 * 60 + os2) * 1000);
      }
      wall = wall.slice(0, offsetMatch.index).trim();
    }
    const wallText = legacyDateTimeText(wall);
    const wallParts = wallText.match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$/);
    if (!wallParts) return originalText;
    const wallUtc = new Date(Date.UTC(
      Number(wallParts[1]), Number(wallParts[2]) - 1, Number(wallParts[3]),
      Number(wallParts[4]), Number(wallParts[5]), Number(wallParts[6])));
    wallUtc.setUTCFullYear(Number(wallParts[1]));
    const wallUtcMs = wallUtc.getTime();
    const zoneOffsetMs = (utcMs) => {
      try {
        const parts = new Intl.DateTimeFormat('en-US', {
          timeZone: zone, hourCycle: 'h23', year: 'numeric',
          month: '2-digit', day: '2-digit', hour: '2-digit',
          minute: '2-digit', second: '2-digit',
        }).formatToParts(new Date(utcMs));
        const got = {};
        for (const part of parts) got[part.type] = Number(part.value);
        const asUtc = new Date(Date.UTC(
          got.year, got.month - 1, got.day, got.hour, got.minute, got.second));
        asUtc.setUTCFullYear(got.year);
        return asUtc.getTime() - utcMs;
      } catch (error) {
        return undefined;
      }
    };
    if (zoneOffsetMs(wallUtcMs) === undefined) return originalText;
    let instantMs;
    if (explicitMs !== null) {
      instantMs = wallUtcMs - explicitMs;
      if (zoneOffsetMs(instantMs) !== explicitMs) return originalText;
    } else {
      instantMs = wallUtcMs - zoneOffsetMs(wallUtcMs);
      instantMs = wallUtcMs - zoneOffsetMs(instantMs);
    }
    const instant = new Date(instantMs);
    if (instant.getFullYear() < 2000 || instant.getFullYear() > 2100) return originalText;
    const padIana = (n) => String(n).padStart(2, '0');
    return `${String(instant.getFullYear()).padStart(4, '0')}-${padIana(instant.getMonth() + 1)}-${padIana(instant.getDate())} ${padIana(instant.getHours())}:${padIana(instant.getMinutes())}:${padIana(instant.getSeconds())}`;
  }
  // Chú thích cuối RFC 2822 ("+0000 (UTC)") không mang giờ: bỏ
  // để offset trước nó đọc được; chú thích mang số giữ nguyên.
  // Ngày dạng Việt và tiền tố "ngày" như legacyDateText.
  const comment = text.match(/\s*\(([^()]*)\)\s*$/);
  if (comment && !/\d/.test(comment[1])) text = text.slice(0, comment.index).trim();
  const folded = text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd').replace(/Đ/g, 'D');
  const vietnamese = folded.replace(/^(?:ngay\s+)?(\d{1,2})\s+thang\s+(\d{1,2})\s+nam\s+(\d{4})\b/i,
    (m, day, month, year) => `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`);
  if (vietnamese !== folded) text = vietnamese;
  text = text.replace(/^(?:ng[aà]y|ngay)\s+/i, '');
  const monthNames = { jan: 1, feb: 2, mar: 3, apr: 4, may: 5, jun: 6, jul: 7, aug: 8, sep: 9, oct: 10, nov: 11, dec: 12 };
  const monthPattern = '(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t\\.?|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)';
  // Ngày thứ tự ('9th Dec 2026') và tên tháng gạch nối/chéo/chấm
  // ('09-Dec-2026') là cùng ngày như server vòng 199.
  const monthSep = '[\\s\\-/.,]+';
  text = text.replace(
    new RegExp(`^(\\d{1,2})(?:st|nd|rd|th)?${monthSep}${monthPattern}${monthSep}(\\d{4})\\b`, 'i'),
    (m, day, month, year) => `${year}-${String(monthNames[month.slice(0, 3).toLowerCase()]).padStart(2, '0')}-${String(day).padStart(2, '0')}`);
  text = text.replace(
    new RegExp(`^${monthPattern}${monthSep}(\\d{1,2})(?:st|nd|rd|th)?${monthSep}(\\d{4})\\b`, 'i'),
    (m, month, day, year) => `${year}-${String(monthNames[month.slice(0, 3).toLowerCase()]).padStart(2, '0')}-${String(day).padStart(2, '0')}`);
  text = text.replace(
    new RegExp(`^(\\d{4})${monthSep}${monthPattern}${monthSep}(\\d{1,2})(?:st|nd|rd|th)?\\b`, 'i'),
    (m, year, month, day) => `${year}-${String(monthNames[month.slice(0, 3).toLowerCase()]).padStart(2, '0')}-${String(day).padStart(2, '0')}`);
  // Gio Viet ruoi/kem/phut day du nhu server vong 229.
  text = text.replace(
    /(?<=[\sT,])(\d{1,2})\s*(?:giờ|gio)?\s*(?:kém|kem)\s*(?:(\d{1,2})(?:\s*(?:phút|phut))?|rưỡi|ruoi)(?=$|\s|[+-]|[Zz](?:$|\s))/gi,
    (m, hour, minute) => {
      const h = Number(hour); const mi = Number(minute || 30);
      if (h < 1 || h > 24 || mi < 1 || mi > 59) return m;
      const total = h * 60 - mi;
      const p2 = (n) => String(n).padStart(2, '0');
      return `${p2(Math.floor(total / 60))}:${p2(total % 60)}:00`;
    });
  text = text.replace(
    /(?<=[\sT,])(\d{1,2})\s*(?:giờ|gio)?\s*(?:rưỡi|ruoi)(?=$|\s|[+-]|[Zz](?:$|\s))/gi,
    (m, hour) => {
      const h = Number(hour);
      if (h > 23) return m;
      return `${String(h).padStart(2, '0')}:30:00`;
    });
  text = text.replace(
    /(?<=[\sT,])(\d{1,2})[hH](\d{1,2})\s*(?:phút|phut|ph)(?:\s*(\d{1,2})\s*(?:giây|giay)?)?(?=$|\s|[+-]|[Zz](?:$|\s))/gi,
    (m, hour, minute, second) => {
      const h = Number(hour); const mi = Number(minute || 0);
      const se = Number(second || 0);
      if (mi > 59 || se > 59 || h > 24 || (h === 24 && (mi || se))) return m;
      const p2 = (n) => String(n).padStart(2, '0');
      return `${p2(h)}:${p2(mi)}:${p2(se)}`;
    });
  // Giờ kiểu Việt '10h30'/'10h30p15' và 'a.m.'/'p.m.' là giờ thật
  // như server; giờ rác (25h00) giữ nguyên để formatWall từ chối.
  text = text.replace(
    /(?<=[\sT,])(\d{1,2})[hH](?:(\d{1,2})(?:[pP](\d{1,2})?)?)?(?=$|\s|[+-]|[Zz](?:$|\s))/g,
    (m, hour, minute, second) => {
      const h = Number(hour); const mi = Number(minute || 0);
      const se = Number(second || 0);
      if (mi > 59 || se > 59 || h > 24 || (h === 24 && (mi || se))) return m;
      const p2 = (n) => String(n).padStart(2, '0');
      return `${p2(h)}:${p2(mi)}:${p2(se)}`;
    });
  // "10 gio 30 phut"/"luc 10:30" nhu server vong 214.
  text = text.replace(
    /(?<=[\sT,])(\d{1,2})\s*(?:giờ|gio)(?!\s*(?:kém|kem|rưỡi|ruoi)\b)(?:\s*(\d{1,2})\s*(?:phút|phut)?(?:\s*(\d{1,2})\s*(?:giây|giay)?)?)?(?=$|\s|[+-]|[Zz](?:$|\s))/gi,
    (m, hour, minute, second) => {
      const h = Number(hour); const mi = Number(minute || 0);
      const se = Number(second || 0);
      if (mi > 59 || se > 59 || h > 24 || (h === 24 && (mi || se))) return m;
      const p2 = (n) => String(n).padStart(2, '0');
      return `${p2(h)}:${p2(mi)}:${p2(se)}`;
    });
  text = text.replace(/(?<=\s)(?:lúc|luc)\s+(?=\d{1,2}[:hH])/gi, '');
  // Gio cham 10.30/offset cham +07.00 va AM/PM dinh lien nhu
  // server vong 229; gio cham rac giu nguyen de formatWall tu choi.
  text = text.replace(
    /(?<=[\sT,])(\d{1,2})\.(\d{2})(?:\.(\d{2})(?:\.(\d+))?)?(?=$|\s|[+-]|[Zz](?:$|\s)|[AaPp][Mm](?:$|\s))/g,
    (m, hour, minute, second, frac) => {
      const h = Number(hour); const mi = Number(minute);
      const se = Number(second || 0);
      if (mi > 59 || se > 59 || h > 24 || (h === 24 && (mi || se))) return m;
      const p2 = (n) => String(n).padStart(2, '0');
      return `${p2(h)}:${p2(mi)}:${p2(se)}${frac ? `.${frac}` : ''}`;
    });
  text = text.replace(/([+-]\d{1,2})\.(\d{2})(?::(\d{2}))?(?=$|\s)/g,
    (m, signHour, minute, second) => `${signHour}:${minute}${second ? `:${second}` : ''}`);
  text = text.replace(/(?<=[\s\d])([AaPp])\.[Mm]\.?(?=$|\s|[+-])/g,
    (m, letter) => ` ${letter.toUpperCase()}M`);
  text = text.replace(/([\s\d])([AaPp][Mm])\.?(?=$|\s|[+-]|[Zz](?:$|\s))/g,
    (m, before, letters) => `${before}${/\s/.test(before) ? '' : ' '}${letters.toUpperCase()}`);
  // Tuần ISO ('2026-W50-3', kèm giờ) về ngày ISO như server.
  const weekPrefix = text.match(/^(\d{4})-?[Ww](\d{2})(?:-?(\d))?(?=$|[ T])/);
  if (weekPrefix) {
    const weekYear = Number(weekPrefix[1]);
    const weekNo = Number(weekPrefix[2]);
    const weekDay = Number(weekPrefix[3] || 1);
    const jan4 = new Date(Date.UTC(weekYear, 0, 4));
    jan4.setUTCFullYear(weekYear);
    const monday = new Date(jan4.getTime()
      - ((jan4.getUTCDay() + 6) % 7) * 86400000);
    const result = new Date(monday.getTime()
      + ((weekNo - 1) * 7 + weekDay - 1) * 86400000);
    // Đối chiếu tuần ISO của kết quả: tuần 53 của năm chỉ có 52 tuần
    // là rác như fromisocalendar của server, không lăn sang năm sau.
    const thursday = new Date(result.getTime()
      + (4 - ((result.getUTCDay() + 6) % 7) - 1) * 86400000);
    const isoYear = thursday.getUTCFullYear();
    const isoJan4 = new Date(Date.UTC(isoYear, 0, 4));
    isoJan4.setUTCFullYear(isoYear);
    const isoMonday = new Date(isoJan4.getTime()
      - ((isoJan4.getUTCDay() + 6) % 7) * 86400000);
    const isoWeek = Math.round((result.getTime() - isoMonday.getTime())
      / (7 * 86400000)) + 1;
    if (weekNo < 1 || weekDay < 1 || weekDay > 7
        || isoYear !== weekYear || isoWeek !== weekNo) return originalText;
    const p2 = (n) => String(n).padStart(2, '0');
    text = `${String(result.getUTCFullYear()).padStart(4, '0')}-${p2(result.getUTCMonth() + 1)}-${p2(result.getUTCDate())}${text.slice(weekPrefix[0].length)}`;
  }
  // Tien to ordinal ISO kem gio ve ngay ISO nhu server vong 229;
  // ordinal rac (2026-366 kem gio) giu nguyen van.
  const ordinalPrefix = text.match(/^(\d{4}-\d{3}|\d{7})(?=[ T])/);
  if (ordinalPrefix) {
    const ordParts = ordinalPrefix[1].replace('-', '');
    const ordYear = Number(ordParts.slice(0, 4));
    const ordDay = Number(ordParts.slice(4));
    const leap = ordYear % 4 === 0 && (ordYear % 100 !== 0 || ordYear % 400 === 0);
    if (ordDay < 1 || ordDay > 365 + (leap ? 1 : 0)) return originalText;
    const ordDate = new Date(Date.UTC(ordYear, 0, ordDay));
    ordDate.setUTCFullYear(ordYear);
    const padOrd = (n) => String(n).padStart(2, '0');
    text = `${String(ordDate.getUTCFullYear()).padStart(4, '0')}-${padOrd(ordDate.getUTCMonth() + 1)}-${padOrd(ordDate.getUTCDate())}${text.slice(ordinalPrefix[0].length)}`;
  }
  // Offset giờ 1 chữ số kèm phút ('+7:30') từng bị cắt chuỗi số
  // thành giờ 73 rồi giữ nguyên văn ở mọi đường: tách theo dấu ':'
  // thì giờ là phần trước dấu đầu tiên, dạng dính số thì độ dài lẻ
  // là giờ 1 chữ số, độ dài chẵn là giờ 2 chữ số.
  const offsetPartsOf = (raw) => {
    if (!raw || raw === 'Z' || raw === 'z') return [0, 0, 0];
    const body = raw.slice(1);
    let hour; let minute = 0; let second = 0;
    if (body.includes(':')) {
      const parts = body.split(':');
      if (parts.length > 3
          || parts.some((part) => !/^\d{1,2}$/.test(part))) return undefined;
      [hour, minute, second] = parts.map(Number);
      minute = minute || 0; second = second || 0;
    } else {
      if (!/^\d{1,6}$/.test(body)) return undefined;
      const hourWidth = body.length % 2 === 1 ? 1 : 2;
      hour = Number(body.slice(0, hourWidth));
      minute = Number(body.slice(hourWidth, hourWidth + 2) || 0);
      second = Number(body.slice(hourWidth + 2, hourWidth + 4) || 0);
    }
    if (hour > 23 || minute >= 60 || second >= 60) return undefined;
    return [hour, minute, second];
  };
  // "UT" là vùng RFC 2822 cũ, cùng nghĩa UTC. Offset kèm giây
  // (GMT+7:30:15) và khoảng trắng giữa tên múi với offset (GMT +7)
  // cũng là cùng mốc như server: không nhận thì ô ngày/giờ hiện
  // nguyên văn trong khi server đã đọc được.
  const zoneNameOffsets = { EST: -300, EDT: -240, CST: -360, CDT: -300, MST: -420, MDT: -360, PST: -480, PDT: -420, WIB: 420, WITA: 480, WIT: 540, SGT: 480, HKT: 480, JST: 540, KST: 540, CET: 60, CEST: 120, EET: 120, EEST: 180, WET: 0, WEST: 60, SAST: 120, MSK: 180, TRT: 180, EAT: 180, PKT: 300, NPT: 345, AWST: 480, ACST: 570, AEST: 600, AEDT: 660, NZST: 720, NZDT: 780, AKST: -540, AKDT: -480, HST: -600 };
  const tzSuffix = text.match(/\s+(ICT|GMT|UTC|UT|CEST|CET|EEST|EET|EST|EDT|CST|CDT|MST|MDT|PST|PDT|WITA|WIB|WIT|SGT|HKT|JST|KST|WEST|WET|SAST|MSK|TRT|EAT|PKT|NPT|AWST|ACST|AEST|AEDT|NZST|NZDT|AKST|AKDT|HST)\s*([+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?$/i);
  if (tzSuffix) {
    const zoneName = tzSuffix[1].toUpperCase();
    if (tzSuffix[2] && !['ICT', 'GMT', 'UTC', 'UT'].includes(zoneName)) return originalText;
    let sign = '+'; const zoneMinutes = zoneName === 'ICT' ? 420 : (zoneNameOffsets[zoneName] || 0); let offsetHour = Math.floor(Math.abs(zoneMinutes) / 60); let offsetMinute = Math.abs(zoneMinutes) % 60; let offsetSecond = 0;
    if (zoneMinutes < 0) sign = '-';
    if (tzSuffix[2]) {
      sign = tzSuffix[2][0];
      const parts = offsetPartsOf(tzSuffix[2]);
      if (parts === undefined) return originalText;
      [offsetHour, offsetMinute, offsetSecond] = parts;
    }
    text = `${text.slice(0, tzSuffix.index)}${sign}${String(offsetHour).padStart(2, '0')}:${String(offsetMinute).padStart(2, '0')}${offsetSecond ? `:${String(offsetSecond).padStart(2, '0')}` : ''}`;
  }
  text = text.replace(/(:\d{2}),(\d+)/g, '$1.$2');
  const pad = (n) => String(n).padStart(2, '0');
  const formatLocal = (date) => `${String(date.getFullYear()).padStart(4, '0')}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  const formatWall = (year, month, day, hour, minute, second, offsetMs) => {
    if (minute > 59 || second > 59 || hour > 24
        || (hour === 24 && (minute !== 0 || second !== 0))) return originalText;
    const dayCheck = new Date(Date.UTC(year, month - 1, day));
    dayCheck.setUTCFullYear(year);
    if (dayCheck.getUTCFullYear() !== year
        || dayCheck.getUTCMonth() !== month - 1
        || dayCheck.getUTCDate() !== day) return originalText;
    if (offsetMs !== null) {
      const utc = new Date(Date.UTC(year, month - 1, day, hour, minute, second));
      utc.setUTCFullYear(year);
      return formatLocal(new Date(utc.getTime() - offsetMs));
    }
    const wall = new Date(year, month - 1, day, hour, minute, second);
    wall.setFullYear(year);
    const expected = new Date(Date.UTC(year, month - 1, day, hour, minute, second));
    expected.setUTCFullYear(year);
    if (wall.getFullYear() !== expected.getUTCFullYear()
        || wall.getMonth() !== expected.getUTCMonth()
        || wall.getDate() !== expected.getUTCDate()
        || wall.getHours() !== expected.getUTCHours()
        || wall.getMinutes() !== minute
        || wall.getSeconds() !== second) return originalText;
    return formatLocal(wall);
  };
  const offsetMsOf = (raw) => {
    if (!raw) return null;
    const parts = offsetPartsOf(raw);
    if (parts === undefined) return undefined;
    const [offsetHour, offsetMinute, offsetSecond] = parts;
    return (raw[0] === '+' ? 1 : -1)
      * ((offsetHour * 3600 + offsetMinute * 60 + offsetSecond) * 1000);
  };
  // Compact kèm offset ngắn ('20261209T100000+07') và chỉ-giờ
  // compact ('20261209T10') là giờ thật như server.
  const compact = text.match(/^(\d{4})(\d{2})(\d{2})(?:(?:[ T]|,\s*)(?:(\d{2})(\d{2})(\d{2})?(?:\.\d+)?|(\d{1,2}))\s*([AaPp][Mm])?\s*([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?)?$/)
    || text.match(/^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})?(?:\.\d+)?\s*([AaPp][Mm])?\s*([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?$/);
  if (compact) {
    let hour = Number(compact[4] || compact[7] || 0);
    const ampm = (compact[8] || '').toLowerCase();
    if (ampm && (hour < 1 || hour > 12)) return originalText;
    if (ampm === 'pm' && hour < 12) hour += 12;
    if (ampm === 'am' && hour === 12) hour = 0;
    const offsetMs = offsetMsOf(compact[9]);
    if (offsetMs === undefined) return originalText;
    return formatWall(
      Number(compact[1]), Number(compact[2]), Number(compact[3]),
      hour, Number(compact[5] || 0),
      Number(compact[6] || 0), offsetMs);
  }
  // Compact ngày + giờ hai chấm và ngày + giờ compact là giờ tường
  // địa phương như server; giờ compact rác giữ nguyên văn.
  const compactDateColon = text.match(/^(\d{4})(\d{2})(\d{2})(?:[ T]|,\s*)(\d{1,2}):(\d{1,2})(?::(\d{1,2})(?:\.\d+)?)?\s*([AaPp][Mm])?\s*([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?$/);
  if (compactDateColon) {
    let hour = Number(compactDateColon[4]);
    const ampm = (compactDateColon[7] || '').toLowerCase();
    if (ampm && (hour < 1 || hour > 12)) return originalText;
    if (ampm === 'pm' && hour < 12) hour += 12;
    if (ampm === 'am' && hour === 12) hour = 0;
    const offsetMs = offsetMsOf(compactDateColon[8]);
    if (offsetMs === undefined) return originalText;
    return formatWall(
      Number(compactDateColon[1]), Number(compactDateColon[2]),
      Number(compactDateColon[3]), hour, Number(compactDateColon[5]),
      Number(compactDateColon[6] || 0), offsetMs);
  }
  const dateCompact = text.match(/^(?:(\d{4})[-\/.](\d{1,2})[-\/.](\d{1,2})|(\d{1,2})[-\/.](\d{1,2})[-\/.](\d{4}))(?:[ T]|,\s*)(\d{2})(\d{2})(\d{2})?(?:\.\d+)?\s*([AaPp][Mm])?\s*([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?$/);
  if (dateCompact) {
    let hour = Number(dateCompact[7]);
    const ampm = (dateCompact[10] || '').toLowerCase();
    if (ampm && (hour < 1 || hour > 12)) return originalText;
    if (ampm === 'pm' && hour < 12) hour += 12;
    if (ampm === 'am' && hour === 12) hour = 0;
    const offsetMs = offsetMsOf(dateCompact[11]);
    if (offsetMs === undefined) return originalText;
    return formatWall(
      Number(dateCompact[1] || dateCompact[6]),
      Number(dateCompact[2] || dateCompact[5]),
      Number(dateCompact[3] || dateCompact[4]),
      hour, Number(dateCompact[8]),
      Number(dateCompact[9] || 0), offsetMs);
  }
  if (/^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(text)) {
    const num = Number(text);
    if (!Number.isFinite(num)) return text;
    const abs = Math.abs(num);
    const ms = abs >= 1e18 ? num / 1e6
      : abs >= 1e15 ? num / 1e3
        : abs >= 1e12 ? num : num * 1000;
    const date = new Date(ms);
    if (Number.isNaN(date.getTime())
        || date.getFullYear() < 2000 || date.getFullYear() > 2100) return text;
    return formatLocal(date);
  }
  // Chỉ-giờ rút gọn ('2026-12-09 22', '2026-12-09 10Z') là giờ
  // thật như server; giờ rác 25 giữ nguyên văn qua formatWall.
  const match = text.match(/^(?:(\d{4})[-\/.](\d{1,2})[-\/.](\d{1,2})|(\d{1,2})[-\/.](\d{1,2})[-\/.](\d{4}))(?:(?:[ T]|,\s*)(?:(\d{1,2}):(\d{1,2})(?::(\d{1,2})(?:\.\d+)?)?|(\d{1,2}))\s*([AaPp][Mm])?\s*([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?)?$/);
  if (!match) return text;
  const year = Number(match[1] || match[6]);
  const month = Number(match[2] || match[5]);
  const day = Number(match[3] || match[4]);
  let hour = Number(match[7] || match[10] || 0);
  const minute = Number(match[8] || 0);
  const second = Number(match[9] || 0);
  const ampm = (match[11] || '').toLowerCase();
  if (ampm && (hour < 1 || hour > 12)) return text;
  if (ampm === 'pm' && hour < 12) hour += 12;
  if (ampm === 'am' && hour === 12) hour = 0;
  const offsetMs = offsetMsOf(match[12]);
  if (offsetMs === undefined) return text;
  return formatWall(year, month, day, hour, minute, second, offsetMs);
}
function checkoutValue(checkin) {
  const text = cleanLegacyText(checkin?.checkout_at).toLowerCase();
  if (['', 'false', '0', 'no', 'off', 'null', 'none'].includes(text)) return '';
  return legacyDateTimeText(checkin?.checkout_at);
}
function subscriptionStatus(value) {
  // 'canceled' một chữ l là đã hủy như server vòng 201: giữ nguyên
  // thì hồ sơ hiện trạng thái lạ thay vì Đã hủy.
  const status = cleanLegacyKey(value);
  if (status === 'canceled') return 'cancelled';
  // Status đời cũ tiếng Việt như server vòng 216 (cleanLegacyKey đã
  // bỏ dấu thanh): giữ nguyên thì hồ sơ hiện trạng thái lạ, nút
  // gia hạn/đổi/hủy biến mất cho gói đang tập.
  const vietnamese = { 'đang tap': 'active', 'dang tap': 'active', 'đang hoat đong': 'active', 'dang hoat dong': 'active', 'đa huy': 'cancelled', 'da huy': 'cancelled', 'đa đoi': 'changed', 'da doi': 'changed', 'đa đoi goi': 'changed', 'da doi goi': 'changed', 'het han': 'expired', 'con han': 'active', 'chua het han': 'active', 'đang con han': 'active', 'dang con han': 'active', 'con hieu luc': 'active', 'đang hieu luc': 'active', 'dang hieu luc': 'active', 'đa het han': 'expired', 'da het han': 'expired', 'qua han': 'expired', 'đa qua han': 'expired', 'da qua han': 'expired', 'đa huy goi': 'cancelled', 'da huy goi': 'cancelled', 'huy roi': 'cancelled', 'đa huy roi': 'cancelled', 'da huy roi': 'cancelled', 'đa đoi roi': 'changed', 'da doi roi': 'changed' };
  return vietnamese[status] || status;
}
function memberStatusValue(value) {
  return cleanLegacyKey(value && typeof value === 'object' ? value.status : value);
}
function faceMemberExists(event) {
  // member_exists đời cũ '0'/'no'/'ｆａｌｓｅ' vẫn là mặt lạ mồ côi
  // chờ gắn, không phải hội viên thật.
  if (event?.member_exists === null || event?.member_exists === undefined) {
    return legacyId(event?.member_id) > 0;
  }
  return legacyBool(event.member_exists);
}
function safeAvatarPath(value) {
  // Cùng dạng server đã nhận: BMP, data URI kèm charset, base64 có
  // khoảng trắng, tên file /faces/ bắt đầu -/. hoặc chứa %/+.
  // Bỏ các dạng này thì form sửa gửi avatar rỗng, xóa mất ảnh cũ.
  const rawSrc = cleanLegacyText(value);
  // /FACES/ hoa đời cũ chuẩn hóa về /faces/ như server, không thì
  // route /faces/ không phục vụ và form sửa gửi avatar rỗng xóa ảnh.
  const src = /^\/faces\//i.test(rawSrc)
    ? '/faces/' + rawSrc.slice('/faces/'.length) : rawSrc;
  // URL credential (user:pass@host)/gạch ngược server đã loại: hiện
  // nguyên thì trình duyệt gửi credential tới host lạ mỗi lần mở
  // hồ sơ, form sửa gửi lại URL rác đó.
  const authority = /^https?:\/\/([^/?#]*)/i.exec(src)?.[1] || '';
  return (/^\/faces\/[^\s/\\"'<>`][^\s/\\"'<>`]*$/.test(src)
      && !src.includes('..') && !/%(?:2e|2f|5c)/i.test(src))
    || (/^https?:\/\/[^\s"'<>\\`]+$/i.test(src) && authority && !authority.includes('@'))
    || /^data:image\/(?:png|jpe?g|webp|gif|bmp)(?:;[^;,]*)*;base64,[A-Za-z0-9+/=\s]+$/i.test(src) ? src : '';
}
function planDisplayName(plan) {
  if (!plan || typeof plan !== 'object') return cleanLegacyText(plan);
  return cleanLegacyText(plan.name)
    || `${nonnegativeInt(plan.duration_months) || 1} tháng`;
}
// Mảng/dòng sai dạng từ API cũ không được làm vỡ dashboard/báo cáo/chuông.
const asObjectList = (value) => (Array.isArray(value) ? value.filter((item) => item && typeof item === 'object' && !Array.isArray(item)) : []);
// Thao tác ngoài modal (check-out, gắn mặt, quét thử, đóng cửa...) bấm
// đúp chỉ chạy một lượt: quét thử hai lượt là toggle vào rồi ra.
const inFlightActions = new Set();
async function runActionOnce(key, action) {
  if (inFlightActions.has(key)) return undefined;
  inFlightActions.add(key);
  try { return await action(); } finally { inFlightActions.delete(key); }
}
const statusText = { active: 'Đang tập', pending: 'Sắp bắt đầu', frozen: 'Đang bảo lưu', expired: 'Hết hạn', locked: 'Tạm khóa', trial: 'Tập thử', lead: 'Khách vé ngày', booked: 'Đã đặt chỗ', waitlist: 'Danh sách chờ', attended: 'Đã tham gia', scheduled: 'Đã hẹn', completed: 'Đã dạy', no_show: 'Vắng mặt', paid: 'Đã thanh toán', partial: 'Thanh toán một phần', unpaid: 'Chưa thanh toán', changed: 'Đã đổi gói', cancelled: 'Đã hủy' };
const roleLabel = { admin: 'Quản trị viên', staff: 'Nhân viên', trainer: 'PT' };
const pageMeta = {
  dashboard: ['Tổng quan', 'Theo dõi nhanh tình hình hoạt động phòng tập hôm nay.'],
  members: ['Hội viên', 'Thêm, sửa, tìm kiếm và theo dõi trạng thái hội viên.'],
  plans: ['Gói tập', 'Quản lý giá, thời hạn và số buổi của từng gói.'],
  promotions: ['Khuyến mại', 'Set chương trình theo ngày, giảm giá hoặc tặng thêm ngày tập.'],
  subscriptions: ['Đăng ký gói', 'Đăng ký, gia hạn, đổi gói, bảo lưu và chuyển nhượng.'],
  payments: ['Thanh toán', 'Thu tiền VietQR/tiền mặt, theo dõi hóa đơn và công nợ.'],
  checkins: ['Điểm danh', 'Check-in/check-out tự động qua máy quét mặt và lịch sử ra vào.'],
  daytickets: ['Vé ngày', 'Bán vé lẻ trong ngày, chăm sóc khách chưa đăng ký gói.'],
  pt: ['PT & lịch tập', 'Huấn luyện viên, lịch hẹn và hoa hồng buổi dạy.'],
  classes: ['Lớp học', 'Lịch lớp, đặt chỗ và danh sách chờ khi lớp đầy.'],
  pos: ['Bán hàng', 'Bán nước, sản phẩm tại quầy và theo dõi tồn kho.'],
  reports: ['Báo cáo', 'Doanh thu, chi phí, lợi nhuận, giờ cao điểm và hội viên lâu chưa đến.'],
  users: ['Tài khoản', 'Phân quyền Admin, nhân viên, PT và nhật ký thao tác.'],
};

function toast(message, error = false) {
  const el = $('#toast');
  if (!el) return;
  el.textContent = message;
  el.className = `toast${error ? ' error' : ''}`;
  clearTimeout(toastHideTimer);
  toastHideTimer = setTimeout(() => el.classList.add('hidden'), 3400);
}

async function api(path, options = {}) {
  const requestToken = state.token;
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (requestToken) headers.Authorization = `Bearer ${requestToken}`;
  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch {
    throw new Error('Không kết nối được tới app. Kiểm tra cửa sổ chạy QLGym còn đang mở không, nếu đã đóng thì chạy lại python run.py rồi tải lại trang.');
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    // Phiên hết hạn (token 24h) thì về màn đăng nhập ngay; 401 cấm quyền
    // theo vai trò (PT/nhân viên) thì giữ nguyên phiên, chỉ báo lỗi.
    if (response.status === 401 && data.error === 'Chưa đăng nhập' && requestToken && state.token === requestToken && path !== '/api/login' && path !== '/api/logout') {
      toast('Phiên đăng nhập đã hết hạn, đăng nhập lại giúp em', true);
      logout();
    }
    throw new Error(data.error || 'Có lỗi xảy ra');
  }
  return data;
}

function esc(value) {
  return String(value ?? '').replace(/[&<>'"]/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' }[char]));
}

const ICONS = {
  users: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
  activity: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>',
  scan: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/><circle cx="12" cy="12" r="3"/></svg>',
  clock: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15.5 14"/></svg>',
  wallet: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12V7H5a2 2 0 0 1 0-4h14v4"/><path d="M3 5v14a2 2 0 0 0 2 2h16v-5"/><path d="M18 12a2 2 0 0 0 0 4h4v-4Z"/></svg>',
  trend: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/><polyline points="16 7 22 7 22 13"/></svg>',
  bag: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4z"/><line x1="3" y1="6" x2="21" y2="6"/><path d="M16 10a4 4 0 0 1-8 0"/></svg>',
  undo: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 14 4 9 9 4"/><path d="M20 20v-7a4 4 0 0 0-4-4H4"/></svg>',
  receipt: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M4 2v20l2-1 2 1 2-1 2 1 2-1 2 1 2-1 2 1V2l-2 1-2-1-2 1-2-1-2 1-2-1-2 1Z"/><line x1="8" y1="9" x2="16" y2="9"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="12" y2="17"/></svg>',
  chart: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg>',
  userPlus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="19" y1="8" x2="19" y2="14"/><line x1="22" y1="11" x2="16" y2="11"/></svg>',
  tag: '<svg class="inline-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12.586 2.586A2 2 0 0 0 11.172 2H4a2 2 0 0 0-2 2v7.172a2 2 0 0 0 .586 1.414l8.704 8.704a2.426 2.426 0 0 0 3.42 0l6.58-6.58a2.426 2.426 0 0 0 0-3.42z"/><circle cx="7.5" cy="7.5" r=".5" fill="currentColor"/></svg>',
  pause: '<svg class="inline-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="10" y1="15" x2="10" y2="9"/><line x1="14" y1="15" x2="14" y2="9"/></svg>',
  alert: '<svg class="inline-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>',
  calendar: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>',
  box: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/></svg>',
};

function badge(status) {
  const rawCanonical = cleanLegacyKey(status);
  // Badge hóa đơn status tiếng Việt như nhãn giao diện là cùng trạng
  // thái như invoiceStatus vòng 218, không hiện nguyên văn lạ.
  const vietnamese = { 'đa huy': 'cancelled', 'da huy': 'cancelled', 'đa thanh toan': 'paid', 'da thanh toan': 'paid', 'chua thanh toan': 'unpaid', 'thanh toan mot phan': 'partial', 'đa huy hoa đon': 'cancelled', 'da huy hoa don': 'cancelled', 'huy roi': 'cancelled', 'đa tra đu': 'paid', 'da tra du': 'paid', 'đa tra': 'paid', 'da tra': 'paid', 'chua tra': 'unpaid', 'tra mot phan': 'partial' };
  const canonical = ['canceled', 'void', 'voided'].includes(rawCanonical) ? 'cancelled' : (vietnamese[rawCanonical] || rawCanonical);
  return `<span class="badge ${esc(canonical)}">${esc(statusText[canonical] || cleanLegacyText(status))}</span>`;
}

function promotionEnumKey(value) { return cleanLegacyText(value).replace(/([a-z0-9])([A-Z])/g, '$1_$2').normalize('NFD').replace(/\p{Mn}|\p{Me}/gu, '').replace(/đ/g, 'd').replace(/Đ/g, 'D').replace(/[^A-Za-z0-9]+/g, '_').replace(/^_+|_+$/g, '').toLowerCase(); }
function promotionBenefitType(promotion) { const rawKey = promotionEnumKey(promotion?.benefit_type); const key = { giam_phan_tram: 'discount_percent', giam_theo_phan_tram: 'discount_percent', giam_theo: 'discount_percent', phan_tram: 'discount_percent', giam_tien_co_dinh: 'discount_fixed', giam_tien: 'discount_fixed', giam_co_dinh: 'discount_fixed', tang_ngay: 'bonus_days', tang_them_ngay: 'bonus_days', tang_ngay_tap: 'bonus_days', tang_them_ngay_tap: 'bonus_days', cong_ngay: 'bonus_days', giam_gia_phan_tram: 'discount_percent', phan_tram_giam: 'discount_percent', giam_truc_tiep: 'discount_fixed', giam_tien_truc_tiep: 'discount_fixed', so_tien_giam: 'discount_fixed', cong_them_ngay: 'bonus_days', them_ngay_tap: 'bonus_days' }[rawKey] || rawKey; return ['discount_percent', 'discount_fixed', 'bonus_days'].includes(key) ? key : cleanLegacyText(promotion?.benefit_type).toLowerCase(); }
function promotionAppliesTo(promotion) { const rawKey = promotionEnumKey(promotion?.applies_to); const key = { tat_ca: 'all', moi_dang_ky: 'all', tat_ca_dang_ky: 'all', moi_thanh_vien: 'all', tat_ca_thanh_vien: 'all', hoi_vien_moi: 'new_member', thanh_vien_moi: 'new_member', nguoi_moi: 'new_member', khach_moi: 'new_member', chi_thanh_vien_moi: 'new_member', thanh_vien_moi_dang_ky_lan_dau: 'new_member', chi_thanh_vien_moi_dang_ky_lan_dau: 'new_member', dang_ky_lan_dau: 'new_member', gia_han: 'renewal', chi_gia_han: 'renewal', thanh_vien_gia_han: 'renewal', chi_thanh_vien_gia_han: 'renewal', hoi_vien_gia_han: 'renewal', dang_ky_gia_han: 'renewal', khach_hang_moi: 'new_member', chi_khach_moi: 'new_member', khach_dang_ky_moi: 'new_member', hoi_vien_cu: 'renewal', thanh_vien_cu: 'renewal', khach_cu: 'renewal', gia_han_goi: 'renewal', chi_gia_han_goi: 'renewal', moi_nguoi: 'all', tat_ca_khach_hang: 'all', tat_ca_khach: 'all' }[rawKey] || rawKey; return ['all', 'new_member', 'renewal'].includes(key) ? key : cleanLegacyText(promotion?.applies_to).toLowerCase(); }
function promotionStatusValue(promotion) { const status = cleanLegacyKey(promotion?.status); const vietnamese = { 'đang chay': 'active', 'dang chay': 'active', 'đang ap dung': 'active', 'dang ap dung': 'active', 'đang dien ra': 'active', 'dang dien ra': 'active', 'đang hoat đong': 'active', 'dang hoat dong': 'active', 'sap chay': 'upcoming', 'sap dien ra': 'upcoming', 'chua bat đau': 'upcoming', 'chua bat dau': 'upcoming', 'het han': 'expired', 'đa ket thuc': 'expired', 'da ket thuc': 'expired', 'ket thuc': 'expired', 'tam tat': 'inactive', 'tam dung': 'inactive', 'ngung chay': 'inactive', 'đa tat': 'inactive', 'da tat': 'inactive' }; return vietnamese[status] || status; }
function promotionDisplayName(promotion) { return cleanLegacyText(promotion?.name) || 'Khuyến mại không tên'; }
function promotionNumber(value) {
  // Số khuyến mại kèm đơn vị đúng trường (100k/10%/1 tuần/50 suất)
  // là cùng giá trị như server vòng 232: đọc 0 thì preview phải
  // thu/hết hạn sai dù chương trình đang chạy.
  if (typeof value === 'number') return value;
  let text = cleanLegacyText(value).normalize('NFD').replace(/\p{Mn}|\p{Me}/gu, '').replace(/đ/g, 'd').replace(/Đ/g, 'D').toLowerCase().replace(/\s+/g, ' ').trim();
  let factor = 1;
  for (const [unit, unitFactor] of [['phan tram', 1], ['trieu', 1000000], ['nghin', 1000], ['ngan', 1000], ['tuan', 7], ['ngay', 1], ['suat', 1], ['luot', 1], ['dong', 1], ['vnd', 1], ['tr', 1000000], ['k', 1000], ['%', 1], ['₫', 1], ['d', 1]]) {
    if (text.endsWith(unit) && text.length > unit.length) { factor = unitFactor; text = text.slice(0, -unit.length).trim(); break; }
  }
  text = text.replace(/\s+/g, '');
  if (/^-?\d{1,3}([.,]\d{3})+$/.test(text)) return Number(text.replace(/[.,]/g, '')) * factor;
  return legacyNumber(text) * factor;
}
function promotionBadge(status) {
  const canonical = promotionStatusValue({ status });
  const text = { active: 'Đang chạy', upcoming: 'Sắp chạy', expired: 'Hết hạn', inactive: 'Tạm tắt' }[canonical] || cleanLegacyText(status);
  const cls = canonical === 'active' ? 'active' : canonical === 'expired' ? 'expired' : 'partial';
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}

function promotionBenefit(promotion) {
  const benefitType = promotionBenefitType(promotion);
  if (benefitType === 'discount_percent') return `Giảm ${Math.min(nonnegativeInt(promotionNumber(promotion.discount_value)), 100)}%`;
  if (benefitType === 'discount_fixed') return `Giảm ${money(Math.min(Math.max(promotionNumber(promotion.discount_value), 0), 1000000000000))}`;
  if (benefitType === 'bonus_days') return `Tặng thêm ${Math.min(nonnegativeInt(promotionNumber(promotion.bonus_days)), 3650)} ngày tập`;
  return 'Ưu đãi không hợp lệ';
}

function fmtUtcToLocal(value) {
  const s = String(value || '').trim();
  if (!/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(s)) return s;
  const d = new Date(`${s.replace(' ', 'T')}Z`);
  if (Number.isNaN(d.getTime())) return s;
  const [y, mo, da, hh, mi, ss] = s.split(/[- :]/).map(Number);
  if (d.getUTCFullYear() !== y || d.getUTCMonth() + 1 !== mo || d.getUTCDate() !== da || d.getUTCHours() !== hh || d.getUTCMinutes() !== mi || d.getUTCSeconds() !== ss) return s;
  const p = (n) => String(n).padStart(2, '0');
  return `${String(d.getFullYear()).padStart(4, '0')}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function isInsideNow(checkin) {
  // Lượt mở ghi ngày mai (dữ liệu cũ/đồng hồ lệch) không phải người
  // đang trong phòng; ân hạn lệch 10 phút như server. Ngày không
  // tồn tại (2026-02-30) Date tự lăn sang tháng sau nên phải đối
  // chiếu từng thành phần, không tính người ma đang trong phòng.
  // Giờ ra ghi ở tương lai xa cũng chưa phải đã ra như server/hồ sơ.
  if (!checkin || faceResult(checkin) === 'rejected') return false;
  const parseMoment = (value) => {
    const text = legacyDateTimeText(value).replace(' ', 'T');
    const parts = text.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/);
    if (!parts) return null;
    const [y, mo, da, hh, mi, ss] = parts.slice(1, 7).map((v) => Number(v || 0));
    const wall = new Date(y, mo - 1, da, hh, mi, ss);
    if (wall.getFullYear() !== y || wall.getMonth() + 1 !== mo || wall.getDate() !== da || wall.getHours() !== hh || wall.getMinutes() !== mi || wall.getSeconds() !== ss) return null;
    const moment = new Date(text);
    return Number.isNaN(moment.getTime()) ? null : moment;
  };
  const checkoutText = checkoutValue(checkin);
  if (checkoutText) {
    const outMoment = parseMoment(checkoutText);
    if (!outMoment || outMoment.getTime() <= Date.now() + 10 * 60 * 1000) return false;
  }
  const moment = parseMoment(checkin.checkin_at);
  return Boolean(moment) && moment.getTime() <= Date.now() + 10 * 60 * 1000;
}

function table(el, headers, rows) {
  if (!el) return;
  el.innerHTML = `<thead><tr>${headers.map((h) => `<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('') || `<tr><td class="empty-cell" colspan="${headers.length}">Chưa có dữ liệu hiển thị</td></tr>`}</tbody>`;
}

function avatarHtml(name, avatar, cls = 'member-avatar') {
  const cleanName = cleanLegacyText(name) || '?';
  const src = safeAvatarPath(avatar);
  const safe = Boolean(src);
  return `<span class="${cls}">${safe ? `<img src="${esc(src)}" alt="" loading="lazy" decoding="async" />` : esc(initials(cleanName))}</span>`;
}

function phoneHref(value) {
  const text = cleanLegacyText(value).normalize('NFKC');
  const digits = text.replace(/\D/g, '');
  if (digits.length < 8 || digits.length > 15) return '';
  return text.trim().startsWith('+') ? `+${digits}` : digits;
}
function memberCell(name, code, avatar, extra = '') {
  const cleanName = cleanLegacyText(name) || 'Hội viên không tên';
  const cleanCode = cleanLegacyText(code);
  const cleanExtra = cleanLegacyText(extra);
  return `<div class="member-cell">${avatarHtml(cleanName, avatar)}<div><strong>${esc(cleanName)}</strong><br><small>${esc(cleanCode)}${cleanExtra ? ` · ${esc(cleanExtra)}` : ''}</small></div></div>`;
}

function memberCellButton(name, code, avatar, extra, memberId) {
  return `<button type="button" class="member-link" title="Xem hồ sơ và ngày đi tập" onclick="openMemberDetail(${legacyId(memberId)})">${memberCell(name, code, avatar, extra)}</button>`;
}

function memberRemaining(member) {
  // Gói bảo lưu/xếp hàng/hết buổi không tập được hôm nay nhưng vẫn là
  // gói hiện tại: hiện đúng gói thay vì "Chưa có gói".
  const sub = member.active_subscription || member.current_subscription;
  const status = memberStatusValue(member);
  if (!sub) return status === 'trial' ? `Tập thử đến ${legacyDateText(member.trial_until)}` : 'Chưa có gói';
  if (status === 'pending') return `Bắt đầu ${legacyDateText(sub.start_date)}`;
  const sessionsTotal = nonnegativeInt(sub.sessions_total);
  const sessionsRemaining = nonnegativeInt(sub.sessions_remaining);
  const remaining = sessionsTotal > 0
    ? `${sessionsRemaining}/${sessionsTotal} buổi`
    : `${nonnegativeInt(sub.days_remaining)}/${nonnegativeInt(sub.total_days)} ngày`;
  if (status === 'frozen') return `Bảo lưu · còn ${remaining}`;
  if (sessionsTotal > 0 && !(sessionsRemaining > 0)) return `Hết buổi · ${remaining}`;
  return remaining;
}

function applyRoleVisibility() {
  // Vai trò lạ/thiếu mặc định quyền thấp nhất như PT, không hiện
  // mục cấm PT theo mặc định nhân viên (vòng 222).
  const role = canonicalRole(state.user?.role) || 'trainer';
  document.querySelectorAll('[data-role-only]').forEach((el) => {
    el.classList.toggle('hidden', el.dataset.roleOnly !== role);
  });
  document.querySelectorAll('[data-role-hide]').forEach((el) => {
    const blocked = el.dataset.roleHide.split(',').map((s) => s.trim());
    el.classList.toggle('hidden', blocked.includes(role));
  });
  const chip = $('#userAvatarChip');
  if (chip && state.user) {
    chip.textContent = initials(state.user.full_name || state.user.username || 'U');
  }
}

let reportSeq = 0;
async function loadReport(from = '', to = '') {
  // Kỳ báo cáo người dùng đã chọn phải giữ nguyên khi loadAll làm mới
  // (quét mặt, Làm mới): trước đây loadAll luôn tải báo cáo mặc định
  // tháng này ghi đè, form vẫn hiện kỳ cũ mà số liệu là kỳ mới. Lượt
  // tải cũ về sau cũng không ghi đè lượt mới.
  const myReportSeq = ++reportSeq;
  let report;
  try {
    report = await api(`/api/reports?from=${encodeURIComponent(from || '')}&to=${encodeURIComponent(to || '')}`);
  } catch (error) {
    if (myReportSeq !== reportSeq) return false;
    throw error;
  }
  if (myReportSeq !== reportSeq || !report) return false;
  state.report = report;
  return true;
}

let loadAllSeq = 0;
async function loadAll(scanOnly = false) {
  // Lượt tải cũ về sau không được ghi đè dữ liệu của lượt mới hơn
  // (gõ tìm kiếm, Làm mới, poll quét mặt chạy chồng nhau).
  const myLoadSeq = ++loadAllSeq;
  const loadToken = state.token;
  // Chuông dùng chung một mốc với refreshNotifications: lượt nào bắt
  // đầu sau thắng, lượt cũ về sau không ghi đè chuông mới (vòng 224).
  const myBellSeq = (typeof bellSeq !== 'undefined' ? ++bellSeq : 0);
  const bellStillMine = () => typeof bellSeq === 'undefined' || bellSeq === myBellSeq;
  // Dòng trùng id biến thể (2/'２') trong mảng API cũ không đếm/hiện
  // hai lần và không cộng đôi công nợ: giữ dòng đầu theo id chuẩn,
  // dòng thiếu id (chuông) giữ nguyên.
  const asList = (v) => {
    const seenIds = new Set();
    return (Array.isArray(v) ? v.filter((item) => item && typeof item === 'object' && !Array.isArray(item)) : [])
      .filter((item) => {
        const id = legacyId(item.id);
        if (!id || seenIds.has(id)) return !id;
        seenIds.add(id);
        return true;
      });
  };
  const isTrainer = canonicalRole(state.user?.role) === 'trainer';
  const isAdmin = canonicalRole(state.user?.role) === 'admin';
  // state.members/checkins luôn là dữ liệu ĐẦY ĐỦ cho toàn app (danh sách
  // chọn hội viên, đếm bộ lọc, nút Check-in/out, số người trong phòng lúc
  // Đóng cửa); kết quả ô tìm kiếm để riêng cho hai bảng. Trước đây đang gõ
  // tìm kiếm là mọi chỗ khác chỉ thấy phần đã lọc.
  const memberQuery = ($('#memberSearch')?.value || '').trim();
  const checkinQuery = ($('#checkinSearch')?.value || '').trim();
  if (scanOnly) {
    let scanData;
    try {
      scanData = await Promise.all([
        api('/api/members'),
        memberQuery ? api(`/api/members?q=${encodeURIComponent(memberQuery)}`) : Promise.resolve(null),
        api('/api/checkins'),
        checkinQuery ? api(`/api/checkins?q=${encodeURIComponent(checkinQuery)}`) : Promise.resolve(null),
        api('/api/face-events'),
        api('/api/notifications').catch(() => state.notifications || []),
        // Vé ngày đi cùng lượt quét: check-in/check-out khách vé ngày
        // xong mà không tải lại thì trạng thái trong phòng cũ mãi
        // tới lượt tải đầy đủ sau (vòng 228). PT không xem vé ngày.
        isTrainer ? Promise.resolve(null) : api('/api/day-tickets').catch(() => state.dayTickets),
      isTrainer ? Promise.resolve(null) : api('/api/lan-device').catch(() => state.lanDevice),
      ]);
    } catch (error) {
      // Lượt cũ lỗi về sau không toast đè lượt mới đã thành công.
      if (myLoadSeq !== loadAllSeq) return false;
      throw error;
    }
    const [members, memberSearchResults, checkins, checkinSearchResults, faceEvents, notifications, dayTickets, lanDevice] = scanData;
    // Chỉ bỏ khi đã có lượt quét/full MỚI HƠN áp dữ liệu quét rồi (hoặc
    // đổi phiên): lượt full bắt đầu trước mà về sau vẫn áp phần full
    // của nó ở nhánh dưới, không bị lượt quét chen ngang hủy cả lượt.
    if (state.token !== loadToken || myLoadSeq <= (loadAll.scanAppliedSeq || 0)) return false;
    loadAll.scanAppliedSeq = myLoadSeq;
    Object.assign(state, { members: asList(members), memberSearchResults: Array.isArray(memberSearchResults) ? asList(memberSearchResults) : null, checkins: asList(checkins), checkinSearchResults: Array.isArray(checkinSearchResults) ? asList(checkinSearchResults) : null, faceEvents: asList(faceEvents), ...(bellStillMine() ? { notifications: asList(notifications) } : {}), ...(dayTickets && typeof dayTickets === 'object' && !Array.isArray(dayTickets) ? { dayTickets } : {}), ...(lanDevice && typeof lanDevice === 'object' && !Array.isArray(lanDevice) ? { lanDevice } : {}) });
    if (typeof updateLanEnrollModal === 'function') updateLanEnrollModal();
    if (state.lastFaceEventId === null) state.lastFaceEventId = Math.max(0, ...state.faceEvents.map((e) => legacyId(e.id)));
    renderAll();
    return true;
  }
  let loadData;
  try {
    loadData = await Promise.all([
      api('/api/members'),
      memberQuery ? api(`/api/members?q=${encodeURIComponent(memberQuery)}`) : Promise.resolve(null),
      api('/api/plans'),
      api('/api/promotions'),
      api('/api/subscriptions'),
      isTrainer ? Promise.resolve([]) : api('/api/invoices'),
      isTrainer ? Promise.resolve([]) : api('/api/payments'),
      api('/api/checkins'),
      checkinQuery ? api(`/api/checkins?q=${encodeURIComponent(checkinQuery)}`) : Promise.resolve(null),
      api('/api/face-events'),
      isTrainer ? Promise.resolve(null) : api('/api/device-info').catch(() => state.deviceInfo),
      api('/api/notifications').catch(() => state.notifications || []),
      api('/api/settings/vietqr').catch(() => state.vietqrSettings),
      api('/api/settings/dahahi').catch(() => state.dahahiSettings),
      api('/api/trainers').catch(() => state.trainers),
      api('/api/pt-sessions').catch(() => state.ptSessions),
      isAdmin ? api('/api/users').catch(() => state.users) : Promise.resolve([]),
      isAdmin ? api('/api/audit-logs').catch(() => state.auditLogs) : Promise.resolve([]),
      api('/api/classes').catch(() => state.classes),
      isTrainer ? Promise.resolve([]) : api('/api/products'),
      isTrainer ? Promise.resolve([]) : api('/api/sales'),
      isTrainer ? Promise.resolve(null) : api('/api/day-tickets').catch(() => state.dayTickets),
      isTrainer ? Promise.resolve(null) : api('/api/lan-device').catch(() => state.lanDevice),
    ]);
  } catch (error) {
    if (myLoadSeq !== loadAllSeq) return false;
    throw error;
  }
  const [members, memberSearchResults, plans, promotions, subscriptions, invoices, payments, checkins, checkinSearchResults, faceEvents, deviceInfo, notifications, vietqrSettings, dahahiSettings, trainers, ptSessions, users, auditLogs, classes, products, sales, dayTickets, lanDevice] = loadData;
  if (state.token !== loadToken) return false;
  // Lượt quét chen ngang đã áp members/checkins mới hơn thì lượt full
  // này chỉ áp phần còn lại (gói/hóa đơn/...), không đè phần quét mới
  // và cũng không bị hủy cả lượt khiến hóa đơn/công nợ ở lại bản cũ.
  const applyScan = myLoadSeq > (loadAll.scanAppliedSeq || 0);
  const applyFull = myLoadSeq > (loadAll.fullAppliedSeq || 0);
  if (!applyScan && !applyFull) return false;
  if (applyScan) loadAll.scanAppliedSeq = myLoadSeq;
  if (applyFull) loadAll.fullAppliedSeq = myLoadSeq;
  // Cài đặt sai dạng thì giữ bản cũ thay vì điền form trắng ghi đè.
  const asSettings = (v, prev) => (v && typeof v === 'object' && !Array.isArray(v) ? v : prev);
  Object.assign(state, {
    ...(applyScan ? { members: asList(members), memberSearchResults: Array.isArray(memberSearchResults) ? asList(memberSearchResults) : null, checkins: asList(checkins), checkinSearchResults: Array.isArray(checkinSearchResults) ? asList(checkinSearchResults) : null, faceEvents: asList(faceEvents), ...(bellStillMine() ? { notifications: asList(notifications) } : {}), dayTickets: asSettings(dayTickets, state.dayTickets) } : {}),
    ...(applyFull ? { plans: asList(plans), promotions: asList(promotions), subscriptions: asList(subscriptions), invoices: asList(invoices), payments: asList(payments), deviceInfo: asSettings(deviceInfo, state.deviceInfo), vietqrSettings: asSettings(vietqrSettings, state.vietqrSettings), dahahiSettings: asSettings(dahahiSettings, state.dahahiSettings), lanDevice: asSettings(lanDevice, state.lanDevice), trainers: asList(trainers), ptSessions: asList(ptSessions), users: asList(users), auditLogs: asList(auditLogs), classes: asList(classes), products: asList(products), sales: asList(sales) } : {}),
  });
  if (applyFull && !isTrainer) {
    const reportForm = $('#reportForm');
    await loadReport(reportForm?.elements?.from?.value || '', reportForm?.elements?.to?.value || '').catch(() => false);
    if (state.token !== loadToken) return false;
  }
  if (applyFull && isAdmin) { const dbHealth = await api('/api/data/health').catch(() => null); if (state.token !== loadToken) return false; if (dbHealth) state.dbHealth = dbHealth; }
  if (applyScan && state.lastFaceEventId === null) state.lastFaceEventId = Math.max(0, ...state.faceEvents.map((e) => legacyId(e.id)));
  renderAll();
  return true;
}

let dashboardSeq = 0;
async function renderDashboard() {
  const myDashboardSeq = ++dashboardSeq;
  let data;
  try {
    data = await api('/api/dashboard');
  } catch (error) {
    if (myDashboardSeq !== dashboardSeq) return;
    throw error;
  }
  if (myDashboardSeq !== dashboardSeq || !data || typeof data !== 'object' || Array.isArray(data)) return;
  const isTrainer = canonicalRole(state.user?.role) === 'trainer';
  // Dòng sắp hết hạn trùng hội viên (id biến thể) không đếm/hiện hai
  // lần: server đã gộp một dòng/người, API cũ trùng thì giữ dòng đầu.
  const expiringSeen = new Set();
  const expiringSoon = asObjectList(data.expiring_soon).filter((item) => {
    const key = legacyId(item.member_id);
    if (!key || expiringSeen.has(key)) return !key;
    expiringSeen.add(key);
    return true;
  });
  const stats = [
    ['Đang tập', nonnegativeInt(data.active_members), "setMemberFilter('active')", ICONS.users, `Tổng ${nonnegativeInt(data.total_members)} hồ sơ · +${nonnegativeInt(data.new_members_month)} tháng này`],
    ['Đang trong phòng', nonnegativeInt(data.inside_now), "setCheckinFilter('inside')", ICONS.activity, nonnegativeInt(data.inside_now) > 0 ? 'Khách đang tập luyện' : 'Hiện phòng đang trống'],
    ['Lượt vào hôm nay', nonnegativeInt(data.checkins_today), "setCheckinFilter('today')", ICONS.scan, `${nonnegativeInt(data.frozen_members)} đang bảo lưu`],
    ['Sắp hết hạn (30 ngày)', expiringSoon.length, "showPage('subscriptions')", ICONS.clock, `${nonnegativeInt(data.expired_members)} hội viên đã hết hạn`],
  ];
  if (!isTrainer) {
    stats.push(
      ['Doanh thu hôm nay', money(data.revenue_today_vnd), "showPage('payments')", ICONS.wallet, `Vé ngày: ${money(data.revenue_day_ticket_today_vnd || 0)} · ${nonnegativeInt(data.day_tickets_today)} vé`],
      ['Doanh thu tháng này', money(data.revenue_month_vnd), "showPage('reports')", ICONS.trend, `Vé ngày tháng: ${money(data.revenue_day_ticket_month_vnd || 0)} · Cả năm: ${money(data.revenue_year_vnd || 0)}`]
    );
  }
  $('#statGrid').innerHTML = stats.map(([label, value, action, icon, sub]) => `
    <article class="stat ${action ? 'clickable' : ''}" ${action ? `onclick="${action}"` : ''}>
      <div class="stat-top"><span>${label}</span><div class="stat-icon" aria-hidden="true">${icon}</div></div>
      <strong>${esc(value)}</strong>
      <small class="stat-sub">${esc(sub)}</small>
    </article>`).join('');

  $('#expiringList').innerHTML = expiringSoon.length
    ? expiringSoon.slice(0, 6).map((item) => `
      <div class="list-item">
        ${memberCellButton(item.member_name, item.member_code, item.member_avatar, `${cleanLegacyText(item.plan_name) || 'Không rõ gói'} · ${cleanLegacyText(item.reminder_tier)}`, item.member_id)}
        <div class="actions">
          <span class="badge ${signedInt(item.days_remaining) <= 3 ? 'expired' : 'partial'}">Hết ${esc(legacyDateText(item.end_date))}${nonnegativeInt(item.bonus_days_applied) ? ` (+${nonnegativeInt(item.bonus_days_applied)}d KM)` : ''}</span>
          ${(typeof phoneHref === 'function' ? phoneHref : () => '')(item.phone) ? `<a class="secondary small-btn" href="tel:${(typeof phoneHref === 'function' ? phoneHref : () => '')(item.phone)}">Gọi</a>` : ''}
          <button class="secondary small-btn" onclick="openMemberDetail(${legacyId(item.member_id)})">Hồ sơ</button>
          <button class="primary small-btn" onclick="renewSubscription(${legacyId(item.id)})">Gia hạn</button>
        </div>
      </div>`).join('')
    : '<p class="empty-state">Không có gói tập nào sắp hết hạn trong 30 ngày tới.</p>';

  const insideEl = $('#insideNowList');
  if (insideEl) {
    // Hai lượt mở của cùng một người (API cũ/dữ liệu đời cũ) là một
    // người trong phòng; lượt gần đây trùng id biến thể hiện một lần.
    const insideSeen = new Set();
    const openCheckins = (Array.isArray(data.inside_list) ? asObjectList(data.inside_list) : asObjectList(state.checkins).filter((c) => isInsideNow(c))).filter((c) => {
      const key = legacyId(c.member_id);
      if (!key || insideSeen.has(key)) return !key;
      insideSeen.add(key);
      return true;
    });
    const recentSeen = new Set();
    const recentToday = (Array.isArray(data.recent_checkins_today) ? asObjectList(data.recent_checkins_today) : asObjectList(state.checkins).filter((c) => legacyDateTimeText(c.checkin_at).slice(0, 10) === localDateText(new Date()))).filter((c) => {
      const key = legacyId(c.id);
      if (!key || recentSeen.has(key)) return !key;
      recentSeen.add(key);
      return true;
    }).slice(0, 5);
    if (openCheckins.length) {
      insideEl.innerHTML = openCheckins.slice(0, 6).map((c) => `
        <div class="list-item">
          ${memberCellButton(c.member_name, c.member_code, c.member_avatar, `${cleanLegacyText(c.plan_name) || 'Tập thử'} · Vào lúc ${legacyDateTimeText(c.checkin_at).slice(11, 16)}`, c.member_id)}
          <div class="actions">
            <span class="badge active">${checkinSource(c) === 'face' ? 'Quét mặt' : 'Thủ công'}</span>
            <button class="primary small-btn" onclick="checkout(${legacyId(c.id)})">Check-out</button>
          </div>
        </div>`).join('');
    } else if (recentToday.length) {
      insideEl.innerHTML = recentToday.map((c) => `
        <div class="list-item">
          ${memberCellButton(c.member_name, c.member_code, c.member_avatar, `Vào ${legacyDateTimeText(c.checkin_at).slice(11, 16)} → Ra ${checkoutValue(c).slice(11, 16)}`, c.member_id)}
          <span class="badge frozen">Đã về</span>
        </div>`).join('');
    } else {
      insideEl.innerHTML = '<p class="empty-state">Chưa có hội viên nào check-in trong phòng hôm nay.</p>';
    }
  }

  const popularEl = $('#popularPlansList');
  if (popularEl) {
    // Gói phổ biến trùng id biến thể gộp lượt đăng ký một dòng.
    const popularMap = new Map();
    asObjectList(data.popular_plans).forEach((plan) => {
      const key = legacyId(plan.id) || cleanLegacyText(plan.name);
      const row = popularMap.get(key) || { ...plan, total: 0 };
      row.total += nonnegativeInt(plan.total);
      popularMap.set(key, row);
    });
    const popular = [...popularMap.values()]
      .sort((a, b) => nonnegativeInt(b.total) - nonnegativeInt(a.total));
    const maxTotal = Math.max(...popular.map((p) => nonnegativeInt(p.total)), 1);
    popularEl.innerHTML = popular.length
      ? popular.map((p) => `
        <div class="list-item" style="cursor:pointer" onclick="openPlanMembers(${legacyId(p.id)})">
          <div><strong>${(cleanLegacyText(p.name) || 'Không rõ gói') === 'Không rõ gói' ? 'Không rõ gói' : `Gói ${esc(cleanLegacyText(p.name))}`}</strong><br><small class="text-muted">${nonnegativeInt(p.total)} lượt đăng ký</small></div>
          <div class="plan-bar-wrap"><div class="plan-bar-fill" style="width:${Math.max(Math.round((nonnegativeInt(p.total) / maxTotal) * 100), nonnegativeInt(p.total) ? 10 : 0)}%"></div></div>
          <span class="badge active">${nonnegativeInt(p.total)} lượt</span>
        </div>`).join('')
      : '<p class="empty-state">Chưa có dữ liệu gói tập.</p>';
  }

  const highlightsEl = $('#dashboardHighlights');
  if (highlightsEl) {
    const cards = [];
    asObjectList(data.active_promotions).slice(0, 3).forEach((p) => {
      const canApply = !legacyId(p.plan_id) || asObjectList(state.plans).some((pl) => planIsActive(pl) && legacyId(pl.id) === legacyId(p.plan_id));
      cards.push(`<div class="list-item"><div class="item-lead"><span class="mini-icon promo">${ICONS.tag}</span><div><strong>${esc(promotionDisplayName(p))}</strong><br><small class="text-muted">${esc(promotionBenefit(p))} · đến ${esc(legacyDateText(p.end_date))}</small></div></div>${canApply ? `<button class="primary small-btn" onclick="newSubscription('', ${legacyId(p.plan_id) || "''"}, ${legacyId(p.id)})">Áp dụng</button>` : ''}</div>`);
    });
    asObjectList(data.birthdays).slice(0, 3).forEach((b) => {
      cards.push(`<div class="list-item">${memberCellButton(b.full_name, b.code, b.avatar_path, signedInt(b.in_days) === 0 ? 'Sinh nhật hôm nay' : signedInt(b.in_days) > 0 ? `Sinh nhật sau ${signedInt(b.in_days)} ngày${legacyDateText(b.birthday) ? ` (${legacyDateText(b.birthday)})` : ''}` : `Sinh nhật ${legacyDateText(b.birthday)}`, b.id)}<button class="secondary small-btn" onclick="openMemberDetail(${legacyId(b.id)})">Hồ sơ</button></div>`);
    });
    asObjectList(data.trials).slice(0, 2).forEach((t) => {
      cards.push(`<div class="list-item">${memberCellButton(t.full_name, t.code, t.avatar_path, `Tập thử đến ${legacyDateText(t.trial_until)}`, t.id)}<button class="primary small-btn" onclick="newSubscription(${legacyId(t.id)})">Chốt gói</button></div>`);
    });
    if (!isTrainer) {
      asObjectList(data.low_stock_products).slice(0, 2).forEach((prod) => {
        cards.push(`<div class="list-item"><div class="item-lead"><span class="mini-icon warn">${ICONS.box}</span><div><strong>${esc(cleanLegacyText(prod.name) || 'Sản phẩm không tên')}</strong><br><small class="text-danger">Tồn kho còn ${nonnegativeInt(prod.stock)}</small></div></div><button class="secondary small-btn" onclick="showPage('pos')">Nhập thêm</button></div>`);
      });
    }
    highlightsEl.innerHTML = cards.length ? cards.join('') : '<p class="empty-state">Mọi thứ đều ổn định — không có cảnh báo tồn kho hay việc tồn đọng.</p>';
  }
}

function updateMemberFilterCounts() {
  const counts = {
    all: state.members.length,
    active: state.members.filter((m) => memberStatusValue(m) === 'active').length,
    expired: state.members.filter((m) => memberStatusValue(m) === 'expired').length,
    locked: state.members.filter((m) => memberStatusValue(m) === 'locked').length,
    frozen: state.members.filter((m) => memberStatusValue(m) === 'frozen').length,
    pending: state.members.filter((m) => memberStatusValue(m) === 'pending').length,
    debt: state.members.filter((m) => finiteNumber(m.debt_vnd) > 0).length,
    face_pending: state.members.filter((m) => !legacyBool(m.face_seen)).length,
    face_seen: state.members.filter((m) => legacyBool(m.face_seen)).length,
    trial: state.members.filter((m) => memberStatusValue(m) === 'trial').length,
  };
  document.querySelectorAll('#memberFilters button').forEach((btn) => {
    const key = btn.dataset.filter;
    if (!btn.dataset.label) btn.dataset.label = btn.textContent.trim();
    const n = counts[key] ?? 0;
    btn.innerHTML = `${esc(btn.dataset.label)} <span class="filter-count">${n}</span>`;
  });
}

function renderMembers() {
  updateMemberFilterCounts();
  const members = (state.memberSearchResults ?? state.members).filter((m) => {
    if (state.memberFilter === 'debt') return finiteNumber(m.debt_vnd) > 0;
    if (state.memberFilter === 'face_pending') return !legacyBool(m.face_seen);
    if (state.memberFilter === 'face_seen') return legacyBool(m.face_seen);
    if (state.memberFilter === 'all') return true;
    return memberStatusValue(m) === state.memberFilter;
  });
  table($('#membersTable'), ['Hội viên', 'Điện thoại', 'Gói & Ưu đãi', 'Thời hạn gói', 'Đi tập', 'Công nợ', 'Trạng thái', 'Thao tác'], members.map((m) => {
    const sub = m.current_subscription || m.active_subscription;
    const faceCode = cleanLegacyText(m.face_code) || cleanLegacyText(m.code);
    return `
    <tr>
      <td>${memberCellButton(m.full_name, m.code, m.avatar_path, `Mặt: ${faceCode} · ${cleanLegacyText(m.face_status) || 'Chờ quét mặt'}`, m.id)}</td>
      <td>${(typeof phoneHref === 'function' ? phoneHref : () => '')(m.phone) ? `<a href="tel:${(typeof phoneHref === 'function' ? phoneHref : () => '')(m.phone)}"><strong>${esc(cleanLegacyText(m.phone))}</strong></a>` : `<strong>${esc(cleanLegacyText(m.phone))}</strong>`}${cleanLegacyText(m.email) ? `<br><small class="text-muted">${esc(cleanLegacyText(m.email))}</small>` : ''}</td>
      <td>${sub ? `<strong>${esc(cleanLegacyText(sub.plan_name) || 'Không rõ gói')}</strong>` : '<span class="text-muted">Chưa có gói</span>'}${cleanLegacyText(sub?.promotion_name) ? `<br><small class="text-muted">${ICONS.tag} ${esc(cleanLegacyText(sub.promotion_name))}${nonnegativeInt(sub.bonus_days_applied) ? ` (+${nonnegativeInt(sub.bonus_days_applied)} ngày)` : ''}</small>` : ''}</td>
      <td><strong>${esc(memberRemaining(m))}</strong>${sub ? `<br><small class="text-muted">${esc(legacyDateText(sub.start_date))} → ${esc(legacyDateText(sub.end_date))}</small>` : ''}</td>
      <td>${nonnegativeInt(m.workout_days_total)} ngày<br><small class="text-muted">${m.last_checkin_at ? `Cuối: ${esc(legacyDateTimeText(m.last_checkin_at).slice(0, 10))}` : 'Chưa đi tập'}</small></td>
      <td><span class="${finiteNumber(m.debt_vnd) > 0 ? 'text-danger' : 'text-muted'}">${money(m.debt_vnd || 0)}</span></td>
      <td>${badge(memberStatusValue(m))}</td>
      <td><div class="actions"><button class="primary small-btn" onclick="openMemberDetail(${legacyId(m.id)})">Hồ sơ</button>${canonicalRole(state.user?.role) === 'trainer' ? '' : `<button class="secondary small-btn" onclick="newSubscription(${legacyId(m.id)})">Đăng ký</button><button class="secondary small-btn" onclick="quickPayMember(${legacyId(m.id)})">Thu tiền</button>`}<button class="secondary small-btn" onclick="quickCheckinMember(${legacyId(m.id)})">${state.checkins.some((c) => legacyId(c.member_id) === legacyId(m.id) && legacyId(m.id) > 0 && isInsideNow(c)) ? 'Check-out' : 'Check-in'}</button>${canonicalRole(state.user?.role) === 'trainer' ? '' : `<button class="secondary small-btn" onclick="editMember(${legacyId(m.id)})">Sửa</button><button class="danger small-btn" onclick="deleteMember(${legacyId(m.id)})">Xóa</button>`}</div></td>
    </tr>`;
  }));
}

function planUnitPriceText(plan) {
  const price = nonnegativeInt(plan?.price_vnd);
  const months = nonnegativeInt(plan?.duration_months);
  const sessions = nonnegativeInt(plan?.session_limit);
  if (!price || !months) return '';
  const perMonth = `≈ ${money(Math.round(price / months))}/tháng`;
  return sessions ? `${perMonth} · ≈ ${money(Math.round(price / sessions))}/buổi` : perMonth;
}
function planActiveMemberCount(planId) {
  const todayText = localDateText(new Date());
  const members = new Set();
  (state.subscriptions || []).forEach((item) => {
    if (legacyId(item.plan_id) !== legacyId(planId) || !legacyId(planId)) return;
    if (subscriptionStatus(item.status) !== 'active') return;
    if (legacyDateText(item.end_date) < todayText) return;
    if (legacyId(item.member_id)) members.add(legacyId(item.member_id));
  });
  return members.size;
}
function renderPlans() {
  const isTrainer = (typeof canonicalRole === 'function' ? canonicalRole(state.user?.role) : state.user?.role) === 'trainer';
  table($('#plansTable'), ['Gói tập', 'Đơn giá', 'Thời hạn', 'Giới hạn buổi', 'Trạng thái', 'Thao tác'], state.plans.map((p) => `
    <tr>
      <td><strong>Gói ${esc(planDisplayName(p))}</strong><br><small class="text-muted">${(typeof planActiveMemberCount === 'function' ? planActiveMemberCount : () => '')(p.id)} hội viên đang dùng</small></td>
      <td><strong>${money(p.price_vnd)}</strong>${(typeof planUnitPriceText === 'function' ? planUnitPriceText : () => '')(p) ? `<br><small class="text-muted">${esc((typeof planUnitPriceText === 'function' ? planUnitPriceText : () => '')(p))}</small>` : ''}</td>
      <td>${nonnegativeInt(p.duration_months)} tháng</td>
      <td>${nonnegativeInt(p.session_limit) > 0 ? `${nonnegativeInt(p.session_limit)} buổi` : 'Không giới hạn'}</td>
      <td>${planIsActive(p) ? '<span class="badge active">Đang mở bán</span>' : '<span class="badge locked">Ngưng bán</span>'}</td>
      <td><div class="actions"><button class="secondary small-btn" onclick="openPlanMembers(${legacyId(p.id)})">Hội viên</button>${isTrainer ? '' : `<button class="secondary small-btn" onclick="editPlan(${legacyId(p.id)})">Sửa</button><button class="danger small-btn" onclick="deletePlan(${legacyId(p.id)})">Xóa</button>`}</div></td>
    </tr>`));
}

function promotionRemainingText(promotion) {
  if (typeof promotionStatusValue === 'function'
      && promotionStatusValue(promotion) !== 'active') return '';
  const endText = legacyDateText(promotion?.end_date);
  const todayText = localDateText(new Date());
  if (!/^\d{4}-\d{2}-\d{2}$/.test(endText) || endText < todayText) return '';
  const days = Math.round((new Date(`${endText}T00:00:00`)
    - new Date(`${todayText}T00:00:00`)) / 86400000);
  const parts = [days === 0 ? 'Hết hôm nay' : `Còn ${days} ngày`];
  const limit = nonnegativeInt(promotionNumber(promotion.usage_limit));
  if (limit) {
    const left = Math.max(limit
      - nonnegativeInt(promotionNumber(promotion.used_count)), 0);
    parts.push(left ? `còn ${left} suất` : 'hết suất');
  }
  return parts.join(' · ');
}
function renderPromotions() {
  const isTrainer = (typeof canonicalRole === 'function' ? canonicalRole(state.user?.role) : state.user?.role) === 'trainer';
  table($('#promotionsTable'), ['Chương trình', 'Thời gian áp dụng', 'Gói áp dụng', 'Mức ưu đãi', 'Đối tượng', 'Trạng thái', 'Thao tác'], state.promotions.map((p) => `
    <tr>
      <td><strong>${esc(promotionDisplayName(p))}</strong></td>
      <td>${esc(legacyDateText(p.start_date))} → ${esc(legacyDateText(p.end_date))}${(typeof promotionRemainingText === 'function' ? promotionRemainingText : () => '')(p) ? `<br><small class="text-muted">${esc((typeof promotionRemainingText === 'function' ? promotionRemainingText : () => '')(p))}</small>` : ''}</td>
      <td>${esc(cleanLegacyText(p.plan_name) || (legacyId(p.plan_id) ? '(gói đã xóa)' : 'Tất cả gói'))}</td>
      <td><strong>${esc(promotionBenefit(p))}</strong>${nonnegativeInt(promotionNumber(p.usage_limit)) ? `<br><small class="text-muted">Đã dùng ${nonnegativeInt(promotionNumber(p.used_count))}/${nonnegativeInt(promotionNumber(p.usage_limit))} suất</small>` : ''}</td>
      <td>${esc(promotionAudienceLabel(p))}</td>
      <td>${promotionBadge(p.status)}</td>
      <td><div class="actions">${!isTrainer && promotionStatusValue(p) === 'active' && !legacyBool(p.usage_exhausted) && (!legacyId(p.plan_id) || state.plans.some((pl) => planIsActive(pl) && legacyId(pl.id) === legacyId(p.plan_id))) ? `<button class="primary small-btn" onclick="newSubscription('', ${legacyId(p.plan_id) || "''"}, ${legacyId(p.id)})">Đăng ký</button>` : ''}<button class="secondary small-btn" onclick="openPromotionUsage(${legacyId(p.id)})">Lượt dùng</button>${isTrainer ? '' : `<button class="secondary small-btn" onclick="editPromotion(${legacyId(p.id)})">Sửa</button><button class="danger small-btn" onclick="deletePromotion(${legacyId(p.id)})">Xóa</button>`}</div></td>
    </tr>`));
}

const searchRenderTimers = {};
function scheduleSearchRender(kind) {
  // Gõ tìm kiếm render lại cả bảng từng phím làm máy yếu giật:
  // chờ 150ms sau phím cuối mới render một lần.
  clearTimeout(searchRenderTimers[kind]);
  searchRenderTimers[kind] = setTimeout(() => {
    if (kind === 'payments') renderPayments();
    else if (kind === 'subscriptions') renderSubscriptions();
    else if (kind === 'daytickets') renderDayTickets();
    else if (kind === 'audit') renderUsers();
  }, 150);
}
function renderSubscriptions() {
  const isTrainer = (typeof canonicalRole === 'function' ? canonicalRole(state.user?.role) : state.user?.role) === 'trainer';
  const todayText = localDateText(new Date());
  const query = typeof dayTicketSearchText === 'function'
    ? dayTicketSearchText($('#subscriptionSearch')?.value || '') : '';
  const queryTokens = query.split(/[^a-z0-9+]+/).filter(Boolean);
  const visibleSubscriptions = state.subscriptions.filter((s) => {
    if (!queryTokens.length) return true;
    const plan = state.plans.find((item) => legacyId(item.id) === legacyId(s.plan_id) && legacyId(s.plan_id) > 0);
    const text = `${s.member_name || ''} ${s.member_code || ''} ${s.plan_name || ''} ${plan ? planDisplayName(plan) : ''} ${s.promotion_name || ''}`;
    const haystack = typeof dayTicketSearchText === 'function'
      ? dayTicketSearchText(text) : text.toLowerCase();
    const compact = haystack.replace(/[^a-z0-9]/g, '');
    return queryTokens.every((token) => haystack.includes(token)
      || compact.includes(token.replace(/[^a-z0-9]/g, '')));
  });
  table($('#subscriptionsTable'), ['Hội viên', 'Gói tập', 'Thời hạn hợp đồng', 'Số buổi', 'Khuyến mại', 'Trạng thái', 'Thao tác'], visibleSubscriptions.map((s) => {
    const status = subscriptionStatus(s.status);
    const startDate = legacyDateText(s.start_date);
    const endDate = legacyDateText(s.end_date);
    const frozenFrom = legacyDateText(s.frozen_from);
    const frozenUntil = legacyDateText(s.frozen_until);
    const frozen = status === 'active' && frozenUntil && frozenUntil >= todayText && (!frozenFrom || frozenFrom <= todayText) && startDate <= todayText && endDate >= todayText;
    const queued = status === 'active' && startDate > todayText;
    const expired = status === 'active' && endDate < todayText;
    const exhausted = status === 'active' && nonnegativeInt(s.sessions_total) > 0 && nonnegativeInt(s.sessions_used) >= nonnegativeInt(s.sessions_total);
    const plan = state.plans.find((item) => legacyId(item.id) === legacyId(s.plan_id) && legacyId(s.plan_id) > 0);
    const planName = cleanLegacyText(s.plan_name) || (plan ? planDisplayName(plan) : 'Không rõ gói');
    const promotionName = cleanLegacyText(s.promotion_name);
    return `
    <tr>
      <td>${memberCellButton(s.member_name, s.member_code, s.member_avatar, '', s.member_id)}</td>
      <td><strong>${esc(planName)}</strong></td>
      <td>${esc(startDate)} → ${esc(endDate)}${frozen ? `<br><small class="text-muted">${ICONS.pause} Bảo lưu đến ${esc(frozenUntil)}</small>` : ''}</td>
      <td>${nonnegativeInt(s.sessions_total) > 0 ? `${nonnegativeInt(s.sessions_used)}/${nonnegativeInt(s.sessions_total)}` : 'Không giới hạn'}</td>
      <td>${promotionName ? `${ICONS.tag} ${esc(promotionName)}` : '<span class="text-muted">—</span>'}${nonnegativeInt(s.bonus_days_applied) ? `<br><small class="text-muted">+${nonnegativeInt(s.bonus_days_applied)} ngày KM</small>` : ''}${nonnegativeInt(s.manual_bonus_days) ? `<br><small class="text-muted">Tặng thêm ${nonnegativeInt(s.manual_bonus_days)} ngày</small>` : ''}</td>
      <td>${badge(queued ? 'pending' : expired ? 'expired' : frozen ? 'frozen' : status)}</td>
      <td><div class="actions"><button class="primary small-btn" onclick="openMemberDetail(${legacyId(s.member_id)})">Hồ sơ</button>${isTrainer ? '' : `<button class="secondary small-btn" onclick="quickPaySubscription(${legacyId(s.id)})">Thu tiền</button>`}<button class="secondary small-btn" onclick="quickCheckinMember(${legacyId(s.member_id)})">Check-in/out</button>${status === 'active' && !isTrainer ? `<button class="secondary small-btn" onclick="renewSubscription(${legacyId(s.id)})">Gia hạn</button><button class="secondary small-btn" onclick="changeSubscription(${legacyId(s.id)})">Đổi gói</button>${frozen ? `<button class="secondary small-btn" onclick="resumeSubscription(${legacyId(s.id)})">Mở bảo lưu</button>` : queued || expired || exhausted ? '' : `<button class="secondary small-btn" onclick="freezeSubscription(${legacyId(s.id)})">Bảo lưu</button>`}${expired || exhausted ? '' : `<button class="secondary small-btn" onclick="transferSubscription(${legacyId(s.id)})">Chuyển nhượng</button>`}<button class="danger small-btn" onclick="cancelSubscription(${legacyId(s.id)})">Hủy gói</button>` : ''}</div></td>
    </tr>`;
  }));
}

function invoiceOverdueText(invoice) {
  const due = legacyDateText(invoice?.due_date);
  if (!due || invoiceDebt(invoice) <= 0) return '';
  const todayText = localDateText(new Date());
  if (due >= todayText) return '';
  const days = Math.round((new Date(`${todayText}T00:00:00`)
    - new Date(`${due}T00:00:00`)) / 86400000);
  return days > 0 ? `quá hạn ${days} ngày` : '';
}
function renderPayments() {
  const nonnegative = nonnegativeInt;
  const isCancelled = (invoice) => invoiceStatus(invoice.status) === 'cancelled';
  const activeInvoices = state.invoices.filter((i) => !isCancelled(i));
  // Đã thu gồm cả phần giữ lại của hóa đơn đã hủy (paid_vnd sau hoàn tiền):
  // loại hóa đơn hủy thì dải tổng kết lệch doanh thu ròng tổng quan/báo cáo.
  // Số tiền đời cũ âm/lẻ kẹp về 0 như chuẩn hóa phía server.
  const totalPaid = state.invoices.reduce((acc, i) => acc + nonnegative(i.paid_vnd), 0);
  const totalDebt = activeInvoices.reduce((acc, i) => acc + invoiceDebt(i), 0);
  const debtCount = activeInvoices.filter((i) => invoiceDebt(i) > 0).length;
  const strip = $('#paymentSummaryStrip');
  if (strip) {
    strip.innerHTML = `
      <span class="summary-pill paid">Đã thu: <strong>${money(totalPaid)}</strong></span>
      <span class="summary-pill debt">Tổng công nợ: <strong>${money(totalDebt)}</strong></span>
      <span class="summary-pill">Hóa đơn còn nợ: <strong>${debtCount}</strong></span>`;
  }
  // Tìm hóa đơn/phiếu thu theo tên, mã HĐ, mã hội viên, gói tập
  // (gõ không dấu cũng khớp); dải tổng kết vẫn tính toàn bộ.
  const query = typeof dayTicketSearchText === 'function'
    ? dayTicketSearchText($('#paymentSearch')?.value || '') : '';
  const queryTokens = query.split(/[^a-z0-9+]+/).filter(Boolean);
  const matchesQuery = (text) => {
    if (!queryTokens.length) return true;
    const haystack = typeof dayTicketSearchText === 'function'
      ? dayTicketSearchText(text) : String(text).toLowerCase();
    const compact = haystack.replace(/[^a-z0-9]/g, '');
    return queryTokens.every((token) => haystack.includes(token)
      || compact.includes(token.replace(/[^a-z0-9]/g, '')));
  };
  const visibleInvoices = state.invoices.filter((i) => matchesQuery(
    `${i.member_name || ''} ${i.member_code || ''} ${i.plan_name || ''} ${invoiceCodeText(i.code, i.id)}`));
  table($('#invoicesTable'), ['Mã HĐ', 'Hội viên', 'Gói tập', 'Tổng', 'Giảm', 'Đã thu', 'Công nợ', 'Trạng thái', 'Thao tác'], visibleInvoices.map((i) => {
    const totalVnd = nonnegative(i.total_vnd);
    const discountVnd = Math.min(nonnegative(i.discount_vnd), totalVnd);
    const creditVnd = Math.min(nonnegative(i.credit_vnd), discountVnd);
    const cancelWipeVnd = Math.min(nonnegative(i.cancel_wipe_vnd), discountVnd - creditVnd);
    const promoDiscountVnd = discountVnd - creditVnd - cancelWipeVnd;
    const paidVnd = nonnegative(i.paid_vnd);
    const debtVnd = invoiceDebt(i);
    return `
    <tr>
      <td><strong>${esc(invoiceCodeText(i.code, i.id))}</strong></td>
      <td>${memberCellButton(i.member_name, i.member_code, i.member_avatar, '', i.member_id)}</td>
      <td>${esc(cleanLegacyText(i.plan_name))}${cleanLegacyText(i.promotion_name) ? `<br><small class="text-muted">${ICONS.tag} ${esc(cleanLegacyText(i.promotion_name))}</small>` : ''}</td>
      <td>${money(totalVnd)}</td>
      <td>${money(promoDiscountVnd)}${creditVnd > 0 ? `<br><small class="text-muted">Trừ gói cũ ${money(creditVnd)}</small>` : ''}${cancelWipeVnd > 0 ? `<br><small class="text-muted">Giảm nợ khi hủy ${money(cancelWipeVnd)}</small>` : ''}</td>
      <td><strong>${money(paidVnd)}</strong></td>
      <td><span class="${debtVnd > 0 ? 'text-danger' : 'text-muted'}">${money(debtVnd)}</span>${legacyDateText(i.due_date) && debtVnd > 0 ? `<br><small class="text-muted">Hạn thu ${esc(legacyDateText(i.due_date))}${(typeof invoiceOverdueText === 'function' ? invoiceOverdueText : () => '')(i) ? ` · ${esc((typeof invoiceOverdueText === 'function' ? invoiceOverdueText : () => '')(i))}` : ''}</small>` : ''}</td>
      <td>${badge(i.status)}${legacyBool(i.overdue) ? ' <span class="badge expired">Quá hạn</span>' : ''}</td>
      <td><div class="actions"><button class="secondary small-btn" onclick="openMemberDetail(${legacyId(i.member_id)})">Hồ sơ</button>${/* cancelled: ẩn nút In biên nhận */ isCancelled(i) ? '' : `<button class="secondary small-btn" onclick="printReceipt(${legacyId(i.id)})">In biên nhận</button>`}${debtVnd > 0 ? `<button class="primary small-btn" onclick="newPayment(${legacyId(i.id)})">Thu tiền</button>` : ''}</div></td>
    </tr>`;
  }));
  table($('#paymentsTable'), ['Hội viên', 'Số tiền thu', 'Phương thức', 'Thời gian thanh toán', 'Thao tác'], state.payments.filter((p) => matchesQuery(`${p.member_name || ''} ${p.member_code || ''} ${p.invoice_code || ''}`)).map((p) => {
    const method = paymentMethod(p.method);
    const methodLabel = method === 'cash' ? 'Tiền mặt' : method === 'transfer' ? 'Chuyển khoản' : esc(cleanLegacyText(p.method) || '—');
    return `
    <tr>
      <td>${memberCellButton(p.member_name, p.member_code, p.member_avatar, '', p.member_id)}</td>
      <td><strong>${money(nonnegative(p.amount_vnd))}</strong>${invoiceCodeText(p.invoice_code, p.invoice_id) ? `<br><small class="text-muted">${esc(invoiceCodeText(p.invoice_code, p.invoice_id))}</small>` : ''}</td>
      <td><span class="badge ${method === 'cash' ? 'active' : 'frozen'}">${methodLabel}</span></td>
      <td>${esc(fmtUtcToLocal(legacyDateTimeText(p.paid_at)))}</td>
      <td><button class="secondary small-btn" onclick="openMemberDetail(${legacyId(p.member_id)})">Hồ sơ</button></td>
    </tr>`;
  }));
}

function checkinPlanLeftText(checkin) {
  const memberId = legacyId(checkin?.member_id);
  if (!memberId) return '';
  const todayText = localDateText(new Date());
  const sub = (state.subscriptions || []).find((item) =>
    legacyId(item.member_id) === memberId
    && subscriptionStatus(item.status) === 'active'
    && legacyDateText(item.start_date) <= todayText
    && legacyDateText(item.end_date) >= todayText);
  if (!sub) return '';
  const total = nonnegativeInt(sub.sessions_total);
  if (total) {
    const left = Math.max(total - nonnegativeInt(sub.sessions_used), 0);
    return `${left} buổi còn lại · hết hạn ${legacyDateText(sub.end_date)}`;
  }
  return `hết hạn ${legacyDateText(sub.end_date)}`;
}
function renderCheckins() {
  const todayText = localDateText(new Date());
  const counts = {
    all: state.checkins.length,
    today: state.checkins.filter((c) => legacyDateTimeText(c.checkin_at).slice(0, 10) === todayText).length,
    inside: state.checkins.filter((c) => isInsideNow(c)).length,
    face: state.checkins.filter((c) => checkinSource(c) === 'face').length,
    manual: state.checkins.filter((c) => checkinSource(c) !== 'face').length,
  };
  document.querySelectorAll('#checkinFilters button').forEach((btn) => {
    const key = btn.dataset.filter;
    if (!btn.dataset.label) btn.dataset.label = btn.textContent.trim();
    btn.innerHTML = `${esc(btn.dataset.label)} <span class="filter-count">${counts[key] ?? 0}</span>`;
  });
  const checkins = (state.checkinSearchResults ?? state.checkins).filter((c) => {
    if (state.checkinFilter === 'today') return legacyDateTimeText(c.checkin_at).slice(0, 10) === todayText;
    if (state.checkinFilter === 'inside') return isInsideNow(c);
    if (state.checkinFilter === 'face') return checkinSource(c) === 'face';
    if (state.checkinFilter === 'manual') return checkinSource(c) !== 'face';
    return true;
  });
  table($('#checkinsTable'), ['Hội viên', 'Gói tập', 'Giờ vào', 'Giờ ra', 'Nguồn ghi nhận', 'Thao tác'], checkins.map((c) => `
    <tr>
      <td>${memberCellButton(c.member_name, c.member_code, c.member_avatar, 'Xem lịch đi tập', c.member_id)}</td>
      <td>${esc(cleanLegacyText(c.plan_name) || 'Tập thử')}${(typeof checkinPlanLeftText === 'function' ? checkinPlanLeftText : () => '')(c) ? `<br><small class="text-muted">${esc((typeof checkinPlanLeftText === 'function' ? checkinPlanLeftText : () => '')(c))}</small>` : ''}</td>
      <td>${esc(legacyDateTimeText(c.checkin_at))}</td>
      <td>${checkoutValue(c) ? `${esc(checkoutValue(c))}<br><small class="text-muted">${esc((typeof workoutDurationText === 'function' ? workoutDurationText : () => '')(c.checkin_at, checkoutValue(c)))}</small>` : isInsideNow(c) ? `<span class="badge active">Đang trong phòng</span><br><small class="text-muted">Đã ở ${esc((typeof workoutDurationText === 'function' ? workoutDurationText : () => '')(c.checkin_at, new Date().toISOString()))}</small>` : '<span class="badge partial">Chưa tới giờ</span>'}</td>
      <td><span class="badge ${checkinSource(c) === 'face' ? 'frozen' : 'partial'}">${checkinSource(c) === 'face' ? 'Quét mặt' : 'Thủ công'}</span></td>
      <td><div class="actions"><button class="secondary small-btn" onclick="openMemberDetail(${legacyId(c.member_id)})">Hồ sơ</button>${isInsideNow(c) ? `<button class="primary small-btn" onclick="checkout(${legacyId(c.id)})">Check-out</button>` : ''}</div></td>
    </tr>`));
}

function initials(name) {
  const parts = cleanLegacyText(name).split(/\s+/).filter(Boolean).slice(-2); return (parts.length ? parts.map((part) => Array.from(part)[0]).join('') : '?').toUpperCase();
}

function faceEventImage(event) {
  // Ảnh chỉ nhận đường nội bộ/URL sạch/data:image vừa phải: raw_payload cũ
  // chứa scheme lạ hoặc base64 khổng lồ không được vào toast/form.
  const cleanImage = (value) => {
    if (typeof value !== 'string' || !value || value.length > 200000) return '';
    if (/^\/faces\/[^\s/\\"'<>`][^\s/\\"'<>`]*$/.test(value) && !value.includes('..') && !/%(?:2e|2f|5c)/i.test(value)) return value;
    if (/^https?:\/\/[^\s"'<>\\`]+$/.test(value)) return value;
    if (/^data:image\/(?:png|jpe?g|webp|gif|bmp)(?:;[^;,]*)*;base64,[A-Za-z0-9+/=\s]+$/i.test(value)) return value;
    return '';
  };
  if (typeof event?.image_url === 'string' && event.image_url) return cleanImage(event.image_url);
  try {
    const raw = JSON.parse(event.raw_payload || '{}');
    const keys = ['attenimage', 'image', 'imageurl', 'photo', 'photourl', 'picture', 'snapshot', 'capture', 'avatar', 'avatarpath', 'faceimage'];
    const normKey = (key) => cleanLegacyText(key).toLowerCase().replace(/[^a-z0-9]/g, '');
    const find = (node) => {
      if (!node || typeof node !== 'object') return '';
      for (const [key, value] of Object.entries(node)) {
        if (keys.includes(normKey(key)) && typeof value === 'string' && value) return value;
      }
      for (const [key, value] of Object.entries(node)) {
        if (['data', 'person', 'user', 'employee', 'member', 'event', 'attendance', 'record', 'result', 'payload', 'item', 'log'].includes(normKey(key))) {
          const found = find(value);
          if (found) return found;
        }
      }
      return '';
    };
    return cleanImage(find(raw));
  } catch { return ''; }
}

function dismissScanToast() {
  const el = $('#scanToast');
  clearTimeout(state.scanToastTimer);
  if (el) el.classList.add('hidden');
  state.scanToastShowing = false;
  const next = state.scanToastQueue.shift();
  if (next) showScanToast(next, 5500);
}

function workoutDurationText(inAt, outAt) {
  if (!inAt || !outAt) return '—';
  // Ngày không tồn tại Date tự lăn sang ngày khác, hiện thời lượng
  // giả: đối chiếu thành phần như isInsideNow.
  const parseStrict = (value) => {
    const text = legacyDateTimeText(value).replace(' ', 'T');
    const parts = text.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/);
    if (!parts) return NaN;
    const [y, mo, da, hh, mi, ss] = parts.slice(1, 7).map((v) => Number(v || 0));
    const wall = new Date(y, mo - 1, da, hh, mi, ss);
    if (wall.getFullYear() !== y || wall.getMonth() + 1 !== mo || wall.getDate() !== da || wall.getHours() !== hh || wall.getMinutes() !== mi || wall.getSeconds() !== ss) return NaN;
    return new Date(text).getTime();
  };
  const t1 = parseStrict(inAt);
  const t2 = parseStrict(outAt);
  if (!Number.isFinite(t1) || !Number.isFinite(t2) || t2 < t1) return '—';
  const mins = Math.round((t2 - t1) / 60000);
  if (mins < 1) return 'Dưới 1 phút';
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return h > 0 ? (m > 0 ? `${h} giờ ${m} phút` : `${h} giờ`) : `${m} phút`;
}

function showScanToast(event, durationMs = 7000) {
  const el = $('#scanToast');
  if (!el) return;
  // Toast quét tay/gọi trực tiếp lúc đang hiện toast khác thì xếp hàng,
  // không ghi đè mất thông báo người trước.
  if (state.scanToastShowing) {
    state.scanToastQueue.push(event);
    trimScanToastQueue(state.scanToastQueue);
    return;
  }
  const result = faceResult(event);
  const member = state.members.find((m) => (legacyId(event.member_id) && legacyId(m.id) === legacyId(event.member_id)) || (faceCodeKey(event.member_code) && faceCodeKey(m.code) === faceCodeKey(event.member_code)))
    || (typeof findMemberByFaceCode === 'function'
      ? findMemberByFaceCode(event.external_member_id || event.member_code)
      : null);
  const isCheckout = result === 'checkout';
  const isEnrolled = result === 'enrolled';
  const accepted = result !== 'rejected';
  const tone = isCheckout ? 'checkout' : (accepted ? 'accepted' : 'rejected');
  const titleText = isEnrolled
    ? 'Đã gắn mã mặt thành công'
    : isCheckout
    ? 'Xác thực Check-out thành công'
    : result === 'duplicate'
      ? 'Xác thực thành công · Vừa điểm danh'
      : accepted
        ? 'Xác thực Check-in thành công'
        : (member ? 'Từ chối Check-in' : 'Chưa nhận diện được hội viên');
  const resultDetail = isEnrolled
    ? 'Mã máy quét đã gắn với hội viên'
    : isCheckout
    ? 'Hợp lệ · Đã ghi nhận ra về'
    : result === 'duplicate'
      ? 'Hợp lệ · Đã ghi nhận vào phòng trước đó'
      : accepted
        ? 'Hợp lệ · Mời vào phòng tập'
        : (cleanLegacyText(event.reason) || (member ? 'Gói tập hết hạn hoặc tạm khóa' : 'Khuôn mặt chưa đăng ký trong hệ thống'));
  const statusSvg = isCheckout
    ? '<svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>'
    : accepted
      ? '<svg viewBox="0 0 24 24" width="30" height="30" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>'
      : '<svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';

  const sub = member?.active_subscription;
  const scanImage = faceEventImage(event);
  const profileImage = safeAvatarPath(member?.avatar_path) || safeAvatarPath(event.member_avatar);
  const hasTwoPhotos = Boolean(scanImage && profileImage && scanImage !== profileImage);
  const singlePhoto = scanImage || profileImage;
  const displayName = cleanLegacyText(member?.full_name) || cleanLegacyText(event.member_name) || 'Khách lạ chưa đăng ký';
  const displayCode = cleanLegacyText(member?.code) || cleanLegacyText(event.member_code) || cleanLegacyText(event.external_member_id) || '—';
  const rawTime = legacyDateTimeText(event.occurred_at);
  const timeStr = rawTime.slice(11, 19) || new Date().toLocaleTimeString('vi-VN');
  const datePart = rawTime.slice(0, 10) || localDateText(new Date());
  const dateVN = datePart.includes('-') ? datePart.split('-').reverse().join('/') : datePart;
  const sourceLabel = checkinSource(event) === 'manual' ? 'Điểm danh tại quầy' : 'Quét khuôn mặt';
  const debt = legacyNumber(member?.debt_vnd || 0);
  const isTrainer = canonicalRole(state.user?.role) === 'trainer';
  const queuedCount = state.scanToastQueue.length;

  const matchedCheckin = isCheckout
    ? ((event.checkin_at && checkoutValue(event))
      ? event
      : (state.checkins || []).find((c) => (legacyId(c.member_id) === legacyId(member?.id) || faceCodeKey(c.member_code) === faceCodeKey(displayCode)) && Boolean(checkoutValue(c))))
    : (state.checkins || []).find((c) => (legacyId(c.member_id) === legacyId(member?.id) || faceCodeKey(c.member_code) === faceCodeKey(displayCode)) && isInsideNow(c));
  const inTimeStr = matchedCheckin?.checkin_at ? legacyDateTimeText(matchedCheckin.checkin_at).slice(11, 19) : timeStr;
  const outTimeStr = matchedCheckin?.checkout_at ? checkoutValue(matchedCheckin).slice(11, 19) : timeStr;
  const durationLabel = isCheckout && matchedCheckin ? (typeof workoutDurationText === 'function' ? workoutDurationText : () => '')(matchedCheckin.checkin_at, matchedCheckin.checkout_at || event.occurred_at) : '';

  const photoBlockHtml = hasTwoPhotos
    ? `<div class="scan-photo-compare">
        <div class="scan-photo-item">
          <div class="scan-portrait ${tone}"><img src="${esc(scanImage)}" alt="" /></div>
          <small>Ảnh vừa quét</small>
        </div>
        <div class="scan-photo-item">
          <div class="scan-portrait"><img src="${esc(profileImage)}" alt="" /></div>
          <small>Ảnh hồ sơ</small>
        </div>
      </div>`
    : `<div class="scan-photo-single">
        <div class="scan-portrait large ${tone}">
          ${singlePhoto ? `<img src="${esc(singlePhoto)}" alt="" />` : `<span>${esc(initials(displayName))}</span>`}
        </div>
      </div>`;

  const openSession = !isCheckout && member ? (state.checkins || []).find((c) => legacyId(c.member_id) === legacyId(member.id) && isInsideNow(c)) : null;
  const actionsHtml = member
    ? `<button type="button" class="secondary" onclick="dismissScanToast(); openMemberDetail(${legacyId(member.id)})">Xem hồ sơ</button>${result === 'duplicate' && openSession ? `<button type="button" class="secondary" onclick="dismissScanToast(); checkout(${legacyId(openSession.id)})">Check-out ngay</button>` : ''}${!accepted ? `<button type="button" class="primary" onclick="dismissScanToast(); newSubscription(${legacyId(member.id)})">Gia hạn gói</button>` : ''}${!isTrainer && debt > 0 ? `<button type="button" class="primary" onclick="dismissScanToast(); quickPayMember(${legacyId(member.id)})">Thu nợ</button>` : ''}`
    : `<button type="button" class="primary" onclick="dismissScanToast(); newMemberFromFace(${legacyId(event.id)})">Đăng ký HV mới</button><button type="button" class="secondary" onclick="dismissScanToast(); showPage('checkins')">Gắn HV cũ</button>`;

  el.className = `scan-toast ${tone}`;
  el.innerHTML = `
    <div class="scan-receipt-card" onclick="event.stopPropagation()">
      <div class="scan-receipt-hero ${tone}">
        <div class="scan-hero-top">
          <span>${queuedCount > 0 ? `<span class="badge frozen">+${queuedCount} lượt tiếp</span>` : ''}</span>
          <button type="button" class="icon scan-close-x" onclick="dismissScanToast()" aria-label="Đóng">
            <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
          </button>
        </div>
        <div class="scan-check-circle ${tone}">${statusSvg}</div>
        <h3 class="scan-hero-title">${esc(titleText)}</h3>
        <div class="scan-hero-time">${esc(timeStr)} · ${esc(dateVN)} · ${esc(sourceLabel)}</div>
      </div>

      <div class="scan-receipt-member">
        ${photoBlockHtml}
        <div class="scan-member-name">${esc(displayName)}</div>
        <div class="scan-member-sub">
          ${member ? `<span>Mã HV: <strong>${esc(cleanLegacyText(member.code))}</strong></span><span>·</span><span>SĐT: <strong>${esc(cleanLegacyText(member.phone))}</strong></span>${isCheckout ? '<span class="badge frozen">Đã ra về</span>' : badge(memberStatusValue(member))}` : `<span>Mã máy quét: <strong>${esc(displayCode)}</strong></span><span class="badge expired">Chưa đăng ký</span>`}
        </div>
      </div>

      <div class="scan-receipt-divider"></div>

      <div class="scan-receipt-rows">
        <div class="scan-receipt-row">
          <span>Kết quả xác thực</span>
          <strong class="${isCheckout ? 'val-out' : (accepted ? 'val-ok' : 'val-err')}">${esc(resultDetail)}</strong>
        </div>
        ${isCheckout ? `
        <div class="scan-receipt-row">
          <span>Giờ vào — Giờ ra</span>
          <strong>${esc(inTimeStr)} → ${esc(outTimeStr)}</strong>
        </div>
        <div class="scan-receipt-row">
          <span>Thời gian buổi tập</span>
          <strong>${esc(durationLabel || '—')}</strong>
        </div>` : (accepted && member ? `
        <div class="scan-receipt-row">
          <span>Giờ vào phòng</span>
          <strong>${esc(inTimeStr)}</strong>
        </div>` : '')}
        <div class="scan-receipt-row">
          <span>Gói tập</span>
          <strong>${sub ? `Gói ${esc(cleanLegacyText(sub.plan_name) || 'Không rõ gói')}` : (memberStatusValue(member) === 'trial' ? 'Tập thử' : 'Chưa có gói hợp lệ')}</strong>
        </div>
        <div class="scan-receipt-row">
          <span>Thời hạn còn lại</span>
          <strong>${sub ? `${esc(memberRemaining(member))} (đến ${esc(legacyDateText(sub.end_date))})` : (memberStatusValue(member) === 'trial' ? `Đến ${esc(legacyDateText(member.trial_until))}` : '—')}</strong>
        </div>
        ${member ? `
        <div class="scan-receipt-row">
          <span>Tổng số ngày đã tập</span>
          <strong>${nonnegativeInt(member.workout_days_total)} ngày</strong>
        </div>` : ''}
        ${!isTrainer && member ? `
        <div class="scan-receipt-row ${debt > 0 ? 'row-debt' : ''}">
          <span>Công nợ hóa đơn</span>
          <strong class="${debt > 0 ? 'val-err' : ''}">${debt > 0 ? `Còn nợ ${money(debt)}` : 'Đã thanh toán đủ (0đ)'}</strong>
        </div>` : ''}
      </div>

      <div class="scan-receipt-foot">
        ${actionsHtml}
        <button type="button" class="${accepted && !(debt > 0 && !isTrainer) ? 'primary' : 'secondary'}" onclick="dismissScanToast()">${queuedCount > 0 ? `Tiếp theo (${queuedCount})` : 'Đóng'}</button>
      </div>
      <div class="scan-progress-track"><div class="scan-progress-bar ${tone}" style="animation-duration:${durationMs}ms"></div></div>
    </div>`;

  el.onclick = () => dismissScanToast();
  const cardEl = el.querySelector('.scan-receipt-card');
  const barEl = el.querySelector('.scan-progress-bar');
  const startTimer = (ms) => {
    clearTimeout(state.scanToastTimer);
    state.scanToastTimer = setTimeout(() => {
      el.classList.add('hidden');
      state.scanToastShowing = false;
      const next = state.scanToastQueue.shift();
      if (next) showScanToast(next, 5500);
    }, ms);
  };
  if (cardEl) {
    cardEl.onmouseenter = () => {
      clearTimeout(state.scanToastTimer);
      if (barEl) barEl.style.animationPlayState = 'paused';
    };
    cardEl.onmouseleave = () => {
      if (barEl) barEl.style.animationPlayState = 'running';
      startTimer(3500);
    };
  }
  state.scanToastShowing = true;
  startTimer(durationMs);
}

function trimScanToastQueue(queue) {
  // Cap 5 toast chờ, nhưng không nuốt thông báo rejected (hết hạn/bảo lưu/
  // tạm khóa — lễ tân cần thấy): cắt lượt thường cũ nhất trước, chỉ cắt
  // rejected khi hàng đợi toàn rejected.
  while (queue.length > 5) {
    const idx = queue.findIndex((event) => faceResult(event) !== 'rejected');
    queue.splice(idx >= 0 ? idx : 0, 1);
  }
}

let pollFaceInFlight = false;
async function pollFaceEvents() {
  if (!state.token || pollFaceInFlight) return;
  pollFaceInFlight = true;
  try { await pollFaceEventsOnce(); } finally { pollFaceInFlight = false; }
}
async function pollFaceEventsOnce() {
  if (!state.token) return;
  const token = state.token;
  const endpoint = state.lastFaceEventId !== null ? `/api/face-events?since_id=${state.lastFaceEventId}` : '/api/face-events';
  const rawEvents = await api(endpoint);
  if (state.token !== token) return; // đăng xuất/đăng nhập lại lúc đang poll: không hiện toast, không nhảy mốc phiên cũ
  const events = Array.isArray(rawEvents) ? rawEvents.filter((item) => item && typeof item === 'object' && !Array.isArray(item)) : [];
  if (!events.length) return;
  if (state.lastFaceEventId === null) {
    state.lastFaceEventId = Math.max(0, ...events.map((e) => legacyId(e.id)));
    return;
  }
  const seenFreshIds = new Set();
  const fresh = events.filter((e) => legacyId(e.id) > state.lastFaceEventId)
    .sort((a, b) => legacyId(a.id) - legacyId(b.id))
    .filter((e) => { const id = legacyId(e.id); if (seenFreshIds.has(id)) return false; seenFreshIds.add(id); return true; });
  if (!fresh.length) return;
  const latest = fresh[fresh.length - 1];
  state.lastFaceEventId = legacyId(latest.id);
  // Chỉ tự gắn khi mọi mặt lạ trong đợt cùng một mã: hai người lạ quét
  // cùng đợt poll (2,5 giây) mà lấy lượt đầu tiên thì gắn nhầm mã của
  // người đứng trước cho hội viên đang chờ đăng ký mặt — để lễ tân
  // chọn tay trên thẻ mặt lạ. Quét đúp cùng một mã vẫn tự gắn như cũ.
  // Mã lạ chỉ toàn dấu ("___", không chữ/số) không phải mã mặt thật:
  // tự gắn là gắn mã rác cho hội viên đang chờ (danh sách chờ gắn
  // dedupeUnknownFaces đã loại mã này). Cần ít nhất một chữ/số.
  // Mã placeholder (unknown/n-a/0000) không phải mặt lạ thật như
  // dedupeUnknownFaces/latestUnknownFace đã loại: đi cùng mặt lạ
  // thật thì thành 2 mã không tự gắn được, một mình thì tự gắn
  // placeholder bị server từ chối (vòng 220). Chỉ lượt rejected
  // mới là mặt lạ chờ gắn.
  const pendingUnknowns = fresh.filter((e) => faceResult(e) === 'rejected' && (!legacyId(e.member_id) || !faceMemberExists(e)) && cleanLegacyText(e.external_member_id) && /[\p{L}\p{N}]/u.test(faceCodeKey(e.external_member_id)) && !(typeof isPlaceholderFaceCode === 'function' && isPlaceholderFaceCode(e.external_member_id)) && !(typeof isKnownFaceCode === 'function' && isKnownFaceCode(e.external_member_id)));
  const pendingUnknownCodes = [...new Set(pendingUnknowns.map((e) => faceCodeKey(e.external_member_id)).filter(Boolean))];
  const pendingUnknown = pendingUnknownCodes.length === 1 ? pendingUnknowns[0] : null;
  // Hội viên đang chờ đã quét nhận diện thành công trong cùng đợt poll thì
  // mặt lạ đi kèm là của người khác: gắn mã lạ sẽ ghi đè mã mặt đúng.
  const pendingRecognized = state.pendingFaceMemberId
    && fresh.some((e) => legacyId(e.member_id) === legacyId(state.pendingFaceMemberId) && faceResult(e) !== 'rejected');
  let attachedUnknownIds = new Set();
  // Chụp hội viên đang chờ lúc bắt đầu gắn: lễ tân đóng modal A mở
  // đăng ký mặt cho B trong lúc gắn A đang chờ mạng thì kết quả của
  // A về sau không được xóa pending/đóng modal của B.
  const pendingMemberId = state.pendingFaceMemberId;
  const pendingModalSeq = state.pendingFaceModalSeq;
  const pendingUnchanged = () => (
    legacyId(state.pendingFaceMemberId) === legacyId(pendingMemberId)
    && state.pendingFaceModalSeq === pendingModalSeq);
  if (pendingMemberId && pendingUnknown && !pendingRecognized) {
    try {
      await api(`/api/members/${pendingMemberId}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: faceCodeText(pendingUnknown.external_member_id) }) });
      if (state.token !== token) return; // đổi phiên lúc gắn mặt: không toast/đóng modal phiên mới
      // Đang chờ gắn cho B thì toast thành công của A đè modal B gây
      // hiểu nhầm B đã gắn xong (như nhánh lỗi đã guard).
      if (pendingUnchanged() || !state.pendingFaceMemberId) toast('Đã nhận mặt và tự gắn mã máy quét cho hội viên');
      // Mọi lượt lạ cùng mã trong đợt đều là người vừa gắn: chỉ lọc
      // lượt đầu thì lượt quét đúp thứ hai vẫn toast "chưa nhận diện"
      // kèm nút Đăng ký HV mới cho chính người vừa gắn xong.
      attachedUnknownIds = new Set(pendingUnknowns.map((e) => legacyId(e.id)));
      if (pendingUnchanged()) {
        const shouldCloseEnroll = pendingModalSeq === state.modalSeq;
        state.pendingFaceMemberId = null;
        state.pendingFaceModalSeq = null;
        if (shouldCloseEnroll) closeModal();
      }
    } catch (error) {
      // Gắn thất bại (mã đã của người khác...) thì báo rõ và giữ trạng
      // thái chờ, không báo thành công giả rồi đóng modal. Lỗi của A
      // không toast đè modal đăng ký mặt của B vừa mở.
      if (state.token === token && pendingUnchanged()) toast(`Chưa gắn được mã mặt: ${error.message}`, true);
    }
  }
  // loadAll lỗi mạng không được nuốt toast: lastFaceEventId đã nhảy qua
  // các lượt này rồi, không hiện bây giờ là mất thông báo vĩnh viễn.
  try { await loadAll(true); } catch { /* vẫn hiện toast bằng dữ liệu cũ */ }
  if (state.token !== token) return;
  // Đang chờ quét mặt hội viên mới bằng máy LAN: lượt lạ vừa quét là
  // của người đó, mở thẳng form thêm hội viên gắn sẵn mã/ảnh, không
  // hiện toast mặt lạ nữa.
  // Quét thử nhận diện: máy nhận đúng mã vừa đăng ký mới cho lưu;
  // mã khác là chưa nhận đúng người, giữ chờ quét thử lại, không
  // tạo trùng và không gắn nhầm mã người khác.
  const enrollSession = state.enrollSession;
  if (enrollSession && enrollSession.stage === 'test'
      && state.pendingNewMemberFaceSeq != null
      && state.pendingNewMemberFaceSeq === state.modalSeq
      && pendingUnknown) {
    const testCode = faceCodeKey(pendingUnknown.external_member_id);
    const expected = [enrollSession.code, enrollSession.eventCode]
      .map((value) => faceCodeKey(value)).filter(Boolean);
    if (expected.includes(testCode)) {
      state.pendingNewMemberFaceSeq = null;
      const prefill = { full_name: enrollSession.name,
        phone: enrollSession.phone, birth_date: enrollSession.birthDate };
      const eventId = enrollSession.eventId;
      state.enrollSession = null;
      clearTimeout(state.enrollTimeoutTimer);
      toast('Máy đã nhận đúng người, điền gói và thanh toán để lưu');
      newMemberFromFace(eventId, prefill);
    } else if (typeof showScannerNotice === 'function') {
      showScannerNotice('Máy chưa nhận đúng người vừa đăng ký — bảo khách nhìn thẳng vào máy quét thử lại.');
    }
    return;
  }
  if (state.pendingNewMemberFaceSeq != null
      && state.pendingNewMemberFaceSeq === state.modalSeq
      && pendingUnknown && !attachedUnknownIds.has(legacyId(pendingUnknown.id))) {
    state.pendingNewMemberFaceSeq = null;
    // Hiện kết quả máy gửi về ngay trong modal (ảnh/mã) với nút
    // Dùng ảnh này/Quét lại; harness cũ không có hàm này thì mở thẳng.
    if (typeof showScannerResult === 'function'
        && document.querySelector('.scanner-enroll')) {
      showScannerResult(pendingUnknown);
    } else {
      const changedPerson = Boolean(state.faceDiscarded);
      state.faceDiscarded = false;
      newMemberFromFace(pendingUnknown.id);
      if (changedPerson) toast('Đã nhận mặt khách mới, ảnh đã đổi sang người vừa quét');
    }
    return;
  }
  if (state.pendingNewMemberFaceSeq != null
      && state.pendingNewMemberFaceSeq === state.modalSeq
      && typeof showScannerNotice === 'function') {
    // Lượt máy trả về không dùng cho khách mới: báo lý do ngay
    // trong modal và giữ chờ quét, không im lặng.
    const recognized = fresh.find((e) => legacyId(e.member_id)
      && faceResult(e) !== 'rejected');
    if (pendingUnknownCodes.length > 1) {
      showScannerNotice('Máy nhận nhiều mặt cùng lúc — chỉ một khách đưa mặt vào máy quét.');
    } else if (recognized) {
      const name = cleanLegacyText(recognized.member_name);
      showScannerNotice(`Máy vừa nhận diện hội viên cũ${name ? ` (${name})` : ''} — khách mới đưa mặt vào máy để đăng ký.`);
    } else if (fresh.some((e) => faceResult(e) === 'rejected')) {
      showScannerNotice('Máy chưa đọc được mặt — đưa mặt gần hơn, nhìn thẳng và giữ yên vài giây.');
    }
  }
  // Lượt lạ vừa gắn thành công không hiện toast "chưa nhận diện" nữa.
  fresh.filter((event) => !attachedUnknownIds.has(legacyId(event.id)))
    .forEach((event) => state.scanToastQueue.push(event));
  trimScanToastQueue(state.scanToastQueue);
  if (!state.scanToastShowing) {
    const first = state.scanToastQueue.shift();
    if (first) showScanToast(first);
  }
  if (pendingMemberId && pendingUnchanged() && fresh.some((e) => legacyId(e.member_id) === legacyId(pendingMemberId) && faceResult(e) !== 'rejected')) {
    toast('Đã nhận mặt hội viên, từ giờ quét là app tự điểm danh');
    const shouldCloseEnroll = pendingModalSeq === state.modalSeq;
    state.pendingFaceMemberId = null;
    state.pendingFaceModalSeq = null;
    if (shouldCloseEnroll) closeModal();
  }
}

function findMemberByFaceCode(codeValue) {
  // Mã đã thuộc hội viên thật (mã HV/mã mặt/SĐT +84/0084/thiếu 0,
  // toàn giác/hoa thường) không phải mặt lạ: lượt rejected mồ côi
  // mang mã đó mà hiện chờ gắn thì lễ tân gắn/xóa nhầm, Thêm hội
  // viên lấy mã của người cũ gắn cho người mới.
  const key = faceCodeKey(codeValue);
  if (!key) return null;
  const phoneKey = (value) => {
    const text = cleanLegacyText(value);
    if (!/^\+?[\d\s.-]+$/.test(text)) return '';
    let digits = text.replace(/\D/g, '');
    if (digits.startsWith('0084')) digits = digits.slice(2);
    if (digits.startsWith('84') && digits.length >= 11) {
      digits = `0${digits.slice(2)}`;
      if (digits.startsWith('00') && [11, 12].includes(digits.length)) digits = digits.slice(1);
    } else if (digits.startsWith('00') && [11, 12].includes(digits.length)
        && '2356789'.includes(digits[2])) {
      digits = digits.slice(1);
    } else if (digits.length === 9 && '35789'.includes(digits[0])) {
      digits = `0${digits}`;
    }
    return digits;
  };
  const codePhone = phoneKey(codeValue);
  return (state.members || []).find((member) => {
    const identifiers = [member?.code, member?.face_external_id, member?.face_code]
      .map((value) => faceCodeKey(value))
      .filter(Boolean);
    if (identifiers.includes(key)) return true;
    const memberPhone = phoneKey(member?.phone);
    return Boolean(codePhone && memberPhone && codePhone === memberPhone);
  }) || null;
}
function isKnownFaceCode(codeValue) {
  return Boolean(findMemberByFaceCode(codeValue));
}

function dedupeUnknownFaces(events) {
  // Cùng một mặt lạ quét nhiều lần (mã khác hoa thường) chỉ hiện một
  // dòng mới nhất trong danh sách chờ gắn, không lặp nhiều dòng giống hệt.
  // Mã chỉ zero-width/bidi hiện dòng trống; member_id mồ côi đời cũ
  // (member_exists=false) vẫn là mặt lạ chờ gắn.
  const seen = new Set();
  return asObjectList(events).filter((event) => {
    if (faceResult(event) !== 'rejected') return false;
    if (legacyId(event.member_id) && faceMemberExists(event)) return false;
    if (typeof isKnownFaceCode === 'function'
        && isKnownFaceCode(event.external_member_id)) return false;
    const key = faceCodeKey(event.external_member_id);
    if (!/[\p{L}\p{N}]/u.test(key) || seen.has(key)
      || (typeof isPlaceholderFaceCode === 'function'
        && isPlaceholderFaceCode(event.external_member_id))) return false;
    seen.add(key);
    return true;
  });
}

function lanStatusText(info) {
  if (!info) return 'Đang tìm máy quét…';
  if (info.status === 'searching') return 'Đang tìm máy quét…';
  if (info.status === 'found' && info.device_ip) return `Đã kết nối máy quét (${info.device_ip})`;
  return 'Chưa thấy máy quét';
}
function renderLanDevice() {
  if (typeof updateLanEnrollModal === 'function') updateLanEnrollModal();
  const el = $('#lanDeviceStatus');
  if (!el) return;
  el.textContent = lanStatusText(state.lanDevice);
  const url = $('#lanReceiveUrl');
  if (url) url.textContent = state.lanDevice?.receive_url ? `Địa chỉ nhận sự kiện: ${state.lanDevice.receive_url}` : '';
  const raw = $('#lanRawEvents');
  if (raw) {
    const events = Array.isArray(state.lanDevice?.raw_events) ? state.lanDevice.raw_events : [];
    raw.textContent = events.length ? `Payload gần nhất: ${JSON.stringify(events[0]).slice(0, 500)}` : '';
  }
}
function renderKiosk() {
  const info = $('#deviceInfo');
  if (info) {
    const url = state.deviceInfo?.webhook_urls?.[0] || '';
    info.textContent = url ? `Webhook LAN nhận sự kiện máy quét: ${url}` : '';
  }
  const form = $('#dahahiForm');
  const settings = state.dahahiSettings;
  if (form && settings && !form.dataset.dirty) {
    form.elements.domain.value = cleanLegacyText(settings.domain);
    form.elements.api_url.value = cleanLegacyText(settings.api_url);
    form.elements.app_key.value = cleanLegacyText(settings.app_key);
    form.elements.secret_key.value = '';
    form.elements.secret_key.placeholder = legacyBool(settings.secret_set) ? 'Đã lưu Secret Key, để trống nếu không đổi' : 'Nhập API Secret Key';
    form.elements.device_code.value = cleanLegacyText(settings.device_code);
    form.elements.poll_minutes.value = nonnegativeInt(settings.poll_minutes) || 10;
    form.elements.enabled.checked = legacyBool(settings.enabled);
    form.dataset.version = settings.version == null || settings.version === '' ? '' : nonnegativeInt(settings.version);
  }
  if (settings && $('#dahahiStatus')) $('#dahahiStatus').textContent = cleanLegacyText(settings.last_status) || (settings.last_sync_at ? `Đồng bộ gần nhất: ${legacyDateTimeText(settings.last_sync_at)}` : 'Chưa đồng bộ DAHAHI.');
  if (typeof renderLanDevice === 'function') renderLanDevice();
  const unknownEl = $('#unknownFaces');
  const unknownCard = $('#unknownFaceCard');
  if (unknownEl) {
    const unknown = dedupeUnknownFaces(state.faceEvents);
    if (unknownCard) unknownCard.classList.toggle('has-items', unknown.length > 0);
    const prevUnknown = {}; unknownEl.querySelectorAll?.('select').forEach((sel) => { prevUnknown[sel.id] = sel.value; });
    unknownEl.innerHTML = unknown.length ? unknown.map((event) => `
      <div class="list-item unknown-face-item">
        <div><strong>Mã mặt: ${esc(cleanLegacyText(event.external_member_id))}</strong><br><small class="text-muted">${esc(legacyDateTimeText(event.occurred_at))}</small></div>
        <select id="unknownMember-${legacyId(event.id)}">${state.members.length ? memberOptions() : '<option value="">Chưa có hội viên</option>'}</select>
        <div class="actions">
          <button class="primary small-btn" onclick="newMemberFromFace(${legacyId(event.id)})">Thêm hội viên</button>
          <button class="secondary small-btn" onclick="assignFaceCode(${legacyId(event.id)})">Gắn hội viên</button>
          <button class="danger small-btn" onclick="deleteFaceEvent(${legacyId(event.id)})">Xóa</button>
        </div>
      </div>`).join('') : '<p class="empty-state">Không có khuôn mặt lạ nào đang chờ gắn hội viên.</p>';
    Object.entries(prevUnknown).forEach(([id, value]) => { const sel = document.getElementById(id); if (sel && value) sel.value = value; });
  }
}

async function reloadAfterAction(successMessage = '') {
  const token = state.token;
  if (!token) return false; // đăng xuất giữa thao tác: không toast phiên cũ
  // Thao tác đã thành công trên server mà tải lại lỗi mạng thì báo rõ
  // phần tải lại, không báo như thao tác thất bại khiến lễ tân làm lại.
  try {
    // Lượt tải bị lượt mới hơn chen ngang (trả false, gồm cả lỗi bị
    // nuốt vì lượt quét chen vào) thì tải lại một lần: báo thành công
    // ngay là bảng hóa đơn/công nợ vẫn bản cũ sau thao tác.
    let applied = await loadAll();
    if (applied === false && state.token === token) applied = await loadAll();
    if (state.token !== token) return false;
    if (successMessage) toast(successMessage);
    return true;
  } catch {
    if (state.token !== token) return false;
    toast(`${successMessage || 'Đã xong'} nhưng tải lại dữ liệu lỗi — bấm Làm mới để xem bản mới nhất`, true);
    return false;
  }
}

async function deleteFaceEvent(eventId) {
  // Lượt quét đã cũ không còn trong danh sách: hỏi xác nhận rồi gọi
  // API xóa id không còn tồn tại chỉ báo lỗi khó hiểu (vòng 145).
  if (!state.faceEvents.some((e) => legacyId(e.id) === legacyId(eventId) && legacyId(eventId) > 0)) { toast('Lượt quét không còn trong danh sách, bấm Làm mới rồi thử lại', true); return; }
  if (!confirm('Xóa lượt quét test này?')) return;
  await runActionOnce(`delete-face-event-${legacyId(eventId)}`, async () => {
    try { await api(`/api/face-events/${legacyId(eventId)}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa lượt quét'); }
    catch (error) { if (state.token) toast(error.message, true); }
  });
}

async function assignFaceCode(eventId) {
  const actionKey = `assign-face-${legacyId(eventId)}`;
  if (inFlightActions.has(actionKey)) return;
  inFlightActions.add(actionKey);
  try {
  const externalId = faceCodeText(state.faceEvents.find((e) => legacyId(e.id) === legacyId(eventId))?.external_member_id);
  if (!externalId) { toast('Lượt quét không còn trong danh sách, bấm Làm mới rồi thử lại', true); return; }
  const memberId = legacyId($(`#unknownMember-${legacyId(eventId)}`)?.value);
  if (!memberId) { toast('Chọn hội viên để gắn mã mặt', true); return; }
  const token = state.token;
  try {
    await api(`/api/members/${memberId}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: externalId }) });
    // Đổi phiên giữa hai bước: lượt quét lại điểm danh không chạy
    // dưới token người mới, nhật ký ghi nhầm người.
    if (state.token !== token) return;
    // Chỉ quét lại để điểm danh khi hội viên đang có gói/tập thử: hết
    // gói/bảo lưu/khóa mà quét lại chỉ sinh toast rejected sau khi gắn.
    const member = state.members.find((m) => legacyId(m.id) === memberId && memberId > 0);
    // Đang trong phòng (check-in tay trước đó) mà quét lại sau 30 giây
    // sẽ toggle thành check-out: chỉ quét lại khi chưa vào.
    const inside = (state.checkins || []).some(
      (c) => legacyId(c.member_id) === memberId && isInsideNow(c));
    if (member && !inside && ['active', 'trial'].includes(memberStatusValue(member))) {
      await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: externalId }) });
    }
    await reloadAfterAction('Đã gắn mặt, từ giờ quét là app tự nhận');
  } catch (error) { if (state.token === token) toast(error.message, true); }
  } finally { inFlightActions.delete(actionKey); }
}

function productIsActive(p) {
  // is_active đời cũ 'false'/'ｆａｌｓｅ' truthy, 'yes'/'ｙｅｓ'/2
  // không phải 1: so nguyên văn thì sản phẩm ngưng bán vẫn nút Bán,
  // đang bán thật lại mất badge/nút.
  return legacyBool(p ? p.is_active : undefined, true);
}
function saleMethodLabel(method) {
  const cleaned = paymentMethod(method);
  if (cleaned === 'cash') return 'Tiền mặt';
  if (cleaned === 'transfer') return 'CK';
  return esc(cleanLegacyText(method) || '—');
}
function renderPos() {
  table($('#productsTable'), ['Sản phẩm', 'Đơn giá', 'Tồn kho', 'Thao tác'], state.products.map((p) => `
    <tr>
      <td><strong>${esc(cleanLegacyText(p.name) || 'Sản phẩm không tên')}</strong></td>
      <td><strong>${money(p.price_vnd)}</strong></td>
      <td><strong>${nonnegativeInt(p.stock)}</strong>${!productIsActive(p) ? ' <span class="badge locked">Ngưng bán</span>' : nonnegativeInt(p.stock) <= 5 ? ' <span class="badge expired">Sắp hết</span>' : ''}${nonnegativeInt(p.stock) > 0 ? `<br><small class="text-muted">Tồn kho trị giá ${money(nonnegativeInt(p.price_vnd) * nonnegativeInt(p.stock))}</small>` : ''}</td>
      <td><div class="actions">${productIsActive(p) && nonnegativeInt(p.stock) > 0 ? `<button class="primary small-btn" onclick="newSale(${legacyId(p.id)})">Bán</button>` : `<button class="primary small-btn" disabled>Bán</button>`}<button class="secondary small-btn" onclick="editProduct(${legacyId(p.id)})">Sửa</button><button class="danger small-btn" onclick="deleteProduct(${legacyId(p.id)})">Xóa</button></div></td>
    </tr>`));
  const isAdmin = (typeof canonicalRole === 'function' ? canonicalRole(state.user?.role) : state.user?.role) === 'admin';
  table($('#salesTable'), ['Thời gian', 'Sản phẩm', 'Khách mua', 'Thành tiền', 'Hình thức', 'Thao tác'], state.sales.map((s) => `
    <tr>
      <td><small class="text-muted">${esc(fmtUtcToLocal(legacyDateTimeText(s.created_at)).slice(0, 16))}</small></td>
      <td><strong>${esc(cleanLegacyText(s.product_name) || 'Sản phẩm đã xóa')}</strong> <span class="text-muted">×${nonnegativeInt(s.quantity) || 1}</span></td>
      <td>${cleanLegacyText(s.member_name) ? (legacyBool(s.member_deleted) ? memberCell(s.member_name, s.member_code, s.member_avatar, 'đã xóa') : memberCellButton(s.member_name, s.member_code, s.member_avatar, '', legacyId(s.member_id))) : '<span class="text-muted">Khách lẻ</span>'}</td>
      <td><strong>${money(s.total_vnd)}</strong></td>
      <td><span class="badge ${saleMethodLabel(s.method) === 'Tiền mặt' ? 'active' : 'frozen'}">${saleMethodLabel(s.method)}</span></td>
      <td>${isAdmin ? `<button class="danger small-btn" onclick="cancelSale(${legacyId(s.id)})">Hủy đơn</button>` : '<span class="text-muted">—</span>'}</td>
    </tr>`));
}

async function cancelSale(id) {
  const saleId = legacyId(id);
  const sale = (state.sales || []).find((item) => legacyId(item.id) === saleId && saleId > 0);
  if (!sale) { toast('Chưa có dữ liệu đơn bán, bấm Làm mới rồi thử lại', true); return; }
  if (!confirm(`Hủy đơn bán ${cleanLegacyText(sale.product_name) || 'sản phẩm'} ×${nonnegativeInt(sale.quantity) || 1} (${money(sale.total_vnd)})? Hàng sẽ hoàn lại kho.`)) return;
  await runActionOnce(`cancel-sale-${saleId}`, async () => {
    const token = state.token;
    try {
      await api(`/api/sales/${saleId}`, { method: 'DELETE' });
      if (state.token !== token) return;
      await reloadAfterAction('Đã hủy đơn bán, hàng đã hoàn kho');
    } catch (error) { if (state.token === token) toast(error.message, true); }
  });
}
function dayTicketSearchText(value) {
  // faceCodeKey đưa chữ số Ả Rập/toàn giác về ASCII như mã mặt, để
  // tìm SĐT gõ ٠٩٠١ vẫn khớp 0901 (vòng 224).
  const text = cleanLegacyText(value).normalize('NFD').replace(/\p{Mn}|\p{Me}/gu, '').replace(/đ/g, 'd').replace(/Đ/g, 'D').toLowerCase();
  return typeof faceCodeKey === 'function' ? faceCodeKey(text) : text;
}
function renderDayTickets() {
  const data = (state.dayTickets && typeof state.dayTickets === 'object' && !Array.isArray(state.dayTickets)) ? state.dayTickets : {};
  const priceInput = $('#dayTicketPrice');
  if (priceInput && document.activeElement !== priceInput && !priceInput.dataset?.dirty) {
    const price = nonnegativeInt(data.price_vnd);
    priceInput.value = price ? price.toLocaleString('vi-VN') : '';
    priceInput.placeholder = price ? '' : 'Chưa đặt giá vé';
  }
  const query = dayTicketSearchText($('#dayTicketSearch')?.value || '');
  // SĐT tìm dạng +84/0084/thiếu số 0 đầu khớp số lưu 0... như tìm
  // hội viên: chuẩn hóa cả hai phía về 0... rồi so chuỗi con.
  const phoneDigits = (value) => {
    let digits = dayTicketSearchText(value).replace(/\D/g, '');
    if (digits.startsWith('0084')) digits = `0${digits.slice(4)}`;
    else if (digits.startsWith('84') && (digits.length >= 11 || String(value).includes('+'))) digits = `0${digits.slice(2)}`;
    return digits;
  };
  // Tìm theo từng từ như tìm hội viên (vòng 226): đảo thứ tự tên,
  // gõ mã HV (kể cả bỏ số 0 đầu) hay tên kèm SĐT đều ra đúng khách,
  // thay vì chỉ khớp nguyên chuỗi tên+SĐT theo đúng thứ tự.
  const queryTokens = query.split(/[^a-z0-9+]+/).filter(Boolean);
  const matches = (name, phone, code) => {
    if (!query) return true;
    const text = dayTicketSearchText(`${name} ${phone} ${code || ''}`);
    const compact = text.replace(/[^a-z0-9]/g, '');
    const codeCompact = dayTicketSearchText(code || '').replace(/[^a-z0-9]/g, '');
    return queryTokens.every((token) => {
      if (text.includes(token) || compact.includes(token.replace(/[^a-z0-9]/g, ''))) return true;
      const digits = phoneDigits(token);
      if (digits.length >= 3 && phoneDigits(phone).includes(digits)) return true;
      const codeMatch = token.match(/^([a-z]+)0*(\d+)$/);
      const storedMatch = codeCompact.match(/^([a-z]+)0*(\d+)$/);
      return !!(codeMatch && storedMatch && codeMatch[1] === storedMatch[1]
        && Number(codeMatch[2]) === Number(storedMatch[2]));
    });
  };
  const dedupBy = (rows, keyOf) => {
    const seen = new Set();
    return rows.filter((row) => { const key = keyOf(row); if (!key || seen.has(key)) return !key; seen.add(key); return true; });
  };
  const todayTickets = dedupBy(asObjectList(data.today_tickets), (t) => legacyId(t.id))
    .filter((t) => matches(t.member_name, t.member_phone, t.member_code));
  table($('#dayTicketsTodayTable'), ['Khách', 'SĐT', 'Giá vé', 'Thanh toán', 'Trạng thái', 'Thao tác'], todayTickets.map((t) => {
    const memberId = legacyId(t.member_id);
    const open = state.checkins.find((c) => legacyId(c.member_id) === memberId && memberId > 0 && isInsideNow(c));
    const paid = legacyBool(t.is_paid);
    return `
    <tr>
      <td>${memberCellButton(t.member_name, t.member_code, '', (typeof memberKindKey === 'function' ? memberKindKey(t.member_kind) : cleanLegacyKey(t.member_kind)) === 'lead' ? 'Khách vé ngày' : 'Hội viên', memberId)}</td>
      <td>${(typeof phoneHref === 'function' ? phoneHref : () => '')(t.member_phone) ? `<a href="tel:${esc((typeof phoneHref === 'function' ? phoneHref : () => '')(t.member_phone))}">${esc(cleanLegacyText(t.member_phone))}</a>` : esc(cleanLegacyText(t.member_phone))}</td>
      <td><strong>${money(t.price_vnd)}</strong></td>
      <td>${paid ? '<span class="badge paid">Đã thanh toán</span>' : `<span class="badge unpaid">Chưa thanh toán</span>`}</td>
      <td>${open || legacyBool(t.inside) ? '<span class="badge active">Đang trong phòng</span>' : '<span class="badge partial">Chưa vào / đã ra</span>'}</td>
      <td><div class="actions"><button class="secondary small-btn" onclick="openMemberDetail(${legacyId(memberId)})">Hồ sơ</button>${paid ? (open ? `<button class="primary small-btn" onclick="checkout(${legacyId(open.id)})">Check-out</button>` : `<button class="primary small-btn" onclick="checkinDayTicket(${legacyId(memberId)})">Check-in</button>`) : `<button class="primary small-btn" onclick="newPayment(${legacyId(t.invoice_id)})">Thu tiền / QR</button><button class="danger small-btn" onclick="cancelDayTicket(${legacyId(t.id)})">Hủy vé</button>`}</div></td>
    </tr>`;
  }));
  const leads = dedupBy(asObjectList(data.leads), (lead) => legacyId(lead.member_id))
    .filter((lead) => matches(lead.full_name, lead.phone, lead.code));
  table($('#dayTicketLeadsTable'), ['Khách', 'SĐT', 'Số vé đã mua', 'Vé gần nhất', 'Tổng đã chi', 'Chăm sóc', 'Thao tác'], leads.map((lead) => {
    const memberId = legacyId(lead.member_id);
    const status = typeof leadStatusKey === 'function' ? leadStatusKey(lead.lead_status) : cleanLegacyKey(lead.lead_status);
    return `
    <tr>
      <td>${memberCellButton(lead.full_name, lead.code, '', (typeof memberKindKey === 'function' ? memberKindKey(lead.member_kind) : cleanLegacyKey(lead.member_kind)) === 'lead' ? 'Khách tiềm năng' : 'Hội viên cũ hết hạn', memberId)}</td>
      <td>${(typeof phoneHref === 'function' ? phoneHref : () => '')(lead.phone) ? `<a href="tel:${esc((typeof phoneHref === 'function' ? phoneHref : () => '')(lead.phone))}">${esc(cleanLegacyText(lead.phone))}</a>` : esc(cleanLegacyText(lead.phone))}</td>
      <td>${nonnegativeInt(lead.ticket_count)} vé</td>
      <td>${esc(legacyDateText(lead.last_ticket_date))}${legacyBool(lead.has_ticket_today) ? ' <span class="badge active">Hôm nay</span>' : ''}</td>
      <td><strong>${money(lead.total_spent_vnd)}</strong></td>
      <td><select onchange="setLeadStatus(${legacyId(memberId)}, this.value)"><option value="" ${status === '' ? 'selected' : ''}>Chưa liên hệ</option><option value="contacted" ${status === 'contacted' ? 'selected' : ''}>Đã liên hệ</option><option value="not_interested" ${status === 'not_interested' ? 'selected' : ''}>Không quan tâm</option></select></td>
      <td><div class="actions"><button class="primary small-btn" onclick="convertDayTicketLead(${legacyId(memberId)})">Đăng ký gói</button><button class="secondary small-btn" ${legacyBool(lead.has_ticket_today) ? 'disabled title="Khách đã có vé hôm nay"' : `onclick="sellDayTicket(${legacyId(memberId)})"`}>Bán vé</button><button class="secondary small-btn" onclick="openMemberDetail(${legacyId(memberId)})">Hồ sơ</button></div></td>
    </tr>`;
  }));
}
async function saveDayTicketPrice() {
  const input = $('#dayTicketPrice');
  const price = Number(moneyDigits(input?.value || ''));
  if (!price) { toast('Nhập giá vé ngày lớn hơn 0', true); return; }
  await runActionOnce('day-ticket-price', async () => {
    const token = state.token;
    try {
      await api('/api/day-tickets/price', { method: 'PUT', body: JSON.stringify({ price_vnd: price, expected_version: nonnegativeInt(state.dayTickets?.version) }) });
      if (state.token !== token) return;
      // Sửa tiếp trong lúc lưu: phần vừa sửa chưa gửi, giữ dirty để
      // reload không ghi đè mất (như form VietQR/DAHAHI).
      if (input && Number(moneyDigits(input.value || '')) === price && input.dataset) delete input.dataset.dirty;
      await reloadAfterAction('Đã lưu giá vé ngày (vé đã bán giữ giá cũ)');
    } catch (error) {
      // Quầy kia vừa đổi giá (version cũ): tải lại version mới,
      // giữ nguyên giá đang gõ (dirty) để bấm lưu lại là được,
      // không kẹt lỗi version cũ tới khi tải lại trang.
      await loadAll().catch(() => {});
      if (state.token === token) toast(error.message, true);
    }
  });
}
function sellDayTicket(memberId = '') {
  const data = (state.dayTickets && typeof state.dayTickets === 'object') ? state.dayTickets : {};
  const price = nonnegativeInt(data.price_vnd);
  if (!price) { toast('Chưa đặt giá vé ngày, nhập giá vé ở trang Vé ngày trước', true); showPage('daytickets'); return; }
  const lead = asObjectList(data.leads).find((item) => legacyId(item.member_id) === legacyId(memberId) && legacyId(memberId) > 0);
  const todayTicket = asObjectList(data.today_tickets).find((item) => legacyId(item.member_id) === legacyId(memberId) && legacyId(memberId) > 0);
  // Bấm Bán vé trên dòng khách đã cũ (đã chuyển thành hội viên/bị
  // xóa): mở form trắng là bán nhầm người mới thay vì khách đó.
  if (memberId !== '' && memberId !== null && memberId !== undefined && !lead && !todayTicket) { toast('Chưa có dữ liệu khách vé ngày, bấm Làm mới rồi thử lại', true); return; }
  const name = cleanLegacyText(lead?.full_name || todayTicket?.member_name);
  const phone = cleanLegacyText(lead?.phone || todayTicket?.member_phone);
  let shownPrice = price;
  openModal('Bán vé ngày', `<label>Họ tên khách<input name="full_name" value="${esc(name)}" required /></label><label>Số điện thoại<input name="phone" value="${esc(phone)}" required /></label><label>Phương thức<select name="method" onchange="this.form.elements.paid.checked = this.value === 'cash'"><option value="cash">Tiền mặt</option><option value="transfer">Chuyển khoản (quét QR)</option></select></label><label class="checkbox"><input name="paid" type="checkbox" checked /> Đã thu tiền</label><p class="device-info full">Giá vé hôm nay ${money(price)} · hiệu lực đúng hôm nay, ra vào nhiều lần, không quét mặt. Trùng SĐT sẽ gắn vé vào hồ sơ cũ. Bỏ chọn "Đã thu tiền" nếu chờ khách quét QR, app sẽ mở mã QR thu tiền ngay sau khi bán.</p>`, async (formData) => {
    let ticket;
    try {
      ticket = await api('/api/day-tickets', { method: 'POST', body: JSON.stringify({ full_name: formData.full_name, phone: formData.phone, method: formData.method, paid: formData.paid === true, expected_price_vnd: shownPrice }) });
    } catch (error) {
      // Quầy kia đổi giá lúc form đang mở: tải giá mới, hiện rõ
      // trong form và để lễ tân bấm Lưu lại theo giá mới, không
      // kẹt mãi giá cũ đã chụp lúc mở form.
      await loadAll().catch(() => {});
      const freshPrice = nonnegativeInt(state.dayTickets?.price_vnd);
      if (freshPrice && freshPrice !== shownPrice) {
        shownPrice = freshPrice;
        const info = document.querySelector('#modalForm .device-info');
        if (info) info.textContent = `Giá vé hôm nay đã đổi thành ${money(freshPrice)} · hiệu lực đúng hôm nay, ra vào nhiều lần, không quét mặt. Trùng SĐT sẽ gắn vé vào hồ sơ cũ.`;
        throw new Error(`Giá vé ngày đã đổi thành ${money(freshPrice)}, kiểm tra rồi bấm Lưu lại`);
      }
      throw error;
    }
    if (!legacyBool(ticket.is_paid)) scheduleAfterModal(async () => {
      // Modal đóng trước khi loadAll của lượt lưu xong: hẹn 350ms mở
      // QR lúc hóa đơn vé chưa vào state là newPayment báo dữ liệu cũ
      // và không mở QR. Chưa có hóa đơn thì tải lại trước đã.
      const invoiceId = legacyId(ticket.invoice_id);
      if (invoiceId && !(state.invoices || []).some((i) => legacyId(i.id) === invoiceId)) {
        await loadAll().catch(() => {});
      }
      newPayment(invoiceId);
    });
    else if (legacyBool(ticket.existing_member)) scheduleAfterModal(() => toast('Đã gắn vé vào hồ sơ cũ của khách'));
    return ticket;
  });
}
async function checkinDayTicket(memberId) {
  const id = legacyId(memberId);
  if (!id) return;
  // Dòng vé đã cũ (vé bị hủy/chưa trả) không check-in tay qua đường
  // generic được: chỉ khách có vé hôm nay đã trả mới vào.
  const data = (state.dayTickets && typeof state.dayTickets === 'object') ? state.dayTickets : {};
  const ticket = asObjectList(data.today_tickets).find((t) => legacyId(t.member_id) === id);
  if (!ticket || !legacyBool(ticket.is_paid)) { toast('Chưa có dữ liệu vé ngày đã thanh toán, bấm Làm mới rồi thử lại', true); return; }
  await runActionOnce(`day-ticket-checkin-${id}`, async () => {
    const token = state.token;
    try {
      await api('/api/checkins', { method: 'POST', body: JSON.stringify({ member_id: id, source: 'manual' }) });
      if (state.token !== token) return;
      await loadAll(true).catch(() => {});
      if (state.token === token) toast('Đã check-in khách vé ngày');
    } catch (error) { if (state.token === token) toast(error.message, true); }
  });
}
const leadStatusChains = new Map();
const leadStatusVersions = new Map();
async function setLeadStatus(memberId, status) {
  const id = legacyId(memberId);
  if (!id) return;
  const token = state.token;
  // Đổi trạng thái chăm sóc hai lượt liên tiếp phải gửi tuần tự:
  // gửi chồng thì lượt đầu về sau ghi đè lựa chọn cuối của lễ tân.
  const previous = leadStatusChains.get(id) || Promise.resolve();
  const run = previous.catch(() => {}).then(async () => {
    if (state.token !== token) return;
    try {
      // Khóa lạc quan: lượt đầu trong chuỗi dùng version trên danh
      // sách, lượt nối tiếp dùng version kết quả lượt trước trả về
      // (state chưa reload giữa chuỗi) — quầy kia sửa chen vào thì
      // server chặn thay vì ghi đè lặng lẽ (vòng 228).
      const lead = asObjectList(state.dayTickets?.leads).find((item) => legacyId(item.member_id) === id);
      const expectedVersion = leadStatusVersions.has(id) ? leadStatusVersions.get(id) : nonnegativeInt(lead?.version);
      const saved = await api(`/api/day-tickets/leads/${id}/status`, { method: 'POST', body: JSON.stringify({ lead_status: status, expected_version: expectedVersion }) });
      if (saved && typeof saved === 'object') leadStatusVersions.set(id, nonnegativeInt(saved.version));
      if (state.token !== token) return;
      // Còn lượt mới hơn đang chờ thì để lượt đó reload một lần.
      if (leadStatusChains.get(id) === run) await reloadAfterAction('Đã cập nhật trạng thái chăm sóc');
    } catch (error) {
      if (state.token === token) {
        toast(error.message, true);
        // Select đã hiện giá trị mới dù lưu lỗi: render lại về cũ.
        if (leadStatusChains.get(id) === run && typeof renderDayTickets === 'function') renderDayTickets();
      }
    }
  });
  leadStatusChains.set(id, run);
  try { await run; } finally { if (leadStatusChains.get(id) === run) { leadStatusChains.delete(id); leadStatusVersions.delete(id); } }
}
async function cancelDayTicket(ticketId) {
  const id = legacyId(ticketId);
  if (!id) return;
  const data = (state.dayTickets && typeof state.dayTickets === 'object') ? state.dayTickets : {};
  const ticket = asObjectList(data.today_tickets).find((t) => legacyId(t.id) === id);
  if (!ticket || legacyBool(ticket.is_paid)) { toast('Chưa có dữ liệu vé ngày chưa thanh toán, bấm Làm mới rồi thử lại', true); return; }
  if (!confirm('Hủy vé ngày chưa thanh toán này?')) return;
  await runActionOnce(`cancel-day-ticket-${id}`, async () => {
    const token = state.token;
    try {
      await api(`/api/day-tickets/${id}/cancel`, { method: 'POST', body: '{}' });
      if (state.token !== token) return;
      await reloadAfterAction('Đã hủy vé ngày');
    } catch (error) { if (state.token === token) toast(error.message, true); }
  });
}
function convertDayTicketLead(memberId) {
  const id = legacyId(memberId);
  if (!id) return;
  const data = (state.dayTickets && typeof state.dayTickets === 'object') ? state.dayTickets : {};
  if (!asObjectList(data.leads).some((lead) => legacyId(lead.member_id) === id)) { toast('Chưa có dữ liệu khách vé ngày, bấm Làm mới rồi thử lại', true); return; }
  const activePlans = state.plans.filter((p) => planIsActive(p));
  if (!activePlans.length) { toast('Chưa có gói tập đang mở bán, hãy tạo gói tập trước'); showPage('plans'); return; }
  const firstPlanId = legacyId(activePlans[0].id);
  openModal('Đăng ký gói cho khách vé ngày', `<label>Gói tập<select name="plan_id" onchange="this.form.elements.promotion_id.innerHTML = promotionOptions(this.form.dataset.promotionId || '', ${legacyId(id)}, this.value, '', this.form.elements.start_date.value); updateConvertPreview(this.form, ${legacyId(id)})">${planOptions(firstPlanId)}</select></label><label>Ngày bắt đầu<input name="start_date" type="text" data-date-picker value="${localDateText(new Date())}" onchange="this.form.elements.promotion_id.innerHTML = promotionOptions(this.form.dataset.promotionId || '', ${legacyId(id)}, this.form.elements.plan_id.value, '', this.form.elements.start_date.value); updateConvertPreview(this.form, ${legacyId(id)})" /></label><label id="convertPromotionField">Khuyến mại<select name="promotion_id" onchange="this.form.dataset.promotionId = this.value === '' ? 'none' : this.value; updateConvertPreview(this.form, ${legacyId(id)})">${promotionOptions('', id, firstPlanId, '', localDateText(new Date()))}</select></label>${manualBonusField()}<p id="convertPreview" class="device-info full"></p>${paymentChoiceFields('paid_amount')}<label class="full">Mã mặt trên máy quét (để trống thì dùng mã hồ sơ)<input name="face_external_id" /></label><p class="device-info full">Đăng ký ngay trên hồ sơ vé ngày cũ, giữ nguyên lịch sử vé. Từ lúc này khách thành hội viên chính thức và mới quét mặt gắn mã.</p>`, async (formData) => {
    const created = await api('/api/subscriptions', { method: 'POST', body: JSON.stringify({ member_id: id, plan_id: Number(formData.plan_id), start_date: formData.start_date, promotion_id: formData.promotion_id === '' ? null : Number(formData.promotion_id), manual_bonus_days: Number(formData.manual_bonus_days || 0), face_external_id: formData.face_external_id || '' }) });
    const settled = await settleInvoicePayment(created.id, formData, 'paid_amount').catch((error) => { scheduleAfterModal(() => toast(`Đã đăng ký gói, nhưng thu tiền ngay lỗi: ${error.message} — thu lại ở trang Thanh toán`, true), 450); return 'error'; });
    if (settled !== 'qr' && settled !== 'partial') scheduleAfterModal(() => openMemberDetail(id));
    return created;
  });
  const form = $('#modalForm');
  if (form) form.dataset.convertMemberId = String(id);
  updateConvertPreview(form, id);
}


function renderReports() {
  const report = state.report;
  if (!report || typeof report !== 'object' || Array.isArray(report)) return;
  const form = $('#reportForm');
  const setReportDate = (field, iso) => { if (typeof setDateFieldValue === 'function') setDateFieldValue(field, iso); else field.value = iso; };
  if (form && !form.elements.from.value) setReportDate(form.elements.from, legacyDateText(report.from));
  if (form && !form.elements.to.value) setReportDate(form.elements.to, legacyDateText(report.to));
  // Theo gói trùng tên biến thể (toàn giác/vô hình) gộp một dòng,
  // sắp lại theo doanh thu như server.
  const byPlanMap = new Map();
  asObjectList(report.by_plan).forEach((item) => {
    // Tên gói chỉ khác hoa/thường là một dòng như server gộp theo
    // casefold; nhãn Không rõ gói giữ dạng chuẩn (vòng 210).
    const rawName = cleanLegacyText(item.plan_name) || 'Không rõ gói';
    const planName = rawName.toLowerCase() === 'không rõ gói' ? 'Không rõ gói' : rawName;
    const key = planName.toLowerCase();
    const row = byPlanMap.get(key)
      || { plan_name: planName, invoices: 0, revenue_vnd: 0 };
    row.invoices += nonnegativeInt(item.invoices);
    row.revenue_vnd += signedInt(item.revenue_vnd);
    byPlanMap.set(key, row);
  });
  const byPlan = [...byPlanMap.values()]
    .sort((a, b) => b.revenue_vnd - a.revenue_vnd);
  const peakHourMap = new Map();
  asObjectList(report.peak_hours).forEach((item) => { const hour = legacyNumber(item.hour); if (Number.isInteger(hour) && hour >= 0 && hour <= 23) peakHourMap.set(hour, (peakHourMap.get(hour) || 0) + nonnegativeInt(item.total)); });
  const peakHours = [...peakHourMap.entries()].sort((a, b) => a[0] - b[0]).map(([hour, total]) => ({ hour, total }));
  const atRiskSeen = new Set();
  const atRisk = asObjectList(report.at_risk).filter((item) => {
    const key = legacyId(item.id);
    if (!key || atRiskSeen.has(key)) return !key;
    atRiskSeen.add(key);
    return true;
  });
  const stats = [
    ['Tổng doanh thu', money(report.revenue_vnd), "showPage('payments')", ICONS.wallet],
    ['Doanh thu bán hàng', money(report.pos_revenue_vnd || 0), "showPage('pos')", ICONS.bag],
    ['Doanh thu vé ngày', money(report.day_ticket_revenue_vnd || 0), "showPage('daytickets')", ICONS.tag],
    ['Hoàn tiền hủy gói', money(report.refunds_vnd), "showPage('payments')", ICONS.undo],
    ['Chi phí vận hành', money(report.expenses_vnd), "", ICONS.receipt],
    ['Lợi nhuận ròng', money(report.profit_vnd), "", ICONS.chart],
    ['Hội viên mới', nonnegativeInt(report.new_members), "showPage('members')", ICONS.userPlus],
    ['Tổng lượt check-in', nonnegativeInt(report.checkins), "showPage('checkins')", ICONS.scan],
    ['Đang trong phòng', nonnegativeInt(report.inside_now), "showPage('checkins')", ICONS.activity],
  ];
  $('#reportStats').innerHTML = stats.map(([label, value, action, icon]) => `<article class="stat ${action ? 'clickable' : ''}" ${action ? `onclick="${action}"` : ''}><div class="stat-top"><span>${label}</span><div class="stat-icon">${icon}</div></div><strong>${esc(value)}</strong></article>`).join('');
  const byPlanTotal = byPlan.reduce((acc, item) => acc + Math.max(signedInt(item.revenue_vnd), 0), 0);
  $('#reportByPlan').innerHTML = byPlan.length ? byPlan.map((item) => { const planName = cleanLegacyText(item.plan_name) || 'Không rõ gói'; const share = byPlanTotal > 0 && signedInt(item.revenue_vnd) > 0 ? ` · ${Math.round(signedInt(item.revenue_vnd) / byPlanTotal * 100)}% doanh thu kỳ` : ''; return `<div class="list-item"><strong>${planName === 'Không rõ gói' || planName === 'Vé ngày' ? esc(planName) : `Gói ${esc(planName)}`}</strong><span>${nonnegativeInt(item.invoices)} hóa đơn · <strong>${money(item.revenue_vnd)}</strong>${share}</span></div>`; }).join('') : '<p class="empty-state">Chưa có doanh thu theo gói trong kỳ này.</p>';
  const maxHour = Math.max(...peakHours.map((item) => nonnegativeInt(item.total)), 1);
  $('#reportPeakHours').innerHTML = peakHours.length ? peakHours.map((item) => `<div class="peak-row"><strong>${String(nonnegativeInt(item.hour)).padStart(2, '0')}:00</strong><span class="peak-bar-track"><span class="peak-bar" style="width:${Math.max(Math.round(nonnegativeInt(item.total) / maxHour * 100), 8)}%"></span></span><strong>${nonnegativeInt(item.total)} lượt</strong></div>`).join('') : '<p class="empty-state">Chưa có dữ liệu giờ cao điểm.</p>';
  $('#reportAtRisk').innerHTML = atRisk.length ? atRisk.map((item) => `<div class="list-item">${memberCell(item.full_name, item.code, item.avatar_path, `${item.last_checkin ? `Lần cuối ${legacyDateTimeText(item.last_checkin).slice(0, 10)}` : 'Chưa check-in'}${cleanLegacyText(item.phone) ? ` · ${cleanLegacyText(item.phone)}` : ''}`)}<div class="actions">${(typeof phoneHref === 'function' ? phoneHref : () => '')(item.phone) ? `<a class="secondary small-btn" href="tel:${(typeof phoneHref === 'function' ? phoneHref : () => '')(item.phone)}">Gọi</a>` : ''}<button class="secondary small-btn" onclick="openMemberDetail(${legacyId(item.id)})">Hồ sơ</button></div></div>`).join('') : '<p class="empty-state">Tuyệt vời — không có hội viên đang tập nào nghỉ quá 14 ngày.</p>';
  const isAdmin = canonicalRole(state.user?.role) === 'admin';
  table($('#expensesTable'), ['Ngày chi', 'Danh mục', 'Số tiền', 'Ghi chú', 'Thao tác'], asObjectList(report.expenses).map((e) => `
    <tr>
      <td>${esc(legacyDateText(e.spent_on) || cleanLegacyText(e.spent_on) || '—')}</td>
      <td><strong>${esc(cleanLegacyText(e.category) || 'Chi phí không tên')}</strong></td>
      <td><span class="text-danger">${money(e.amount_vnd)}</span></td>
      <td>${esc(cleanLegacyText(e.note) || '—')}</td>
      <td>${isAdmin ? `<div class="actions"><button class="secondary small-btn" onclick="editExpense(${legacyId(e.id)})">Sửa</button><button class="danger small-btn" onclick="deleteExpense(${legacyId(e.id)})">Xóa</button></div>` : '—'}</td>
    </tr>`));
}

const auditActionText = {
  create_member: 'Thêm hội viên',
  update_member: 'Cập nhật hội viên',
  delete_member: 'Xóa hội viên',
  restore_member: 'Khôi phục hội viên',
  create_plan: 'Thêm gói tập',
  update_plan: 'Sửa gói tập',
  delete_plan: 'Xóa gói tập',
  create_promotion: 'Thêm khuyến mại',
  update_promotion: 'Sửa khuyến mại',
  delete_promotion: 'Xóa khuyến mại',
  create_subscription: 'Đăng ký gói tập',
  renew_subscription: 'Gia hạn gói tập',
  change_subscription: 'Đổi gói tập',
  freeze_subscription: 'Bảo lưu gói tập',
  resume_subscription: 'Mở bảo lưu gói',
  cancel_subscription: 'Hủy gói & hoàn tiền',
  transfer_subscription: 'Chuyển nhượng gói',
  record_payment: 'Thu tiền hóa đơn',
  delete_payment: 'Hủy phiếu thu',
  sepay_payment: 'Thu tự động SePay',
  create_product: 'Thêm sản phẩm',
  update_product: 'Sửa sản phẩm/tồn kho',
  delete_product: 'Xóa sản phẩm',
  create_sale: 'Bán hàng tại quầy',
  cancel_sale: 'Hủy đơn bán hàng',
  create_expense: 'Ghi chi phí',
  delete_expense: 'Xóa chi phí',
  update_expense: 'Sửa chi phí',
  create_user: 'Tạo tài khoản',
  update_user: 'Cập nhật tài khoản',
  check_in: 'Check-in thủ công',
  check_out: 'Check-out thủ công',
  create_trainer: 'Thêm PT',
  delete_trainer: 'Xóa PT',
  create_pt_session: 'Tạo buổi PT',
  update_pt_session: 'Cập nhật buổi PT',
  sepay_unmatched: 'Tiền SePay chưa khớp hóa đơn',
  login_failed: 'Đăng nhập thất bại',
  login_success: 'Đăng nhập thành công',
  logout: 'Đăng xuất',
  access_denied: 'Chặn truy cập trái quyền',
  login_locked: 'Khóa tạm đăng nhập',
  login_unlocked: 'Mở khóa đăng nhập',
  update_vietqr_settings: 'Đổi cài đặt VietQR',
  update_dahahi_settings: 'Đổi cài đặt máy quét',
  settings_change_denied: 'Chặn đổi cài đặt trái quyền',
  optimize_database: 'Dọn nhẹ & sao lưu dữ liệu',
  start_trial: 'Cho tập thử',
  sell_day_ticket: 'Bán vé ngày',
  update_day_ticket_price: 'Sửa giá vé ngày',
  lead_status: 'Chăm sóc khách vé ngày',
  cancel_day_ticket: 'Hủy vé ngày',
  set_face_code: 'Gắn mã mặt',
  add_measurement: 'Nhập chỉ số cơ thể',
  delete_face_event: 'Xóa lượt quét mặt',
  create_class_session: 'Tạo lớp học',
  book_class: 'Đặt chỗ lớp học',
  cancel_class_booking: 'Hủy đặt chỗ lớp học',
  sync_dahahi: 'Đồng bộ DAHAHI thủ công',
  import_dahahi: 'Nhập dữ liệu DAHAHI thủ công',
  download_backup: 'Tải bản sao lưu',
  export_data: 'Xuất dữ liệu CSV',
  shutdown: 'Đóng cửa phòng tập',
};

function renderDbHealth() {
  const box = $('#dbHealthBox');
  if (!box) return;
  const h = state.dbHealth;
  if (!h) {
    box.innerHTML = '<span class="summary-pill">Đang tải thông tin dữ liệu...</span>';
    return;
  }
  const sizeKb = (value) => Math.max(finiteNumber(value), 0)
    .toLocaleString('vi-VN', { maximumFractionDigits: 1 });
  const integrity = cleanLegacyText(h.integrity || 'ok').toUpperCase() || 'OK';
  const latestBackup = cleanLegacyText(h.latest_backup);
  const backupDate = latestBackup.match(/qlgym-(\d{4}-\d{2}-\d{2})\.db/)?.[1] || '';
  const backupAgeDays = backupDate
    ? Math.round((new Date(`${typeof localDateText === 'function' ? localDateText(new Date()) : new Date().toISOString().slice(0, 10)}T00:00:00`)
      - new Date(`${backupDate}T00:00:00`)) / 86400000) : 0;
  box.innerHTML = `
    <span class="summary-pill paid">Toàn vẹn SQLite: <strong>${esc(integrity)}</strong></span>
    <span class="summary-pill">Dung lượng DB: <strong>${sizeKb(h.db_size_kb)} KB</strong></span>
    <span class="summary-pill">Ảnh mặt tách riêng: <strong>${nonnegativeInt(h.faces_count)} ảnh (${sizeKb(h.faces_size_kb)} KB)</strong></span>
    ${nonnegativeInt(h.backups_count) ? (backupAgeDays > 2 ? `<span class="summary-pill debt">Sao lưu đã cũ ${backupAgeDays} ngày (mới nhất ${esc(latestBackup)}) — bấm Dọn nhẹ &amp; Sao lưu ngay</span>` : `<span class="summary-pill">Sao lưu tự động: <strong>${nonnegativeInt(h.backups_count)} bản${latestBackup ? ` · mới nhất ${esc(latestBackup)}` : ''}</strong></span>`) : '<span class="summary-pill debt">Chưa có bản sao lưu nào — bấm Dọn nhẹ &amp; Sao lưu ngay</span>'}
    <span class="summary-pill">Bản ghi: <strong>${nonnegativeInt(h.counts?.members)} HV · ${nonnegativeInt(h.counts?.checkins)} ra vào · ${nonnegativeInt(h.counts?.invoices)} HĐ</strong></span>`;
}

async function runOptimizeDb() {
  const btn = $('#optimizeDbBtn');
  if (btn?.disabled) return;
  if (btn) { btn.disabled = true; btn.textContent = 'Đang tối ưu...'; }
  const token = state.token;
  try {
    const res = await api('/api/data/optimize', { method: 'POST', body: '{}' });
    if (state.token !== token) return;
    state.dbHealth = res.health;
    renderDbHealth();
    const sizeKb = Math.max(finiteNumber(res.health?.db_size_kb), 0)
      .toLocaleString('vi-VN', { maximumFractionDigits: 1 });
    const backupFile = cleanLegacyText(res.backup_file);
    toast(backupFile
      ? `Đã tối ưu DB (${sizeKb} KB) & tạo bản sao lưu ${backupFile}`
      : `Đã tối ưu DB (${sizeKb} KB), chưa tạo được bản sao lưu`);
  } catch (error) {
    if (state.token === token) toast(error.message, true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Dọn nhẹ & Sao lưu ngay'; }
  }
}

function renderUsers() {
  table($('#usersTable'), ['Tài khoản', 'Họ tên', 'Vai trò', 'Trạng thái', 'Thao tác'], state.users.map((raw) => {
    const u = normalizeStoredUser(raw) || raw;
    // Vai trò lạ/trống server hạ xuống PT (quyền thấp nhất): hiện
    // nguyên văn/mặc định Nhân viên là admin sửa họ tên vô tình
    // nâng quyền khi lưu form.
    const role = canonicalRole(u.role) || 'trainer';
    return `
    <tr>
      <td><strong>${esc(cleanLegacyText(u.username))}</strong></td>
      <td>${esc(cleanLegacyText(u.full_name) || '—')}</td>
      <td><span class="badge ${role === 'admin' ? 'trial' : role === 'trainer' ? 'frozen' : 'active'}">${esc(roleLabel[role] || role)}</span></td>
      <td>${userIsActive(u.is_active) ? '<span class="badge active">Đang dùng</span>' : '<span class="badge expired">Đã khóa</span>'}</td>
      <td><button class="secondary small-btn" onclick="editUser(${legacyId(u.id)})">Sửa</button></td>
    </tr>`;
  }));
  const auditQuery = typeof dayTicketSearchText === 'function'
    ? dayTicketSearchText($('#auditSearch')?.value || '') : '';
  const visibleAuditLogs = state.auditLogs.filter((item) => {
    if (!auditQuery) return true;
    const action = cleanLegacyText(item.action).replace(/ /g, '_');
    const haystack = dayTicketSearchText(
      `${auditActionText[action] || action} ${item.detail || ''} ${item.username || ''}`);
    return auditQuery.split(/[^a-z0-9+]+/).filter(Boolean)
      .every((token) => haystack.includes(token));
  });
  $('#auditList').innerHTML = visibleAuditLogs.length ? visibleAuditLogs.map((item) => {
    const action = cleanLegacyText(item.action).replace(/ /g, '_');
    return `<div class="list-item"><div><strong>${esc(auditActionText[action] || action)}</strong><br><small class="text-muted">${esc(cleanLegacyText(item.detail))}</small></div><span style="text-align:right"><strong>${esc(cleanLegacyText(item.username) || 'Hệ thống')}</strong><br><small class="text-muted">${esc(fmtUtcToLocal(legacyDateTimeText(item.created_at)))}</small></span></div>`;
  }).join('') : `<p class="empty-state">${auditQuery ? 'Không có nhật ký nào khớp tìm kiếm.' : 'Chưa có nhật ký thao tác.'}</p>`;
  renderDbHealth();
}

function productForm(product = {}) {
  return `<input type="hidden" name="expected_version" value="${product.version === null || product.version === undefined ? '' : nonnegativeInt(product.version)}" /><label>Tên sản phẩm<input name="name" value="${esc(cleanLegacyText(product.name))}" required /></label><label>Giá<input name="price_vnd" type="text" inputmode="numeric" data-money value="${nonnegativeInt(product.price_vnd)}" /></label><label>Tồn kho<input name="stock" type="number" min="0" value="${nonnegativeInt(product.stock)}" /></label><label class="checkbox full"><input name="is_active" type="checkbox" ${productIsActive(product) ? 'checked' : ''} /> Đang bán sản phẩm này</label>`;
}
function newProduct() { openModal('Thêm sản phẩm', productForm(), (data) => api('/api/products', { method: 'POST', body: JSON.stringify({ name: data.name, price_vnd: nonnegativeInt(data.price_vnd), stock: nonnegativeInt(data.stock), is_active: data.is_active === true }) })); }
function editProduct(id) { const productId = legacyId(id); const p = state.products.find((item) => legacyId(item.id) === productId && productId > 0); if (!p) { toast('Chưa có dữ liệu sản phẩm, bấm Làm mới rồi thử lại', true); return; } openModal('Sửa sản phẩm', productForm(p), (data) => api(`/api/products/${productId}`, { method: 'PUT', body: JSON.stringify({ name: data.name, price_vnd: nonnegativeInt(data.price_vnd), stock: nonnegativeInt(data.stock), is_active: data.is_active === true, expected_version: data.expected_version }) })); }
async function deleteProduct(id) { const productId = legacyId(id); const p = (state.products || []).find((item) => legacyId(item.id) === productId && productId > 0); if (!p) { toast('Chưa có dữ liệu sản phẩm, bấm Làm mới rồi thử lại', true); return; } if (!confirm(`Xóa sản phẩm ${cleanLegacyText(p.name) || 'Sản phẩm không tên'} (tồn ${nonnegativeInt(p.stock)})?`)) return; await runActionOnce(`delete-product-${productId}`, async () => { try { await api(`/api/products/${productId}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa'); } catch (error) { if (state.token) toast(error.message, true); } }); }
function newSale(productId = '') {
  // Chỉ định id rác/0 (dòng sản phẩm đời cũ thiếu id) không rơi
  // sang sản phẩm đầu danh sách như bấm Bán hàng chung.
  if (productId !== '' && productId !== null && productId !== undefined && !legacyId(productId)) { toast('Chưa có dữ liệu sản phẩm, bấm Làm mới rồi thử lại', true); return; }
  // Ngưng bán/hết tồn mà vẫn nằm trong dropdown thì chọn vào chỉ bị
  // server từ chối; không còn gì bán được thì báo rõ thay vì form trống.
  const sellable = state.products.filter((p) => productIsActive(p) && nonnegativeInt(p.stock) > 0);
  if (!sellable.length) { toast('Chưa có sản phẩm đang bán còn tồn kho', true); return; }
  // Sản phẩm chỉ định đã cũ/hết tồn/ngưng bán: không rơi sang bán
  // sản phẩm đầu danh sách của quầy khác (vòng 144).
  if (legacyId(productId) > 0 && !sellable.some((p) => legacyId(p.id) === legacyId(productId))) { toast('Chưa có dữ liệu sản phẩm, bấm Làm mới rồi thử lại', true); return; }
  const options = sellable.map((p) => `<option value="${legacyId(p.id)}" data-stock="${nonnegativeInt(p.stock)}" data-price="${nonnegativeInt(p.price_vnd)}" ${legacyId(p.id) === legacyId(productId) && legacyId(productId) > 0 ? 'selected' : ''}>${esc(cleanLegacyText(p.name) || 'Sản phẩm không tên')} - ${money(p.price_vnd)} (còn ${nonnegativeInt(p.stock)})</option>`).join('');
  const selected = sellable.find((p) => legacyId(p.id) === legacyId(productId) && legacyId(productId) > 0) || sellable[0];
  openModal('Bán hàng', `<label>Sản phẩm<select name="product_id" onchange="this.form.elements.quantity.max = this.selectedOptions[0].dataset.stock; updateSalePreview(this.form)">${options}</select></label><label>Số lượng<input name="quantity" type="number" min="1" step="1" max="${nonnegativeInt(selected.stock)}" value="1" oninput="updateSalePreview(this.form)" /></label><p id="salePreview" class="device-info full"></p><label>Hội viên<select name="member_id"><option value="">Khách lẻ</option>${memberOptions()}</select></label><label>Phương thức<select name="method"><option value="cash">Tiền mặt</option><option value="transfer">Chuyển khoản</option></select></label>`, (data) => {
    const product = sellable.find((p) => legacyId(p.id) === legacyId(data.product_id));
    return api('/api/sales', { method: 'POST', body: JSON.stringify({ product_id: legacyId(data.product_id), quantity: nonnegativeInt(data.quantity) || 1, member_id: data.member_id ? legacyId(data.member_id) : null, method: data.method, expected_price_vnd: product ? nonnegativeInt(product.price_vnd) : null }) });
  });
  if (typeof updateSalePreview === 'function') updateSalePreview($('#modalForm'));
}
function updateSalePreview(form) {
  const preview = document.querySelector('#salePreview');
  if (!preview || !form) return;
  const option = form.elements.product_id?.selectedOptions?.[0];
  const price = nonnegativeInt(option?.dataset?.price);
  const quantity = Math.max(nonnegativeInt(form.elements.quantity?.value), 0);
  preview.textContent = price && quantity
    ? `Thành tiền: ${money(price * quantity)} (${money(price)} × ${quantity})`
    : 'Nhập số lượng để xem thành tiền.';
}
async function downloadBackup() {
  await runActionOnce('download-backup', async () => {
  const token = state.token;
  try {
    const response = await fetch('/api/backup', { headers: { Authorization: `Bearer ${token}` } });
    if (state.token !== token) return;
    if (!response.ok) { toast('Không tải được bản sao lưu', true); return; }
    const blob = await response.blob();
    if (state.token !== token) return;
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    // Giữ tên kèm giờ server gửi: rút thành ngày thì nhiều bản
    // sao lưu cùng ngày trùng tên, khó biết bản nào mới nhất.
    const disposition = response.headers?.get?.('content-disposition') || '';
    const serverName = disposition.match(/filename="?([^";]+)"?/)?.[1] || '';
    link.download = /^qlgym-backup-[\w.-]+\.db$/.test(serverName)
      ? serverName : `qlgym-backup-${localDateText(new Date())}.db`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch { if (state.token === token) toast('Không tải được bản sao lưu, kiểm tra app còn đang chạy không', true); }
  });
}
function startTrialPrompt(memberId) {
  if (!state.members.some((m) => legacyId(m.id) === legacyId(memberId) && legacyId(memberId) > 0)
      && !(typeof detailMember !== 'undefined' && detailMember && legacyId(detailMember.id) === legacyId(memberId) && legacyId(memberId) > 0)) { toast('Chưa có dữ liệu hội viên, bấm Làm mới rồi thử lại', true); return; }
  openModal('Cho tập thử', `<label>Số ngày tập thử<input name="days" type="number" min="1" max="30" value="1" /></label>`, async (data) => {
    const result = await api(`/api/members/${legacyId(memberId)}/trial`, { method: 'POST', body: JSON.stringify({ days: Number(data.days || 1) }) });
    scheduleAfterModal(() => openMemberDetail(legacyId(memberId)));
    return result;
  });
}
function addMeasurementPrompt(memberId) {
  if (!state.members.some((m) => legacyId(m.id) === legacyId(memberId) && legacyId(memberId) > 0)
      && !(typeof detailMember !== 'undefined' && detailMember && legacyId(detailMember.id) === legacyId(memberId) && legacyId(memberId) > 0)) { toast('Chưa có dữ liệu hội viên, bấm Làm mới rồi thử lại', true); return; }
  openModal('Nhập chỉ số cơ thể', `<label>Ngày đo<input name="measured_on" type="text" data-date-picker value="${localDateText(new Date())}" /></label><label>Cân nặng (kg)<input name="weight_kg" type="number" step="0.1" min="0" /></label><label>Chiều cao (cm)<input name="height_cm" type="number" step="0.1" min="0" /></label><label>Mỡ cơ thể (%)<input name="body_fat_percent" type="number" step="0.1" min="0" /></label><label class="full">Ghi chú<input name="note" /></label>`, async (data) => {
    const result = await api(`/api/members/${legacyId(memberId)}/measurements`, { method: 'POST', body: JSON.stringify(data) });
    scheduleAfterModal(() => openMemberDetail(memberId));
    return result;
  });
}
function printReceipt(invoiceId) {
  const invoice = state.invoices.find((item) => legacyId(item.id) === legacyId(invoiceId) && legacyId(invoiceId) > 0);
  if (!invoice) { toast('Chưa có dữ liệu hóa đơn, bấm Làm mới rồi thử lại', true); return; }
  if (invoiceStatus(invoice.status) === 'cancelled') { toast('Hóa đơn đã hủy, không in biên nhận được', true); return; }
  const win = window.open('', '_blank');
  if (!win) { toast('Trình duyệt chặn cửa sổ in, cho phép popup cho trang này rồi in lại', true); return; }
  // discount_vnd gồm cả khuyến mại lẫn credit giá trị gói cũ khi đổi gói:
  // biên nhận tách hai dòng để khách không hiểu credit là giảm giá.
  const nonnegative = nonnegativeInt;
  const totalVnd = nonnegative(invoice.total_vnd);
  const discountVnd = Math.min(nonnegative(invoice.discount_vnd), totalVnd);
  const creditVnd = Math.min(nonnegative(invoice.credit_vnd), discountVnd);
  const cancelWipeVnd = Math.min(nonnegative(invoice.cancel_wipe_vnd), discountVnd - creditVnd);
  const promoDiscountVnd = discountVnd - creditVnd - cancelWipeVnd;
  const paidVnd = nonnegative(invoice.paid_vnd);
  const debtVnd = invoiceDebt(invoice);
  win.document.write(`<html><head><title>Biên nhận ${esc(invoiceCodeText(invoice.code, invoice.id))}</title><style>body{font-family:Inter,'Segoe UI',Arial,sans-serif;padding:28px;color:#0f172a;max-width:480px;margin:0 auto}.box{border:1.5px solid #cbd5e1;border-radius:14px;padding:22px}h2{margin:0;font-size:20px;letter-spacing:.02em}.sub{margin:4px 0 16px;color:#64748b;font-size:13px;border-bottom:1px dashed #cbd5e1;padding-bottom:12px}.row{display:flex;justify-content:space-between;padding:7px 0;border-bottom:1px solid #f1f5f9;font-size:14px}.row.total{border-top:1.5px dashed #cbd5e1;border-bottom:0;margin-top:6px;padding-top:10px;font-size:15px}.foot{margin-top:16px;font-size:12px;color:#64748b;text-align:center}</style></head><body><div class="box"><h2>CLUB GYM BẮC CƯỜNG</h2><p class="sub">Biên nhận thanh toán dịch vụ phòng tập</p><div class="row"><span>Mã hóa đơn</span><strong>${esc(invoiceCodeText(invoice.code, invoice.id))}</strong></div><div class="row"><span>Hội viên</span><strong>${esc(cleanLegacyText(invoice.member_name))} (${esc(cleanLegacyText(invoice.member_code))})</strong></div><div class="row"><span>Gói tập</span><span>${esc(cleanLegacyText(invoice.plan_name))}</span></div><div class="row"><span>Tổng giá gói</span><span>${money(totalVnd)}</span></div><div class="row"><span>Giảm giá</span><span>${money(promoDiscountVnd)}</span></div>${creditVnd > 0 ? `<div class="row"><span>Trừ giá trị gói cũ</span><span>${money(creditVnd)}</span></div>` : ''}${cancelWipeVnd > 0 ? `<div class="row"><span>Giảm nợ khi hủy gói</span><span>${money(cancelWipeVnd)}</span></div>` : ''}<div class="row"><span>Đã thu</span><strong>${money(paidVnd)}</strong></div>${paidVnd > 0 && invoice.last_paid_at && legacyDateTimeText(invoice.last_paid_at).slice(0, 10) <= localDateText(new Date()) ? `<div class="row"><span>Ngày thanh toán</span><span>${esc(legacyDateTimeText(invoice.last_paid_at).slice(0, 10))}</span></div>` : ''}<div class="row total"><span>Còn nợ</span><strong>${money(debtVnd)}</strong></div><p class="foot">Ngày in: ${new Date().toLocaleString('vi-VN')} · Cảm ơn quý hội viên!</p></div><script>window.print()</` + `script></body></html>`);
  win.document.close();
}

function newExpense() {
  openModal('Thêm chi phí', `<label>Ngày chi<input name="spent_on" type="text" data-date-picker value="${localDateText(new Date())}" required /></label><label>Danh mục<input name="category" placeholder="Điện, nước, lương, sửa chữa..." required /></label><label>Số tiền<input name="amount_vnd" type="text" inputmode="numeric" data-money required /></label><label>Ghi chú<input name="note" /></label>`, (data) => api('/api/expenses', { method: 'POST', body: JSON.stringify({ ...data, amount_vnd: Number(data.amount_vnd) }) }));
}
function editExpense(id) {
  const expenseId = legacyId(id);
  const expense = asObjectList(state.report && state.report.expenses).find((item) => legacyId(item.id) === expenseId && expenseId > 0);
  if (!expense) { toast('Chưa có dữ liệu chi phí, bấm Làm mới rồi thử lại', true); return; }
  openModal('Sửa chi phí', `<label>Ngày chi<input name="spent_on" type="text" data-date-picker value="${esc(legacyDateText(expense.spent_on))}" required /></label><label>Danh mục<input name="category" value="${esc(cleanLegacyText(expense.category))}" required /></label><label>Số tiền<input name="amount_vnd" type="text" inputmode="numeric" data-money value="${nonnegativeInt(expense.amount_vnd)}" required /></label><label>Ghi chú<input name="note" value="${esc(cleanLegacyText(expense.note))}" /></label>`, (data) => api(`/api/expenses/${expenseId}`, { method: 'PUT', body: JSON.stringify({ ...data, amount_vnd: Number(data.amount_vnd) }) }));
}
async function deleteExpense(id) { const expenseId = legacyId(id); const expense = asObjectList(state.report && state.report.expenses).find((item) => legacyId(item.id) === expenseId && expenseId > 0); if (!expense) { toast('Chưa có dữ liệu chi phí, bấm Làm mới rồi thử lại', true); return; } if (!confirm('Xóa chi phí này?')) return; await runActionOnce(`delete-expense-${expenseId}`, async () => { try { await api(`/api/expenses/${expenseId}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa'); } catch (error) { if (state.token) toast(error.message, true); } }); }
async function exportCsv(kind) {
  // Kind toàn giác/vô hình là cùng loại xuất với dạng thường: gửi
  // nguyên văn thì server báo loại không hợp lệ, tên file thành data.
  const exportKind = cleanLegacyKey(kind).replace(/[^a-z0-9]/g, '') || 'data';
  // Khóa chống bấm đúp theo từng loại: xuất hội viên rồi bấm xuất
  // thanh toán ngay là hai việc khác nhau, khóa chung nuốt lượt sau.
  await runActionOnce(`export-csv-${exportKind}`, async () => {
  const token = state.token;
  try {
    const response = await fetch(`/api/reports/export?kind=${encodeURIComponent(exportKind)}`, { headers: { Authorization: `Bearer ${token}` } });
    if (state.token !== token) return;
    if (!response.ok) { toast('Không xuất được dữ liệu', true); return; }
    const blob = await response.blob();
    if (state.token !== token) return;
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = `qlgym-${exportKind}-${localDateText(new Date())}.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch { if (state.token === token) toast('Không xuất được dữ liệu, kiểm tra app còn đang chạy không', true); }
  });
}

function newUser() {
  openModal('Thêm tài khoản', `<label>Tên đăng nhập<input name="username" required /></label><label>Họ tên<input name="full_name" /></label><label>Mật khẩu<input name="password" type="password" autocomplete="new-password" required /></label><label>Vai trò<select name="role"><option value="staff">Nhân viên</option><option value="trainer">PT</option><option value="admin">Quản trị viên</option></select></label><p class="device-info full">Quản trị viên: mọi quyền. Nhân viên: hội viên, gói, thu tiền, điểm danh; không xem được tài khoản và chi phí. PT: chỉ xem lịch dạy và điểm danh, không xem tiền.</p>`, (data) => api('/api/users', { method: 'POST', body: JSON.stringify(data) }));
}
function editUser(id) {
  const userId = legacyId(id);
  const found = state.users.find((item) => legacyId(item.id) === userId && userId > 0);
  const u = found ? (normalizeStoredUser(found) || found) : null;
  if (!u) { toast('Chưa có dữ liệu tài khoản, bấm Làm mới rồi thử lại', true); return; }
  const role = canonicalRole(u.role) || 'trainer';
  openModal('Sửa tài khoản', `<input type="hidden" name="expected_version" value="${nonnegativeInt(u.version)}" /><label>Họ tên<input name="full_name" value="${esc(cleanLegacyText(u.full_name))}" /></label><label>Vai trò<select name="role"><option value="staff" ${role === 'staff' ? 'selected' : ''}>Nhân viên</option><option value="trainer" ${role === 'trainer' ? 'selected' : ''}>PT</option><option value="admin" ${role === 'admin' ? 'selected' : ''}>Quản trị viên</option></select></label><label class="full">Mật khẩu mới (để trống nếu không đổi)<input name="password" type="password" autocomplete="new-password" /></label><p class="device-info full">Quản trị viên: mọi quyền. Nhân viên: hội viên, gói, thu tiền, điểm danh; không xem được tài khoản và chi phí. PT: chỉ xem lịch dạy và điểm danh, không xem tiền.</p><label class="checkbox full"><input name="is_active" type="checkbox" ${userIsActive(u.is_active) ? 'checked' : ''} /> Đang dùng</label>`, (data) => api(`/api/users/${userId}`, { method: 'PUT', body: JSON.stringify({ ...data, is_active: data.is_active === 'on' || data.is_active === true }) }));
}

function freezeSubscription(id) {
  const s = state.subscriptions.find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0);
  if (!s) { toast('Chưa có dữ liệu gói, bấm Làm mới rồi thử lại', true); return; }
  openModal('Bảo lưu gói', `<label>Số ngày bảo lưu<input name="days" type="number" min="1" required /></label><label>Lý do<input name="reason" placeholder="Đi công tác, chấn thương..." /></label><p class="device-info full">Trong thời gian bảo lưu hội viên không check-in được; ngày hết hạn tự cộng thêm số ngày bảo lưu.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${legacyId(id)}/freeze`, { method: 'POST', body: JSON.stringify({ days: Number(data.days), reason: data.reason }) });
    scheduleAfterModal(() => openMemberDetail(result.member_id));
    return result;
  });
}
async function resumeSubscription(id) { if (!state.subscriptions.some((s) => legacyId(s.id) === legacyId(id) && legacyId(id) > 0)) { toast('Chưa có dữ liệu gói, bấm Làm mới rồi thử lại', true); return; } await runActionOnce(`resume-subscription-${legacyId(id)}`, async () => { const token = state.token; const capturedModalSeq = state.modalSeq; try { const result = await api(`/api/subscriptions/${legacyId(id)}/resume`, { method: 'POST', body: '{}' }); if (state.token !== token) return; await reloadAfterAction('Đã mở bảo lưu'); if (state.token === token && state.modalSeq === capturedModalSeq) openMemberDetail(result.member_id); } catch (error) { if (state.token === token) toast(error.message, true); } }); }
function cancelSubscription(id) {
  const s = state.subscriptions.find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0);
  if (!s) { toast('Chưa có dữ liệu gói, bấm Làm mới rồi thử lại', true); return; }
  openModal('Hủy gói & hoàn tiền', `<label class="full">Lý do hủy<input name="reason" /></label><p class="device-info full">App tự tính phần đã dùng theo ngày/buổi; phần tiền đã trả vượt phần đã dùng sẽ ghi hoàn tiền và hủy hóa đơn.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${legacyId(id)}/cancel`, { method: 'POST', body: JSON.stringify({ reason: data.reason }) });
    scheduleAfterModal(() => { toast(`Đã hủy gói, hoàn ${money(result.refund_vnd || 0)}`); openMemberDetail(result.member_id); });
    return result;
  });
}
function transferSubscription(id) {
  const s = state.subscriptions.find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0);
  if (!s) { toast('Chưa có dữ liệu gói, bấm Làm mới rồi thử lại', true); return; }
  // Người bán và hội viên bị khóa không nhận được gói: liệt kê cả
  // hai thì chọn mặc định người đầu danh sách là bị server từ chối.
  const eligible = state.members.filter((m) => legacyId(m.id) > 0 && legacyId(m.id) !== legacyId(s.member_id) && !(typeof memberLockedBool === 'function' ? memberLockedBool(m.is_locked) : legacyBool(m.is_locked)) && memberStatusValue(m) !== 'locked');
  if (!eligible.length) { toast('Chưa có hội viên khác nhận được gói này', true); return; }
  openModal('Chuyển nhượng gói', `<label class="full">Hội viên nhận<select name="to_member_id">${memberOptions('', eligible)}</select></label><p class="device-info full">Gói và hóa đơn chuyển sang hội viên nhận, giữ nguyên ngày hết hạn và số buổi còn lại.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${legacyId(id)}/transfer`, { method: 'POST', body: JSON.stringify({ to_member_id: legacyId(data.to_member_id) }) });
    scheduleAfterModal(() => openMemberDetail(result.member_id));
    return result;
  });
}

function renderActivePage() {
  switch (state.page) {
    case 'dashboard': renderDashboard().catch((e) => toast(e.message, true)); break;
    case 'members': renderMembers(); break;
    case 'plans': renderPlans(); break;
    case 'promotions': renderPromotions(); break;
    case 'subscriptions': renderSubscriptions(); break;
    case 'payments': renderPayments(); break;
    case 'checkins': renderCheckins(); renderKiosk(); break;
    case 'daytickets': renderDayTickets(); break;
    case 'pos': renderPos(); break;
    case 'reports': renderReports(); break;
    case 'users': renderUsers(); break;
    default: break;
  }
}

function renderAll() {
  applyRoleVisibility();
  renderBell();
  fillVietqrForm();
  const closeBtn = document.querySelector('#closeShopBtn');
  if (closeBtn) closeBtn.classList.toggle('hidden', canonicalRole(state.user?.role) === 'trainer');
  renderActivePage();
}

function showPage(page) {
  if (!pageMeta[page]) page = 'dashboard';
  // Nav đã ẩn theo vai trò nhưng chuông cũ/hàm toàn cục vẫn gọi thẳng
  // được: PT/vai trò lạ không vào trang tiền/bán hàng/báo cáo/tài
  // khoản, nhân viên không vào trang tài khoản (vòng 222).
  const pageRole = canonicalRole(state.user?.role);
  if ((pageRole !== 'admin' && pageRole !== 'staff'
        && ['payments', 'pos', 'reports', 'users', 'daytickets'].includes(page))
      || (pageRole === 'staff' && page === 'users')) page = 'dashboard';
  state.page = page;
  document.querySelectorAll('.nav').forEach((btn) => btn.classList.toggle('active', btn.dataset.page === page));
  document.querySelectorAll('.page').forEach((el) => el.classList.add('hidden'));
  $(`#${page}Page`)?.classList.remove('hidden');
  $('#pageTitle').textContent = pageMeta[page][0];
  $('#pageSubtitle').textContent = pageMeta[page][1];
  renderActivePage();
}

// Lịch chọn ngày tiếng Việt (2026-12-14, Sếp lệnh thay lịch native
// hiện December/thứ tiếng Anh/định dạng Mỹ khó hiểu): ô hiện
// dd/mm/yyyy, hidden cùng tên gốc giữ yyyy-mm-dd nên FormData,
// form.elements.<tên>.value và mọi code cũ đọc/gửi backend không
// đổi. Gõ tay dd/mm/yyyy vẫn được, kiểm tra ngày thật; ngày sinh
// không chọn tương lai, ô khác giữ min/max cũ nếu có.
function makeIsoDate(year, month, day) {
  const y = Number(year); const m = Number(month); const d = Number(day);
  if (!Number.isInteger(y) || !Number.isInteger(m) || !Number.isInteger(d)) return '';
  if (y < 1 || y > 9999 || m < 1 || m > 12 || d < 1 || d > 31) return '';
  const date = new Date(Date.UTC(y, m - 1, d));
  date.setUTCFullYear(y);
  if (date.getUTCFullYear() !== y || date.getUTCMonth() !== m - 1
      || date.getUTCDate() !== d) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${String(y).padStart(4, '0')}-${pad(m)}-${pad(d)}`;
}
function isoDateParts(iso) {
  const match = String(iso ?? '').trim().match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!match || makeIsoDate(match[1], match[2], match[3]) !== match[0]) return null;
  return { year: Number(match[1]), month: Number(match[2]), day: Number(match[3]) };
}
function formatDateDisplay(iso) {
  const parts = isoDateParts(iso);
  if (!parts) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${pad(parts.day)}/${pad(parts.month)}/${String(parts.year).padStart(4, '0')}`;
}
function parseDateDisplay(text) {
  // Nhận dd/mm/yyyy (kể cả d/m/yyyy, dấu - hoặc .), yyyy-mm-dd dán
  // từ nơi khác và 8 chữ số liền ddmmyyyy; ngày không tồn tại
  // (31/04, 29/02 năm không nhuận) trả rỗng để chặn lưu.
  // Dán từ tài liệu: khoảng trắng quanh dấu ngăn và chữ số
  // full-width (０１/０２/２０２６) là cùng một ngày.
  const value = String(text ?? '').trim()
    .replace(/[０-９]/g, (ch) => String(ch.charCodeAt(0) - 0xFF10));
  if (!value) return '';
  let match = value.match(/^(\d{1,2})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{4})$/);
  if (match) return makeIsoDate(match[3], match[2], match[1]);
  match = value.match(/^(\d{4})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{1,2})$/);
  if (match) return makeIsoDate(match[1], match[2], match[3]);
  match = value.match(/^(\d{4})(\d{2})(\d{2})$/);
  if (match && Number(match[1]) >= 1900 && Number(match[1]) <= 2100) {
    return makeIsoDate(match[1], match[2], match[3]);
  }
  match = value.match(/^(\d{2})(\d{2})(\d{4})$/);
  if (match) return makeIsoDate(match[3], match[2], match[1]);
  return '';
}
function maskDateDisplayText(text) {
  // Gõ liền 8 chữ số tự chèn dấu / thành dd/mm/yyyy.
  const digits = String(text ?? '').replace(/\D/g, '');
  // Hơn 8 chữ số liền là gõ/dán thừa: giữ nguyên để báo ngày không
  // hợp lệ, không cắt cụt thành một ngày hợp lệ khác.
  if (digits.length > 8) return digits;
  // Dán yyyymmdd từ Excel: 20260201 không mask thành 20/26/0201.
  if (digits.length === 8 && Number(digits.slice(0, 4)) >= 1900
      && Number(digits.slice(0, 4)) <= 2100
      && typeof makeIsoDate === 'function'
      && makeIsoDate(digits.slice(0, 4), digits.slice(4, 6), digits.slice(6))) {
    return `${digits.slice(6)}/${digits.slice(4, 6)}/${digits.slice(0, 4)}`;
  }
  if (digits.length <= 2) return digits;
  if (digits.length <= 4) return `${digits.slice(0, 2)}/${digits.slice(2)}`;
  return `${digits.slice(0, 2)}/${digits.slice(2, 4)}/${digits.slice(4)}`;
}
function datePickerTitle(year, month) {
  return `Tháng ${month} năm ${year}`;
}
function datePickerMonthGrid(year, month) {
  // 42 ô, tuần bắt đầu thứ Hai; ngày tháng kề hiện mờ vẫn chọn được.
  const first = new Date(year, month - 1, 1);
  first.setFullYear(year);
  const offset = (first.getDay() + 6) % 7;
  const cells = [];
  for (let i = 0; i < 42; i += 1) {
    const date = new Date(year, month - 1, 1 - offset + i);
    date.setFullYear(date.getFullYear());
    const iso = makeIsoDate(date.getFullYear(), date.getMonth() + 1, date.getDate());
    cells.push({ iso, day: date.getDate(), inMonth: date.getMonth() === month - 1 });
  }
  return cells;
}
function dateValueError(iso, minIso = '', maxIso = '') {
  if (!iso) return '';
  if (minIso && iso < minIso) return `Ngày phải từ ${formatDateDisplay(minIso)} trở đi.`;
  if (maxIso && iso > maxIso) return `Ngày không được sau ${formatDateDisplay(maxIso)}.`;
  return '';
}
function dateFieldLimits(display) {
  const today = localDateText(new Date());
  const resolve = (value) => (value === 'today' ? today : (isoDateParts(value) ? value : ''));
  return {
    min: resolve(display?.dataset?.dateMin || ''),
    max: resolve(display?.dataset?.dateMax || ''),
  };
}
function syncDateFieldFromDisplay(display, normalize = false) {
  const hidden = display?._qlgymDateHidden;
  if (!hidden) return true;
  const text = String(display.value || '').trim();
  let error = '';
  if (!text) {
    hidden.value = '';
  } else {
    const iso = parseDateDisplay(text);
    if (!iso) {
      hidden.value = '';
      error = 'Ngày không hợp lệ. Nhập theo dạng dd/mm/yyyy, ví dụ 09/12/2026.';
    } else {
      hidden.value = iso;
      const limits = dateFieldLimits(display);
      error = dateValueError(iso, limits.min, limits.max);
      if (normalize && !error) display.value = formatDateDisplay(iso);
    }
  }
  if (typeof display.setCustomValidity === 'function') display.setCustomValidity(error);
  display.classList?.toggle('date-invalid', Boolean(error));
  return !error;
}
function setDateFieldValue(field, iso, fireChange = false) {
  // Code cũ gán form.elements.from.value = 'yyyy-mm-dd': nhận cả ô
  // hidden lẫn ô hiện, đồng bộ hai ô để màn hình luôn dd/mm/yyyy.
  if (!field) return;
  const display = field._qlgymDateDisplay || (field._qlgymDateHidden ? field : null);
  if (!display) { field.value = iso || ''; return; }
  const hidden = display._qlgymDateHidden;
  const validIso = isoDateParts(iso) ? iso : '';
  hidden.value = validIso;
  display.value = formatDateDisplay(validIso);
  const limits = dateFieldLimits(display);
  const error = dateValueError(validIso, limits.min, limits.max);
  if (typeof display.setCustomValidity === 'function') display.setCustomValidity(error);
  display.classList?.toggle('date-invalid', Boolean(error));
  display.dataset.dateIso = validIso;
  if (fireChange && typeof display.dispatchEvent === 'function'
      && typeof Event === 'function') {
    display.dispatchEvent(new Event('input', { bubbles: true }));
    display.dispatchEvent(new Event('change', { bubbles: true }));
  }
}
function validateDateFields(root) {
  if (!root || typeof root.querySelectorAll !== 'function') return true;
  let firstInvalid = null;
  root.querySelectorAll('input[data-date-enhanced]').forEach((display) => {
    const before = display._qlgymDateHidden?.value || '';
    if (!syncDateFieldFromDisplay(display, true) && !firstInvalid) firstInvalid = display;
    // Enter trong ô ngày submit không qua blur: hidden vừa đổi thì
    // phát change như blur để preview (khuyến mại/hết hạn) cập nhật
    // trước khi đọc FormData, không lưu theo preview cũ.
    const after = display._qlgymDateHidden?.value || '';
    if (after !== before && typeof display.dispatchEvent === 'function'
        && typeof Event === 'function') {
      display.dispatchEvent(new Event('change', { bubbles: true }));
    }
    if (display.dataset) display.dataset.dateIso = after;
  });
  if (firstInvalid) {
    firstInvalid.focus?.();
    firstInvalid.reportValidity?.();
    return false;
  }
  return true;
}
let datePickerState = null;
let datePickerEl = null;
function ensureDatePickerEl() {
  if (datePickerEl) return datePickerEl;
  const el = document.createElement('div');
  el.className = 'date-picker hidden';
  el.setAttribute('role', 'dialog');
  el.setAttribute('aria-label', 'Chọn ngày');
  document.body.appendChild(el);
  datePickerEl = el;
  document.addEventListener('mousedown', (event) => {
    if (!datePickerState) return;
    if (el.contains(event.target) || datePickerState.wrap.contains(event.target)) return;
    closeDatePicker();
  }, true);
  document.addEventListener('keydown', (event) => {
    // Esc đóng lịch trước, không đóng luôn modal phía dưới.
    if (datePickerState && event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      const display = datePickerState.display;
      closeDatePicker();
      display.focus?.();
    }
  }, true);
  const reposition = () => { if (datePickerState) positionDatePicker(); };
  window.addEventListener('resize', reposition);
  window.addEventListener('scroll', reposition, true);
  return el;
}
function positionDatePicker() {
  if (!datePickerState || !datePickerEl) return;
  const rect = datePickerState.wrap.getBoundingClientRect();
  const width = Math.min(324, window.innerWidth - 16);
  datePickerEl.style.width = `${width}px`;
  const height = datePickerEl.offsetHeight;
  const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
  let top = rect.bottom + 6;
  if (top + height > window.innerHeight - 8 && rect.top - height - 6 >= 8) {
    top = rect.top - height - 6;
  } else if (top + height > window.innerHeight - 8) {
    top = Math.max(8, window.innerHeight - height - 8);
  }
  datePickerEl.style.left = `${left}px`;
  datePickerEl.style.top = `${top}px`;
}
function closeDatePicker() {
  if (datePickerState?.display) {
    datePickerState.display.setAttribute('aria-expanded', 'false');
  }
  datePickerState = null;
  datePickerEl?.classList.add('hidden');
}
function chooseDateValue(iso) {
  if (!datePickerState) return;
  const { display } = datePickerState;
  setDateFieldValue(display, iso, true);
  closeDatePicker();
  display.focus?.();
}
function renderDatePicker() {
  if (!datePickerState) return;
  const el = ensureDatePickerEl();
  const state = datePickerState;
  const limits = dateFieldLimits(state.display);
  const today = localDateText(new Date());
  const selected = state.display._qlgymDateHidden?.value || '';
  if (state.mode === 'jump') {
    const months = Array.from({ length: 12 }, (_, i) => i + 1).map((month) => {
      const iso = makeIsoDate(state.jumpYear, month, 1);
      const monthEnd = makeIsoDate(state.jumpYear, month,
        new Date(state.jumpYear, month, 0).getDate());
      const disabled = (limits.min && monthEnd < limits.min)
        || (limits.max && iso > limits.max);
      const current = month === state.viewMonth && state.jumpYear === state.viewYear;
      return `<button type="button" class="date-picker-month${current ? ' current' : ''}" data-date-month="${month}" ${disabled ? 'disabled' : ''}>Tháng ${month}</button>`;
    }).join('');
    el.innerHTML = `
      <div class="date-picker-head">
        <button type="button" class="date-picker-nav" data-date-action="back" aria-label="Quay lại lịch">‹</button>
        <span class="date-picker-title-static">Chọn tháng, năm</span>
        <span class="date-picker-nav-spacer"></span>
      </div>
      <div class="date-picker-year-row">
        <button type="button" class="date-picker-nav" data-date-action="year-10" aria-label="Lùi 10 năm">«</button>
        <button type="button" class="date-picker-nav" data-date-action="year-1" aria-label="Năm trước">‹</button>
        <input class="date-picker-year" type="number" inputmode="numeric" min="1900" max="2100" value="${state.jumpYear}" aria-label="Năm" />
        <button type="button" class="date-picker-nav" data-date-action="year+1" aria-label="Năm sau">›</button>
        <button type="button" class="date-picker-nav" data-date-action="year+10" aria-label="Tiến 10 năm">»</button>
      </div>
      <div class="date-picker-months">${months}</div>
      <p class="date-picker-hint">Gõ năm sinh (ví dụ 1990) rồi chọn tháng.</p>`;
  } else {
    const weekdays = ['Hai', 'Ba', 'Tư', 'Năm', 'Sáu', 'Bảy', 'CN']
      .map((label, i) => `<span class="${i === 6 ? 'sunday' : ''}" title="${i === 6 ? 'Chủ nhật' : `Thứ ${label.toLowerCase()}`}">${label}</span>`).join('');
    const days = datePickerMonthGrid(state.viewYear, state.viewMonth).map((cell) => {
      const disabled = (limits.min && cell.iso < limits.min)
        || (limits.max && cell.iso > limits.max);
      const classes = ['date-picker-day',
        cell.inMonth ? '' : 'outside',
        cell.iso === today ? 'today' : '',
        cell.iso === selected ? 'selected' : ''].filter(Boolean).join(' ');
      const parts = isoDateParts(cell.iso);
      return `<button type="button" class="${classes}" data-date-iso="${cell.iso}" ${disabled ? 'disabled' : ''} aria-label="Ngày ${parts.day} tháng ${parts.month} năm ${parts.year}" aria-pressed="${cell.iso === selected}">${cell.day}</button>`;
    }).join('');
    const viewIso = makeIsoDate(state.viewYear, state.viewMonth, 1);
    const viewEnd = makeIsoDate(state.viewYear, state.viewMonth,
      new Date(state.viewYear, state.viewMonth, 0).getDate());
    const prevDisabled = limits.min && viewIso <= limits.min;
    const nextDisabled = limits.max && viewEnd >= limits.max;
    const todayDisabled = dateValueError(today, limits.min, limits.max) !== '';
    el.innerHTML = `
      <div class="date-picker-head">
        <button type="button" class="date-picker-nav" data-date-action="prev" aria-label="Tháng trước" ${prevDisabled ? 'disabled' : ''}>‹</button>
        <button type="button" class="date-picker-title" data-date-action="jump" aria-label="Chọn tháng, năm nhanh">${datePickerTitle(state.viewYear, state.viewMonth)} <span aria-hidden="true">▾</span></button>
        <button type="button" class="date-picker-nav" data-date-action="next" aria-label="Tháng sau" ${nextDisabled ? 'disabled' : ''}>›</button>
      </div>
      <div class="date-picker-weekdays" aria-hidden="true">${weekdays}</div>
      <div class="date-picker-days">${days}</div>
      <div class="date-picker-foot">
        <button type="button" class="date-picker-clear" data-date-action="clear">Xóa</button>
        <button type="button" class="date-picker-today" data-date-action="today" ${todayDisabled ? 'disabled' : ''}>Hôm nay</button>
      </div>`;
  }
  el.classList.remove('hidden');
  el.querySelectorAll('[data-date-iso]').forEach((button) => {
    button.addEventListener('click', () => chooseDateValue(button.dataset.dateIso));
    button.addEventListener('keydown', (event) => {
      const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[event.key];
      if (!step) return;
      event.preventDefault();
      const parts = isoDateParts(button.dataset.dateIso);
      const target = new Date(parts.year, parts.month - 1, parts.day + step);
      const iso = makeIsoDate(target.getFullYear(), target.getMonth() + 1, target.getDate());
      const limitsNow = dateFieldLimits(state.display);
      if (dateValueError(iso, limitsNow.min, limitsNow.max)) return;
      state.viewYear = target.getFullYear();
      state.viewMonth = target.getMonth() + 1;
      renderDatePicker();
      el.querySelector(`[data-date-iso="${iso}"]`)?.focus();
    });
  });
  el.querySelectorAll('[data-date-month]').forEach((button) => {
    button.addEventListener('click', () => {
      state.viewYear = state.jumpYear;
      state.viewMonth = Number(button.dataset.dateMonth);
      state.mode = 'days';
      renderDatePicker();
    });
  });
  const yearInput = el.querySelector('.date-picker-year');
  if (yearInput) {
    const applyYear = () => {
      const year = Math.max(1900, Math.min(2100, Number(yearInput.value) || state.jumpYear));
      if (year !== state.jumpYear) { state.jumpYear = year; renderDatePicker(); }
    };
    yearInput.addEventListener('change', applyYear);
    yearInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') { event.preventDefault(); applyYear(); }
    });
  }
  el.querySelectorAll('[data-date-action]').forEach((button) => {
    button.addEventListener('click', () => {
      const action = button.dataset.dateAction;
      if (action === 'prev' || action === 'next') {
        const shift = action === 'prev' ? -1 : 1;
        const next = new Date(state.viewYear, state.viewMonth - 1 + shift, 1);
        state.viewYear = next.getFullYear();
        state.viewMonth = next.getMonth() + 1;
        renderDatePicker();
        el.querySelector(`[data-date-action="${action}"]`)?.focus();
      } else if (action === 'jump') {
        state.mode = 'jump';
        state.jumpYear = state.viewYear;
        renderDatePicker();
        const input = el.querySelector('.date-picker-year');
        input?.focus();
        input?.select?.();
      } else if (action === 'back') {
        state.mode = 'days';
        renderDatePicker();
      } else if (action.startsWith('year')) {
        const delta = Number(action.slice(4));
        state.jumpYear = Math.max(1900, Math.min(2100, state.jumpYear + delta));
        renderDatePicker();
      } else if (action === 'clear') {
        chooseDateValue('');
      } else if (action === 'today') {
        chooseDateValue(localDateText(new Date()));
      }
    });
  });
  positionDatePicker();
}
function openDatePicker(display, focusDay = false) {
  if (datePickerState?.display === display) {
    if (focusDay) {
      const selected = display._qlgymDateHidden?.value || localDateText(new Date());
      datePickerEl?.querySelector(`[data-date-iso="${selected}"]`)?.focus();
    }
    return;
  }
  closeDatePicker();
  const selected = display._qlgymDateHidden?.value || '';
  const limits = dateFieldLimits(display);
  let anchor = selected || localDateText(new Date());
  if (limits.max && anchor > limits.max) anchor = limits.max;
  if (limits.min && anchor < limits.min) anchor = limits.min;
  const parts = isoDateParts(anchor) || isoDateParts(localDateText(new Date()));
  datePickerState = {
    display,
    wrap: display.closest('.date-field') || display.parentNode,
    viewYear: parts.year,
    viewMonth: parts.month,
    jumpYear: parts.year,
    mode: 'days',
  };
  display.setAttribute('aria-expanded', 'true');
  renderDatePicker();
  if (focusDay) {
    const target = selected || localDateText(new Date());
    datePickerEl?.querySelector(`[data-date-iso="${target}"]`)?.focus();
  }
}
function enhanceDatePickers(root) {
  if (!root || typeof root.querySelectorAll !== 'function') return;
  root.querySelectorAll('input[data-date-picker]:not([data-date-enhanced])')
    .forEach((input) => {
      const name = input.name || '';
      const rawValue = String(input.value || '').trim();
      const initialIso = parseDateDisplay(rawValue);
      const wrap = document.createElement('span');
      wrap.className = 'date-field';
      input.parentNode?.insertBefore(wrap, input);
      wrap.appendChild(input);
      const hidden = document.createElement('input');
      hidden.type = 'hidden';
      hidden.name = name;
      hidden.className = 'date-value';
      hidden.value = initialIso;
      const toggle = document.createElement('button');
      toggle.type = 'button';
      toggle.className = 'date-toggle';
      toggle.setAttribute('aria-label', 'Mở lịch chọn ngày');
      toggle.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4.5" width="18" height="17" rx="3"/><line x1="3" y1="9.5" x2="21" y2="9.5"/><line x1="8" y1="2.5" x2="8" y2="6.5"/><line x1="16" y1="2.5" x2="16" y2="6.5"/></svg>';
      wrap.appendChild(toggle);
      wrap.appendChild(hidden);
      if (input.getAttribute('min')) input.dataset.dateMin = input.getAttribute('min');
      if (input.getAttribute('max')) input.dataset.dateMax = input.getAttribute('max');
      input.removeAttribute('min');
      input.removeAttribute('max');
      if (name === 'birth_date' && !input.dataset.dateMax) input.dataset.dateMax = 'today';
      input.type = 'text';
      input.removeAttribute('name');
      input.classList.add('date-display');
      input.placeholder = 'dd/mm/yyyy';
      input.autocomplete = 'off';
      input.inputMode = 'numeric';
      input.dataset.dateEnhanced = '1';
      input.dataset.dateName = name;
      input.dataset.dateIso = initialIso;
      input.setAttribute('aria-haspopup', 'dialog');
      input.setAttribute('aria-expanded', 'false');
      input.value = initialIso ? formatDateDisplay(initialIso) : rawValue;
      input._qlgymDateHidden = hidden;
      hidden._qlgymDateDisplay = input;
      syncDateFieldFromDisplay(input);
      input.addEventListener('input', () => {
        const caretAtEnd = input.selectionStart === input.value.length;
        if (caretAtEnd && /^\d+$/.test(input.value)) {
          input.value = maskDateDisplayText(input.value);
        }
        syncDateFieldFromDisplay(input);
      });
      input.addEventListener('blur', () => {
        const before = input.dataset.dateIso || '';
        syncDateFieldFromDisplay(input, true);
        input.dataset.dateIso = hidden.value;
        if (hidden.value !== before
            && typeof Event === 'function') {
          input.dispatchEvent(new Event('change', { bubbles: true }));
        }
      });
      input.addEventListener('click', () => openDatePicker(input));
      input.addEventListener('keydown', (event) => {
        if (event.key === 'ArrowDown' && !datePickerState) {
          event.preventDefault();
          openDatePicker(input, true);
        }
      });
      toggle.addEventListener('click', (event) => {
        event.preventDefault();
        if (datePickerState?.display === input) closeDatePicker();
        else { openDatePicker(input); input.focus?.(); }
      });
    });
}

let modalSeq = 0;
let modalSaving = false;
function scheduleAfterModal(fn, delayMs = 350) {
  // Hẹn mở hồ sơ/QR/gắn mặt sau khi lưu: chỉ mở khi modal vừa lưu đã
  // đóng và người dùng chưa mở form khác, tránh ghi đè form đang gõ.
  const capturedSeq = modalSeq;
  const token = state.token;
  const run = () => {
    if (!token || state.token !== token) return; // đăng xuất/đăng nhập lại lúc chờ: không mở modal phiên cũ
    if (modalSeq > capturedSeq + 1) return;
    if (!$('#modal')?.classList.contains('hidden')) { setTimeout(run, 100); return; }
    fn();
  };
  setTimeout(run, delayMs);
}
function openModal(title, fieldsHtml, onSubmit, showSubmit = true) {
  // Modal mới thay modal cũ (bấm toast quét mặt/hồ sơ lúc đang chờ QR
  // hay đăng ký mặt): dọn tác dụng phụ của modal cũ như closeModal,
  // kẻo poll QR về sau đóng modal mới, kết quả quét cũ ghi đè
  // form đang gõ, mặt lạ tự gắn cho hội viên không còn chờ nữa.
  state.pendingFaceMemberId = null;
  state.pendingFaceModalSeq = null;
  state.pendingNewMemberFaceSeq = null;
  if (typeof stopScannerLive === 'function') stopScannerLive();
  if (typeof vietqrSeq !== 'undefined') {
    vietqrSeq++;
    if (typeof vietqrTimer !== 'undefined' && vietqrTimer) { clearInterval(vietqrTimer); vietqrTimer = null; }
    if (typeof vietqrRefreshTimer !== 'undefined' && vietqrRefreshTimer) { clearTimeout(vietqrRefreshTimer); vietqrRefreshTimer = null; }
  }
  if (typeof closeDatePicker === 'function') closeDatePicker();
  const myModalSeq = ++modalSeq;
  state.modalSeq = myModalSeq;
  $('#modalTitle').textContent = title;
  const form = $('#modalForm');
  form.innerHTML = `<div class="form-grid">${fieldsHtml}</div>${showSubmit ? '<div class="modal-actions"><button class="secondary" type="button" onclick="closeModal()">Đóng</button><button class="primary" type="submit">Lưu thông tin</button></div>' : ''}`;
  if (typeof enhanceDatePickers === 'function') enhanceDatePickers(form);
  $('#modal').classList.remove('hidden');
  form.querySelectorAll('[data-money]').forEach((input) => {
    formatMoneyInput(input);
    input.addEventListener('input', () => formatMoneyInput(input));
    // Bấm vào ô giá đã có số cũ là chọn hết: gõ giá mới thay hẳn,
    // không chèn thêm chữ số vào giá cũ (400000 thành 440000).
    input.addEventListener('focus', () => { try { input.select(); } catch { /* bỏ qua */ } });
  });
  form.querySelector('input:not([type="hidden"]), select, textarea')?.focus();
  let saving = false;
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (typeof validateDateFields === 'function' && !validateDateFields(form)) return;
    if (saving) return;
    // Đóng modal lúc đang lưu rồi mở form khác lưu tiếp là lưu trùng
    // (thu tiền hai lần): một lượt lưu modal tại một thời điểm.
    if (modalSaving) { toast('Đang lưu thông tin trước, chờ một chút rồi lưu tiếp', true); return; }
    saving = true;
    modalSaving = true;
    const saveToken = state.token;
    const saveButton = form.querySelector('button[type="submit"]');
    if (saveButton) { saveButton.disabled = true; saveButton.textContent = 'Đang lưu...'; }
    const data = Object.fromEntries(new FormData(form).entries());
    form.querySelectorAll('[data-money]').forEach((input) => { data[input.name] = moneyDigits(input.value); });
    document.querySelectorAll('#modalForm input[type="checkbox"]').forEach((input) => { data[input.name] = input.checked; });
    let submitResult;
    try { submitResult = await onSubmit(data); }
    catch (error) { if (state.token === saveToken) toast(error.message, true); saving = false; modalSaving = false; if (saveButton) { saveButton.disabled = false; saveButton.textContent = 'Lưu thông tin'; } return; }
    // Đăng xuất (hoặc đổi phiên) lúc đang lưu: kết quả phiên cũ không
    // đóng modal/tải lại/toast trên màn đăng nhập hay phiên người sau.
    if (submitResult && submitResult.keepOpen) {
      saving = false;
      modalSaving = false;
      if (saveButton) { saveButton.disabled = false; saveButton.textContent = 'Lưu thông tin'; }
      return;
    }
    if (state.token === saveToken) {
      if (myModalSeq === modalSeq) closeModal();
      try { await loadAll(); if (state.token === saveToken) toast('Đã lưu thành công'); }
      catch { if (state.token === saveToken) toast('Đã lưu, nhưng tải lại dữ liệu lỗi — bấm Làm mới để xem bản mới nhất', true); }
    }
    saving = false;
    modalSaving = false;
    if (saveButton) { saveButton.disabled = false; saveButton.textContent = 'Lưu thông tin'; }
  };
}

function closeModal() {
  if (typeof closeDatePicker === 'function') closeDatePicker();
  if (state.pendingFaceEventId != null) {
    state.consumedFaceEvents = state.consumedFaceEvents || new Set();
    state.consumedFaceEvents.add(legacyId(state.pendingFaceEventId));
    state.pendingFaceEventId = null;
  }
  modalSeq++;
  state.modalSeq = modalSeq;
  // Đóng modal đăng ký mặt là hủy chờ gắn mặt: lượt lạ quét sau đó
  // không tự gắn cho hội viên này nữa.
  state.pendingFaceMemberId = null;
  state.pendingFaceModalSeq = null;
  state.pendingNewMemberFaceSeq = null;
  vietqrSeq++;
  if (vietqrTimer) { clearInterval(vietqrTimer); vietqrTimer = null; }
  if (vietqrRefreshTimer) { clearTimeout(vietqrRefreshTimer); vietqrRefreshTimer = null; }
  clearTimeout(state.scannerResultTimer);
  clearTimeout(state.scannerNoticeTimer);
  if (typeof stopScannerLive === 'function') stopScannerLive();
  document.querySelector('.modal-card')?.classList.remove('wide');
  $('#modal').classList.add('hidden');
}

function memberOptions(selected = '', members = state.members) { return members.map((m) => `<option value="${legacyId(m.id)}" ${legacyId(m.id) === legacyId(selected) && legacyId(selected) > 0 ? 'selected' : ''}>${esc(cleanLegacyText(m.full_name) || 'Hội viên không tên')} (${esc(cleanLegacyText(m.code))})</option>`).join(''); }
function planOptions(selected = '') { return state.plans.filter((p) => planIsActive(p)).map((p) => `<option value="${legacyId(p.id)}" ${legacyId(p.id) === legacyId(selected) && legacyId(selected) > 0 ? 'selected' : ''}>${esc(planDisplayName(p))} - ${money(p.price_vnd)}</option>`).join(''); }
function invoiceOptions(selected = '') { return state.invoices.filter((i) => invoiceDebt(i) > 0).map((i) => `<option value="${legacyId(i.id)}" ${legacyId(i.id) === legacyId(selected) && legacyId(selected) > 0 ? 'selected' : ''}>${esc(invoiceCodeText(i.code, i.id))} · ${esc(cleanLegacyText(i.member_name))} - còn nợ ${money(invoiceDebt(i))}</option>`).join(''); }
function promotionAudienceLabel(promotion) {
  const appliesTo = promotionAppliesTo(promotion);
  if (appliesTo === 'new_member') return 'thành viên mới';
  if (appliesTo === 'renewal') return 'gia hạn';
  if (appliesTo === 'all') return 'mọi đăng ký';
  return 'đối tượng không hợp lệ';
}
function memberIsNew(memberId) {
  if (!memberId) return true;
  // Người bán đã chuyển nhượng gói không còn gói nào trong
  // state.subscriptions nhưng server vẫn tính đã từng đăng ký:
  // cờ has_previous_subscription của API là nguồn đúng.
  const member = (state.members || []).find((m) => legacyId(m.id) === legacyId(memberId) && legacyId(memberId) > 0);
  if (member && member.has_previous_subscription !== null && member.has_previous_subscription !== undefined) {
    return !legacyBool(member.has_previous_subscription);
  }
  return !state.subscriptions.some((s) => legacyId(s.member_id) === legacyId(memberId) && legacyId(memberId) > 0);
}
function eligiblePromotions(memberId = '', planId = '', keepPromotionId = '') {
  const isNew = memberIsNew(memberId);
  return state.promotions.filter((p) => {
    if (promotionStatusValue(p) !== 'active') return false;
    // Loại ưu đãi/đối tượng lạ server coi inactive và từ chối áp
    // dụng: không đưa vào danh sách chọn/tự chọn tốt nhất.
    if (!['discount_percent', 'discount_fixed', 'bonus_days'].includes(promotionBenefitType(p))) return false;
    if (!['all', 'new_member', 'renewal'].includes(promotionAppliesTo(p))) return false;
    if (legacyId(p.plan_id) && legacyId(planId) && legacyId(p.plan_id) !== legacyId(planId)) return false;
    // Đổi gói giữ nguyên khuyến mại của chính gói cũ: suất của gói cũ
    // sắp nhả ra và đối tượng người mới đã hưởng từ đăng ký đầu, nên
    // chương trình đó vẫn chọn được dù đã hết suất.
    if (legacyId(keepPromotionId) && legacyId(p.id) === legacyId(keepPromotionId)) return true;
    if (legacyBool(p.usage_exhausted)) return false;
    const appliesTo = promotionAppliesTo(p);
    if (appliesTo === 'new_member' && !isNew) return false;
    if (appliesTo === 'renewal' && isNew) return false;
    return true;
  });
}
function promotionValue(promotion, plan) {
  if (!plan) return 0;
  const price = Math.max(promotionNumber(plan.price_vnd), 0);
  const benefitType = promotionBenefitType(promotion);
  // Số liệu đời cũ vượt trần/âm không làm preview phải thu âm; loại
  // lạ thật không được tính như tặng ngày.
  if (benefitType === 'discount_percent') return Math.round(price * Math.min(Math.max(promotionNumber(promotion.discount_value), 0), 100) / 100);
  if (benefitType === 'discount_fixed') return Math.min(Math.max(promotionNumber(promotion.discount_value), 0), price);
  if (benefitType !== 'bonus_days') return 0;
  return Math.round(price * Math.min(Math.max(promotionNumber(promotion.bonus_days), 0), 3650) / Math.max(nonnegativeInt(promotionNumber(plan.duration_months)) * 30, 1));
}
function bestPromotionId(memberId = '', planId = '', keepPromotionId = '') {
  const plan = state.plans.find((p) => legacyId(p.id) === legacyId(planId) && legacyId(planId) > 0);
  const eligible = eligiblePromotions(memberId, planId, keepPromotionId);
  if (!eligible.length) return '';
  return legacyId(eligible.slice().sort((a, b) => promotionValue(b, plan) - promotionValue(a, plan))[0].id);
}
function promotionOptions(selected = '', memberId = '', planId = '', keepPromotionId = '') {
  const startText = arguments[4] || '';
  const chosen = selected === '' ? bestPromotionId(memberId, planId, keepPromotionId) : selected;
  const plan = state.plans.find((p) => legacyId(p.id) === legacyId(planId) && legacyId(planId) > 0);
  const price = plan ? Math.max(promotionNumber(plan.price_vnd), 0) : 0;
  return `<option value="">Không áp dụng khuyến mại</option>` + eligiblePromotions(memberId, planId, keepPromotionId).map((p) => {
    const benefitType = promotionBenefitType(p);
    const total = benefitType === 'bonus_days' ? price : price - promotionValue(p, plan);
    const bonus = benefitType === 'bonus_days' ? nonnegativeInt(promotionNumber(p.bonus_days)) : 0;
    const end = plan ? subscriptionEndDate(startText || localDateText(new Date()), nonnegativeInt(promotionNumber(plan.duration_months)), bonus) : '';
    return `<option value="${legacyId(p.id)}" ${legacyId(p.id) === legacyId(chosen) && legacyId(chosen) > 0 ? 'selected' : ''}>${esc(promotionDisplayName(p))} - ${esc(promotionBenefit(p))} · Phải thu ${money(total)}${end ? ` · Hết hạn ${end}` : ''}</option>`;
  }).join('');
}
function manualBonusField() {
  return `<label>Tặng thêm ngày (tùy ý)<input name="manual_bonus_days" type="number" min="0" max="365" step="1" value="0" list="manualBonusOptions" oninput="refreshManualBonusPreview(this.form)" /><datalist id="manualBonusOptions"><option value="7" label="7 ngày"></option><option value="14" label="14 ngày"></option><option value="30" label="30 ngày"></option></datalist></label>`;
}
function manualBonusDays(form) {
  const value = Number(form?.elements?.manual_bonus_days?.value || 0);
  return Number.isInteger(value) && value > 0 ? Math.min(value, 365) : 0;
}
function refreshManualBonusPreview(form) {
  // Gõ ngày tặng tay là ngày hết hạn trong form cập nhật ngay.
  if (!form) return;
  if (form.elements.plan_id && document.querySelector('#subscriptionPreview')) updateSubscriptionPreview();
  else if (document.querySelector('#convertPreview')) updateConvertPreview(form, form.dataset?.convertMemberId || '');
  else if (document.querySelector('#changePreview')) updateChangePreview(form);
  else if (document.querySelector('#renewPreview')) updateRenewPreview(form.dataset?.renewMemberId || '', form.dataset?.renewSubscriptionId || '');
  else if (form.elements.plan_id) updateMemberPromoPreview(form);
}
function updateChangePreview(form) {
  // Đổi gói: hiện ngày hết hạn gói mới gồm ngày tặng khuyến mại +
  // tặng tay ngay khi gõ/đổi gói, như form đăng ký/gia hạn.
  const preview = document.querySelector('#changePreview');
  if (!preview || !form) return;
  const plan = state.plans.find((p) => legacyId(p.id) === legacyId(form.elements.plan_id?.value) && legacyId(form.elements.plan_id?.value) > 0);
  if (!plan) { preview.textContent = ''; return; }
  const promotion = state.promotions.find((p) => legacyId(p.id) === legacyId(form.elements.promotion_id?.value) && legacyId(form.elements.promotion_id?.value) > 0);
  const benefitType = promotion ? promotionBenefitType(promotion) : '';
  const bonus = (benefitType === 'bonus_days' ? nonnegativeInt(promotionNumber(promotion.bonus_days)) : 0) + manualBonusDays(form);
  const end = subscriptionEndDate(localDateText(new Date()), nonnegativeInt(promotionNumber(plan.duration_months)), bonus);
  preview.textContent = `Gói mới bắt đầu hôm nay · Hết hạn ${end}${bonus ? ` (gồm ${bonus} ngày tặng)` : ''} · Giá trị phần chưa dùng của gói cũ sẽ được trừ vào hóa đơn gói mới.`;
}
function updateConvertPreview(form, memberId) {
  // Khách vé ngày đăng ký gói: preview phải thu/hết hạn + tự điền
  // thanh toán luôn như form đăng ký thường.
  const preview = document.querySelector('#convertPreview');
  if (!preview || !form) return;
  const plan = state.plans.find((p) => legacyId(p.id) === legacyId(form.elements.plan_id?.value) && legacyId(form.elements.plan_id?.value) > 0);
  if (!plan) { preview.textContent = ''; return; }
  const promotion = state.promotions.find((p) => legacyId(p.id) === legacyId(form.elements.promotion_id?.value) && legacyId(form.elements.promotion_id?.value) > 0);
  const benefitType = promotion ? promotionBenefitType(promotion) : '';
  const bonus = (benefitType === 'bonus_days' ? nonnegativeInt(promotionNumber(promotion.bonus_days)) : 0) + manualBonusDays(form);
  const price = Math.max(promotionNumber(plan.price_vnd), 0);
  const total = promotion && benefitType !== 'bonus_days' ? price - promotionValue(promotion, plan) : price;
  const startText = legacyDateText(form.elements.start_date?.value) || localDateText(new Date());
  const end = subscriptionEndDate(startText, nonnegativeInt(promotionNumber(plan.duration_months)), bonus);
  const promoField = form.querySelector?.('#convertPromotionField');
  if (promoField) promoField.style.display = eligiblePromotions(memberId, plan.id).length ? '' : 'none';
  preview.textContent = `${promotion ? `Khuyến mại: ${promotionDisplayName(promotion)} · ${promotionBenefit(promotion)} · ` : 'Không áp dụng khuyến mại · '}Phải thu ${money(total)} · Hết hạn ${end}`;
  autofillPayAmount(form, 'paid_amount', total);
}
function planOptionsWithAll(selected = '', selectedLabel = '') {
  // Khuyến mại gắn gói đã xóa: gói không còn trong state.plans, thiếu
  // option thì select về "Tất cả gói" và lưu là mở rộng chương trình.
  const missing = legacyId(selected) && !state.plans.some((p) => legacyId(p.id) === legacyId(selected))
    ? `<option value="${legacyId(selected)}" selected>${esc(cleanLegacyText(selectedLabel) || 'Gói đã xóa')}</option>` : '';
  return `<option value="">Tất cả gói</option>` + missing + state.plans.map((p) => `<option value="${legacyId(p.id)}" ${legacyId(p.id) === legacyId(selected) && legacyId(selected) > 0 ? 'selected' : ''}>${esc(planDisplayName(p))}</option>`).join('');
}

function memberForm(member = {}, faceEvent = null) {
  return `
    <input type="hidden" name="expected_version" value="${member.version === null || member.version === undefined ? '' : nonnegativeInt(member.version)}" />
    <label>Họ tên<input name="full_name" value="${esc(cleanLegacyText(member.full_name))}" required /></label>
    <label>Số điện thoại<input name="phone" value="${esc(cleanLegacyText(member.phone))}" required /></label>
    <label>Ngày sinh<input name="birth_date" type="text" data-date-picker data-date-max="today" value="${esc(legacyDateText(member.birth_date))}" /></label>
    <div class="avatar-field full">
      <span id="memberAvatarPreview">${avatarHtml(member.full_name || '?', member.avatar_path, 'member-avatar large')}</span>
      <label>Ảnh mặt hội viên<small id="memberAvatarHint">${safeAvatarPath(member.avatar_path) ? `Ảnh đã nhận từ máy quét${faceEvent ? ` · Ảnh quét lúc ${esc(legacyDateTimeText(faceEvent.occurred_at || faceEvent.created_at).slice(11, 16))}` : ''}. Chỉ cần hỏi tên và số điện thoại rồi lưu.` : 'Bảo khách đưa mặt vào máy quét trước, ảnh sẽ tự nhảy vào đây. Chưa quét thì lưu xong app sẽ chờ quét.'}</small></label>
      ${faceEvent && !member.id ? `<button class="secondary small-btn" type="button" id="discardFaceBtn" onclick="discardPendingFace(${legacyId(faceEvent.id)})">Không phải người này — Xóa ảnh</button>` : ''}
      <input name="avatar_path" type="hidden" value="${esc(safeAvatarPath(member.avatar_path))}" />
    </div>
    <details class="full more-fields"><summary>Thông tin thêm (Email, Giới tính, Địa chỉ, Ghi chú)</summary><div class="form-grid">
      <label>Email<input name="email" value="${esc(typeof cleanEmailText === 'function' ? cleanEmailText(member.email) : cleanLegacyText(member.email))}" /></label>
      <label>Giới tính<input name="gender" value="${esc(cleanLegacyText(member.gender))}" placeholder="Nam/Nữ" /></label>
      <label class="full">Địa chỉ<input name="address" value="${esc(cleanLegacyText(member.address))}" /></label>
      <label class="full">Ghi chú<textarea name="note">${esc(cleanLegacyNote(member.note))}</textarea></label>
    </div></details>
    ${member.id ? '' : `<label>Gói tập đăng ký ngay<select name="plan_id" onchange="togglePaidAmount(this)"><option value="">Chưa chọn gói</option>${planOptions()}</select></label><div id="paidAmountField" class="full" style="display:none">${paymentChoiceFields('paid_amount')}</div><label id="memberPromotionField" style="display:none">Khuyến mại<select name="promotion_id" onchange="updateMemberPromoPreview(this.form)"></select></label>${manualBonusField()}<p id="memberPromoPreview" class="device-info full" style="display:none"></p><label>Cho tập thử (số ngày, 0 = không)<input name="trial_days" type="number" min="0" max="30" value="0" /></label>`}
    <label class="checkbox full"><input name="is_locked" type="checkbox" ${(typeof memberLockedBool === 'function' ? memberLockedBool(member.is_locked) : legacyBool(member.is_locked)) ? 'checked' : ''} /> Tạm khóa hội viên</label>`;
}
function paymentChoiceFields(amountName = 'paid_amount') {
  // Thanh toán luôn/Ghi nợ ngay trong form: khách đóng luôn thì Lưu
  // là xong, không vòng qua bước nợ; ghi nợ thì hóa đơn vào công nợ.
  return `<div class="full" id="paymentChoiceField">
    <label class="checkbox"><input type="radio" name="payment_mode" value="pay_now" checked onchange="togglePaymentChoice(this.form)" /> Thanh toán luôn</label>
    <label class="checkbox"><input type="radio" name="payment_mode" value="debt" onchange="togglePaymentChoice(this.form)" /> Ghi nợ</label>
    <label id="paymentMethodField">Phương thức<select name="payment_method"><option value="cash">Tiền mặt</option><option value="transfer">Chuyển khoản QR</option></select></label>
    <label id="paymentAmountField">Số tiền thanh toán<input name="${amountName}" data-money inputmode="numeric" placeholder="0" oninput="updatePayRemaining(this.form)" /></label>
    <p id="payRemainingHint" class="device-info full"></p>
  </div>`;
}
function updatePayRemaining(form) {
  const hint = form?.querySelector?.('#payRemainingHint');
  const input = form?.querySelector?.('#paymentAmountField input');
  if (!hint || !input) return;
  const total = Number(input.dataset?.autofill || 0);
  const amount = Number(moneyDigits(input.value || '')) || 0;
  if (!total || amount === total) { hint.textContent = ''; return; }
  hint.textContent = amount < total
    ? `Thu một phần: còn nợ ${money(total - amount)} sau khi lưu.`
    : `Thu thừa ${money(amount - total)}: app chỉ ghi đủ nợ, nhớ trả lại khách phần thừa.`;
}
function togglePaymentChoice(form) {
  if (!form) return;
  const mode = form.querySelector('input[name="payment_mode"]:checked')?.value || 'pay_now';
  const method = form.querySelector('#paymentMethodField');
  const amount = form.querySelector('#paymentAmountField');
  if (method) method.style.display = mode === 'debt' ? 'none' : '';
  if (amount) amount.style.display = mode === 'debt' ? 'none' : '';
}
function autofillPayAmount(form, amountName, total) {
  // Tự điền đủ số phải trả sau khuyến mại; lễ tân đã sửa tay số khác
  // (thu một phần) thì không ghi đè khi preview tính lại.
  const input = form?.elements?.[amountName];
  if (!input) return;
  const current = Number(moneyDigits(input.value || '')) || 0;
  const previous = Number(input.dataset?.autofill || 0);
  if (!current || current === previous) {
    input.value = total ? Number(total).toLocaleString('vi-VN') : '';
    if (input.dataset) input.dataset.autofill = String(total || 0);
  }
  if (typeof updatePayRemaining === 'function') updatePayRemaining(form);
}
async function settleInvoicePayment(subscriptionId, data, amountName = 'paid_amount') {
  // Thanh toán luôn: tiền mặt ghi thu đủ ngay (hóa đơn hết nợ),
  // chuyển khoản mở QR đúng số tiền sau khi lưu. Ghi nợ: không thu.
  const mode = data.payment_mode || 'pay_now';
  if (mode === 'debt') return 'debt';
  await loadAll().catch(() => {});
  let invoice = state.invoices.find((item) => legacyId(item.subscription_id) === legacyId(subscriptionId) && legacyId(subscriptionId) > 0);
  if (!invoice) {
    const invoices = await api('/api/invoices').catch(() => []);
    invoice = asObjectList(invoices).find((item) => legacyId(item.subscription_id) === legacyId(subscriptionId) && legacyId(subscriptionId) > 0);
  }
  if (!invoice || invoiceDebt(invoice) <= 0) return 'paid';
  const debt = invoiceDebt(invoice);
  // Ô tiền trống/0 là lễ tân chủ ý chưa thu: không tự thu đủ tiền
  // mặt. Form cũ không gửi ô tiền thì thu đủ như trước.
  const rawAmount = data[amountName];
  const amount = rawAmount === undefined || rawAmount === null
    ? debt : Number(moneyDigits(rawAmount || '0'));
  if (!amount) return 'unpaid';
  const payable = Math.min(amount, debt);
  if (data.payment_method === 'transfer') {
    // QR đúng số đã nhập (thu một phần), không mở QR đủ nợ.
    scheduleAfterModal(
      () => newPayment(legacyId(invoice.id), 'transfer', payable), 400);
    return 'qr';
  }
  await api('/api/payments', { method: 'POST', body: JSON.stringify({ invoice_id: legacyId(invoice.id), amount_vnd: payable, method: 'cash' }) });
  if (amount > debt) {
    const excess = amount - debt;
    scheduleAfterModal(() => toast(
      `Đã thu đủ, trả lại khách tiền thừa ${money(excess)}`), 450);
  }
  if (payable < debt) {
    scheduleAfterModal(() => newPayment(legacyId(invoice.id)), 400);
    return 'partial';
  }
  return 'paid';
}
function togglePaidAmount(select) {
  const form = select.closest('form');
  const field = form?.querySelector('#paidAmountField');
  if (field) field.style.display = select.value ? '' : 'none';
  // Thêm hội viên chọn gói là server tự áp dụng khuyến mại tốt nhất:
  // hiện trước chương trình + số tiền phải thu để ô Thu tiền ngay
  // không thu theo giá gốc khi khách được giảm giá/tặng ngày.
  const preview = form?.querySelector('#memberPromoPreview');
  if (!preview) return;
  const plan = state.plans.find((p) => legacyId(p.id) === legacyId(select.value) && legacyId(select.value) > 0);
  if (!plan) { preview.style.display = 'none'; preview.textContent = ''; return; }
  // Danh sách khuyến mại áp được cho lễ tân chọn, mặc định tốt
  // nhất; không có chương trình nào thì không hiện danh sách thừa.
  const promoField = form.querySelector('#memberPromotionField');
  const promoSelect = form.elements?.promotion_id;
  const eligible = eligiblePromotions('', plan.id);
  if (promoField) promoField.style.display = eligible.length ? '' : 'none';
  if (promoSelect) promoSelect.innerHTML = promotionOptions('', '', plan.id);
  updateMemberPromoPreview(form, select);
}
function updateMemberPromoPreview(form, planSelectOverride = null) {
  const preview = form?.querySelector('#memberPromoPreview');
  const planSelect = planSelectOverride || form?.elements?.plan_id;
  if (!preview || !planSelect) return;
  const plan = state.plans.find((p) => legacyId(p.id) === legacyId(planSelect.value) && legacyId(planSelect.value) > 0);
  if (!plan) { preview.style.display = 'none'; preview.textContent = ''; return; }
  const chosenId = form.elements?.promotion_id
    ? form.elements.promotion_id.value
    : bestPromotionId('', plan.id);
  const promotion = chosenId === '' || chosenId === undefined
    ? null
    : state.promotions.find((p) => legacyId(p.id) === legacyId(chosenId) && legacyId(chosenId) > 0);
  const benefitType = promotion ? promotionBenefitType(promotion) : '';
  const bonus = benefitType === 'bonus_days' ? nonnegativeInt(promotionNumber(promotion.bonus_days)) : 0;
  const price = Math.max(promotionNumber(plan.price_vnd), 0);
  const total = promotion && benefitType !== 'bonus_days'
    ? price - promotionValue(promotion, plan) : price;
  const manualBonus = manualBonusDays(form);
  const end = subscriptionEndDate(localDateText(new Date()), nonnegativeInt(promotionNumber(plan.duration_months)), bonus + manualBonus);
  preview.textContent = promotion
    ? `Khuyến mại: ${promotionDisplayName(promotion)} · ${promotionBenefit(promotion)}${manualBonus ? ` · Tặng thêm ${manualBonus} ngày` : ''} · Phải thu ${money(total)} · Hết hạn ${end}`
    : `Không áp dụng khuyến mại${manualBonus ? ` · Tặng thêm ${manualBonus} ngày` : ''} · Phải thu ${money(total)} · Hết hạn ${end}`;
  preview.style.display = '';
  // Thanh toán luôn tự điền đủ số phải trả sau khuyến mại: trước
  // đây ô Thu tiền ngay trống, điền thiếu là còn bước nợ rườm rà.
  autofillPayAmount(form, 'paid_amount', total);
}

let detailMember = null;
let memberDetailSeq = 0;
function showFaceEnroll(member) {
  if (!legacyId(member?.id)) { toast('Chưa có dữ liệu hội viên, bấm Làm mới rồi thử lại', true); return; }
  const hasFace = Boolean(cleanLegacyText(member.face_external_id));
  const code = cleanLegacyText(member.face_external_id)
    || cleanLegacyText(member.phone) || cleanLegacyText(member.code);
  const enrollHtml = typeof scannerWaitHtml === 'function'
    ? scannerWaitHtml({
      subtitle: `Bảo hội viên <strong>${esc(cleanLegacyText(member.full_name) || 'Hội viên không tên')}</strong> nhìn thẳng vào máy DAH-1017 để ${hasFace ? 'đăng ký lại mặt, mẫu mới thay mẫu cũ' : 'đăng ký mặt'}. Mã trên máy: <strong>${esc(code)}</strong>. Nhận được mã app tự gắn cho hội viên này và từ giờ quét là tự điểm danh.`,
      buttons: '<button class="secondary" type="button" onclick="closeModal()">Đóng</button>',
    })
    : '<div class="full"><p class="device-info">Bảo hội viên đưa mặt vào máy DAH-1017 để đăng ký mặt. App đang chờ, nhận được mã máy gửi về sẽ tự gắn cho hội viên này.</p></div>';
  openModal(hasFace ? 'Đăng ký lại mặt DAH-1017' : 'Đăng ký mặt DAH-1017',
    enrollHtml, async () => {}, false);
  // Đặt chờ gắn SAU openModal: openModal dọn pending của modal cũ.
  state.pendingFaceMemberId = legacyId(member.id);
  state.pendingFaceModalSeq = state.modalSeq;
  if (typeof startScannerLive === 'function') startScannerLive();
  // Gửi hồ sơ xuống máy + kích hoạt lấy mẫu cho đúng mã (best-effort,
  // máy không hỗ trợ thì hướng dẫn đăng ký trên máy theo mã).
  if (typeof api === 'function' && code) {
    api('/api/lan-device/enroll', { method: 'POST',
      body: JSON.stringify({ code, name: cleanLegacyText(member.full_name) }) })
      .then((result) => {
        if (state.pendingFaceMemberId === legacyId(member.id)
            && result?.message) toast(result.message);
      }).catch(() => {});
  }
}
function latestUnknownFace() {
  const cutoff = Date.now() - 120000;
  const found = state.faceEvents.find((event) => {
    // Mã chỉ toàn dấu không phải mặt lạ thật (như poll tự gắn): loại
    // để Thêm hội viên không vớ mã rác gắn cho người mới.
    if (faceResult(event) !== 'rejected' || !cleanLegacyText(event.external_member_id) || !/[\p{L}\p{N}]/u.test(faceCodeKey(event.external_member_id)) || (typeof isPlaceholderFaceCode === 'function' && isPlaceholderFaceCode(event.external_member_id))) return false;
    if (legacyId(event.member_id) && faceMemberExists(event)) return false;
    if (typeof isKnownFaceCode === 'function'
        && isKnownFaceCode(event.external_member_id)) return false;
    if (state.consumedFaceEvents?.has(event.id)
      || state.consumedFaceEvents?.has(legacyId(event.id))) return false;
    const when = Date.parse(legacyDateTimeText(event.occurred_at || event.created_at).replace(' ', 'T'));
    // Lượt ghi giờ tương lai xa (đồng hồ máy lệch) không phải lượt vừa
    // quét: ân hạn 10 phút như server, quá đó không tự gắn cho người mới.
    return Number.isFinite(when) && when >= cutoff && when <= Date.now() + 10 * 60 * 1000;
  });
  return found ? { ...found, external_member_id: faceCodeText(found.external_member_id) } : found;
}
async function createMemberWithPlan(data) {
  const createToken = state.token;
  const planId = data.plan_id;
  const paymentData = { payment_mode: data.payment_mode, payment_method: data.payment_method, paid_amount: data.paid_amount };
  const promotionId = data.promotion_id;
  const manualBonus = Number(data.manual_bonus_days || 0);
  delete data.promotion_id;
  delete data.manual_bonus_days;
  delete data.plan_id;
  delete data.paid_amount;
  delete data.payment_mode;
  delete data.payment_method;
  // Chọn gói đăng ký ngay thì gói thay thế tập thử: gửi kèm trial_days
  // chỉ đốt lượt tập thử duy nhất vào trial_until không dùng được.
  if (planId) delete data.trial_days;
  const member = await api('/api/members', { method: 'POST', body: JSON.stringify(data) });
  // Đăng xuất/đăng nhập lại lúc đang tạo: gói và thu tiền sau đó sẽ
  // chạy dưới token phiên mới, nhật ký ghi nhầm người mới — hủy hội
  // viên vừa tạo (như nhánh gói lỗi đã làm) rồi dừng, không tạo tiếp.
  if (state.token !== createToken) {
    await api(`/api/members/${member.id}`, { method: 'DELETE' }).catch(() => {});
    throw new Error('Phiên đăng nhập đã đổi, đã hủy thao tác đang làm dở');
  }
  if (planId) {
    let subscription;
    try {
      subscription = await api('/api/subscriptions', { method: 'POST', body: JSON.stringify({ member_id: member.id, plan_id: Number(planId), promotion_id: promotionId === '' || promotionId === undefined ? null : Number(promotionId), manual_bonus_days: manualBonus }) });
    } catch (error) {
      await api(`/api/members/${member.id}`, { method: 'DELETE' }).catch(() => {});
      throw error;
    }
    // Hội viên + gói đã tạo xong: tải lại lỗi không được báo như tạo
    // thất bại (lễ tân tạo lại sẽ trùng số điện thoại).
    if (state.token !== createToken) throw new Error('Phiên đăng nhập đã đổi, đã hủy thao tác đang làm dở');
    try {
      await settleInvoicePayment(subscription.id, paymentData, 'paid_amount');
    } catch (error) {
      // Gói đã đăng ký, chỉ thu tiền ngay hỏng: cảnh báo riêng sau khi
      // modal đóng, không báo tạo hội viên thất bại.
      if (state.token === createToken) scheduleAfterModal(() => toast(`Đã tạo hội viên và gói, nhưng thu tiền ngay lỗi: ${error.message} — thu lại ở trang Thanh toán`, true), 450);
    }
  }
  return member;
}
function discardPendingFace(eventId) {
  // Khách trước quét nhầm: bỏ ảnh/mã mặt chờ ngay, form về trạng
  // thái chờ khách thật quét lại trên máy quét; ảnh đã xóa không
  // hiện lại khi mở form lần sau (đánh dấu lượt đã dùng).
  state.consumedFaceEvents = state.consumedFaceEvents || new Set();
  state.consumedFaceEvents.add(legacyId(eventId));
  state.pendingFaceEventId = null;
  state.faceDiscarded = true;
  const form = $('#modalForm');
  if (form?.elements?.avatar_path) form.elements.avatar_path.value = '';
  const preview = $('#memberAvatarPreview');
  if (preview) preview.innerHTML = avatarHtml('?', '', 'member-avatar large');
  const hint = $('#memberAvatarHint');
  if (hint) hint.textContent = 'Đã xóa ảnh người trước. Bảo khách thật đưa mặt vào máy quét, ảnh mới sẽ tự nhảy vào đây.';
  $('#discardFaceBtn')?.remove();
  state.pendingNewMemberFaceSeq = state.modalSeq;
  toast('Đã xóa ảnh cũ, đang chờ khách thật quét lại');
}
function newMemberFromFace(eventId, prefill) {
  prefill = prefill || {};
  // Lượt quét đã cũ không còn trong danh sách: lấy lượt lạ mới nhất
  // thay thế là gắn mã/ảnh của người khác cho hội viên mới.
  const event = (eventId === '' || eventId === null || eventId === undefined)
    ? latestUnknownFace()
    : state.faceEvents.find((item) => legacyId(item.id) === legacyId(eventId) && legacyId(eventId) > 0);
  if (eventId !== '' && eventId !== null && eventId !== undefined && !event) {
    toast('Lượt quét không còn trong danh sách, bấm Làm mới rồi thử lại', true); return;
  }
  const image = event ? faceEventImage(event) : '';
  openModal('Thêm hội viên', memberForm({ full_name: prefill.full_name || '',
    phone: prefill.phone || '', birth_date: prefill.birth_date || '',
    avatar_path: image }, event), async (data) => {
    const token = state.token;
    const hadPlanOrTrial = Boolean(data.plan_id || Number(data.trial_days || 0) > 0);
    const member = await createMemberWithPlan(data);
    // Đổi phiên sau khi tạo hội viên: gắn mã/quét lại không chạy dưới
    // token người mới (createMemberWithPlan chỉ chốt tới bước thu tiền).
    if (state.token !== token) return member;
    if (cleanLegacyText(event?.external_member_id) && /[\p{L}\p{N}]/u.test(faceCodeKey(event.external_member_id))) {
      try {
        await api(`/api/members/${member.id}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: faceCodeText(event.external_member_id) }) });
      } catch (error) {
        // Hội viên đã tạo xong, chỉ gắn mã mặt hỏng: cảnh báo riêng,
        // không báo thêm hội viên thất bại khiến lễ tân tạo lại trùng SĐT.
        if (state.token === token) scheduleAfterModal(() => toast(`Đã tạo hội viên, nhưng gắn mã mặt lỗi: ${error.message} — gắn lại ở trang Điểm danh`, true), 450);
        return member;
      }
      if (state.token !== token) return member;
      if (hadPlanOrTrial) {
        await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: faceCodeText(event.external_member_id), attenImage: image }) }).catch(() => null);
      }
      state.consumedFaceEvents = state.consumedFaceEvents || new Set();
      // Lưu id chuẩn: lượt id biến thể '２' đã dùng mà lưu nguyên văn
      // thì lần sau id 2 không khớp, lượt cũ bị lấy gắn lại.
      state.consumedFaceEvents.add(legacyId(event.id));
      if (state.token === token) toast('Đã gắn ảnh và mã mặt từ máy quét cho hội viên');
    }
    return member;
  });
  state.pendingFaceEventId = event ? legacyId(event.id) : null;
}
function lanScannerConnected() {
  return state.lanDevice?.status === 'found' && Boolean(state.lanDevice?.device_ip);
}
function scannerWaitHtml(options = {}) {
  // Màn chờ quét mặt trên máy DAH-1017 (2026-12-14, Sếp lệnh gỡ
  // hẳn camera máy tính, nền sáng không oval xanh trên nền đen):
  // khung mặt DỌC đúng tỉ lệ, hiệu ứng quét nhẹ, trạng thái rõ.
  // Chưa thấy máy thì hiện hướng dẫn cắm nguồn/LAN + nút Tìm lại;
  // nhận được mặt qua poll sẽ tự chuyển form điền tên/SĐT.
  const connected = lanScannerConnected();
  const ip = cleanLegacyText(state.lanDevice?.device_ip);
  const pillText = connected
    ? `Đã kết nối máy quét${ip ? ` (${ip})` : ''}`
    : 'Đang tìm máy quét trong mạng…';
  const faceSvg = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8.2" r="3.6"/><path d="M4.8 20.2c1.4-3.4 4-5 7.2-5s5.8 1.6 7.2 5"/></svg>';
  return `
    <div class="full scanner-enroll${connected ? '' : ' searching'}">
      <div id="lanEnrollPill" class="scanner-pill ${connected ? 'connected' : 'searching'}"><span class="scanner-dot"></span><span id="lanEnrollPillText">${esc(pillText)}</span></div>
      <div class="scanner-frame" id="scannerFrame">
        <img id="scannerLiveImg" class="scanner-live-img hidden" alt="Hình trực tiếp từ máy quét" />
        <span class="scanner-corner tl"></span><span class="scanner-corner tr"></span><span class="scanner-corner bl"></span><span class="scanner-corner br"></span>
        <div class="scanner-oval" id="scannerOval">${faceSvg}</div>
        <div class="scanner-line"></div>
        <div id="scannerLiveBadge" class="scanner-live-badge hidden"><span class="scanner-live-dot"></span>Hình trực tiếp từ máy quét</div>
      </div>
      <p id="scannerLiveStatus" class="scanner-live-status">Đang dò hình trực tiếp từ máy quét…</p>
      <div id="scannerLiveActions" class="scanner-live-actions hidden">
        <button class="secondary" type="button" onclick="retryScannerLive(this)">Thử lại hình trực tiếp</button>
        <button class="secondary" type="button" onclick="exportLanDiagnostics(this)">Xuất chẩn đoán</button>
      </div>
      <h4 id="scannerHeading">Đưa mặt vào máy quét</h4>
      <p class="scanner-sub" id="scannerSub">${options.subtitle || 'Bảo khách nhìn thẳng vào máy DAH-1017, giữ mặt trong khung vài giây. Nhận được mặt, app hiện ảnh để xem rồi bấm Dùng ảnh này điền tên và số điện thoại.'}</p>
      <p id="lanEnrollWaiting" class="scanner-waiting"><span class="scanner-spinner"></span>${connected ? 'Đang chờ lượt quét…' : 'Đang tìm máy quét, vẫn chờ được lượt quét…'}</p>
      <div id="lanEnrollGuide" class="scanner-guide${connected ? ' hidden' : ''}">
        <strong>Chưa thấy máy quét, kiểm tra nhanh:</strong>
        <ul>
          <li>Máy quét đã cắm nguồn và màn hình đang sáng.</li>
          <li>Dây mạng LAN đã cắm chặt vào máy quét và modem/switch.</li>
          <li>Máy quét và máy tính dùng chung một mạng LAN/Wi-Fi.</li>
        </ul>
      </div>
      <div class="actions scanner-actions" id="scannerActions">
        <button id="lanEnrollRetry" class="primary${connected ? ' hidden' : ''}" type="button" onclick="retryLanEnroll(this)">Tìm lại máy quét</button>
        ${options.buttons || '<button class="secondary" type="button" onclick="manualMemberEntry()">Nhập tay không quét</button><button class="secondary" type="button" onclick="closeModal()">Hủy</button>'}
      </div>
    </div>`;
}
function stopScannerLive() {
  // Dừng làm mới khung hình khi đóng modal/chuyển kết quả/mở modal
  // khác: interval sót lại tải hình máy quét vô ích và ghi đè modal mới.
  if (state.scannerLive?.timer) clearInterval(state.scannerLive.timer);
  state.scannerLive = null;
}
function scannerLiveEls() {
  if (typeof document === 'undefined') return {};
  return {
    wrap: document.querySelector('.scanner-enroll'),
    img: document.querySelector('#scannerLiveImg'),
    badge: document.querySelector('#scannerLiveBadge'),
    status: document.querySelector('#scannerLiveStatus'),
    actions: document.querySelector('#scannerLiveActions'),
  };
}
function showScannerLiveUnsupported(note) {
  const els = scannerLiveEls();
  if (state.scannerLive?.timer) clearInterval(state.scannerLive.timer);
  state.scannerLive = { ...(state.scannerLive || {}), timer: null,
    mode: 'unsupported', lastTryAt: Date.now() };
  els.wrap?.classList.remove('live');
  els.img?.classList.add('hidden');
  els.badge?.classList.add('hidden');
  if (els.status) {
    els.status.textContent = note
      || 'Máy chưa cấp hình trực tiếp qua LAN — vẫn chờ lượt quét như thường, bảo khách nhìn vào màn hình máy quét.';
    els.status.classList.remove('hidden');
  }
  els.actions?.classList.remove('hidden');
}
function refreshScannerLiveFrame() {
  const live = state.scannerLive;
  const els = scannerLiveEls();
  if (!live || live.mode !== 'live' || !els.img) return;
  const now = Date.now();
  // Khung trước chưa về (máy chậm/mất hình): không dồn request,
  // quá 2 giây mới thử khung mới để tự nối lại.
  if (live.loading && now - (live.lastSetAt || 0) < 2000) return;
  live.loading = true;
  live.lastSetAt = now;
  els.img.src = `/api/lan-device/live-frame?t=${now}`;
}
async function startScannerLive(force = false) {
  // Mở modal quét là tự dò hình trực tiếp: máy cấp snapshot/MJPEG
  // thì hiện hình thật làm mới ~3 khung/giây qua proxy (cookie
  // đăng nhập sẵn có), không cấp thì ghi rõ + nút xuất chẩn đoán.
  const els = scannerLiveEls();
  if (!els.img || typeof api !== 'function') return;
  stopScannerLive();
  const seq = state.modalSeq;
  // Hai lượt dò chồng nhau trong cùng modal (tự dò lại khi máy nối
  // lại + bấm Thử lại): lượt cũ về trước không được kết luận thay
  // lượt mới rồi làm lượt mới bị bỏ vì mode đã rời probing.
  const liveState = { timer: null, mode: 'probing',
    lastTryAt: Date.now(), lastOkAt: 0, loading: false };
  state.scannerLive = liveState;
  if (els.status) {
    els.status.textContent = 'Đang dò hình trực tiếp từ máy quét…';
    els.status.classList.remove('hidden');
  }
  els.actions?.classList.add('hidden');
  let result;
  try {
    result = await api('/api/lan-device/live-view'
      + (force ? '?refresh=1' : ''));
  } catch {
    result = null;
  }
  if (seq !== state.modalSeq || state.scannerLive !== liveState
      || liveState.mode !== 'probing') return;
  const current = scannerLiveEls();
  if (!current.img) return;
  if (!result?.supported) {
    showScannerLiveUnsupported(result?.note
      ? `${result.note} Vẫn chờ lượt quét như thường, bảo khách nhìn vào màn hình máy quét.`
      : '');
    return;
  }
  liveState.mode = 'live';
  liveState.lastOkAt = Date.now();
  current.wrap?.classList.add('live');
  current.img.classList.remove('hidden');
  current.badge?.classList.remove('hidden');
  if (current.status) {
    current.status.textContent = 'Hình trực tiếp từ máy quét — bảo khách đưa mặt vào khung oval.';
    current.status.classList.remove('hidden');
  }
  current.actions?.classList.add('hidden');
  current.img.onload = () => {
    const live = state.scannerLive;
    if (live !== liveState || live.mode !== 'live') return;
    live.loading = false;
    live.lastOkAt = Date.now();
    const now = scannerLiveEls();
    now.wrap?.classList.add('live');
    now.img?.classList.remove('hidden');
    now.badge?.classList.remove('hidden');
    if (now.status) {
      now.status.textContent = 'Hình trực tiếp từ máy quét — bảo khách đưa mặt vào khung oval.';
    }
    now.actions?.classList.add('hidden');
  };
  current.img.onerror = () => {
    const live = state.scannerLive;
    if (live !== liveState || live.mode !== 'live') return;
    live.loading = false;
    // Mất hình: interval tự thử lại; quá lâu không có khung mới
    // thì hiện ghi chú + nút Thử lại/Xuất chẩn đoán.
    if (Date.now() - (live.lastOkAt || 0) > 6000) {
      const now = scannerLiveEls();
      if (now.status) {
        now.status.textContent = 'Mất hình trực tiếp từ máy quét, đang tự nối lại…';
        now.status.classList.remove('hidden');
      }
      now.actions?.classList.remove('hidden');
    }
  };
  refreshScannerLiveFrame();
  liveState.timer = setInterval(refreshScannerLiveFrame, 350);
}
async function retryScannerLive(button) {
  if (button) { button.disabled = true; button.textContent = 'Đang dò lại…'; }
  try { await startScannerLive(true); } finally {
    if (button && document.body.contains(button)) {
      button.disabled = false;
      button.textContent = 'Thử lại hình trực tiếp';
    }
  }
}
async function exportLanDiagnostics(button) {
  if (button) button.disabled = true;
  try {
    const result = await api('/api/lan-device/diagnostics');
    const blob = new Blob([result.content || ''],
      { type: 'text/plain;charset=utf-8' });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = result.filename || 'qlgym-chan-doan-lan.txt';
    link.click();
    URL.revokeObjectURL(link.href);
  } catch (error) { toast(error.message, true); } finally {
    if (button && document.body.contains(button)) {
      button.disabled = false;
    }
  }
}
function updateLanEnrollModal() {
  // Poll cập nhật trạng thái máy quét lúc modal đang mở: pill,
  // hướng dẫn và nút Tìm lại đổi theo, không phải đóng mở lại modal.
  const pill = typeof document !== 'undefined' ? document.querySelector('#lanEnrollPill') : null;
  if (!pill) return;
  if (document.querySelector('.scanner-enroll.received')) return;
  const connected = lanScannerConnected();
  const ip = cleanLegacyText(state.lanDevice?.device_ip);
  pill.className = `scanner-pill ${connected ? 'connected' : 'searching'}`;
  const pillText = document.querySelector('#lanEnrollPillText');
  if (pillText) {
    pillText.textContent = connected
      ? `Đã kết nối máy quét${ip ? ` (${ip})` : ''}`
      : 'Đang tìm máy quét trong mạng…';
  }
  document.querySelector('.scanner-enroll')?.classList.toggle('searching', !connected);
  document.querySelector('#lanEnrollGuide')?.classList.toggle('hidden', connected);
  document.querySelector('#lanEnrollRetry')?.classList.toggle('hidden', connected);
  if (connected && state.scannerLive?.mode === 'unsupported'
      && Date.now() - (state.scannerLive.lastTryAt || 0) > 15000
      && typeof startScannerLive === 'function') {
    startScannerLive(true);
  }
  const waiting = document.querySelector('#lanEnrollWaiting');
  if (waiting && !(state.scannerNoticeText
      && Date.now() < (state.scannerNoticeUntil || 0))) {
    waiting.innerHTML = `<span class="scanner-spinner"></span>${connected ? 'Đang chờ lượt quét…' : 'Đang tìm máy quét, vẫn chờ được lượt quét…'}`;
  }
}
async function retryLanEnroll(button) {
  if (button) { button.disabled = true; button.textContent = 'Đang tìm…'; }
  try { await lanScan(''); } finally {
    if (button && document.body.contains(button)) {
      button.disabled = false;
      button.textContent = 'Tìm lại máy quét';
    }
    updateLanEnrollModal();
  }
}
function showScannerNotice(message) {
  // Máy trả lượt không dùng được cho khách mới (nhận diện hội viên
  // cũ, chưa đọc được mặt, nhiều mặt cùng lúc): báo ngay trong
  // modal và giữ trạng thái chờ, không đóng modal.
  state.scannerNoticeText = message;
  state.scannerNoticeUntil = Date.now() + 6000;
  const wrap = document.querySelector('.scanner-enroll');
  if (!wrap || wrap.classList.contains('received')) return;
  wrap.classList.add('notice');
  const waiting = document.querySelector('#lanEnrollWaiting');
  if (waiting) {
    waiting.innerHTML = `<span class="scanner-notice-icon">!</span>${esc(message)}`;
  }
  clearTimeout(state.scannerNoticeTimer);
  state.scannerNoticeTimer = setTimeout(() => {
    document.querySelector('.scanner-enroll')?.classList.remove('notice');
    updateLanEnrollModal();
  }, 6000);
}
function continueScannerResult(eventId) {
  clearTimeout(state.scannerResultTimer);
  if (state.scannerResultSeq !== state.modalSeq) return;
  state.scannerResultSeq = null;
  const changedPerson = Boolean(state.faceDiscarded);
  state.faceDiscarded = false;
  const session = state.enrollSession;
  if (session) {
    // Luồng chuẩn: dùng ảnh xong quét thử nhận diện 1 lần, máy
    // nhận đúng người mới mở form gói/thanh toán để lưu.
    const event = (state.faceEvents || []).find(
      (item) => legacyId(item.id) === legacyId(eventId));
    session.stage = 'test';
    session.eventId = legacyId(eventId);
    session.eventCode = cleanLegacyText(event?.external_member_id);
    state.pendingNewMemberFaceSeq = state.modalSeq;
    const heading = document.querySelector('#scannerHeading');
    if (heading) heading.textContent = 'Quét thử nhận diện';
    const sub = document.querySelector('#scannerSub');
    if (sub) {
      sub.textContent = `Bảo ${session.name || 'khách'} nhìn thẳng vào máy DAH-1017 một lần nữa. Máy nhận đúng người app tự mở form chọn gói và thanh toán.`;
    }
    const waiting = document.querySelector('#lanEnrollWaiting');
    if (waiting) {
      waiting.innerHTML = '<span class="scanner-spinner"></span>Đang chờ máy nhận diện…';
    }
    const actions = document.querySelector('#scannerActions');
    if (actions) {
      actions.innerHTML = `<button class="primary" type="button" onclick="confirmTestScan()">Máy đã nhận đúng — tiếp tục</button><button class="secondary" type="button" onclick="discardScannerResult(${legacyId(eventId)})">Quét lại từ đầu</button><button class="secondary" type="button" onclick="cancelEnrollSession()">Hủy đăng ký</button>`;
    }
    const oval = document.querySelector('#scannerOval');
    if (oval) oval.innerHTML = '';
    if (typeof startScannerLive === 'function') startScannerLive();
    toast('Đã dùng ảnh này, bảo khách quét thử một lần');
    return;
  }
  newMemberFromFace(eventId);
  if (changedPerson) toast('Đã nhận mặt khách mới, ảnh đã đổi sang người vừa quét');
}
function confirmTestScan() {
  // Lượt quét thử trong 30 giây có thể bị server gộp trùng với
  // lượt lấy mẫu nên poll không thấy sự kiện mới: lễ tân nhìn màn
  // hình máy thấy nhận đúng người thì xác nhận tiếp tục. Poll
  // nhận đúng mã trước thì tự chuyển, không cần bấm nút này.
  const session = state.enrollSession;
  if (!session || session.stage !== 'test') return;
  const prefill = { full_name: session.name, phone: session.phone,
    birth_date: session.birthDate };
  const eventId = session.eventId;
  state.enrollSession = null;
  clearTimeout(state.enrollTimeoutTimer);
  state.pendingNewMemberFaceSeq = null;
  toast('Máy đã nhận đúng người, điền gói và thanh toán để lưu');
  newMemberFromFace(eventId, prefill);
}
function cancelScannerResult() {
  if (state.enrollSession) cancelEnrollSession();
  else closeModal();
}
async function cancelEnrollSession(reason = '') {
  // Hủy/timeout: dọn hồ sơ chờ trên máy, không để người rác; bỏ
  // ảnh/mã chờ, không tạo hội viên trùng khi làm lại.
  const session = state.enrollSession;
  state.enrollSession = null;
  clearTimeout(state.enrollTimeoutTimer);
  if (session?.eventId) {
    state.consumedFaceEvents = state.consumedFaceEvents || new Set();
    state.consumedFaceEvents.add(legacyId(session.eventId));
  }
  closeModal();
  if (session?.code && typeof api === 'function') {
    try {
      const result = await api('/api/lan-device/delete-user',
        { method: 'POST', body: JSON.stringify({ code: session.code }) });
      toast(reason || `Đã hủy đăng ký. ${result?.message || ''}`.trim());
      return;
    } catch { /* máy không nhận lệnh: vẫn báo đã hủy phía app */ }
  }
  toast(reason || 'Đã hủy đăng ký mặt');
}
function discardScannerResult(eventId) {
  // Ảnh vừa nhận là người cũ quét nhầm: bỏ lượt này, quay lại màn
  // chờ quét cho khách thật, ảnh đã xóa không hiện lại.
  clearTimeout(state.scannerResultTimer);
  state.scannerResultSeq = null;
  state.consumedFaceEvents = state.consumedFaceEvents || new Set();
  state.consumedFaceEvents.add(legacyId(eventId));
  state.faceDiscarded = true;
  if (state.enrollSession) {
    state.enrollSession.stage = 'waiting';
    state.enrollSession.eventId = null;
    state.enrollSession.eventCode = '';
    // Kích hoạt lại lấy mẫu cho đúng mã sau khi bỏ ảnh mờ/sai người.
    if (typeof api === 'function') {
      api('/api/lan-device/enroll', { method: 'POST',
        body: JSON.stringify({ code: state.enrollSession.code,
          name: state.enrollSession.name }) }).catch(() => {});
    }
  }
  showLanEnroll();
  toast('Đã bỏ ảnh vừa nhận, bảo khách đưa mặt vào máy quét lại');
}
function showScannerResult(event) {
  // Kết quả sống từ máy quét: hiện ảnh/mã máy gửi về rõ trong modal
  // để lễ tân xem, bấm "Dùng ảnh này" mới chuyển form điền tên/SĐT,
  // "Quét lại" bỏ ảnh+mã vừa nhận và chờ quét lại, lặp nhiều lần.
  // Giao thức 4370 không cấp
  // hình trực tiếp soi gương màn hình máy; ảnh chỉ có khi máy đẩy
  // kèm sự kiện, không có ảnh thì hiện mã mặt máy trả về.
  const wrap = document.querySelector('.scanner-enroll');
  if (!wrap) { newMemberFromFace(event.id); return; }
  if (typeof stopScannerLive === 'function') stopScannerLive();
  wrap.classList.remove('live');
  document.querySelector('#scannerLiveImg')?.classList.add('hidden');
  document.querySelector('#scannerLiveBadge')?.classList.add('hidden');
  document.querySelector('#scannerLiveStatus')?.classList.add('hidden');
  document.querySelector('#scannerLiveActions')?.classList.add('hidden');
  clearTimeout(state.scannerResultTimer);
  clearTimeout(state.scannerNoticeTimer);
  state.scannerNoticeText = '';
  wrap.classList.remove('searching', 'notice');
  wrap.classList.add('received');
  const pill = document.querySelector('#lanEnrollPill');
  if (pill) pill.className = 'scanner-pill connected';
  const pillText = document.querySelector('#lanEnrollPillText');
  if (pillText) pillText.textContent = 'Đã nhận mặt từ máy quét';
  const image = typeof faceEventImage === 'function' ? faceEventImage(event) : '';
  const oval = document.querySelector('#scannerOval');
  if (oval && image) {
    oval.innerHTML = `<img src="${esc(image)}" alt="Ảnh mặt máy quét gửi về" />`;
  }
  const heading = document.querySelector('#scannerHeading');
  if (heading) heading.textContent = 'Đã nhận mặt';
  const code = cleanLegacyText(event.external_member_id);
  const when = legacyDateTimeText(event.occurred_at || event.created_at);
  // Máy báo chất lượng thấp (quality/score trong payload) hoặc ảnh
  // gửi về quá nhỏ/mờ: gợi ý quét lại ngay thay vì lưu ảnh xấu.
  let qualityHint = '';
  try {
    const raw = JSON.parse(event.raw_payload || '{}');
    const quality = Number(raw.quality ?? raw.score ?? raw.confidence);
    if (Number.isFinite(quality) && quality > 0
        && quality < (quality <= 1 ? 0.6 : 60)) {
      qualityHint = ' Máy báo chất lượng ảnh thấp, nên bấm Quét lại.';
    }
  } catch { /* payload không phải JSON: bỏ qua gợi ý chất lượng */ }
  if (!qualityHint && image.startsWith('data:image') && image.length < 9000) {
    qualityHint = ' Ảnh máy gửi về khá nhỏ, có thể mờ — nên bấm Quét lại cho rõ mặt.';
  }
  const sub = document.querySelector('#scannerSub');
  if (sub) {
    sub.textContent = `Mã mặt ${code}${when ? ` · ${when}` : ''}. `
      + (image
        ? 'Xem ảnh máy quét gửi về: rõ mặt, đúng người thì bấm Dùng ảnh này; mờ, nhắm mắt hoặc sai người thì Quét lại.'
        : 'Máy không gửi kèm ảnh, app giữ mã mặt này để gắn cho hội viên. Đúng người thì bấm Dùng ảnh này, sai người thì Quét lại.')
      + qualityHint;
  }
  const waiting = document.querySelector('#lanEnrollWaiting');
  if (waiting) {
    waiting.innerHTML = '<span class="scanner-check">✓</span>Kết quả từ máy DAH-1017';
  }
  document.querySelector('#lanEnrollGuide')?.classList.add('hidden');
  const actions = document.querySelector('#scannerActions');
  if (actions) {
    actions.innerHTML = `<button class="primary" type="button" onclick="continueScannerResult(${legacyId(event.id)})">Dùng ảnh này</button><button class="secondary" type="button" onclick="discardScannerResult(${legacyId(event.id)})">Quét lại</button><button class="secondary" type="button" onclick="cancelScannerResult()">Hủy</button>`;
  }
  // Không tự chuyển form: chỉ lưu khi lễ tân bấm Dùng ảnh này rồi
  // lưu hội viên; Quét lại bỏ kết quả này và chờ lượt mới.
  state.scannerResultSeq = state.modalSeq;
  if (state.enrollSession) state.enrollSession.stage = 'result';
}
function showLanEnroll() {
  // Màn chờ lấy mẫu trên máy DAH-1017 theo phiên đăng ký (tên/SĐT
  // đã nhập, mã trên máy = SĐT app cấp). Chưa thấy máy vẫn hiện
  // trạng thái đang tìm + hướng dẫn + Tìm lại + Nhập tay; mất kết
  // nối giữa chừng giữ nguyên phiên chờ, nối lại poll tự đối chiếu
  // kết quả, không tạo trùng. Không có camera máy tính.
  const session = state.enrollSession;
  const options = session ? {
    subtitle: `Đăng ký mặt cho <strong>${esc(session.name)}</strong> · mã trên máy <strong>${esc(session.code)}</strong>. ${esc(session.message || 'Bảo khách nhìn thẳng vào máy DAH-1017, giữ mặt trong khung vài giây.')}`,
    buttons: '<button class="secondary" type="button" onclick="manualMemberEntry()">Nhập tay không quét</button><button class="secondary" type="button" onclick="cancelEnrollSession()">Hủy đăng ký</button>',
  } : {};
  openModal('Quét mặt bằng máy DAH-1017',
    scannerWaitHtml(options), async () => {}, false);
  state.pendingNewMemberFaceSeq = state.modalSeq;
  if (typeof startScannerLive === 'function') startScannerLive();
}
function manualMemberEntry(prefill = null) {
  // Không có máy quét vẫn thêm hội viên bằng tay; mặt chỉ lấy từ
  // máy DAH-1017, lưu xong app mở màn chờ đăng ký mặt trên máy.
  const session = state.enrollSession;
  const data = prefill || (session
    ? { full_name: session.name, phone: session.phone,
        birth_date: session.birthDate } : {});
  state.enrollSession = null;
  clearTimeout(state.enrollTimeoutTimer);
  openModal('Thêm hội viên', memberForm(data), async (formData) => {
    const member = await createMemberWithPlan(formData);
    scheduleAfterModal(() => showFaceEnroll(member));
    return member;
  });
}
function normalizeEnrollPhone(value) {
  let digits = String(value || '').replace(/\D/g, '');
  if (digits.startsWith('84') && digits.length >= 11) {
    digits = `0${digits.slice(2)}`;
  }
  if (digits.length === 9 && '35789'.includes(digits[0])) {
    digits = `0${digits}`;
  }
  return digits;
}
function newMember() {
  const unknown = latestUnknownFace();
  if (unknown && !state.enrollSession) {
    newMemberFromFace(unknown.id);
    return;
  }
  // Luồng chuẩn phòng gym (Sếp chốt 2026-12-14): nhập tên/SĐT
  // trước, kiểm tra trùng SĐT/trùng mặt, app cấp mã trên máy =
  // SĐT, gửi hồ sơ xuống máy + kích hoạt đăng ký mặt, khách nhìn
  // máy lấy mẫu, ảnh mờ Quét lại, Dùng ảnh này xong quét thử
  // nhận diện đúng người mới lưu hội viên + gói + thanh toán.
  openModal('Thêm hội viên', `
    <label>Họ tên<input name="full_name" required /></label>
    <label>Số điện thoại<input name="phone" required /></label>
    <label>Ngày sinh<input name="birth_date" type="text" data-date-picker data-date-max="today" /></label>
    <p class="device-info full">Bước 1: nhập tên và số điện thoại. App kiểm tra trùng, cấp mã trên máy quét bằng số điện thoại rồi gửi hồ sơ xuống máy DAH-1017 để đăng ký mặt. Chọn gói và thanh toán sau khi quét thử nhận diện đúng người.</p>
    <div class="actions full">
      <button class="secondary" type="button" onclick="manualMemberEntry({full_name: this.form.elements.full_name.value, phone: this.form.elements.phone.value, birth_date: this.form.elements.birth_date.value})">Nhập tay không quét</button>
    </div>`, async (data) => {
    const name = cleanLegacyText(data.full_name);
    const phone = normalizeEnrollPhone(data.phone);
    if (!name || phone.length < 9) {
      throw new Error('Nhập họ tên và số điện thoại hợp lệ');
    }
    const dupPhone = (state.members || []).find((member) =>
      normalizeEnrollPhone(member.phone) === phone);
    if (dupPhone) {
      throw new Error(`Số điện thoại đã có hồ sơ: ${cleanLegacyText(dupPhone.full_name)} — mở hồ sơ cũ, không tạo trùng`);
    }
    const dupFace = typeof findMemberByFaceCode === 'function'
      ? findMemberByFaceCode(phone) : null;
    if (dupFace) {
      throw new Error(`Mã mặt ${phone} đã gắn cho hội viên ${cleanLegacyText(dupFace.full_name)} — một mặt không gắn hai hội viên`);
    }
    state.enrollSession = { name, phone, code: phone,
      birthDate: data.birth_date || '', stage: 'waiting',
      eventId: null, eventCode: '', message: '' };
    try {
      const result = await api('/api/lan-device/enroll',
        { method: 'POST',
          body: JSON.stringify({ code: phone, name }) });
      if (state.enrollSession) {
        state.enrollSession.message = result?.message || '';
      }
    } catch {
      if (state.enrollSession) {
        state.enrollSession.message = `Chưa gửi được hồ sơ xuống máy: đăng ký mặt trên máy theo mã ${phone}.`;
      }
    }
    showLanEnroll();
    // Timeout 3 phút không có kết quả: dọn hồ sơ chờ trên máy.
    clearTimeout(state.enrollTimeoutTimer);
    state.enrollTimeoutTimer = setTimeout(() => {
      if (state.enrollSession) {
        cancelEnrollSession('Hết thời gian chờ quét, đã hủy và dọn hồ sơ chờ trên máy');
      }
    }, 180000);
    return { keepOpen: true };
  });
  const submit = document.querySelector('#modalForm button[type="submit"]');
  if (submit) submit.textContent = 'Tiếp tục quét mặt';
}
function editMember(id) { const memberId = legacyId(id); const m = state.members.find((x) => legacyId(x.id) === memberId && memberId > 0) || (detailMember && legacyId(detailMember.id) === memberId && memberId > 0 ? detailMember : null); if (!m) { toast('Chưa có dữ liệu hội viên, bấm Làm mới rồi thử lại', true); return; } openModal('Sửa hội viên', memberForm(m), async (data) => { const wasLocked = typeof memberLockedBool === 'function' ? memberLockedBool(m.is_locked) : legacyBool(m.is_locked); const locking = Boolean(data.is_locked) && !wasLocked; if (locking && !confirm('Tạm khóa hội viên này? Mẫu mặt trên máy quét sẽ bị xóa/vô hiệu, mở khóa phải đăng ký mặt lại.')) throw new Error('Đã hủy khóa hội viên'); const result = await api(`/api/members/${memberId}`, { method: 'PUT', body: JSON.stringify(data) }); if (locking) { const code = cleanLegacyText(m.face_external_id) || cleanLegacyText(m.phone); if (code) { try { const del = await api('/api/lan-device/delete-user', { method: 'POST', body: JSON.stringify({ code }) }); if (del?.message) scheduleAfterModal(() => toast(del.message), 450); } catch { scheduleAfterModal(() => toast('Đã khóa hội viên nhưng chưa xóa được mẫu mặt trên máy — xóa tay trên máy', true), 450); } } } return result; }); }
async function deleteMember(id) { const memberId = legacyId(id); if (!state.members.some((m) => legacyId(m.id) === memberId && memberId > 0) && !(typeof detailMember !== 'undefined' && detailMember && legacyId(detailMember.id) === memberId && memberId > 0)) { toast('Chưa có dữ liệu hội viên, bấm Làm mới rồi thử lại', true); return; } const member = state.members.find((x) => legacyId(x.id) === memberId) || detailMember; if (!confirm('Xóa hội viên này? Lịch sử vẫn được giữ, mẫu mặt trên máy quét sẽ bị xóa.')) return; await runActionOnce(`delete-member-${memberId}`, async () => { try { await api(`/api/members/${memberId}`, { method: 'DELETE' }); const code = cleanLegacyText(member?.face_external_id) || cleanLegacyText(member?.phone); let note = ''; if (code) { try { const del = await api('/api/lan-device/delete-user', { method: 'POST', body: JSON.stringify({ code }) }); note = del?.message || ''; } catch { note = 'Chưa xóa được mẫu mặt trên máy — xóa tay trên máy'; } } await reloadAfterAction(note ? `Đã xóa hội viên. ${note}` : 'Đã xóa'); } catch (error) { if (state.token) toast(error.message, true); } }); }

function planForm(plan = {}) {
  return `
    <input type="hidden" name="expected_version" value="${nonnegativeInt(plan.version)}" />
    <label>Thời hạn (tháng)<input name="duration_months" type="number" min="1" step="1" value="${nonnegativeInt(plan.duration_months) || 1}" placeholder="Ví dụ: 1, 3, 6, 12" required /></label>
    <label>Giá (VNĐ)<input name="price_vnd" type="text" inputmode="numeric" data-money value="${nonnegativeInt(plan.price_vnd) || ''}" required /></label>
    <label class="full">Số buổi (để trống = không giới hạn)<input name="session_limit" type="number" min="1" value="${nonnegativeInt(plan.session_limit) || ''}" /></label>
    <label class="checkbox full"><input name="is_active" type="checkbox" ${planIsActive(plan) ? 'checked' : ''} /> Đang bán gói này</label>`;
}
function normalizePlan(data) { data.price_vnd = Number(data.price_vnd); data.duration_months = Number(data.duration_months); data.name = `${data.duration_months} tháng`; data.description = ''; data.session_limit = data.session_limit === '' ? null : Number(data.session_limit); return data; }
function newPlan() { openModal('Thêm gói tập', planForm(), (data) => api('/api/plans', { method: 'POST', body: JSON.stringify(normalizePlan(data)) })); }
function editPlan(id) { const p = state.plans.find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0); if (!p) { toast('Chưa có dữ liệu gói tập, bấm Làm mới rồi thử lại', true); return; } openModal('Sửa gói tập', planForm(p), (data) => api(`/api/plans/${legacyId(id)}`, { method: 'PUT', body: JSON.stringify(normalizePlan(data)) })); }
async function deletePlan(id) { const planId = legacyId(id); if (!state.plans.some((p) => legacyId(p.id) === planId && planId > 0)) { toast('Chưa có dữ liệu gói tập, bấm Làm mới rồi thử lại', true); return; } if (!confirm('Xóa gói tập này?')) return; await runActionOnce(`delete-plan-${planId}`, async () => { try { await api(`/api/plans/${planId}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa'); } catch (error) { if (state.token) toast(error.message, true); } }); }

function promotionForm(promotion = {}) {
  // Loại ưu đãi/đối tượng đời cũ lạ: giữ nguyên option đang chọn để
  // server báo lỗi rõ, không lặng lẽ đổi thành giảm %/mọi đăng ký khi
  // chỉ sửa tên chương trình.
  const benefitType = promotionBenefitType(promotion);
  const appliesTo = promotionAppliesTo(promotion);
  const unknownBenefit = benefitType && !['discount_percent', 'discount_fixed', 'bonus_days'].includes(benefitType)
    ? `<option value="${esc(benefitType)}" selected>Loại cũ không hợp lệ (${esc(benefitType)})</option>` : '';
  const unknownApplies = appliesTo && !['all', 'new_member', 'renewal'].includes(appliesTo)
    ? `<option value="${esc(appliesTo)}" selected>Đối tượng cũ không hợp lệ (${esc(appliesTo)})</option>` : '';
  // Chương trình đời cũ số liệu rác/gói áp dụng không còn: form hiện
  // số đã kẹp trần (giảm 150% thành 100%, suất rác thành trống =
  // không giới hạn, gói rác thành "Tất cả gói") nên tick sẵn "Bật
  // chương trình" thì chỉ sửa tên rồi lưu là chương trình tự bật lại
  // với giá trị đã kẹp. Bỏ tick sẵn + cảnh báo: quản trị viên kiểm
  // tra số liệu/gói rồi tự tick mới chạy lại.
  const invalidLegacy = (promotion.values_valid !== undefined && !legacyBool(promotion.values_valid, true))
    || (promotion.plan_usable !== undefined && !legacyBool(promotion.plan_usable, true)
      && (!legacyId(promotion.plan_id) || !(state.plans || []).some((pl) => legacyId(pl.id) === legacyId(promotion.plan_id))));
  const isActive = (promotion.is_active === undefined || legacyBool(promotion.is_active)) && !invalidLegacy;
  return `
    <input type="hidden" name="expected_version" value="${nonnegativeInt(promotionNumber(promotion.version))}" />
    <label>Tên chương trình<input name="name" value="${esc(cleanLegacyText(promotion.name))}" required /></label>
    <label>Áp dụng cho gói<select name="plan_id">${planOptionsWithAll(promotion.plan_id || '', cleanLegacyText(promotion.plan_name))}</select></label>
    <label>Từ ngày<input name="start_date" type="text" data-date-picker value="${esc(legacyDateText(promotion.start_date) || (promotion.id || typeof localDateText !== 'function' ? '' : localDateText(new Date())))}" required /></label>
    <label>Đến ngày<input name="end_date" type="text" data-date-picker value="${esc(legacyDateText(promotion.end_date) || (promotion.id || typeof localDateText !== 'function' ? '' : localDateText(new Date(Date.now() + 30 * 86400000))))}" required /></label>
    <label>Loại ưu đãi<select name="benefit_type" onchange="togglePromotionFields(this, true)">${unknownBenefit}
      <option value="discount_percent" ${benefitType === 'discount_percent' ? 'selected' : ''}>Giảm theo %</option>
      <option value="discount_fixed" ${benefitType === 'discount_fixed' ? 'selected' : ''}>Giảm tiền cố định</option>
      <option value="bonus_days" ${benefitType === 'bonus_days' ? 'selected' : ''}>Tặng thêm ngày tập</option>
    </select></label>
    <label id="promoDiscountField"><span id="promoDiscountLabel">Giá trị giảm</span><input name="discount_value" type="number" min="0" value="${nonnegativeInt(promotionNumber(promotion.discount_value)) || ''}" /></label>
    <label id="promoBonusField">Số ngày tặng thêm<input name="bonus_days" type="number" min="0" value="${nonnegativeInt(promotionNumber(promotion.bonus_days)) || ''}" /></label>
    <label>Giới hạn suất (để trống = không giới hạn)<input name="usage_limit" type="number" min="1" value="${nonnegativeInt(promotionNumber(promotion.usage_limit)) || ''}" /></label>
    <label class="full">Áp dụng cho<select name="applies_to" onchange="this.dataset.touched = '1'">${unknownApplies}
      <option value="all" ${appliesTo === 'all' ? 'selected' : ''}>Mọi đăng ký</option>
      <option value="new_member" ${appliesTo === 'new_member' ? 'selected' : ''}>Chỉ thành viên mới đăng ký lần đầu</option>
      <option value="renewal" ${appliesTo === 'renewal' ? 'selected' : ''}>Chỉ thành viên gia hạn</option>
    </select></label>
    <p class="device-info full">Khuyến mại tính theo ngày đăng ký: đăng ký trong thời gian khuyến mại thì được hưởng, kể cả ngày bắt đầu tập nằm sau đợt khuyến mại.</p>
    ${invalidLegacy ? '<p class="device-info full">Chương trình cũ có số liệu hoặc gói áp dụng không hợp lệ nên đang tạm tắt: kiểm tra lại mức ưu đãi, giới hạn suất và gói áp dụng, rồi tick "Bật chương trình" nếu muốn chạy lại.</p>' : ''}
    <label class="checkbox full"><input name="is_active" type="checkbox" ${isActive ? 'checked' : ''} /> Bật chương trình</label>`;
}
function togglePromotionFields(select, fromUser = false) {
  if (!select) return;
  const form = select.closest('form');
  const isBonus = select.value === 'bonus_days';
  // Tặng ngày mặc định cho thành viên mới: người làm tự đổi loại ưu đãi
  // sang tặng ngày mà chưa đụng ô đối tượng thì chuyển mặc định, mở
  // form sửa chương trình cũ thì giữ nguyên đối tượng đã lưu.
  if (fromUser && isBonus) {
    const applies = form.querySelector('select[name="applies_to"]');
    if (applies && applies.value === 'all' && !applies.dataset.touched) applies.value = 'new_member';
  }
  const discountField = form.querySelector('#promoDiscountField');
  const bonusField = form.querySelector('#promoBonusField');
  if (discountField) discountField.style.display = isBonus ? 'none' : '';
  if (bonusField) bonusField.style.display = isBonus ? '' : 'none';
  const label = form.querySelector('#promoDiscountLabel');
  if (label) label.textContent = select.value === 'discount_percent' ? 'Giá trị giảm (%)' : 'Giá trị giảm (VNĐ)';
  const discountInput = form.querySelector('input[name="discount_value"]');
  if (discountInput) {
    if (select.value === 'discount_percent') discountInput.max = '100';
    else discountInput.removeAttribute?.('max');
  }
  const bonusInput = form.querySelector('input[name="bonus_days"]');
  if (bonusInput) bonusInput.max = '3650';
}
function normalizePromotion(data) { data.plan_id = data.plan_id === '' || data.plan_id == null ? null : legacyId(data.plan_id); data.benefit_type = promotionBenefitType(data); data.applies_to = promotionAppliesTo(data); data.discount_value = nonnegativeInt(promotionNumber(data.discount_value)); data.bonus_days = nonnegativeInt(promotionNumber(data.bonus_days)); data.usage_limit = data.usage_limit === '' || data.usage_limit == null ? null : nonnegativeInt(promotionNumber(data.usage_limit)); if (data.benefit_type === 'bonus_days') data.discount_value = 0; else data.bonus_days = 0; return data; }
function newPromotion() { openModal('Thêm khuyến mại', promotionForm(), (data) => api('/api/promotions', { method: 'POST', body: JSON.stringify(normalizePromotion(data)) })); togglePromotionFields(document.querySelector('#modalForm select[name="benefit_type"]')); }
function editPromotion(id) { const p = state.promotions.find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0); if (!p) { toast('Chưa có dữ liệu khuyến mại, bấm Làm mới rồi thử lại', true); return; } openModal('Sửa khuyến mại', promotionForm(p), (data) => api(`/api/promotions/${legacyId(id)}`, { method: 'PUT', body: JSON.stringify(normalizePromotion(data)) })); togglePromotionFields(document.querySelector('#modalForm select[name="benefit_type"]')); }
async function deletePromotion(id) { const p = (state.promotions || []).find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0); if (!p) { toast('Chưa có dữ liệu khuyến mại, bấm Làm mới rồi thử lại', true); return; } if (!confirm('Xóa chương trình khuyến mại này?')) return; await runActionOnce(`delete-promotion-${legacyId(id)}`, async () => { try { await api(`/api/promotions/${legacyId(id)}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa'); } catch (error) { if (state.token) toast(error.message, true); } }); }

function localDateText(d) {
  if (!d || Number.isNaN(d.getTime())) return '';
  const p = (n) => String(n).padStart(2, '0');
  return `${String(d.getFullYear()).padStart(4, '0')}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
function subscriptionEndDate(startText, months, bonusDays = 0) {
  // Ngày không tồn tại (2026-02-30) Date tự lăn sang tháng 3, tháng/
  // ngày tặng lẻ/rác từ dữ liệu cũ cũng cho ngày preview sai lệch
  // server: trả rỗng thay vì hiện ngày hết hạn giả.
  const monthCount = Number(months);
  const bonus = Number(bonusDays || 0);
  // Trần gồm tặng khuyến mại tối đa 3650 + tặng tay tối đa 365:
  // kẹp 3650 thì preview mất ngày hết hạn khi cộng dồn (vòng 232).
  if (!Number.isInteger(monthCount) || monthCount < 1 || monthCount > 600 || !Number.isInteger(bonus) || bonus < 0 || bonus > 4015) return '';
  const start = startText ? new Date(`${startText}T00:00:00`) : new Date();
  if (Number.isNaN(start.getTime())) return '';
  if (startText && localDateText(start) !== String(startText).slice(0, 10)) return '';
  const targetMonth = start.getMonth() + monthCount;
  const targetYear = start.getFullYear() + Math.floor(targetMonth / 12);
  const month = ((targetMonth % 12) + 12) % 12;
  const lastDay = new Date(targetYear, month + 1, 0).getDate();
  const end = new Date(targetYear, month, Math.min(start.getDate(), lastDay));
  end.setDate(end.getDate() - 1 + bonus);
  if (Number.isNaN(end.getTime()) || end.getFullYear() > 9999) return '';
  return localDateText(end);
}
function updateSubscriptionPreview(refreshPromotions = false, keepPromotionId = '') {
  const form = $('#modalForm');
  if (!form?.elements.member_id) return;
  const memberId = form.elements.member_id.value;
  const planId = form.elements.plan_id.value;
  // Nhãn Hết hạn từng chương trình tính từ ngày bắt đầu đã chọn,
  // không phải hôm nay (đăng ký bắt đầu tháng sau mà nhãn ghi hạn
  // tháng này là báo sai cho khách).
  const chosenStart = legacyDateText(form.elements.start_date?.value)
    || localDateText(new Date());
  if (refreshPromotions) form.elements.promotion_id.innerHTML = promotionOptions(keepPromotionId, memberId, planId, '', chosenStart);
  const plan = state.plans.find((p) => legacyId(p.id) === legacyId(planId) && legacyId(planId) > 0);
  const promotion = state.promotions.find((p) => legacyId(p.id) === legacyId(form.elements.promotion_id.value) && legacyId(form.elements.promotion_id.value) > 0);
  const preview = $('#subscriptionPreview');
  if (!plan || !preview) return;
  // Loại ưu đãi đọc thô ('bonusDays' -> 'bonusdays') thì preview mất
  // ngày tặng như vòng 142 đã sửa ở eligible/promotionBenefit:
  // dùng promotionBenefitType đã canonical như togglePaidAmount.
  const benefitType = promotionBenefitType(promotion);
  const discount = promotion ? promotionValue(promotion, plan) : 0;
  const bonus = (benefitType === 'bonus_days' ? nonnegativeInt(promotionNumber(promotion.bonus_days)) : 0) + manualBonusDays(form);
  const promoField = form.querySelector?.('#subscriptionPromotionField');
  if (promoField) promoField.style.display = eligiblePromotions(memberId, planId).length ? '' : 'none';
  const planPrice = Math.max(finiteNumber(plan.price_vnd), 0);
  const total = benefitType === 'bonus_days' ? planPrice : planPrice - discount;
  // Mua thêm khi gói cũ còn hạn thì server xếp hàng sau chuỗi chồng
  // chéo: preview phải hiện ngày bắt đầu/hết hạn thật của gói xếp
  // hàng, không phải ngày chọn trên form.
  let startText = chosenStart;
  let endText = subscriptionEndDate(startText, nonnegativeInt(plan.duration_months), bonus);
  for (let guard = 0; guard < 100; guard += 1) {
    const overlaps = state.subscriptions.filter((item) => legacyId(item.member_id) === legacyId(memberId) && legacyId(memberId) > 0 && subscriptionStatus(item.status) === 'active' && legacyDateText(item.start_date) <= endText && legacyDateText(item.end_date) >= startText);
    if (!overlaps.length) break;
    const lastEnd = overlaps.map((item) => legacyDateText(item.end_date)).sort().pop();
    const next = new Date(`${lastEnd}T00:00:00`);
    next.setDate(next.getDate() + 1);
    startText = localDateText(next);
    endText = subscriptionEndDate(startText, nonnegativeInt(plan.duration_months), bonus);
  }
  preview.innerHTML = `Giá gói ${money(planPrice)}${promotion ? ` · ${esc(cleanLegacyText(promotion.name) || 'Khuyến mại không tên')}: ${esc(promotionBenefit(promotion))}` : ''} · <strong>Phải thu ${money(total)}</strong>${startText !== chosenStart ? ` · Bắt đầu ${startText} (xếp hàng sau gói cũ)` : ''} · Hết hạn ${endText}${memberIsNew(memberId) ? ' · Thành viên mới' : ' · Đã từng đăng ký'}`;
  autofillPayAmount(form, 'paid_amount', total);
}

function newSubscription(memberId = '', planId = '', promotionId = '') {
  // Hội viên/gói/khuyến mại đã cũ (vừa bị xóa ở máy khác): select
  // không có option khớp sẽ lặng lẽ chọn người/gói đầu danh sách,
  // đăng ký nhầm người. Báo làm mới thay vì mở form sai đối tượng.
  if (memberId !== '' && memberId !== null && memberId !== undefined
      && !state.members.some((m) => legacyId(m.id) === legacyId(memberId) && legacyId(memberId) > 0)) {
    toast('Chưa có dữ liệu hội viên, bấm Làm mới rồi thử lại', true); return;
  }
  if (planId !== '' && planId !== null && planId !== undefined
      && !state.plans.some((p) => planIsActive(p) && legacyId(p.id) === legacyId(planId) && legacyId(planId) > 0)) {
    toast('Chưa có dữ liệu gói tập, bấm Làm mới rồi thử lại', true); return;
  }
  if (promotionId !== '' && promotionId !== null && promotionId !== undefined
      && !state.promotions.some((p) => legacyId(p.id) === legacyId(promotionId) && legacyId(promotionId) > 0)) {
    toast('Chưa có dữ liệu khuyến mại, bấm Làm mới rồi thử lại', true); return;
  }
  if (!state.members.length) { toast('Chưa có hội viên nào, hãy thêm hội viên trước'); newMember(); return; }
  if (!state.plans.filter((p) => planIsActive(p)).length) { toast('Chưa có gói tập đang mở bán, hãy tạo gói tập trước'); showPage('plans'); newPlan(); return; }
  openModal('Đăng ký gói', `<label>Hội viên<select name="member_id" onchange="updateSubscriptionPreview(true, this.form.dataset.promotionId || '')">${memberOptions(memberId)}</select></label><label>Gói tập<select name="plan_id" onchange="updateSubscriptionPreview(true, this.form.dataset.promotionId || '')">${planOptions(planId)}</select></label><label>Ngày bắt đầu<input name="start_date" type="text" data-date-picker value="${localDateText(new Date())}" onchange="updateSubscriptionPreview(true, this.form.dataset.promotionId || this.form.elements.promotion_id.value)" /></label><label id="subscriptionPromotionField">Khuyến mại<select name="promotion_id" onchange="this.form.dataset.promotionId = this.value === '' ? 'none' : this.value; updateSubscriptionPreview()">${promotionOptions(promotionId, memberId, planId)}</select></label>${manualBonusField()}<p id="subscriptionPreview" class="device-info full"></p>${paymentChoiceFields('paid_amount')}`, async (data) => {
    const created = await api('/api/subscriptions', { method: 'POST', body: JSON.stringify({ member_id: Number(data.member_id), plan_id: Number(data.plan_id), start_date: data.start_date, promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id), manual_bonus_days: Number(data.manual_bonus_days || 0) }) });
    const settled = await settleInvoicePayment(created.id, data, 'paid_amount').catch((error) => { scheduleAfterModal(() => toast(`Đã đăng ký gói, nhưng thu tiền ngay lỗi: ${error.message} — thu lại ở trang Thanh toán`, true), 450); return 'error'; });
    if (settled !== 'qr' && settled !== 'partial') scheduleAfterModal(() => openMemberDetail(created.member_id));
    return created;
  });
  // Đăng ký từ thẻ khuyến mại: giữ chương trình đã bấm khi đổi hội
  // viên (hội viên mặc định có thể không thuộc đối tượng chương
  // trình), đổi sang hội viên áp dụng được là chương trình hiện lại.
  const form = $('#modalForm');
  if (form) form.dataset.promotionId = promotionId ? String(promotionId) : '';
  updateSubscriptionPreview(true, promotionId);
}
function renewStartDate(subscriptionId) {
  // Gia hạn gói còn chạy bắt đầu ngày sau hạn gói cũ như server:
  // preview tính từ hôm nay thì báo hết hạn sớm hơn thật đúng số
  // ngày còn lại của gói cũ (vòng 232).
  const today = localDateText(new Date());
  const old = state.subscriptions.find((s) => legacyId(s.id) === legacyId(subscriptionId) && legacyId(subscriptionId) > 0);
  if (!old || subscriptionStatus(old.status) !== 'active') return today;
  const oldEnd = legacyDateText(old.end_date);
  if (!oldEnd || oldEnd < today) return today;
  const next = new Date(`${oldEnd}T00:00:00`);
  next.setDate(next.getDate() + 1);
  return localDateText(next);
}
function updateRenewPreview(memberId) {
  const subscriptionId = arguments[1] || '';
  const form = $('#modalForm');
  if (!form?.elements.plan_id) return;
  const plan = state.plans.find((p) => legacyId(p.id) === legacyId(form.elements.plan_id.value) && legacyId(form.elements.plan_id.value) > 0);
  if (!plan) return;
  const promotion = state.promotions.find((p) => legacyId(p.id) === legacyId(form.elements.promotion_id.value) && legacyId(form.elements.promotion_id.value) > 0);
  const benefitType = promotionBenefitType(promotion);
  const discount = promotion ? promotionValue(promotion, plan) : 0;
  const total = benefitType === 'bonus_days' ? Math.max(finiteNumber(plan.price_vnd), 0) : Math.max(finiteNumber(plan.price_vnd), 0) - discount;
  const manualBonus = manualBonusDays(form);
  const bonus = (benefitType === 'bonus_days' ? nonnegativeInt(promotionNumber(promotion.bonus_days)) : 0) + manualBonus;
  const end = subscriptionEndDate(renewStartDate(subscriptionId || form.dataset?.renewSubscriptionId || ''), nonnegativeInt(promotionNumber(plan.duration_months)), bonus);
  const promoField = form.querySelector?.('#renewPromotionField');
  if (promoField) promoField.style.display = eligiblePromotions(memberId || form.dataset?.renewMemberId || '', plan.id).length ? '' : 'none';
  const preview = $('#renewPreview');
  if (preview) preview.textContent = `Phải thu ${money(total)}${promotion ? ` · ${cleanLegacyText(promotion.name) || 'Khuyến mại'}: ${promotionBenefit(promotion)}` : ''}${manualBonus ? ` · Tặng thêm ${manualBonus} ngày` : ''}${end ? ` · Hết hạn ${end}` : ''}`;
  autofillPayAmount(form, 'paid_amount', total);
}
function renewSubscription(id) { const s = state.subscriptions.find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0); if (!s) { toast('Chưa có dữ liệu gói, bấm Làm mới rồi thử lại', true); return; } const selectedPlanId = state.plans.some((p) => planIsActive(p) && legacyId(p.id) === legacyId(s.plan_id)) ? legacyId(s.plan_id) : (state.plans.find((p) => planIsActive(p)) ? legacyId(state.plans.find((p) => planIsActive(p))?.id) : ''); if (!selectedPlanId) { toast('Chưa có gói tập đang mở bán để gia hạn', true); return; } openModal('Gia hạn gói', `<label>Gói gia hạn<select name="plan_id" onchange="this.form.elements.promotion_id.innerHTML = promotionOptions(this.form.dataset.promotionId || '', ${legacyId(s.member_id)}, this.value, '', renewStartDate(${legacyId(id)})); updateRenewPreview(${legacyId(s.member_id)}, ${legacyId(id)})">${planOptions(selectedPlanId)}</select></label><label id="renewPromotionField">Khuyến mại<select name="promotion_id" onchange="this.form.dataset.promotionId = this.value === '' ? 'none' : this.value; updateRenewPreview(${legacyId(s.member_id)}, ${legacyId(id)})">${promotionOptions('', legacyId(s.member_id), selectedPlanId, '', renewStartDate(id))}</select></label>${manualBonusField()}<p id="renewPreview" class="device-info full"></p>${paymentChoiceFields('paid_amount')}`, async (data) => { const created = await api(`/api/subscriptions/${legacyId(id)}/renew`, { method: 'POST', body: JSON.stringify({ plan_id: Number(data.plan_id), promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id), manual_bonus_days: Number(data.manual_bonus_days || 0) }) }); const settled = await settleInvoicePayment(created.id, data, 'paid_amount').catch((error) => { scheduleAfterModal(() => toast(`Đã gia hạn gói, nhưng thu tiền ngay lỗi: ${error.message} — thu lại ở trang Thanh toán`, true), 450); return 'error'; }); if (settled !== 'qr' && settled !== 'partial') scheduleAfterModal(() => openMemberDetail(legacyId(created.member_id) || legacyId(s.member_id))); return created; }); const renewForm = $('#modalForm'); if (renewForm) { renewForm.dataset.renewMemberId = String(legacyId(s.member_id)); renewForm.dataset.renewSubscriptionId = String(legacyId(id)); } updateRenewPreview(legacyId(s.member_id), legacyId(id)); }
function changeSubscription(id) { const s = state.subscriptions.find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0); if (!s) { toast('Chưa có dữ liệu gói, bấm Làm mới rồi thử lại', true); return; } const selectedPlanId = legacyId(state.plans.find((p) => planIsActive(p) && legacyId(p.id) !== legacyId(s.plan_id))?.id) || ''; if (!selectedPlanId) { toast('Chưa có gói khác đang mở bán để đổi', true); return; } openModal('Đổi gói', `<label>Gói mới<select name="plan_id" onchange="this.form.elements.promotion_id.innerHTML = promotionOptions(this.form.dataset.promotionId || '', ${legacyId(s.member_id)}, this.value, ${legacyId(s.promotion_id) || "''"}); updateChangePreview(this.form)">${planOptions(selectedPlanId)}</select></label><label>Khuyến mại<select name="promotion_id" onchange="this.form.dataset.promotionId = this.value === '' ? 'none' : this.value; updateChangePreview(this.form)">${promotionOptions('', legacyId(s.member_id), selectedPlanId, legacyId(s.promotion_id) || '')}</select></label>${manualBonusField()}<p id="changePreview" class="device-info full"></p>${paymentChoiceFields('paid_amount')}<p class="device-info full">Thanh toán luôn: để trống số tiền là thu đủ phần chênh sau khi trừ giá trị gói cũ (chuyển khoản mở QR đúng phần chênh); nhập số nhỏ hơn nếu thu một phần.</p>`, async (data) => { const created = await api(`/api/subscriptions/${legacyId(id)}/change`, { method: 'POST', body: JSON.stringify({ plan_id: Number(data.plan_id), promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id), manual_bonus_days: Number(data.manual_bonus_days || 0) }) }); const settleData = { ...data }; if (!moneyDigits(settleData.paid_amount || '')) delete settleData.paid_amount; const settled = await settleInvoicePayment(created.id, settleData, 'paid_amount').catch((error) => { scheduleAfterModal(() => toast(`Đã đổi gói, nhưng thu tiền ngay lỗi: ${error.message} — thu lại ở trang Thanh toán`, true), 450); return 'error'; }); if (settled !== 'qr' && settled !== 'partial') scheduleAfterModal(() => openMemberDetail(legacyId(created.member_id) || legacyId(s.member_id))); return created; }); updateChangePreview($('#modalForm')); }

function syncPaymentAmount(select) {
  // Đổi hóa đơn thì số tiền phải theo công nợ hóa đơn mới, không giữ
  // số tiền của hóa đơn cũ (QR/thu tay sẽ thu thừa hoặc bị server chặn).
  const invoice = state.invoices.find((item) => legacyId(item.id) === legacyId(select.value) && legacyId(select.value) > 0);
  const amount = select.form?.amount_vnd;
  if (invoice && amount) amount.value = invoiceDebt(invoice).toLocaleString('vi-VN');
}
function newPayment(invoiceId = '', presetMethod = '', presetAmount = 0) {
  if (invoiceId !== '' && invoiceId !== null && invoiceId !== undefined && !legacyId(invoiceId)) { toast('Chưa có dữ liệu hóa đơn, bấm Làm mới rồi thử lại', true); return; }
  const unpaid = state.invoices.filter((i) => invoiceDebt(i) > 0);
  if (!unpaid.length) { toast('Hiện không có hóa đơn nào còn công nợ'); return; }
  // Hóa đơn chỉ định đã cũ/đã trả đủ: rơi sang hóa đơn nợ đầu danh
  // sách là thu tiền nhầm người khác, báo làm mới như hội viên/gói/
  // khuyến mại đã cũ vòng 134/141/142.
  const invoice = legacyId(invoiceId) > 0
    ? unpaid.find((item) => legacyId(item.id) === legacyId(invoiceId))
    : unpaid[0];
  if (!invoice) { toast('Chưa có dữ liệu hóa đơn, bấm Làm mới rồi thử lại', true); return; }
  openModal('Thu tiền', `<label class="full">Hóa đơn<select name="invoice_id" onchange="syncPaymentAmount(this); refreshVietqr()">${invoiceOptions(invoice?.id || invoiceId)}</select></label><label>Số tiền<input name="amount_vnd" type="text" inputmode="numeric" data-money oninput="refreshVietqr()" onchange="refreshVietqr()" value="${esc((presetAmount > 0 ? Math.min(presetAmount, invoiceDebt(invoice)) : invoiceDebt(invoice)) || '')}" required /></label><label>Phương thức<select name="method" onchange="toggleVietqr(this)"><option value="cash" ${presetMethod === 'transfer' ? '' : 'selected'}>Tiền mặt</option><option value="transfer" ${presetMethod === 'transfer' ? 'selected' : ''}>Chuyển khoản (quét QR)</option></select></label><p class="device-info full">Có thể thu một phần, phần còn nợ vẫn hiện lại ở bảng công nợ.</p><div id="vietqrBox" class="full"></div><label class="full">Ghi chú<input name="note" /></label>`, async (data) => {
    const payment = await api('/api/payments', { method: 'POST', body: JSON.stringify({ invoice_id: Number(data.invoice_id), amount_vnd: Number(data.amount_vnd), method: data.method, note: data.note }) });
    return payment;
  });
  if (presetMethod === 'transfer') refreshVietqr();
}
function refreshVietqr() {
  // Gõ sửa số tiền/hóa đơn: chờ gõ xong mới tạo lại QR, tránh gọi API
  // từng phím và khách quét nhầm QR số tiền cũ. Lượt hỏi QR cũ bị vô
  // hiệu ngay, không chờ debounce xong mới hủy.
  vietqrSeq++;
  if (vietqrTimer) { clearInterval(vietqrTimer); vietqrTimer = null; }
  if (vietqrRefreshTimer) clearTimeout(vietqrRefreshTimer);
  vietqrRefreshTimer = setTimeout(() => {
    vietqrRefreshTimer = null;
    const method = $('#modalForm')?.elements?.method;
    if (method?.value === 'transfer' && !$('#modal').classList.contains('hidden')) toggleVietqr(method);
  }, 400);
}
async function copyVietqrCode(code) {
  const text = cleanLegacyText(code);
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    toast(`Đã sao chép nội dung ${text}`);
  } catch {
    const area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    try { document.execCommand('copy'); toast(`Đã sao chép nội dung ${text}`); }
    catch { toast(`Nội dung chuyển khoản: ${text}`, true); }
    area.remove();
  }
}
async function toggleVietqr(select) {
  const box = $('#vietqrBox');
  if (!box) return;
  const myVietqrSeq = ++vietqrSeq;
  if (vietqrTimer) { clearInterval(vietqrTimer); vietqrTimer = null; }
  if (select.value !== 'transfer') { box.innerHTML = ''; return; }
  const form = select.closest('form');
  const invoiceId = Number(form?.invoice_id?.value || 0);
  // Chỉ nhận số nguyên hoặc nhóm nghìn (300.000): số âm/lẻ bỏ dấu rồi
  // tạo QR số khác là khách quét trả sai số tiền.
  const amountText = cleanLegacyText(form?.amount_vnd?.value || '0');
  const amountCore = amountText.replace(/([0-9])[.,]00$/, '$1');
  const amount = (/^[0-9]+$/.test(amountCore.replace(/\s/g, ''))
    || /^[0-9]{1,3}([.,][0-9]{3})+$/.test(amountCore))
    ? Number(amountCore.replace(/\D/g, '')) || 0 : 0;
  if (!invoiceId || !amount) { box.innerHTML = '<p class="device-info">Chọn hóa đơn và nhập số tiền để hiện mã QR.</p>'; return; }
  box.innerHTML = '<p class="device-info">Đang tạo mã QR…</p>';
  try {
    const qr = await api(`/api/vietqr?invoice_id=${invoiceId}&amount=${amount}`);
    if (myVietqrSeq !== vietqrSeq) return;
    if (!qr.url) { box.innerHTML = '<p class="device-info">Không tạo được mã QR cho hóa đơn này. Kiểm tra cài đặt VietQR ở trang Thanh toán và trạng thái hóa đơn rồi thử lại.</p>'; return; }
    box.innerHTML = `<div style="text-align:center;padding:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:16px"><img src="${esc(qr.url)}" alt="Mã QR chuyển khoản" style="width:220px;border-radius:14px"><p style="margin:8px 0 0">Khách quét mã này, nội dung <strong>${esc(qr.code)}</strong>. Đang chờ tiền về…</p><button type="button" class="secondary small-btn" onclick="copyVietqrCode('${esc(qr.code)}')">Sao chép nội dung</button><p id="vietqrStatus" style="margin:6px 0 0;font-weight:700;color:#059669"></p></div>`;
    let vietqrPolling = false;
    // Số tiền mã QR đang hiện: nhận một phần thì tạo lại QR theo số
    // còn nợ, không gọi lại khi số còn nợ không đổi. Nợ lúc phát hành
    // QR là mốc so: QR thu một phần (100k trên hóa đơn nợ 300k) mà
    // so với số tiền QR thì lượt poll đầu đã "thấy nợ khác" rồi tạo
    // lại QR 300k, khách quét sau 5 giây chuyển thừa 200k. Chỉ tạo
    // lại khi nợ thật sự ĐỔI so với lúc phát hành QR này — giảm (đã
    // thu một phần) hay tăng (quầy khác xóa phiếu thu/sửa hóa đơn).
    // Nợ tăng chỉ tin khi hóa đơn có thật trong state: hóa đơn vắng
    // (mốc rơi về số tiền QR) mà "tăng" thì tạo lại thành nợ toàn
    // hóa đơn là đúng lỗi vòng 179.
    let lastQrAmount = amount;
    const qrInvoice = (state.invoices || []).find((item) => legacyId(item.id) === invoiceId);
    let lastQrDebt = invoiceDebt(qrInvoice) || amount;
    let lastQrDebtKnown = Boolean(qrInvoice && invoiceDebt(qrInvoice) > 0);
    vietqrTimer = setInterval(async () => {
      if (myVietqrSeq !== vietqrSeq) { clearInterval(vietqrTimer); vietqrTimer = null; return; }
      // Hỏi SePay chậm hơn chu kỳ 5 giây thì bỏ lượt này, không chồng
      // nhiều lượt hỏi cùng lúc (kết quả cũ về sau ghi đè kết quả mới).
      if (vietqrPolling) return;
      vietqrPolling = true;
      try {
        const status = await api(`/api/vietqr/status?invoice_id=${invoiceId}`);
        if (myVietqrSeq !== vietqrSeq) return;
        const statusEl = $('#vietqrStatus');
        if (legacyBool(status.cancelled)) {
          clearInterval(vietqrTimer);
          vietqrTimer = null;
          // Dỡ luôn khung QR: chỉ đổi chữ trạng thái thì ảnh QR vẫn
          // còn đó cho khách quét, tiền chuyển vào hóa đơn đã hủy.
          // Giữ lại <p id="vietqrStatus"> để trạng thái hủy vẫn đọc
          // được qua đúng phần tử cũ.
          box.innerHTML = '<p id="vietqrStatus" class="device-info">Hóa đơn đã hủy — không thu QR cho hóa đơn này nữa, khách đã chuyển thì hoàn lại.</p>';
          toast('Hóa đơn đã hủy, không thu QR nữa', true);
          await loadAll().catch(() => {});
          return;
        }
        if (legacyBool(status.paid) && legacyBool(status.fully_paid)) {
          clearInterval(vietqrTimer);
          vietqrTimer = null;
          const receivedAmount = nonnegativeInt(status.amount);
          if (statusEl) statusEl.textContent = receivedAmount
            ? `Đã nhận ${receivedAmount.toLocaleString('vi-VN')}đ — thanh toán thành công!`
            : 'Hóa đơn đã thanh toán đủ!';
          toast('Đã nhận tiền, hóa đơn đã thanh toán');
          // Tiền đã về: tải lại lỗi không được ghi đè thành "chưa kiểm
          // tra được" và giữ khung QR mở như chưa nhận tiền.
          await loadAll().catch(() => {});
          if (myVietqrSeq === vietqrSeq) closeModal();
        } else {
          // Nhận một phần: giữ khung + tiếp tục chờ phần còn lại, không
          // báo đã thanh toán đủ khi hóa đơn còn nợ. Poll SePay chỉ báo
          // paid khi có tiền SePay mới — quầy khác thu tay một phần thì
          // paid vẫn false nhưng debt_vnd tươi đã giảm; QR cũ vẫn mang
          // số nợ ban đầu thì khách quét lại chuyển thừa phần đã nhận.
          const remainingDebt = nonnegativeInt(status.debt_vnd);
          // Poll sau thành công thì thông báo lỗi SePay cũ phải mất,
          // không để lễ tân tưởng vẫn chưa kiểm tra được tiền về.
          if (statusEl && statusEl.textContent.startsWith('Chưa kiểm tra được')) statusEl.textContent = '';
          if (legacyBool(status.paid)) {
            if (statusEl) statusEl.textContent = `Đã nhận một phần, còn nợ ${remainingDebt.toLocaleString('vi-VN')}đ — đang chờ tiếp…`;
          }
          // QR cũ vẫn mang số nợ ban đầu: khách quét lại chuyển thừa
          // phần đã nhận, phần thừa chỉ còn nhật ký hoàn tiền. Tạo lại
          // QR theo số còn nợ để lần quét sau đúng số tiền; chỉ ghi
          // nhận số mới SAU KHI tạo lại thành công — tạo lại lỗi mà
          // ghi nhận trước thì lần poll sau thấy nợ bằng số đã ghi nên
          // không thử lại nữa, QR cũ sai số ở lại mãi.
          if (remainingDebt > 0 && (remainingDebt < lastQrDebt || (lastQrDebtKnown && remainingDebt > lastQrDebt))) {
            if (!legacyBool(status.paid) && statusEl) statusEl.textContent = `Còn nợ ${remainingDebt.toLocaleString('vi-VN')}đ — đang chờ tiếp…`;
            // Ô số tiền đồng bộ số còn nợ mới như QR tạo lại: giữ số
            // cũ thì bấm Lưu thu tay là thu thừa phần quầy khác đã thu.
            if (form?.amount_vnd) form.amount_vnd.value = remainingDebt.toLocaleString('vi-VN');
            try {
              const nextQr = await api(`/api/vietqr?invoice_id=${invoiceId}&amount=${remainingDebt}`);
              if (myVietqrSeq === vietqrSeq && nextQr && nextQr.url) {
                const qrImg = box.querySelector('img');
                if (qrImg) qrImg.src = nextQr.url;
                lastQrAmount = remainingDebt;
                lastQrDebt = remainingDebt;
                lastQrDebtKnown = true; // nợ nay lấy từ trạng thái server, tin được cả hai chiều
              }
            } catch { /* giữ QR cũ, lần poll sau thử lại */ }
          }
        }
      } catch (error) {
        // Lỗi cấu hình/mạng phải hiện rõ, không để lễ tân chờ tiền về
        // trong khi hệ thống không kiểm tra được (sai/chưa có mã SePay).
        if (myVietqrSeq === vietqrSeq) {
          const statusEl = $('#vietqrStatus');
          if (statusEl) statusEl.textContent = `Chưa kiểm tra được tiền về: ${error.message}`;
        }
      } finally { vietqrPolling = false; }
    }, 5000);
  } catch { if (myVietqrSeq === vietqrSeq) box.innerHTML = '<p class="device-info">Không tạo được mã QR, thử lại sau.</p>'; }
}
async function saveVietqr() {
  // Bấm đúp gửi hai lượt cùng expected_version: lượt sau báo lỗi version
  // oan dù lượt đầu đã lưu. Đăng xuất giữa lúc lưu thì kết quả về sau
  // không điền lại số tài khoản lên màn đăng nhập.
  if (vietqrSaving) return;
  // Cài đặt chưa tải được (form trắng) mà lưu là xóa ngân hàng/số
  // tài khoản/tên đã cấu hình trên server: bắt làm mới trước.
  const loadedSettings = state.vietqrSettings || state.vietqr;
  if (!loadedSettings || typeof loadedSettings !== 'object' || Array.isArray(loadedSettings)) {
    toast('Chưa tải được cài đặt VietQR, hãy bấm Làm mới rồi lưu lại', true);
    return;
  }
  vietqrSaving = true;
  const token = state.token;
  const payload = { bank: $('#vietqrBank').value.trim(), account: vietqrAccountText($('#vietqrAccount').value), account_name: $('#vietqrName').value.trim(), sepay_token: $('#vietqrSepay').value.trim(), expected_version: $('#vietqrBank').dataset.version || '' };
  try {
    const saved = await api('/api/settings/vietqr', { method: 'PUT', body: JSON.stringify(payload) });
    if (state.token !== token) return;
    state.vietqr = saved;
    state.vietqrSettings = state.vietqr;
    // Sửa form trong lúc đang lưu: phần vừa sửa chưa được gửi, kết
    // quả lưu cũ không được xóa dirty/ghi đè mất phần đó. Version
    // vẫn cập nhật theo bản đã lưu để lần lưu sau không lỗi version.
    const editedDuringSave = (
      $('#vietqrBank').value.trim() !== payload.bank
      || vietqrAccountText($('#vietqrAccount').value) !== payload.account
      || $('#vietqrName').value.trim() !== payload.account_name
      || $('#vietqrSepay').value.trim() !== payload.sepay_token);
    if (editedDuringSave) {
      ['#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].forEach((sel) => { const el = $(sel); if (el) el.dataset.dirty = '1'; });
      if (saved && saved.version !== null && saved.version !== undefined) {
        $('#vietqrBank').dataset.version = nonnegativeInt(saved.version);
      }
      if ($('#vietqrSepay').value.trim() === payload.sepay_token) {
        $('#vietqrSepay').value = '';
        delete $('#vietqrSepay').dataset.dirty;
      }
    } else {
      ['#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].forEach((sel) => { const el = $(sel); if (el) delete el.dataset.dirty; });
      $('#vietqrSepay').value = '';
    }
    fillVietqrForm();
    toast('Đã lưu thông tin VietQR');
  } catch (error) {
    // Máy khác vừa sửa cài đặt (version cũ): tải lại version mới,
    // giữ nguyên nội dung đang gõ để bấm lưu lại là được.
    await loadAll().catch(() => {});
    const fresh = state.vietqrSettings || state.vietqr;
    if (state.token === token && fresh && fresh.version !== null
        && fresh.version !== undefined && $('#vietqrBank')) {
      $('#vietqrBank').dataset.version = nonnegativeInt(fresh.version);
    }
    if (state.token === token) toast(error.message, true);
  }
  finally { vietqrSaving = false; }
}
function fillVietqrForm() {
  const v = state.vietqrSettings || state.vietqr || {};
  // Tài khoản lưu dạng số thực "123456.0" hiện nguyên văn thì bấm
  // lưu bị server từ chối vì có dấu chấm, badge cũng sai số.
  const account = vietqrAccountText(v.account);
  const dirty = ['#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].some((sel) => $(sel)?.dataset?.dirty);
  if (!dirty) {
    if ($('#vietqrBank')) { $('#vietqrBank').value = cleanLegacyText(v.bank); $('#vietqrBank').dataset.version = v.version === null || v.version === undefined || v.version === '' ? '' : nonnegativeInt(v.version); }
    if ($('#vietqrAccount')) $('#vietqrAccount').value = account;
    if ($('#vietqrName')) $('#vietqrName').value = cleanLegacyText(v.account_name);
  }
  const badgeEl = $('#vietqrConfigBadge');
  if (badgeEl) {
    const configured = v.configured === null || v.configured === undefined ? Boolean(cleanLegacyText(v.bank) && account) : legacyBool(v.configured);
    badgeEl.textContent = configured ? (account ? `${cleanLegacyText(v.bank)} · ${account}` : 'Đã cấu hình') : 'Chưa cấu hình';
    badgeEl.className = `badge ${configured ? 'active' : 'partial'}`;
  }
}
let bellSeq = 0;
async function refreshNotifications() {
  if (!state.token) return;
  const myBellSeq = ++bellSeq;
  try {
    const notifications = await api('/api/notifications');
    if (myBellSeq !== bellSeq || !state.token) return;
    state.notifications = asObjectList(notifications);
    renderBell();
  } catch { /* giữ chuông cũ */ }
}
function renderBell() {
  // Mục chuông trùng hệt (cùng loại/người/nội dung, id biến thể) chỉ
  // hiện và đếm một lần; loại khác nhau của cùng người vẫn giữ đủ.
  // Chuông cũ của phiên trước/lỗi tải giữ chuông cũ: PT và vai trò lạ
  // không hiện mục nợ/tồn kho dù state còn dữ liệu tài chính (vòng 222).
  const bellRole = canonicalRole(state.user?.role);
  const bellRestricted = bellRole !== 'admin' && bellRole !== 'staff';
  const bellSeen = new Set();
  const items = asObjectList(state.notifications).filter((item) => {
    if (bellRestricted && ['debt', 'stock'].includes(cleanLegacyKey(item.kind))) return false;
    const key = [cleanLegacyKey(item.kind), legacyId(item.member_id),
      cleanLegacyText(item.title), cleanLegacyText(item.detail)].join('|');
    if (bellSeen.has(key)) return false;
    bellSeen.add(key);
    return true;
  });
  const badgeEl = $('#bellBadge');
  if (badgeEl) { badgeEl.textContent = items.length; badgeEl.classList.toggle('hidden', items.length === 0); }
  const panel = $('#bellPanel');
  if (panel) panel.innerHTML = items.length ? items.map((item) => { const page = cleanLegacyKey(item.page); return `<button class="bell-item" onclick="openNotification(${legacyId(item.member_id)}, '${pageMeta[page] ? page : 'dashboard'}')"><strong>${esc(cleanLegacyText(item.title))}</strong><small>${esc(cleanLegacyText(item.detail))}</small></button>`; }).join('') : '<p class="bell-empty">Không có thông báo mới.</p>';
}
function toggleBell(event) {
  event.stopPropagation();
  $('#bellPanel').classList.toggle('hidden');
}
document.addEventListener('click', (event) => {
  const panel = $('#bellPanel');
  if (panel && !panel.classList.contains('hidden') && !event.target.closest('.bell-wrap')) panel.classList.add('hidden');
});
function openNotification(memberId, page) {
  $('#bellPanel').classList.add('hidden');
  if (memberId) { openMemberDetail(memberId); return; }
  showPage(page);
}
function newCheckin(memberId = '') {
  if (memberId !== '' && memberId !== null && memberId !== undefined
      && !state.members.some((m) => legacyId(m.id) === legacyId(memberId) && legacyId(memberId) > 0)) {
    toast('Chưa có dữ liệu hội viên, bấm Làm mới rồi thử lại', true); return;
  }
  if (!state.members.length) { toast('Chưa có hội viên để check-in'); return; }
  // Chỉ liệt kê người vào được lúc này: có gói đang chạy/tập thử/
  // vé ngày hôm nay, không tạm khóa, chưa đang trong phòng. Liệt kê
  // cả người hết gói/khóa là chọn xong mới bị server từ chối.
  const insideIds = new Set(state.checkins
    .filter((c) => isInsideNow(c)).map((c) => legacyId(c.member_id)));
  const eligibleMembers = state.members.filter((m) => {
    const status = memberStatusValue(m);
    if (status === 'locked' || insideIds.has(legacyId(m.id))) return false;
    return status === 'active' || status === 'trial'
      || legacyBool(m.has_day_ticket_today);
  });
  if (!eligibleMembers.length) {
    toast('Chưa có hội viên nào vào được lúc này (cần gói còn hạn, tập thử hoặc vé ngày hôm nay)', true);
    return;
  }
  if (legacyId(memberId) > 0
      && !eligibleMembers.some((m) => legacyId(m.id) === legacyId(memberId))) {
    toast('Hội viên này chưa vào được lúc này, kiểm tra gói/vé ngày hoặc lượt đang trong phòng', true);
    return;
  }
  openModal('Check-in', `<label>Hội viên<select name="member_id">${memberOptions(memberId, eligibleMembers)}</select></label><label>Nguồn<select name="source"><option value="manual">Thủ công</option><option value="face">Quét mặt</option></select></label><p class="device-info full">Máy quét tự ghi lượt quét, không cần bấm ở đây. Chọn Thủ công khi tự bấm check-in cho khách; chỉ chọn Quét mặt khi ghi lại một lượt quét từ máy.</p>`, async (data) => {
    const token = state.token;
    const checkin = await api('/api/checkins', { method: 'POST', body: JSON.stringify({ member_id: Number(data.member_id), source: data.source }) });
    setTimeout(() => { if (state.token === token) showScanToast({
      id: `manual-in-${checkin.id}`,
      member_id: checkin.member_id,
      member_code: checkin.member_code,
      member_name: checkin.member_name,
      member_avatar: checkin.member_avatar,
      occurred_at: checkin.checkin_at,
      checkin_at: checkin.checkin_at,
      source: checkin.source || 'manual',
      result: 'checkin',
    }); }, 120);
    return checkin;
  });
}
async function checkout(id) {
  const checkinId = legacyId(id);
  if (!checkinId) { toast('Chưa có dữ liệu lượt vào, bấm Làm mới rồi thử lại', true); return; }
  const actionKey = `checkout-${checkinId}`;
  if (inFlightActions.has(actionKey)) return;
  inFlightActions.add(actionKey);
  try {
  const token = state.token;
  let done;
  try { done = await api(`/api/checkins/${checkinId}/checkout`, { method: 'POST', body: '{}' }); }
  catch (error) { if (state.token === token) toast(error.message, true); return; }
  try { await loadAll(true); } catch { if (state.token === token) toast('Đã check-out nhưng tải lại dữ liệu lỗi — bấm Làm mới để xem bản mới nhất', true); }
  if (state.token !== token) return; // đăng xuất/đăng nhập lại lúc chờ: không hiện toast phiên cũ
  showScanToast({
    id: `manual-out-${checkinId}-${Date.now()}`,
    member_id: done.member_id,
    member_code: done.member_code,
    member_name: done.member_name,
    member_avatar: done.member_avatar,
    occurred_at: done.checkout_at,
    checkin_at: done.checkin_at,
    checkout_at: done.checkout_at,
    source: 'manual',
    result: 'checkout',
  });
  } finally { inFlightActions.delete(actionKey); }
}

function setMemberFilter(filter) {
  state.memberFilter = filter;
  document.querySelectorAll('#memberFilters button').forEach((item) => item.classList.toggle('active', item.dataset.filter === filter));
  showPage('members');
  renderMembers();
}

function memberDebtInvoice(memberId) {
  return state.invoices.find((invoice) => legacyId(invoice.member_id) === legacyId(memberId) && legacyId(memberId) > 0 && invoiceDebt(invoice) > 0);
}

function subscriptionDebtInvoice(subscriptionId) {
  // Gói đã đổi: hóa đơn gói mới trả đủ nhưng hóa đơn chuỗi gói cũ còn
  // nợ thì nút Thu tiền vẫn phải tìm được khoản nợ đó.
  const chainIds = [legacyId(subscriptionId)];
  let cursor = state.subscriptions.find((s) => legacyId(s.id) === legacyId(subscriptionId) && legacyId(subscriptionId) > 0);
  while (legacyId(cursor?.renewed_from_id)) {
    const predecessor = state.subscriptions.find((s) => legacyId(s.id) === legacyId(cursor.renewed_from_id));
    if (!predecessor || subscriptionStatus(predecessor.status) !== 'changed' || chainIds.includes(legacyId(predecessor.id))) break;
    chainIds.push(legacyId(predecessor.id));
    cursor = predecessor;
  }
  return state.invoices.find((invoice) => chainIds.includes(legacyId(invoice.subscription_id)) && invoiceDebt(invoice) > 0);
}

function quickPayMember(memberId) {
  const invoice = memberDebtInvoice(memberId);
  if (!invoice) { toast('Hội viên không còn công nợ'); return; }
  newPayment(invoice.id);
}

function quickPaySubscription(subscriptionId) {
  const invoice = subscriptionDebtInvoice(subscriptionId);
  if (!invoice) { toast('Đăng ký này không còn công nợ'); return; }
  newPayment(invoice.id);
}

function quickCheckinMember(memberId) {
  const id = legacyId(memberId);
  const open = state.checkins.find((checkin) => legacyId(checkin.member_id) === id && id > 0 && isInsideNow(checkin));
  if (open) { checkout(legacyId(open.id)); return; }
  const member = state.members.find((m) => legacyId(m.id) === id && id > 0);
  if (memberStatusValue(member) === 'locked') { toast('Hội viên đang tạm khóa'); openMemberDetail(id); return; }
  if (member && !member.active_subscription && memberStatusValue(member) !== 'trial' && !legacyBool(member.has_day_ticket_today)) { toast('Hội viên chưa có gói hợp lệ, đăng ký gói trước'); newSubscription(id); return; }
  newCheckin(id);
}

function setCheckinFilter(filter) {
  state.checkinFilter = filter;
  document.querySelectorAll('#checkinFilters button').forEach((item) => item.classList.toggle('active', item.dataset.filter === filter));
  showPage('checkins');
  renderCheckins();
}

function openPlanMembers(planId) {
  const plan = state.plans.find((p) => legacyId(p.id) === legacyId(planId) && legacyId(planId) > 0);
  if (!plan) { toast('Chưa có dữ liệu gói tập, bấm Làm mới rồi thử lại', true); return; }
  const subs = state.subscriptions.filter((s) => legacyId(s.plan_id) === legacyId(planId) && legacyId(planId) > 0);
  const rows = subs.map((s) => `<div class="list-item">${memberCell(s.member_name, s.member_code, s.member_avatar, `${legacyDateText(s.start_date)} → ${legacyDateText(s.end_date)}`)}<div class="actions"><button class="secondary small-btn" type="button" onclick="closeModal(); openMemberDetail(${legacyId(s.member_id)})">Hồ sơ</button>${subscriptionStatus(s.status) === 'active' ? `<button class="secondary small-btn" type="button" onclick="closeModal(); renewSubscription(${legacyId(s.id)})">Gia hạn</button>` : ''}</div></div>`).join('') || '<p class="empty-state">Chưa có hội viên dùng gói này.</p>';
  openModal(`Hội viên dùng gói ${plan ? planDisplayName(plan) : ''}`, `<div class="list full">${rows}</div>`, async () => {}, false);
}

function openPromotionUsage(promotionId) {
  const promotion = (state.promotions || []).find((p) => legacyId(p.id) === legacyId(promotionId) && legacyId(promotionId) > 0);
  if (!promotion) { toast('Chưa có dữ liệu khuyến mại, bấm Làm mới rồi thử lại', true); return; }
  const subs = state.subscriptions.filter((s) => legacyId(s.promotion_id) === legacyId(promotionId) && legacyId(promotionId) > 0);
  const todayText = localDateText(new Date());
  const rows = subs.map((s) => {
    const status = subscriptionStatus(s.status);
    const startDate = legacyDateText(s.start_date);
    const endDate = legacyDateText(s.end_date);
    const plan = state.plans.find((item) => legacyId(item.id) === legacyId(s.plan_id) && legacyId(s.plan_id) > 0);
    const planName = cleanLegacyText(s.plan_name) || (plan ? planDisplayName(plan) : 'Không rõ gói');
    const statusLabel = status !== 'active' ? (statusText[status] || status) : startDate > todayText ? 'xếp hàng' : endDate < todayText ? 'Hết hạn' : (statusText[status] || status);
    return `<div class="list-item">${memberCell(s.member_name, s.member_code, s.member_avatar, `${planName} · ${startDate} → ${endDate} · ${statusLabel}`)}<button class="secondary small-btn" type="button" onclick="closeModal(); openMemberDetail(${legacyId(s.member_id)})">Hồ sơ</button></div>`;
  }).join('') || '<p class="empty-state">Chưa có lượt dùng khuyến mại này.</p>';
  openModal(`Lượt dùng: ${cleanLegacyText(promotion?.name) || ''}`, `<div class="list full">${rows}</div>`, async () => {}, false);
}

async function openMemberDetail(memberId) {
  const myDetailSeq = ++memberDetailSeq;
  const token = state.token;
  const capturedModalSeq = state.modalSeq;
  let detail;
  try { detail = await api(`/api/members/${legacyId(memberId)}/detail`); }
  catch (error) { if (myDetailSeq === memberDetailSeq && state.token === token) toast(error.message, true); return; }
  // Form khác đã mở lúc hồ sơ đang tải (hoặc đã đổi phiên): hồ sơ về
  // muộn không ghi đè form đang gõ dở.
  if (myDetailSeq !== memberDetailSeq || state.token !== token || state.modalSeq !== capturedModalSeq) return;
  const rawMember = (detail && typeof detail.member === 'object' && detail.member) || {};
  const m = {
    ...rawMember,
    full_name: cleanLegacyText(rawMember.full_name) || 'Hội viên không tên',
    code: cleanLegacyText(rawMember.code),
    phone: cleanLegacyText(rawMember.phone),
    email: cleanLegacyText(rawMember.email),
    face_status: cleanLegacyText(rawMember.face_status),
    status: cleanLegacyKey(rawMember.status),
    trial_until: legacyDateText(rawMember.trial_until),
    debt_vnd: Math.max(finiteNumber(rawMember.debt_vnd), 0),
  };
  detailMember = m;
  const sub = m.current_subscription || m.active_subscription;
  const isTrainer = canonicalRole(state.user?.role) === 'trainer';
  const debtInvoice = asObjectList(detail.invoices).find((invoice) => invoiceDebt(invoice) > 0);
  const recentCheckins = asObjectList(detail.checkins).slice(0, 5).map((c) => { const source = checkinSource(c); return `<div class="list-item"><span>${esc(legacyDateTimeText(c.checkin_at))} → ${esc(checkoutValue(c) || (isInsideNow(c) ? 'Đang trong phòng' : 'Chưa tới giờ'))}</span><span class="badge ${source === 'face' ? 'frozen' : 'partial'}">${source === 'face' ? 'Quét mặt' : 'Thủ công'}</span></div>`; }).join('') || '<p class="empty-state">Chưa có lịch sử ra vào.</p>';
  // paid_at ở hồ sơ đã về giờ địa phương từ server (member_detail
  // _localize_times, như checkin/invoice trong cùng hồ sơ): chỉ dùng
  // legacyDateTimeText, không bọc fmtUtcToLocal như trang Thanh toán
  // (list_payments trả UTC nguyên văn) kẻo cộng thêm 7 tiếng, thanh
  // toán buổi tối nhảy sang ngày hôm sau (vòng 158).
  const recentPayments = asObjectList(detail.payments).slice(0, 5).map((p) => `<div class="list-item"><span>${esc(legacyDateTimeText(p.paid_at))}${cleanLegacyText(p.invoice_code) ? ` · ${esc(invoiceCodeText(p.invoice_code, p.invoice_id))}` : ''}${invoiceStatus(p.invoice_status) === 'cancelled' ? ' · hóa đơn đã hủy' : ''}</span><strong>${money(p.amount_vnd)}</strong></div>`).join('') || '<p class="empty-state">Chưa có thanh toán.</p>';
  const subscriptionList = asObjectList(detail.subscriptions).map((s) => {
    const status = subscriptionStatus(s.status);
    const startDate = legacyDateText(s.start_date);
    const endDate = legacyDateText(s.end_date);
    const promotionName = cleanLegacyText(s.promotion_name);
    const missed = (Array.isArray(s.missed_promotions) ? s.missed_promotions : [])
      .map((name) => cleanLegacyText(name)).filter(Boolean);
    const statusLabel = status !== 'active' ? (statusText[status] || status)
      : startDate > localDateText(new Date()) ? 'xếp hàng'
      : endDate < localDateText(new Date()) ? 'Hết hạn' : (statusText[status] || status);
    return `<div class="list-item"><div><strong>${esc(cleanLegacyText(s.plan_name) || 'Không rõ gói')}</strong><br><small class="text-muted">${esc(startDate)} → ${esc(endDate)} · ${esc(statusLabel)}</small><br><span class="promo-chip${promotionName ? '' : (missed.length ? ' missed' : '')}">${promotionName ? `${ICONS.tag} Ngày khuyến mại: ${esc(promotionName)}${nonnegativeInt(s.bonus_days_applied) ? ` · +${nonnegativeInt(s.bonus_days_applied)} ngày tập` : ''}` : (missed.length ? `${ICONS.alert} Ngày có khuyến mại nhưng chưa áp dụng: ${esc(missed.join(', '))}` : 'Ngày thường · không có khuyến mại')}</span>${nonnegativeInt(s.manual_bonus_days) ? `<br><span class="promo-chip">Tặng thêm ${nonnegativeInt(s.manual_bonus_days)} ngày · hết hạn ${esc(endDate)}</span>` : ''}</div>${status === 'active' ? `<div class="actions"><button class="secondary small-btn" type="button" onclick="closeModal(); renewSubscription(${legacyId(s.id)})">Gia hạn</button><button class="secondary small-btn" type="button" onclick="closeModal(); changeSubscription(${legacyId(s.id)})">Đổi gói</button></div>` : ''}</div>`;
  }).join('') || '<p class="empty-state">Chưa đăng ký gói.</p>';
  const invoiceList = asObjectList(detail.invoices).map((invoice) => {
    const cancelled = invoiceStatus(invoice.status) === 'cancelled';
    const debt = invoiceDebt(invoice);
    const paid = Math.max(finiteNumber(invoice.paid_vnd), 0);
    const lastPaid = legacyDateTimeText(invoice.last_paid_at).slice(0, 10);
    const paidNote = cancelled ? ' · hóa đơn đã hủy'
      : debt <= 0 && lastPaid && lastPaid <= localDateText(new Date()) ? ` · Đã thanh toán ngày ${esc(lastPaid)}`
      : paid > 0 && lastPaid && lastPaid <= localDateText(new Date()) ? ` · Trả gần nhất ${esc(lastPaid)}` : '';
    return `<div class="list-item"><div><strong>${esc(invoiceCodeText(invoice.code, invoice.id))}</strong><br><small class="text-muted">Tổng ${money(invoice.total_vnd)} · Đã trả ${money(paid)}${paidNote}</small></div><div class="actions"><span class="${debt > 0 ? 'text-danger' : 'text-muted'}">${money(debt)}</span>${debt > 0 ? `<button class="primary small-btn" type="button" onclick="closeModal(); newPayment(${legacyId(invoice.id)})">Thu tiền</button>` : ''}</div></div>`;
  }).join('') || '<p class="empty-state">Chưa có hóa đơn.</p>';
  const dayTicketList = asObjectList(detail.day_tickets).slice(0, 10).map((t) => `<div class="list-item"><span>Vé ngày ${esc(legacyDateText(t.valid_date))}</span><strong>${money(t.price_vnd)} · ${esc(typeof dayTicketStatusText === 'function' ? dayTicketStatusText(t) : (legacyBool(t.is_paid) ? 'đã thanh toán' : 'chưa thanh toán'))}</strong></div>`).join('') || '<p class="empty-state">Chưa mua vé ngày.</p>';
  const isLead = (typeof memberKindKey === 'function' ? memberKindKey(rawMember.member_kind) : cleanLegacyKey(rawMember.member_kind)) === 'lead' && !cleanLegacyText(rawMember.converted_at);
  const faceList = asObjectList(detail.face_events).slice(0, 5).map((event) => { const result = faceResult(event); return `<div class="list-item"><span>${esc(legacyDateTimeText(event.occurred_at))}</span><span class="badge ${result === 'rejected' ? 'expired' : 'active'}">${result === 'rejected' ? 'Bị từ chối' : 'Đã nhận'}</span></div>`; }).join('') || '<p class="empty-state">Chưa có lượt quét mặt.</p>';
  const attendance = (detail.attendance && typeof detail.attendance === 'object' && !Array.isArray(detail.attendance)) ? detail.attendance : { total_days: 0, total_visits: 0, days_this_month: 0, visits_this_month: 0, current_streak_days: 0, dates: [] };
  const attendanceList = asObjectList(attendance.dates).slice(0, 14).map((item) => { const firstIn = legacyDateTimeText(item.first_in); const lastOut = legacyDateTimeText(item.last_out); const hasOpen = legacyBool(item.has_open); return `<div class="list-item"><span><strong>${esc(legacyDateText(item.day))}</strong></span><span>${nonnegativeInt(item.visits)} lượt${firstIn ? ` · vào ${esc(firstIn.slice(11, 16))}` : ''}${hasOpen ? ' · đang trong phòng' : lastOut ? ` · ra ${esc(lastOut.slice(11, 16))}` : ' · đang trong phòng'}</span></div>`; }).join('') || '<p class="empty-state">Chưa có ngày đi tập.</p>';
  // Chỉ số ngày tương lai/ngày rác đời cũ chưa phải lịch sử thật:
  // hiện trong hồ sơ và lấy làm mốc chênh lệch làm lần đo thật gần
  // nhất báo tăng/giảm sai như thanh toán/lượt vào tương lai.
  const measurements = asObjectList(detail.measurements).filter((item) => {
    const day = legacyDateText(item.measured_on);
    return /^\d{4}-\d{2}-\d{2}$/.test(day)
      && legacyDateText(day) === day
      && day <= localDateText(new Date());
  });
  const salesList = asObjectList(detail.sales).map((item) => `<div class="list-item"><span>${esc(cleanLegacyText(item.product_name) || 'Sản phẩm')} × ${nonnegativeInt(item.quantity) || 1}</span><strong>${money(item.total_vnd)}</strong></div>`).join('') || '<p class="empty-state">Chưa mua hàng.</p>';
  const measurementList = measurements.slice(0, 6).map((item, index) => {
    const prev = measurements[index + 1];
    const weight = typeof measurementNumber === 'function' ? measurementNumber(item.weight_kg, 'weight_kg') : finiteNumber(item.weight_kg);
    const prevWeight = prev ? (typeof measurementNumber === 'function' ? measurementNumber(prev.weight_kg, 'weight_kg') : finiteNumber(prev.weight_kg)) : 0;
    const diff = prev && weight > 0 && prevWeight > 0 ? ` (${weight - prevWeight >= 0 ? '+' : ''}${(weight - prevWeight).toFixed(1)}kg)` : '';
    const height = typeof measurementNumber === 'function' ? measurementNumber(item.height_cm, 'height_cm') : finiteNumber(item.height_cm); const bodyFat = typeof measurementNumber === 'function' ? measurementNumber(item.body_fat_percent, 'body_fat_percent') : finiteNumber(item.body_fat_percent); return `<div class="list-item"><span><strong>${esc(legacyDateText(item.measured_on))}</strong></span><span>${weight > 0 ? `${weight}kg${diff}` : ''}${height > 0 ? ` · ${height}cm` : ''}${finiteNumber(item.bmi) > 0 ? ` · BMI ${finiteNumber(item.bmi)}` : ''}${bodyFat > 0 ? ` · mỡ ${bodyFat}%` : ''}</span></div>`;
  }).join('') || '<p class="empty-state">Chưa có chỉ số cơ thể.</p>';
  openModal('Hồ sơ hội viên', `
    <div class="member-detail full">
      <div class="member-detail-head">
        ${avatarHtml(m.full_name, m.avatar_path, 'member-avatar large')}
        <div>
          <strong>${esc(m.full_name)}</strong> ${badge(m.status)}
          <p>${esc(m.code)} · ${(typeof phoneHref === 'function' ? phoneHref : () => '')(m.phone) ? `<a href="tel:${esc((typeof phoneHref === 'function' ? phoneHref : () => '')(m.phone))}">${esc(m.phone)}</a>` : esc(m.phone)} · ${esc(m.face_status)}${m.email ? ` · ${esc(m.email)}` : ''}</p>
        </div>
      </div>
      <div class="profile-stats">
        <div class="profile-stat"><span>Gói hiện tại</span><strong>${sub ? esc(cleanLegacyText(sub.plan_name) || 'Không rõ gói') : 'Chưa có'}</strong></div>
        <div class="profile-stat"><span>Còn lại</span><strong>${sub ? esc(memberRemaining(m)) : '—'}</strong></div>
        <div class="profile-stat"><span>Hết hạn</span><strong>${sub ? esc(legacyDateText(sub.end_date)) : '—'}</strong></div>
        <div class="profile-stat debt"><span>Công nợ</span><strong>${isTrainer ? '—' : money(m.debt_vnd || 0)}</strong></div>
      </div>
      <div class="actions">
        <button class="primary small-btn" type="button" onclick="closeModal(); ${isLead ? `convertDayTicketLead(${legacyId(m.id)})` : `newSubscription(${legacyId(m.id)})`}">${isLead ? 'Đăng ký gói thành hội viên' : 'Đăng ký / gia hạn gói'}</button>
        ${isTrainer ? '' : `<button class="secondary small-btn" type="button" onclick="closeModal(); ${debtInvoice ? `newPayment(${legacyId(debtInvoice.id)})` : `toast('Hội viên không còn công nợ')`}">Thu tiền</button>`}
        <button class="secondary small-btn" type="button" onclick="closeModal(); ${detail.open_checkin ? `checkout(${legacyId(detail.open_checkin.id)})` : `quickCheckinMember(${legacyId(m.id)})`}">${detail.open_checkin ? 'Check-out' : 'Check-in'}</button>
        ${isLead ? '' : `<button class="secondary small-btn" type="button" onclick="showFaceEnroll(detailMember)">${cleanLegacyText(m.face_external_id) ? 'Đăng ký lại mặt' : 'Đăng ký mặt'}</button>`}
        ${sub || m.trial_until ? '' : `<button class="secondary small-btn" type="button" onclick="startTrialPrompt(${legacyId(m.id)})">Cho tập thử</button>`}
        <button class="secondary small-btn" type="button" onclick="addMeasurementPrompt(${legacyId(m.id)})">Nhập chỉ số</button>
        <button class="secondary small-btn" type="button" onclick="editMember(${legacyId(m.id)})">Sửa hồ sơ</button>
      </div>
      <div class="grid two">
        <div><h4>Gói đã đăng ký</h4><div class="list">${subscriptionList}</div></div>
        ${isTrainer ? '' : `<div><h4>Hóa đơn / công nợ</h4><div class="list">${invoiceList}</div></div>`}
        <div><h4>Ra vào gần đây</h4><div class="list">${recentCheckins}</div></div>
        ${isTrainer ? '' : `<div><h4>Thanh toán gần đây</h4><div class="list">${recentPayments}</div></div>`}
        ${isTrainer ? '' : `<div><h4>Mua hàng gần đây</h4><div class="list">${salesList}</div></div>`}
        ${isTrainer ? '' : `<div><h4>Vé ngày đã mua</h4><div class="list">${dayTicketList}</div></div>`}
        <div><h4>Quét mặt gần đây</h4><div class="list">${faceList}</div></div>
        <div><h4>Ngày đi tập</h4><p style="margin:0 0 8px;font-size:13px;color:var(--muted)">Đã đi <strong>${nonnegativeInt(attendance.total_days)} ngày</strong> (${nonnegativeInt(attendance.total_visits)} lượt) · Tháng này ${nonnegativeInt(attendance.days_this_month)} ngày · Chuỗi ${nonnegativeInt(attendance.current_streak_days)} ngày${attendance.last_checkin_at ? ` · Cuối ${esc(legacyDateTimeText(attendance.last_checkin_at).slice(0, 16))}` : ''}</p><div class="list">${attendanceList}</div></div>
        <div><h4>Chỉ số cơ thể</h4><div class="list">${measurementList}</div></div>
      </div>
    </div>`, async () => {}, false);
  document.querySelector('.modal-card')?.classList.add('wide');
}

function enterApp() {
  $('#loginView').classList.add('hidden');
  $('#appView').classList.remove('hidden');
  if (state.user) {
    const role = canonicalRole(state.user.role) || cleanLegacyText(state.user.role);
    const rText = roleLabel[role] || role;
    const displayName = state.user.full_name || state.user.username;
    $('#userInfo').textContent = displayName === rText ? `${displayName} (@${state.user.username})` : `${displayName} · ${rText}`;
  } else {
    $('#userInfo').textContent = '';
  }
  applyRoleVisibility();
  showPage('dashboard');
  const enterToken = state.token;
  loadAll().catch((error) => {
    if (state.token !== enterToken) return;
    toast(error.message, true);
    if (error.message === 'Chưa đăng nhập') logout();
  });
}

function logout() {
  if (state.token) api('/api/logout', { method: 'POST', body: '{}' }).catch(() => {});
  state.token = '';
  state.user = null;
  // Vô hiệu mọi lượt tải ngầm của phiên cũ (loadAll/dashboard/báo cáo/
  // hồ sơ/tìm kiếm/chuông) để dữ liệu người cũ không hiện lại sau đăng
  // xuất hoặc ghi đè dữ liệu người đăng nhập tiếp theo.
  loadAllSeq++; dashboardSeq++; reportSeq++; memberDetailSeq++;
  globalSearchSeq++; bellSeq++;
  detailMember = null;
  globalSearchResults = []; globalSearchQuery = ''; globalSearchResultsQuery = '';
  Object.assign(state, {
    members: [], plans: [], promotions: [], subscriptions: [], invoices: [],
    payments: [], checkins: [], faceEvents: [], trainers: [], ptSessions: [],
    classes: [], products: [], sales: [], report: null, users: [],
    dayTickets: { price_vnd: 0, today_tickets: [], leads: [] },
    auditLogs: [], notifications: [], deviceInfo: null, dahahiSettings: null, lanDevice: null,
    vietqrSettings: null, vietqr: null, dbHealth: null, memberSearchResults: null,
    checkinSearchResults: null, lastFaceEventId: null,
    pendingFaceMemberId: null, pendingFaceModalSeq: null,
    scanToastQueue: [], scanToastShowing: false, consumedFaceEvents: null,
    memberFilter: 'all', checkinFilter: 'all',
  });
  clearTimeout(state.scanToastTimer);
  vietqrSeq++;
  if (vietqrTimer) { clearInterval(vietqrTimer); vietqrTimer = null; }
  if (vietqrRefreshTimer) { clearTimeout(vietqrRefreshTimer); vietqrRefreshTimer = null; }
  closeModal();
  removeStored('qlgym_token');
  removeStored('qlgym_user');
  // Mật khẩu vừa gõ không ở lại form đăng nhập cho người sau ở quầy,
  // timer tìm kiếm đang chờ của phiên cũ cũng dừng hẳn.
  const loginPassword = $('#loginForm')?.elements?.password;
  if (loginPassword) loginPassword.value = '';
  if (typeof memberSearchTimer !== 'undefined') clearTimeout(memberSearchTimer);
  if (typeof checkinSearchTimer !== 'undefined') clearTimeout(checkinSearchTimer);
  if (typeof globalSearchTimer !== 'undefined') clearTimeout(globalSearchTimer);
  // Ô tìm kiếm/cài đặt đang gõ dở của phiên cũ không giữ lại cho người sau.
  ['#globalSearch', '#memberSearch', '#checkinSearch', '#dayTicketSearch', '#paymentSearch', '#subscriptionSearch', '#auditSearch', '#dayTicketPrice', '#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].forEach((sel) => {
    const el = $(sel);
    if (el) { el.value = ''; if (el.dataset) { delete el.dataset.dirty; delete el.dataset.version; } }
  });
  const vietqrBadge = $('#vietqrConfigBadge');
  if (vietqrBadge) { vietqrBadge.textContent = 'Chưa cấu hình'; vietqrBadge.className = 'badge partial'; }
  const dahahiForm = $('#dahahiForm');
  if (dahahiForm?.dataset) { delete dahahiForm.dataset.dirty; delete dahahiForm.dataset.version; }
  // Domain/app key/mã thiết bị của phiên cũ không ở lại form cho người sau.
  dahahiForm?.reset?.();
  if (dahahiForm?.elements?.secret_key) dahahiForm.elements.secret_key.placeholder = 'Đã lưu thì để trống';
  if ($('#dahahiStatus')) $('#dahahiStatus').textContent = '';
  if ($('#lanDeviceStatus')) $('#lanDeviceStatus').textContent = '';
  if ($('#updateStatus')) $('#updateStatus').textContent = '';
  $('#globalSearchResults')?.classList.add('hidden');
  $('#scanToast')?.classList.add('hidden');
  // DOM dữ liệu phiên cũ không ở lại cho người đăng nhập tiếp theo ở
  // máy quầy dùng chung: state đã xóa nhưng thẻ doanh thu/chuông nợ/
  // bảng hóa đơn/báo cáo/tài khoản cũ vẫn hiện trong lúc phiên mới
  // (vd PT) đang tải, renderReports còn trả sớm khi report rỗng nên
  // báo cáo cũ không tự mất (vòng 207).
  ['#statGrid', '#expiringList', '#insideNowList', '#popularPlansList',
    '#dashboardHighlights', '#bellPanel', '#paymentSummaryStrip',
    '#membersTable', '#plansTable', '#promotionsTable',
    '#subscriptionsTable', '#invoicesTable', '#paymentsTable',
    '#checkinsTable', '#unknownFaces', '#deviceInfo', '#trainersTable',
    '#ptSessionsTable', '#classesTable', '#productsTable', '#salesTable',
    '#reportStats', '#reportByPlan', '#reportPeakHours', '#reportAtRisk',
    '#expensesTable', '#usersTable', '#auditList', '#dbHealthBox',
    '#dayTicketsTodayTable', '#dayTicketLeadsTable',
    '#globalSearchResults', '#modalForm', '#lanRawEvents',
  ].forEach((sel) => { const el = $(sel); if (el) el.innerHTML = ''; });
  ['#bellBadge', '#modalTitle', '#toast', '#scanToast', '#userInfo',
    '#userAvatarChip', '#dahahiStatus',
  ].forEach((sel) => { const el = $(sel); if (el) el.textContent = ''; });
  $('#bellBadge')?.classList.add('hidden');
  $('#bellPanel')?.classList.add('hidden');
  $('#toast')?.classList.add('hidden');
  $('#appView').classList.add('hidden');
  $('#loginView').classList.remove('hidden');
}

let loginSaving = false;
$('#loginForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (loginSaving) return;
  loginSaving = true;
  const submitButton = event.target.querySelector('button[type="submit"]');
  if (submitButton) submitButton.disabled = true;
  const data = Object.fromEntries(new FormData(event.target).entries());
  try {
    if (state.needsSetup) {
      await api('/api/setup', { method: 'POST', body: JSON.stringify(data) });
      state.needsSetup = false;
      toast('Đã tạo mật khẩu quản trị, đăng nhập bằng mật khẩu vừa tạo');
    }
    const result = await api('/api/login', { method: 'POST', body: JSON.stringify(data) });
    state.token = result.token; state.user = normalizeStoredUser(result.user) || result.user;
    storeText('qlgym_token', state.token); storeText('qlgym_user', JSON.stringify(state.user));
    enterApp();
  } catch (error) { toast(error.message, true); }
  finally { loginSaving = false; if (submitButton) submitButton.disabled = false; }
});
document.querySelectorAll('.nav').forEach((btn) => btn.addEventListener('click', () => showPage(btn.dataset.page)));
$('#refreshBtn').addEventListener('click', () => runActionOnce('refresh', async () => { const token = state.token; try { let applied = await loadAll(); if (applied === false && state.token === token) applied = await loadAll(); if (state.token === token) toast('Đã cập nhật dữ liệu mới nhất'); } catch (e) { if (state.token === token) toast(e.message, true); } }));
$('#closeShopBtn').addEventListener('click', () => runActionOnce('close-shop', async () => {
  const inside = state.checkins.filter((c) => isInsideNow(c)).length;
  if (!confirm(`Đóng cửa sẽ check-out tất cả ${inside} người còn trong phòng rồi tắt ứng dụng. Mai mở lại bằng run.bat.`)) return;
  let result;
  try { result = await api('/api/shutdown', { method: 'POST', body: '{}' }); }
  catch (error) { toast(error.message, true); return; }
  document.body.innerHTML = `<div style="min-height:100vh;display:grid;place-items:center;background:#0b1120;color:#f8fafc;font-family:inherit;text-align:center;padding:24px"><div style="background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.12);border-radius:24px;padding:36px 42px;max-width:460px"><h2 style="font-size:26px;margin:0 0 10px">Đã đóng cửa phòng tập</h2><p style="color:#94a3b8;margin:0;line-height:1.6">Đã tự động check-out <strong>${nonnegativeInt(result.closed)}</strong> hội viên còn trong phòng.<br>Ngày mai mở lại ứng dụng bằng <strong>run.bat</strong>.</p></div></div>`;
}));
$('#quickMemberBtn').addEventListener('click', () => { showPage('members'); newMember(); });
$('#quickSubscriptionBtn').addEventListener('click', () => { newSubscription(); });
$('#quickDayTicketBtn').addEventListener('click', () => { showPage('daytickets'); sellDayTicket(); });
$('#quickCheckinBtn').addEventListener('click', () => { showPage('checkins'); newCheckin(); });
$('#quickPaymentBtn').addEventListener('click', () => { showPage('payments'); newPayment(); });
$('#logoutBtn').addEventListener('click', logout);
$('#modalClose').addEventListener('click', closeModal);
$('#modal').addEventListener('click', (event) => { if (event.target.id === 'modal') closeModal(); });
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    if (!$('#scanToast').classList.contains('hidden')) { dismissScanToast(); return; }
    if (!$('#modal').classList.contains('hidden')) closeModal();
    $('#bellPanel')?.classList.add('hidden');
    $('#globalSearchResults')?.classList.add('hidden');
  } else if (event.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName || '') && !$('#appView').classList.contains('hidden')) {
    event.preventDefault();
    $('#globalSearch')?.focus();
  }
});

let memberSearchTimer = null;
$('#memberSearch').addEventListener('input', () => { clearTimeout(memberSearchTimer); memberSearchTimer = setTimeout(() => loadAll().catch((e) => toast(e.message, true)), 300); });
document.querySelectorAll('#memberFilters button').forEach((btn) => btn.addEventListener('click', () => {
  state.memberFilter = btn.dataset.filter;
  document.querySelectorAll('#memberFilters button').forEach((item) => item.classList.toggle('active', item === btn));
  renderMembers();
}));
document.querySelectorAll('#checkinFilters button').forEach((btn) => btn.addEventListener('click', () => setCheckinFilter(btn.dataset.filter)));

let globalSearchTimer = null;
let globalSearchResults = [];
let globalSearchQuery = '';
let globalSearchSeq = 0;
let globalSearchResultsQuery = '';
function renderGlobalSearchResults() {
  const box = $('#globalSearchResults');
  // Kết quả id rác/thiếu id bấm vào mở hồ sơ 0: loại khỏi danh sách,
  // id biến thể toàn giác/nhóm nghìn vẫn giữ qua nonnegativeInt.
  // Cùng hội viên id biến thể (2/'２') không hiện hai lần như
  // dashboard sắp hết hạn vòng 150: giữ dòng đầu theo id chuẩn.
  const seenSearchIds = new Set();
  globalSearchResults = asObjectList(globalSearchResults)
    .filter((m) => {
      const id = nonnegativeInt(m.id);
      if (!id || seenSearchIds.has(id)) return false;
      seenSearchIds.add(id);
      return true;
    });
  if (!globalSearchResults.length) {
    if (globalSearchQuery) {
      box.innerHTML = `<div class="global-search-item">Không tìm thấy hội viên nào cho "${esc(globalSearchQuery)}"</div>`;
      box.classList.remove('hidden');
    } else {
      box.classList.add('hidden');
      box.innerHTML = '';
    }
    return;
  }
  box.innerHTML = globalSearchResults.map((m) => `<button type="button" class="global-search-item" onclick="selectGlobalSearchMember(${nonnegativeInt(m.id)})">${memberCell(m.full_name, m.code, m.avatar_path, m.phone)}</button>`).join('');
  box.classList.remove('hidden');
}
function selectGlobalSearchMember(memberId) {
  const id = nonnegativeInt(memberId);
  if (!id) return;
  $('#globalSearchResults').classList.add('hidden');
  $('#globalSearch').value = '';
  globalSearchQuery = '';
  globalSearchResultsQuery = '';
  globalSearchSeq++;
  openMemberDetail(id);
}
$('#globalSearch').addEventListener('input', (event) => {
  const query = event.target.value.trim();
  globalSearchQuery = query;
  const mySearchSeq = ++globalSearchSeq;
  globalSearchResultsQuery = '';
  clearTimeout(globalSearchTimer);
  if (!query) { globalSearchResults = []; renderGlobalSearchResults(); return; }
  // Gõ từ khóa mới là bỏ kết quả cũ ngay, không để danh sách của từ
  // khóa trước hiện dưới từ khóa mới trong lúc chờ (250ms + mạng);
  // tìm lỗi mạng cũng không còn kết quả cũ để hiện nhầm.
  globalSearchResults = [];
  const searchBox = $('#globalSearchResults');
  if (searchBox) { searchBox.classList.add('hidden'); searchBox.innerHTML = ''; }
  globalSearchTimer = setTimeout(async () => {
    try {
      const results = asObjectList(await api(`/api/members?q=${encodeURIComponent(query)}`)).slice(0, 8);
      if (mySearchSeq !== globalSearchSeq) return;
      globalSearchResults = results;
      globalSearchResultsQuery = query;
      renderGlobalSearchResults();
    } catch (error) { if (mySearchSeq === globalSearchSeq) toast(error.message, true); }
  }, 250);
});
$('#globalSearch').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && globalSearchResults.length && globalSearchResultsQuery === globalSearchQuery) selectGlobalSearchMember(nonnegativeInt(globalSearchResults[0].id));
  if (event.key === 'Escape') {
    $('#globalSearchResults')?.classList.add('hidden');
    event.target.blur?.();
  }
  if (event.key === 'ArrowDown') {
    const first = document.querySelector('#globalSearchResults .global-search-item');
    if (first) { event.preventDefault(); first.focus?.(); }
  }
});
document.addEventListener('click', (event) => {
  if (!event.target.closest('.global-search')) $('#globalSearchResults').classList.add('hidden');
});
['#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].forEach((sel) => $(sel)?.addEventListener('input', (event) => { event.target.dataset.dirty = '1'; }));
$('#dayTicketPrice')?.addEventListener('input', (event) => { event.target.dataset.dirty = '1'; formatMoneyInput(event.target); });
$('#dayTicketPrice')?.addEventListener('focus', (event) => { try { event.target.select(); } catch { /* bỏ qua */ } });
$('#dahahiForm').addEventListener('input', (event) => { event.currentTarget.dataset.dirty = '1'; });
async function saveDahahi(event) {
  event.preventDefault();
  // Bấm đúp gửi hai lượt cùng expected_version: lượt sau báo lỗi
  // version oan dù lượt đầu đã lưu. Đăng xuất giữa lúc lưu thì kết
  // quả về sau không điền lại domain/app key lên màn đăng nhập.
  if (dahahiSaving) return;
  // Cài đặt chưa tải được (form trắng) mà lưu là xóa domain/app key/
  // thiết bị đã cấu hình trên server: bắt làm mới trước.
  if (!state.dahahiSettings) {
    toast('Chưa tải được cài đặt DAHAHI, hãy bấm Làm mới rồi lưu lại', true);
    return;
  }
  dahahiSaving = true;
  const token = state.token;
  const form = event.target;
  const data = Object.fromEntries(new FormData(form).entries());
  const submitted = { ...data };
  const submittedEnabled = form.elements.enabled.checked;
  data.enabled = submittedEnabled;
  data.poll_minutes = nonnegativeInt(data.poll_minutes) || 10;
  data.expected_version = form.dataset.version || '';
  try {
    const saved = await api('/api/settings/dahahi', { method: 'PUT', body: JSON.stringify(data) });
    if (state.token !== token) return;
    state.dahahiSettings = saved;
    // Sửa form trong lúc đang lưu: phần vừa sửa chưa được gửi, không
    // xóa dirty để renderKiosk điền đè mất phần đó; version vẫn cập
    // nhật theo bản đã lưu để lần lưu sau không lỗi version oan.
    const current = Object.fromEntries(new FormData(form).entries());
    const editedDuringSave = (
      form.elements.enabled.checked !== submittedEnabled
      || Object.keys(submitted).some(
        (key) => String(current[key] ?? '') !== String(submitted[key] ?? '')));
    if (editedDuringSave) {
      form.dataset.dirty = '1';
      if (saved && saved.version !== null && saved.version !== undefined) {
        form.dataset.version = nonnegativeInt(saved.version);
      }
    } else {
      delete form.dataset.dirty;
    }
    renderKiosk();
    toast('Đã lưu kết nối DAHAHI');
  } catch (error) {
    await loadAll().catch(() => {});
    if (state.token === token && state.dahahiSettings
        && state.dahahiSettings.version !== null
        && state.dahahiSettings.version !== undefined) {
      form.dataset.version = nonnegativeInt(state.dahahiSettings.version);
    }
    if (state.token === token) toast(error.message, true);
  }
  finally { dahahiSaving = false; }
}
$('#dahahiForm').addEventListener('submit', saveDahahi);
async function lanScan(ip) {
  const token = state.token;
  const el = $('#lanDeviceStatus'); if (el) el.textContent = 'Đang tìm máy quét…';
  try {
    const result = await api('/api/lan-device/scan', { method: 'POST', body: JSON.stringify(ip ? { ip } : {}) });
    if (state.token !== token) return;
    state.lanDevice = result; renderLanDevice();
    toast(result.device_ip ? `Đã kết nối máy quét (${result.device_ip})` : 'Chưa thấy máy quét');
  } catch (error) { if (state.token === token) { renderLanDevice(); toast(error.message, true); } }
}
$('#lanScanBtn')?.addEventListener('click', () => runActionOnce('lan-scan', () => lanScan('')));
$('#lanManualBtn')?.addEventListener('click', () => runActionOnce('lan-manual', () => lanScan($('#lanManualIp')?.value?.trim() || '')));
$('#lanDiagnosticsBtn')?.addEventListener('click', () => runActionOnce('lan-diagnostics',
  () => exportLanDiagnostics()));
$('#updateCheckBtn')?.addEventListener('click', () => runActionOnce('update-check', async () => {
  const status = $('#updateStatus');
  try {
    const info = await api('/api/update/check');
    if (status) status.textContent = info.update_available ? `Có bản mới ${info.latest_version} (đang dùng ${info.current_version})` : `Đang dùng bản mới nhất (${info.current_version})`;
    $('#updateInstallBtn')?.classList.toggle('hidden', !info.update_available);
  } catch (error) { if (status) status.textContent = error.message; toast(error.message, true); }
}));
$('#updateInstallBtn')?.addEventListener('click', () => runActionOnce('update-install', async () => {
  const status = $('#updateStatus');
  if (!confirm('Tải bản cập nhật mới (QLGym.zip) về thư mục Downloads? Sau đó đóng app hẳn, giải nén đè lên thư mục QLGym cũ rồi mở lại QLGym.exe. Dữ liệu giữ nguyên.')) return;
  try {
    const result = await api('/api/update/install', { method: 'POST', body: '{}' });
    if (status) status.textContent = result.message || 'Đang cập nhật';
    toast(result.message || 'Đang cập nhật');
  } catch (error) { toast(error.message, true); }
}));
$('#dahahiSyncBtn').addEventListener('click', () => runActionOnce('dahahi-sync', async () => {
  const token = state.token;
  try {
    const result = await api('/api/dahahi/sync', { method: 'POST', body: '{}' });
    if (state.token !== token) return;
    await reloadAfterAction(result.status || 'Đã đồng bộ DAHAHI');
  } catch (error) { if (state.token === token) toast(error.message, true); }
}));
let checkinSearchTimer = null;
$('#checkinSearch').addEventListener('input', () => { clearTimeout(checkinSearchTimer); checkinSearchTimer = setTimeout(() => loadAll().catch((e) => toast(e.message, true)), 300); });
$('#newMemberBtn').addEventListener('click', newMember);
$('#newPlanBtn').addEventListener('click', newPlan);
$('#newPromotionBtn').addEventListener('click', newPromotion);
$('#newSubscriptionBtn').addEventListener('click', () => newSubscription());
$('#newPaymentBtn').addEventListener('click', () => newPayment());
$('#newCheckinBtn').addEventListener('click', () => newCheckin());
$('#newProductBtn').addEventListener('click', newProduct);
$('#newSaleBtn').addEventListener('click', () => newSale());
$('#newExpenseBtn').addEventListener('click', newExpense);
$('#newUserBtn').addEventListener('click', newUser);
function setReportRange(kind) {
  const form = $('#reportForm');
  const now = new Date();
  const iso = (d) => localDateText(d);
  const setReportDate = (field, value) => { if (typeof setDateFieldValue === 'function') setDateFieldValue(field, value); else field.value = value; };
  if (kind === 'today') { setReportDate(form.elements.from, iso(now)); setReportDate(form.elements.to, iso(now)); }
  if (kind === 'month') { setReportDate(form.elements.from, iso(new Date(now.getFullYear(), now.getMonth(), 1))); setReportDate(form.elements.to, iso(now)); }
  if (kind === 'year') { setReportDate(form.elements.from, iso(new Date(now.getFullYear(), 0, 1))); setReportDate(form.elements.to, iso(now)); }
  if (kind === 'last7' || kind === 'last30') {
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - (kind === 'last7' ? 6 : 29));
    setReportDate(form.elements.from, iso(start)); setReportDate(form.elements.to, iso(now));
  }
  if (kind === 'lastMonth') {
    setReportDate(form.elements.from, iso(new Date(now.getFullYear(), now.getMonth() - 1, 1)));
    setReportDate(form.elements.to, iso(new Date(now.getFullYear(), now.getMonth(), 0)));
  }
  form.requestSubmit();
}
enhanceDatePickers(document);
$('#reportForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!validateDateFields(event.target)) return;
  const data = Object.fromEntries(new FormData(event.target).entries());
  try {
    if (await loadReport(data.from || '', data.to || '')) renderReports();
  } catch (error) { toast(error.message, true); }
});
setInterval(() => {
  if (typeof document !== 'undefined' && document.hidden) return;
  pollFaceEvents().catch(() => {});
}, 2500);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && state.token) pollFaceEvents().catch(() => {});
});
setInterval(() => {
  if (!state.token || (typeof document !== 'undefined' && document.hidden)) return;
  refreshNotifications();
}, 60000);
// Token còn mà user lưu hỏng/thiếu (hoặc ngược lại) thì phiên không
// dùng được đúng quyền: xóa cả hai, bắt đăng nhập lại thay vì vào app
// với vai trò mặc định staff.
async function checkFirstSetup() {
  try {
    const info = await api('/api/setup/status');
    state.needsSetup = Boolean(info?.needs_setup);
    if (state.needsSetup) {
      $('#setupConfirmWrap')?.classList.remove('hidden');
      const btn = $('#loginSubmitBtn'); if (btn) btn.textContent = 'Tạo mật khẩu quản trị';
      const hint = $('#loginHint'); if (hint) hint.textContent = 'Lần đầu mở app: tạo mật khẩu quản trị (ít nhất 8 ký tự), không có mật khẩu mặc định.';
      const form = $('#loginForm');
      if (form?.elements?.username) { form.elements.username.value = 'admin'; form.elements.username.readOnly = true; }
      if (form?.elements?.password) form.elements.password.value = '';
    }
  } catch { /* app cũ/mạng lỗi: giữ màn đăng nhập thường */ }
}
if (state.token && state.user) enterApp();
else {
  if (state.token || state.user) { state.token = ''; state.user = null; removeStored('qlgym_token'); removeStored('qlgym_user'); }
  // Cài mới chưa có token vẫn phải kiểm tra first-run để hiện màn
  // tạo mật khẩu quản trị, không thì không đăng nhập được lần đầu.
  checkFirstSetup();
}
