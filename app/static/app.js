function storedText(key) { try { return localStorage.getItem(key) || ''; } catch { return ''; } }
function storeText(key, value) { try { localStorage.setItem(key, value); } catch { /* trình duyệt chặn lưu trữ: phiên vẫn dùng trong bộ nhớ */ } }
function removeStored(key) { try { localStorage.removeItem(key); } catch { /* bỏ qua */ } }
function cleanLegacyText(value) {
  // Chữ đời cũ toàn giác/vô hình/bidi về dạng nhìn thấy chuẩn như server.
  return String(value ?? '').normalize('NFKC')
    .replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u0000-\u001f\u007f]/g, ' ')
    .replace(/\s+/g, ' ').trim();
}
function cleanLegacyNote(value) {
  // Ghi chú hội viên được xuống dòng: cleanLegacyText gộp mọi khoảng
  // trắng thành một dòng, mở form sửa rồi lưu là mất định dạng gốc.
  return String(value ?? '').normalize('NFKC').replace(/\r\n?/g, '\n')
    .replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, '')
    .trim();
}
function canonicalRole(value) {
  const role = cleanLegacyText(value).toLowerCase();
  return ['admin', 'staff', 'trainer'].includes(role) ? role : '';
}
function legacyBool(value, fallback = false) {
  // Boolean đời cũ dạng chữ 'false' là truthy: tick nhầm Tạm khóa/Bật
  // DAHAHI/Đang bán rồi lưu là đổi trạng thái oan.
  if (value === null || value === undefined) return fallback;
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number') return value >= 1;
  const text = cleanLegacyText(value).toLowerCase();
  if (['1', 'true', 'yes', 'on'].includes(text)) return true;
  const num = Number(text);
  return text !== '' && Number.isFinite(num) && num >= 1;
}
function userIsActive(value) {
  return legacyBool(value, true);
}
function planIsActive(plan) {
  return legacyBool(plan?.is_active, true);
}
function normalizeStoredUser(user) {
  if (!user || typeof user !== 'object' || Array.isArray(user)) return null;
  if (typeof user.username !== 'string' || typeof user.role !== 'string') return null;
  const username = cleanLegacyText(user.username);
  const role = canonicalRole(user.role);
  if (!username || !role) return null;
  const id = legacyId(user.id);
  return {
    ...user,
    id: id > 0 ? id : user.id,
    version: nonnegativeInt(user.version),
    username,
    full_name: typeof user.full_name === 'string' ? cleanLegacyText(user.full_name) : '',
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
  memberFilter: 'all',
  checkinFilter: 'all',
  memberSearchResults: null,
  checkinSearchResults: null,
  pendingFaceMemberId: null,
  pendingFaceModalSeq: null,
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
const legacyNumber = (value) => { const text = typeof value === 'number' ? value : cleanLegacyText(value).replace(/\s+/g, ''); if (typeof text === 'number') return text; if (/^[+-]?\d{1,3}(?:[.,]\d{3})+$/.test(text)) return Number(text.replace(/[.,]/g, '')); if (/^[+-]?\d{1,3}(?:[.,]\d{3})+[.,]0+$/.test(text)) return Number(text.slice(0, Math.max(text.lastIndexOf('.'), text.lastIndexOf(','))).replace(/[.,]/g, '')); return Number(/^-?\d+,\d+$/.test(text) ? text.replace(',', '.') : (text || 0)); };
function invoiceStatus(value) { return cleanLegacyText(value).toLowerCase(); }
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
  if (['cash', 'tienmat', 'cashpayment', 'cod'].includes(folded)) return 'cash';
  if (['transfer', 'chuyenkhoan', 'banktransfer', 'vietqr', 'qr', 'qrcode', 'sepay'].includes(folded)) return 'transfer';
  return cleanLegacyText(value);
}
function legacyId(value) { return nonnegativeInt(value); }
function legacyDateText(value) {
  // Ký tự vô hình chèn giữa ngày bị cleanLegacyText đổi thành khoảng
  // trắng làm ngày thật thành rác: bỏ hẳn trước khi làm sạch.
  const text = cleanLegacyText(String(value ?? '').normalize('NFKC')
    .replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u0000-\u001f\u007f]/g, ''));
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
  return text;
}
function faceResult(event) {
  return cleanLegacyText(event?.result).toLowerCase();
}
function checkinSource(checkin) {
  return cleanLegacyText(checkin?.source).toLowerCase();
}
function legacyDateTimeText(value) {
  // Giờ biến thể dd-mm-yyyy/AM-PM/toàn giác/compact/epoch/offset về
  // chuỗi địa phương canonical để cắt ngày/giờ và so hôm nay không
  // trượt. Đuôi rác/AM-PM/offset không hợp lệ giữ nguyên văn, không
  // cắt thành giờ thật.
  const text = cleanLegacyText(String(value ?? '').normalize('NFKC')
    .replace(/[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u0000-\u001f\u007f]/g, ''));
  if (!text) return '';
  const pad = (n) => String(n).padStart(2, '0');
  const formatLocal = (date) => `${String(date.getFullYear()).padStart(4, '0')}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  const formatWall = (year, month, day, hour, minute, second, offsetMs) => {
    if (minute > 59 || second > 59 || hour > 24
        || (hour === 24 && (minute !== 0 || second !== 0))) return text;
    const dayCheck = new Date(Date.UTC(year, month - 1, day));
    dayCheck.setUTCFullYear(year);
    if (dayCheck.getUTCFullYear() !== year
        || dayCheck.getUTCMonth() !== month - 1
        || dayCheck.getUTCDate() !== day) return text;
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
        || wall.getSeconds() !== second) return text;
    return formatLocal(wall);
  };
  const compact = text.match(/^(\d{4})(\d{2})(\d{2})(?:(?:[ T]|,\s*)(\d{2})(\d{2})(\d{2})?(?:\.\d+)?)?$/)
    || text.match(/^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})?(?:\.\d+)?$/);
  if (compact) {
    return formatWall(
      Number(compact[1]), Number(compact[2]), Number(compact[3]),
      Number(compact[4] || 0), Number(compact[5] || 0),
      Number(compact[6] || 0), null);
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
  const match = text.match(/^(?:(\d{4})[-\/.](\d{1,2})[-\/.](\d{1,2})|(\d{1,2})[-\/.](\d{1,2})[-\/.](\d{4}))(?:(?:[ T]|,\s*)(\d{1,2}):(\d{1,2})(?::(\d{1,2})(?:\.\d+)?)?\s*([AaPp][Mm])?\s*([Zz]|[+-]\d{2}(?::?\d{2})?(?::\d{2})?)?)?$/);
  if (!match) return text;
  const year = Number(match[1] || match[6]);
  const month = Number(match[2] || match[5]);
  const day = Number(match[3] || match[4]);
  let hour = Number(match[7] || 0);
  const minute = Number(match[8] || 0);
  const second = Number(match[9] || 0);
  const ampm = (match[10] || '').toLowerCase();
  if (ampm && (hour < 1 || hour > 12)) return text;
  if (ampm === 'pm' && hour < 12) hour += 12;
  if (ampm === 'am' && hour === 12) hour = 0;
  let offsetMs = null;
  if (match[11]) {
    if (match[11] === 'Z' || match[11] === 'z') {
      offsetMs = 0;
    } else {
      const digits = match[11].slice(1).replace(/:/g, '');
      const offsetHour = Number(digits.slice(0, 2));
      const offsetMinute = Number(digits.slice(2, 4) || 0);
      const offsetSecond = Number(digits.slice(4, 6) || 0);
      if (offsetHour > 23 || offsetMinute >= 60 || offsetSecond >= 60) return text;
      offsetMs = (match[11][0] === '+' ? 1 : -1)
        * ((offsetHour * 3600 + offsetMinute * 60 + offsetSecond) * 1000);
    }
  }
  return formatWall(year, month, day, hour, minute, second, offsetMs);
}
function checkoutValue(checkin) {
  const text = cleanLegacyText(checkin?.checkout_at).toLowerCase();
  if (['', 'false', '0', 'no', 'off', 'null', 'none'].includes(text)) return '';
  return legacyDateTimeText(checkin?.checkout_at);
}
function subscriptionStatus(value) {
  return cleanLegacyText(value).toLowerCase();
}
function memberStatusValue(value) {
  return cleanLegacyText(value && typeof value === 'object' ? value.status : value).toLowerCase();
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
  const src = cleanLegacyText(value);
  return /^\/faces\/[A-Za-z0-9._-]+$/.test(src)
    || /^https?:\/\/[^\s"'<>]+$/i.test(src)
    || /^data:image\/(?:png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=]+$/i.test(src) ? src : '';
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
const statusText = { active: 'Đang tập', pending: 'Sắp bắt đầu', frozen: 'Đang bảo lưu', expired: 'Hết hạn', locked: 'Tạm khóa', trial: 'Tập thử', booked: 'Đã đặt chỗ', waitlist: 'Danh sách chờ', attended: 'Đã tham gia', scheduled: 'Đã hẹn', completed: 'Đã dạy', no_show: 'Vắng mặt', paid: 'Đã thanh toán', partial: 'Thanh toán một phần', unpaid: 'Chưa thanh toán', changed: 'Đã đổi gói', cancelled: 'Đã hủy' };
const roleLabel = { admin: 'Quản trị viên', staff: 'Nhân viên', trainer: 'PT' };
const pageMeta = {
  dashboard: ['Tổng quan', 'Theo dõi nhanh tình hình hoạt động phòng tập hôm nay.'],
  members: ['Hội viên', 'Thêm, sửa, tìm kiếm và theo dõi trạng thái hội viên.'],
  plans: ['Gói tập', 'Quản lý giá, thời hạn và số buổi của từng gói.'],
  promotions: ['Khuyến mại', 'Set chương trình theo ngày, giảm giá hoặc tặng thêm ngày tập.'],
  subscriptions: ['Đăng ký gói', 'Đăng ký, gia hạn, đổi gói, bảo lưu và chuyển nhượng.'],
  payments: ['Thanh toán', 'Thu tiền VietQR/tiền mặt, theo dõi hóa đơn và công nợ.'],
  checkins: ['Điểm danh', 'Check-in/check-out tự động qua máy quét mặt và lịch sử ra vào.'],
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
  const canonical = cleanLegacyText(status).toLowerCase();
  return `<span class="badge ${esc(canonical)}">${esc(statusText[canonical] || cleanLegacyText(status))}</span>`;
}

function promotionBenefitType(promotion) { return cleanLegacyText(promotion?.benefit_type).toLowerCase(); }
function promotionAppliesTo(promotion) { return cleanLegacyText(promotion?.applies_to).toLowerCase(); }
function promotionStatusValue(promotion) { return cleanLegacyText(promotion?.status).toLowerCase(); }
function promotionDisplayName(promotion) { return cleanLegacyText(promotion?.name) || 'Khuyến mại không tên'; }
function promotionNumber(value) {
  const text = cleanLegacyText(value).replace(/\s+/g, '');
  if (/^-?\d{1,3}([.,]\d{3})+$/.test(text)) return Number(text.replace(/[.,]/g, ''));
  return legacyNumber(value);
}
function promotionBadge(status) {
  const canonical = cleanLegacyText(status).toLowerCase();
  const text = { active: 'Đang chạy', upcoming: 'Sắp chạy', expired: 'Hết hạn', inactive: 'Tạm tắt' }[canonical] || cleanLegacyText(status);
  const cls = canonical === 'active' ? 'active' : canonical === 'expired' ? 'expired' : 'partial';
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}

function promotionBenefit(promotion) {
  const benefitType = promotionBenefitType(promotion);
  if (benefitType === 'discount_percent') return `Giảm ${Math.min(nonnegativeInt(promotionNumber(promotion.discount_value)), 100)}%`;
  if (benefitType === 'discount_fixed') return `Giảm ${money(Math.max(promotionNumber(promotion.discount_value), 0))}`;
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
  if (!checkin || faceResult(checkin) === 'rejected' || checkoutValue(checkin)) return false;
  const text = legacyDateTimeText(checkin.checkin_at).replace(' ', 'T');
  const parts = text.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/);
  if (!parts) return false;
  const [y, mo, da, hh, mi, ss] = parts.slice(1, 7).map((v) => Number(v || 0));
  const wall = new Date(y, mo - 1, da, hh, mi, ss);
  if (wall.getFullYear() !== y || wall.getMonth() + 1 !== mo || wall.getDate() !== da || wall.getHours() !== hh || wall.getMinutes() !== mi || wall.getSeconds() !== ss) return false;
  const moment = new Date(text);
  return !Number.isNaN(moment.getTime()) && moment.getTime() <= Date.now() + 10 * 60 * 1000;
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
  const role = canonicalRole(state.user?.role) || 'staff';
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
  const isTrainer = canonicalRole(state.user?.role) === 'trainer';
  const isAdmin = canonicalRole(state.user?.role) === 'admin';
  // state.members/checkins luôn là dữ liệu ĐẦY ĐỦ cho toàn app (danh sách
  // chọn hội viên, đếm bộ lọc, nút Check-in/out, số người trong phòng lúc
  // Đóng cửa); kết quả ô tìm kiếm để riêng cho hai bảng. Trước đây đang gõ
  // tìm kiếm là mọi chỗ khác chỉ thấy phần đã lọc.
  const memberQuery = ($('#memberSearch')?.value || '').trim();
  const checkinQuery = ($('#checkinSearch')?.value || '').trim();
  if (scanOnly) {
    const [members, memberSearchResults, checkins, checkinSearchResults, faceEvents, notifications] = await Promise.all([
      api('/api/members'),
      memberQuery ? api(`/api/members?q=${encodeURIComponent(memberQuery)}`) : Promise.resolve(null),
      api('/api/checkins'),
      checkinQuery ? api(`/api/checkins?q=${encodeURIComponent(checkinQuery)}`) : Promise.resolve(null),
      api('/api/face-events'),
      api('/api/notifications').catch(() => state.notifications || []),
    ]);
    if (myLoadSeq !== loadAllSeq) return;
    const asList = (v) => (Array.isArray(v) ? v.filter((item) => item && typeof item === 'object' && !Array.isArray(item)) : []);
    Object.assign(state, { members: asList(members), memberSearchResults: Array.isArray(memberSearchResults) ? asList(memberSearchResults) : null, checkins: asList(checkins), checkinSearchResults: Array.isArray(checkinSearchResults) ? asList(checkinSearchResults) : null, faceEvents: asList(faceEvents), notifications: asList(notifications) });
    if (state.lastFaceEventId === null) state.lastFaceEventId = Math.max(0, ...state.faceEvents.map((e) => legacyId(e.id)));
    renderAll();
    return;
  }
  const [members, memberSearchResults, plans, promotions, subscriptions, invoices, payments, checkins, checkinSearchResults, faceEvents, deviceInfo, notifications, vietqrSettings, dahahiSettings, trainers, ptSessions, users, auditLogs, classes, products, sales] = await Promise.all([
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
  ]);
  if (myLoadSeq !== loadAllSeq) return;
  // Dòng sai dạng (null/chữ) trong mảng API cũ làm vỡ mọi render;
  // cài đặt sai dạng thì giữ bản cũ thay vì điền form trắng ghi đè.
  const asList = (v) => (Array.isArray(v) ? v.filter((item) => item && typeof item === 'object' && !Array.isArray(item)) : []);
  const asSettings = (v, prev) => (v && typeof v === 'object' && !Array.isArray(v) ? v : prev);
  Object.assign(state, { members: asList(members), memberSearchResults: Array.isArray(memberSearchResults) ? asList(memberSearchResults) : null, plans: asList(plans), promotions: asList(promotions), subscriptions: asList(subscriptions), invoices: asList(invoices), payments: asList(payments), checkins: asList(checkins), checkinSearchResults: Array.isArray(checkinSearchResults) ? asList(checkinSearchResults) : null, faceEvents: asList(faceEvents), deviceInfo: asSettings(deviceInfo, state.deviceInfo), notifications: asList(notifications), vietqrSettings: asSettings(vietqrSettings, state.vietqrSettings), dahahiSettings: asSettings(dahahiSettings, state.dahahiSettings), trainers: asList(trainers), ptSessions: asList(ptSessions), users: asList(users), auditLogs: asList(auditLogs), classes: asList(classes), products: asList(products), sales: asList(sales) });
  if (!isTrainer) {
    const reportForm = $('#reportForm');
    await loadReport(reportForm?.elements?.from?.value || '', reportForm?.elements?.to?.value || '').catch(() => false);
    if (myLoadSeq !== loadAllSeq) return;
  }
  if (isAdmin) { const dbHealth = await api('/api/data/health').catch(() => null); if (myLoadSeq !== loadAllSeq) return; if (dbHealth) state.dbHealth = dbHealth; }
  if (state.lastFaceEventId === null) state.lastFaceEventId = Math.max(0, ...state.faceEvents.map((e) => legacyId(e.id)));
  renderAll();
}

let dashboardSeq = 0;
async function renderDashboard() {
  const myDashboardSeq = ++dashboardSeq;
  const data = await api('/api/dashboard');
  if (myDashboardSeq !== dashboardSeq || !data || typeof data !== 'object' || Array.isArray(data)) return;
  const isTrainer = canonicalRole(state.user?.role) === 'trainer';
  const expiringSoon = asObjectList(data.expiring_soon);
  const stats = [
    ['Đang tập', nonnegativeInt(data.active_members), "setMemberFilter('active')", ICONS.users, `Tổng ${nonnegativeInt(data.total_members)} hồ sơ · +${nonnegativeInt(data.new_members_month)} tháng này`],
    ['Đang trong phòng', nonnegativeInt(data.inside_now), "setCheckinFilter('inside')", ICONS.activity, nonnegativeInt(data.inside_now) > 0 ? 'Khách đang tập luyện' : 'Hiện phòng đang trống'],
    ['Lượt vào hôm nay', nonnegativeInt(data.checkins_today), "setCheckinFilter('today')", ICONS.scan, `${nonnegativeInt(data.frozen_members)} đang bảo lưu`],
    ['Sắp hết hạn (30 ngày)', expiringSoon.length, "showPage('subscriptions')", ICONS.clock, `${nonnegativeInt(data.expired_members)} hội viên đã hết hạn`],
  ];
  if (!isTrainer) {
    stats.push(
      ['Doanh thu hôm nay', money(data.revenue_today_vnd), "showPage('payments')", ICONS.wallet, 'Đã trừ hoàn tiền hủy gói'],
      ['Doanh thu tháng này', money(data.revenue_month_vnd), "showPage('reports')", ICONS.trend, `Cả năm: ${money(data.revenue_year_vnd || 0)}`]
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
          <button class="secondary small-btn" onclick="openMemberDetail(${legacyId(item.member_id)})">Hồ sơ</button>
          <button class="primary small-btn" onclick="renewSubscription(${legacyId(item.id)})">Gia hạn</button>
        </div>
      </div>`).join('')
    : '<p class="empty-state">Không có gói tập nào sắp hết hạn trong 30 ngày tới.</p>';

  const insideEl = $('#insideNowList');
  if (insideEl) {
    const openCheckins = Array.isArray(data.inside_list) ? asObjectList(data.inside_list) : asObjectList(state.checkins).filter((c) => isInsideNow(c));
    const recentToday = Array.isArray(data.recent_checkins_today) ? asObjectList(data.recent_checkins_today) : asObjectList(state.checkins).filter((c) => legacyDateTimeText(c.checkin_at).slice(0, 10) === localDateText(new Date())).slice(0, 5);
    if (openCheckins.length) {
      insideEl.innerHTML = openCheckins.slice(0, 6).map((c) => `
        <div class="list-item">
          ${memberCellButton(c.member_name, c.member_code, c.member_avatar, `${cleanLegacyText(c.plan_name) || 'Tập thử'} · Vào lúc ${legacyDateTimeText(c.checkin_at).slice(11, 16)}`, c.member_id)}
          <div class="actions">
            <span class="badge active">${cleanLegacyText(c.source).toLowerCase() === 'face' ? 'Quét mặt' : 'Thủ công'}</span>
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
    const popular = asObjectList(data.popular_plans);
    const maxTotal = Math.max(...popular.map((p) => nonnegativeInt(p.total)), 1);
    popularEl.innerHTML = popular.length
      ? popular.map((p) => `
        <div class="list-item" style="cursor:pointer" onclick="openPlanMembers(${legacyId(p.id)})">
          <div><strong>Gói ${esc(cleanLegacyText(p.name) || 'Không rõ gói')}</strong><br><small class="text-muted">${nonnegativeInt(p.total)} lượt đăng ký</small></div>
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
      cards.push(`<div class="list-item">${memberCellButton(b.full_name, b.code, b.avatar_path, signedInt(b.in_days) === 0 ? 'Sinh nhật hôm nay' : signedInt(b.in_days) > 0 ? `Sinh nhật sau ${signedInt(b.in_days)} ngày (${legacyDateText(b.birthday)})` : `Sinh nhật ${legacyDateText(b.birthday)}`, b.id)}<button class="secondary small-btn" onclick="openMemberDetail(${legacyId(b.id)})">Hồ sơ</button></div>`);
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
      <td><strong>${esc(cleanLegacyText(m.phone))}</strong>${cleanLegacyText(m.email) ? `<br><small class="text-muted">${esc(cleanLegacyText(m.email))}</small>` : ''}</td>
      <td>${sub ? `<strong>${esc(cleanLegacyText(sub.plan_name) || 'Không rõ gói')}</strong>` : '<span class="text-muted">Chưa có gói</span>'}${cleanLegacyText(sub?.promotion_name) ? `<br><small class="text-muted">${ICONS.tag} ${esc(cleanLegacyText(sub.promotion_name))}${nonnegativeInt(sub.bonus_days_applied) ? ` (+${nonnegativeInt(sub.bonus_days_applied)} ngày)` : ''}</small>` : ''}</td>
      <td><strong>${esc(memberRemaining(m))}</strong>${sub ? `<br><small class="text-muted">${esc(legacyDateText(sub.start_date))} → ${esc(legacyDateText(sub.end_date))}</small>` : ''}</td>
      <td>${nonnegativeInt(m.workout_days_total)} ngày<br><small class="text-muted">${m.last_checkin_at ? `Cuối: ${esc(legacyDateTimeText(m.last_checkin_at).slice(0, 10))}` : 'Chưa đi tập'}</small></td>
      <td><span class="${finiteNumber(m.debt_vnd) > 0 ? 'text-danger' : 'text-muted'}">${money(m.debt_vnd || 0)}</span></td>
      <td>${badge(memberStatusValue(m))}</td>
      <td><div class="actions"><button class="primary small-btn" onclick="openMemberDetail(${legacyId(m.id)})">Hồ sơ</button><button class="secondary small-btn" onclick="newSubscription(${legacyId(m.id)})">Đăng ký</button>${canonicalRole(state.user?.role) === 'trainer' ? '' : `<button class="secondary small-btn" onclick="quickPayMember(${legacyId(m.id)})">Thu tiền</button>`}<button class="secondary small-btn" onclick="quickCheckinMember(${legacyId(m.id)})">${state.checkins.some((c) => legacyId(c.member_id) === legacyId(m.id) && legacyId(m.id) > 0 && isInsideNow(c)) ? 'Check-out' : 'Check-in'}</button><button class="secondary small-btn" onclick="editMember(${legacyId(m.id)})">Sửa</button><button class="danger small-btn" onclick="deleteMember(${legacyId(m.id)})">Xóa</button></div></td>
    </tr>`;
  }));
}

function renderPlans() {
  table($('#plansTable'), ['Gói tập', 'Đơn giá', 'Thời hạn', 'Giới hạn buổi', 'Trạng thái', 'Thao tác'], state.plans.map((p) => `
    <tr>
      <td><strong>Gói ${esc(planDisplayName(p))}</strong></td>
      <td><strong>${money(p.price_vnd)}</strong></td>
      <td>${nonnegativeInt(p.duration_months)} tháng</td>
      <td>${nonnegativeInt(p.session_limit) > 0 ? `${nonnegativeInt(p.session_limit)} buổi` : 'Không giới hạn'}</td>
      <td>${planIsActive(p) ? '<span class="badge active">Đang mở bán</span>' : '<span class="badge locked">Ngưng bán</span>'}</td>
      <td><div class="actions"><button class="secondary small-btn" onclick="openPlanMembers(${legacyId(p.id)})">Hội viên</button><button class="secondary small-btn" onclick="editPlan(${legacyId(p.id)})">Sửa</button><button class="danger small-btn" onclick="deletePlan(${legacyId(p.id)})">Xóa</button></div></td>
    </tr>`));
}

function renderPromotions() {
  table($('#promotionsTable'), ['Chương trình', 'Thời gian áp dụng', 'Gói áp dụng', 'Mức ưu đãi', 'Đối tượng', 'Trạng thái', 'Thao tác'], state.promotions.map((p) => `
    <tr>
      <td><strong>${esc(promotionDisplayName(p))}</strong></td>
      <td>${esc(legacyDateText(p.start_date))} → ${esc(legacyDateText(p.end_date))}</td>
      <td>${esc(cleanLegacyText(p.plan_name) || (legacyId(p.plan_id) ? '(gói đã xóa)' : 'Tất cả gói'))}</td>
      <td><strong>${esc(promotionBenefit(p))}</strong>${nonnegativeInt(promotionNumber(p.usage_limit)) ? `<br><small class="text-muted">Đã dùng ${nonnegativeInt(promotionNumber(p.used_count))}/${nonnegativeInt(promotionNumber(p.usage_limit))} suất</small>` : ''}</td>
      <td>${esc(promotionAudienceLabel(p))}</td>
      <td>${promotionBadge(p.status)}</td>
      <td><div class="actions">${promotionStatusValue(p) === 'active' && !legacyBool(p.usage_exhausted) && (!legacyId(p.plan_id) || state.plans.some((pl) => planIsActive(pl) && legacyId(pl.id) === legacyId(p.plan_id))) ? `<button class="primary small-btn" onclick="newSubscription('', ${legacyId(p.plan_id) || "''"}, ${legacyId(p.id)})">Đăng ký</button>` : ''}<button class="secondary small-btn" onclick="openPromotionUsage(${legacyId(p.id)})">Lượt dùng</button><button class="secondary small-btn" onclick="editPromotion(${legacyId(p.id)})">Sửa</button><button class="danger small-btn" onclick="deletePromotion(${legacyId(p.id)})">Xóa</button></div></td>
    </tr>`));
}

function renderSubscriptions() {
  const todayText = localDateText(new Date());
  table($('#subscriptionsTable'), ['Hội viên', 'Gói tập', 'Thời hạn hợp đồng', 'Số buổi', 'Khuyến mại', 'Trạng thái', 'Thao tác'], state.subscriptions.map((s) => {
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
      <td>${promotionName ? `${ICONS.tag} ${esc(promotionName)}` : '<span class="text-muted">—</span>'}${nonnegativeInt(s.bonus_days_applied) ? `<br><small class="text-muted">+${nonnegativeInt(s.bonus_days_applied)} ngày KM</small>` : ''}</td>
      <td>${badge(queued ? 'pending' : expired ? 'expired' : frozen ? 'frozen' : status)}</td>
      <td><div class="actions"><button class="primary small-btn" onclick="openMemberDetail(${legacyId(s.member_id)})">Hồ sơ</button>${canonicalRole(state.user?.role) === 'trainer' ? '' : `<button class="secondary small-btn" onclick="quickPaySubscription(${legacyId(s.id)})">Thu tiền</button>`}<button class="secondary small-btn" onclick="quickCheckinMember(${legacyId(s.member_id)})">Check-in/out</button>${status === 'active' ? `<button class="secondary small-btn" onclick="renewSubscription(${legacyId(s.id)})">Gia hạn</button><button class="secondary small-btn" onclick="changeSubscription(${legacyId(s.id)})">Đổi gói</button>${frozen ? `<button class="secondary small-btn" onclick="resumeSubscription(${legacyId(s.id)})">Mở bảo lưu</button>` : queued || expired || exhausted ? '' : `<button class="secondary small-btn" onclick="freezeSubscription(${legacyId(s.id)})">Bảo lưu</button>`}${expired || exhausted ? '' : `<button class="secondary small-btn" onclick="transferSubscription(${legacyId(s.id)})">Chuyển nhượng</button>`}<button class="danger small-btn" onclick="cancelSubscription(${legacyId(s.id)})">Hủy gói</button>` : ''}</div></td>
    </tr>`;
  }));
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
  table($('#invoicesTable'), ['Mã HĐ', 'Hội viên', 'Gói tập', 'Tổng', 'Giảm', 'Đã thu', 'Công nợ', 'Trạng thái', 'Thao tác'], state.invoices.map((i) => {
    const totalVnd = nonnegative(i.total_vnd);
    const discountVnd = Math.min(nonnegative(i.discount_vnd), totalVnd);
    const creditVnd = Math.min(nonnegative(i.credit_vnd), discountVnd);
    const cancelWipeVnd = Math.min(nonnegative(i.cancel_wipe_vnd), discountVnd - creditVnd);
    const promoDiscountVnd = discountVnd - creditVnd - cancelWipeVnd;
    const paidVnd = nonnegative(i.paid_vnd);
    const debtVnd = invoiceDebt(i);
    return `
    <tr>
      <td><strong>${esc(cleanLegacyText(i.code))}</strong></td>
      <td>${memberCellButton(i.member_name, i.member_code, i.member_avatar, '', i.member_id)}</td>
      <td>${esc(cleanLegacyText(i.plan_name))}${cleanLegacyText(i.promotion_name) ? `<br><small class="text-muted">${ICONS.tag} ${esc(cleanLegacyText(i.promotion_name))}</small>` : ''}</td>
      <td>${money(totalVnd)}</td>
      <td>${money(promoDiscountVnd)}${creditVnd > 0 ? `<br><small class="text-muted">Trừ gói cũ ${money(creditVnd)}</small>` : ''}${cancelWipeVnd > 0 ? `<br><small class="text-muted">Giảm nợ khi hủy ${money(cancelWipeVnd)}</small>` : ''}</td>
      <td><strong>${money(paidVnd)}</strong></td>
      <td><span class="${debtVnd > 0 ? 'text-danger' : 'text-muted'}">${money(debtVnd)}</span>${legacyDateText(i.due_date) && debtVnd > 0 ? `<br><small class="text-muted">Hạn thu ${esc(legacyDateText(i.due_date))}</small>` : ''}</td>
      <td>${badge(i.status)}${legacyBool(i.overdue) ? ' <span class="badge expired">Quá hạn</span>' : ''}</td>
      <td><div class="actions"><button class="secondary small-btn" onclick="openMemberDetail(${legacyId(i.member_id)})">Hồ sơ</button>${/* cancelled: ẩn nút In biên nhận */ isCancelled(i) ? '' : `<button class="secondary small-btn" onclick="printReceipt(${legacyId(i.id)})">In biên nhận</button>`}${debtVnd > 0 ? `<button class="primary small-btn" onclick="newPayment(${legacyId(i.id)})">Thu tiền</button>` : ''}</div></td>
    </tr>`;
  }));
  table($('#paymentsTable'), ['Hội viên', 'Số tiền thu', 'Phương thức', 'Thời gian thanh toán', 'Thao tác'], state.payments.map((p) => {
    const method = paymentMethod(p.method);
    const methodLabel = method === 'cash' ? 'Tiền mặt' : method === 'transfer' ? 'Chuyển khoản' : esc(cleanLegacyText(p.method) || '—');
    return `
    <tr>
      <td>${memberCellButton(p.member_name, p.member_code, p.member_avatar, '', p.member_id)}</td>
      <td><strong>${money(nonnegative(p.amount_vnd))}</strong></td>
      <td><span class="badge ${method === 'cash' ? 'active' : 'frozen'}">${methodLabel}</span></td>
      <td>${esc(fmtUtcToLocal(legacyDateTimeText(p.paid_at)))}</td>
      <td><button class="secondary small-btn" onclick="openMemberDetail(${legacyId(p.member_id)})">Hồ sơ</button></td>
    </tr>`;
  }));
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
      <td>${esc(cleanLegacyText(c.plan_name) || 'Tập thử')}</td>
      <td>${esc(legacyDateTimeText(c.checkin_at))}</td>
      <td>${checkoutValue(c) ? esc(checkoutValue(c)) : isInsideNow(c) ? '<span class="badge active">Đang trong phòng</span>' : '<span class="badge partial">Chưa tới giờ</span>'}</td>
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
    if (/^\/faces\/[A-Za-z0-9][A-Za-z0-9._-]*$/.test(value) && !value.includes('..')) return value;
    if (/^https?:\/\/[^\s"'<>\\`]+$/.test(value)) return value;
    if (/^data:image\/(?:png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=]+$/i.test(value)) return value;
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
  const member = state.members.find((m) => (legacyId(event.member_id) && legacyId(m.id) === legacyId(event.member_id)) || (cleanLegacyText(event.member_code) && cleanLegacyText(m.code).toLowerCase() === cleanLegacyText(event.member_code).toLowerCase()))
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
      : (state.checkins || []).find((c) => (legacyId(c.member_id) === legacyId(member?.id) || cleanLegacyText(c.member_code) === displayCode) && Boolean(checkoutValue(c))))
    : (state.checkins || []).find((c) => (legacyId(c.member_id) === legacyId(member?.id) || cleanLegacyText(c.member_code) === displayCode) && isInsideNow(c));
  const inTimeStr = matchedCheckin?.checkin_at ? legacyDateTimeText(matchedCheckin.checkin_at).slice(11, 19) : timeStr;
  const outTimeStr = matchedCheckin?.checkout_at ? checkoutValue(matchedCheckin).slice(11, 19) : timeStr;
  const durationLabel = isCheckout && matchedCheckin ? workoutDurationText(matchedCheckin.checkin_at, matchedCheckin.checkout_at || event.occurred_at) : '';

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
  const fresh = events.filter((e) => legacyId(e.id) > state.lastFaceEventId).sort((a, b) => legacyId(a.id) - legacyId(b.id));
  if (!fresh.length) return;
  const latest = fresh[fresh.length - 1];
  state.lastFaceEventId = legacyId(latest.id);
  const pendingUnknown = fresh.find((e) => (!legacyId(e.member_id) || !faceMemberExists(e)) && cleanLegacyText(e.external_member_id) && !(typeof isKnownFaceCode === 'function' && isKnownFaceCode(e.external_member_id)));
  // Hội viên đang chờ đã quét nhận diện thành công trong cùng đợt poll thì
  // mặt lạ đi kèm là của người khác: gắn mã lạ sẽ ghi đè mã mặt đúng.
  const pendingRecognized = state.pendingFaceMemberId
    && fresh.some((e) => legacyId(e.member_id) === legacyId(state.pendingFaceMemberId) && faceResult(e) !== 'rejected');
  let attachedUnknownId = null;
  if (state.pendingFaceMemberId && pendingUnknown && !pendingRecognized) {
    try {
      await api(`/api/members/${state.pendingFaceMemberId}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: cleanLegacyText(pendingUnknown.external_member_id) }) });
      toast('Đã nhận mặt và tự gắn mã máy quét cho hội viên');
      attachedUnknownId = legacyId(pendingUnknown.id);
      const shouldCloseEnroll = state.pendingFaceModalSeq === state.modalSeq;
      state.pendingFaceMemberId = null;
      state.pendingFaceModalSeq = null;
      if (shouldCloseEnroll) closeModal();
    } catch (error) {
      // Gắn thất bại (mã đã của người khác...) thì báo rõ và giữ trạng
      // thái chờ, không báo thành công giả rồi đóng modal.
      if (state.token === token) toast(`Chưa gắn được mã mặt: ${error.message}`, true);
    }
  }
  // loadAll lỗi mạng không được nuốt toast: lastFaceEventId đã nhảy qua
  // các lượt này rồi, không hiện bây giờ là mất thông báo vĩnh viễn.
  try { await loadAll(true); } catch { /* vẫn hiện toast bằng dữ liệu cũ */ }
  if (state.token !== token) return;
  // Lượt lạ vừa gắn thành công không hiện toast "chưa nhận diện" nữa.
  fresh.filter((event) => legacyId(event.id) !== attachedUnknownId)
    .forEach((event) => state.scanToastQueue.push(event));
  trimScanToastQueue(state.scanToastQueue);
  if (!state.scanToastShowing) {
    const first = state.scanToastQueue.shift();
    if (first) showScanToast(first);
  }
  if (state.pendingFaceMemberId && fresh.some((e) => legacyId(e.member_id) === legacyId(state.pendingFaceMemberId) && faceResult(e) !== 'rejected')) {
    toast('Đã nhận mặt hội viên, từ giờ quét là app tự điểm danh');
    const shouldCloseEnroll = state.pendingFaceModalSeq === state.modalSeq;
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
  const key = cleanLegacyText(codeValue).toLowerCase();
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
      .map((value) => cleanLegacyText(value).toLowerCase())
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
    const key = String(event.external_member_id || '').normalize('NFKC')
      .replace(/[\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2060\ufeff]/g, ' ')
      .trim().replace(/\s+/g, ' ').toLowerCase();
    if (!/[\p{L}\p{N}]/u.test(key) || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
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
  const simulateEl = $('#simulateMember');
  if (simulateEl) { const prev = simulateEl.value; simulateEl.innerHTML = state.members.length ? memberOptions() : '<option value="">Chưa có hội viên, quét như khách mới</option>'; if (prev) simulateEl.value = prev; }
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
  if (!state.token) return false; // đăng xuất giữa thao tác: không toast phiên cũ
  // Thao tác đã thành công trên server mà tải lại lỗi mạng thì báo rõ
  // phần tải lại, không báo như thao tác thất bại khiến lễ tân làm lại.
  try {
    await loadAll();
    if (successMessage) toast(successMessage);
    return true;
  } catch {
    toast(`${successMessage || 'Đã xong'} nhưng tải lại dữ liệu lỗi — bấm Làm mới để xem bản mới nhất`, true);
    return false;
  }
}

async function deleteFaceEvent(eventId) {
  if (!confirm('Xóa lượt quét test này?')) return;
  await runActionOnce(`delete-face-event-${eventId}`, async () => {
    try { await api(`/api/face-events/${eventId}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa lượt quét'); }
    catch (error) { if (state.token) toast(error.message, true); }
  });
}

async function assignFaceCode(eventId) {
  const actionKey = `assign-face-${eventId}`;
  if (inFlightActions.has(actionKey)) return;
  inFlightActions.add(actionKey);
  try {
  const externalId = cleanLegacyText(state.faceEvents.find((e) => legacyId(e.id) === legacyId(eventId))?.external_member_id);
  if (!externalId) return;
  const memberId = legacyId($(`#unknownMember-${legacyId(eventId)}`)?.value);
  if (!memberId) return;
  try {
    await api(`/api/members/${memberId}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: externalId }) });
    // Chỉ quét lại để điểm danh khi hội viên đang có gói/tập thử: hết
    // gói/bảo lưu/khóa mà quét lại chỉ sinh toast rejected sau khi gắn.
    const member = state.members.find((m) => legacyId(m.id) === memberId && memberId > 0);
    // Đang trong phòng (check-in tay trước đó) mà quét lại sau 30 giây
    // sẽ toggle thành check-out: chỉ quét lại khi chưa vào.
    const inside = (state.checkins || []).some(
      (c) => legacyId(c.member_id) === memberId && isInsideNow(c));
    if (member && !inside && ['active', 'trial'].includes(cleanLegacyText(member.status).toLowerCase())) {
      await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: externalId }) });
    }
    await reloadAfterAction('Đã gắn mặt, từ giờ quét là app tự nhận');
  } catch (error) { if (state.token) toast(error.message, true); }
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
      <td><strong>${nonnegativeInt(p.stock)}</strong>${!productIsActive(p) ? ' <span class="badge locked">Ngưng bán</span>' : nonnegativeInt(p.stock) <= 5 ? ' <span class="badge expired">Sắp hết</span>' : ''}</td>
      <td><div class="actions">${productIsActive(p) && nonnegativeInt(p.stock) > 0 ? `<button class="primary small-btn" onclick="newSale(${legacyId(p.id)})">Bán</button>` : `<button class="primary small-btn" disabled>Bán</button>`}<button class="secondary small-btn" onclick="editProduct(${legacyId(p.id)})">Sửa</button><button class="danger small-btn" onclick="deleteProduct(${legacyId(p.id)})">Xóa</button></div></td>
    </tr>`));
  table($('#salesTable'), ['Thời gian', 'Sản phẩm', 'Khách mua', 'Thành tiền', 'Hình thức'], state.sales.map((s) => `
    <tr>
      <td><small class="text-muted">${esc(fmtUtcToLocal(legacyDateTimeText(s.created_at)).slice(0, 16))}</small></td>
      <td><strong>${esc(cleanLegacyText(s.product_name) || 'Sản phẩm đã xóa')}</strong> <span class="text-muted">×${nonnegativeInt(s.quantity) || 1}</span></td>
      <td>${cleanLegacyText(s.member_name) ? (legacyBool(s.member_deleted) ? memberCell(s.member_name, s.member_code, s.member_avatar, 'đã xóa') : memberCellButton(s.member_name, s.member_code, s.member_avatar, '', legacyId(s.member_id))) : '<span class="text-muted">Khách lẻ</span>'}</td>
      <td><strong>${money(s.total_vnd)}</strong></td>
      <td><span class="badge ${saleMethodLabel(s.method) === 'Tiền mặt' ? 'active' : 'frozen'}">${saleMethodLabel(s.method)}</span></td>
    </tr>`));
}

function renderReports() {
  const report = state.report;
  if (!report || typeof report !== 'object' || Array.isArray(report)) return;
  const form = $('#reportForm');
  if (form && !form.elements.from.value) form.elements.from.value = legacyDateText(report.from);
  if (form && !form.elements.to.value) form.elements.to.value = legacyDateText(report.to);
  const byPlan = asObjectList(report.by_plan);
  const peakHourMap = new Map();
  asObjectList(report.peak_hours).forEach((item) => { const hour = signedInt(item.hour); if (hour >= 0 && hour <= 23) peakHourMap.set(hour, (peakHourMap.get(hour) || 0) + nonnegativeInt(item.total)); });
  const peakHours = [...peakHourMap.entries()].sort((a, b) => a[0] - b[0]).map(([hour, total]) => ({ hour, total }));
  const atRisk = asObjectList(report.at_risk);
  const stats = [
    ['Tổng doanh thu', money(report.revenue_vnd), "showPage('payments')", ICONS.wallet],
    ['Doanh thu bán hàng', money(report.pos_revenue_vnd || 0), "showPage('pos')", ICONS.bag],
    ['Hoàn tiền hủy gói', money(report.refunds_vnd), "showPage('payments')", ICONS.undo],
    ['Chi phí vận hành', money(report.expenses_vnd), "", ICONS.receipt],
    ['Lợi nhuận ròng', money(report.profit_vnd), "", ICONS.chart],
    ['Hội viên mới', nonnegativeInt(report.new_members), "showPage('members')", ICONS.userPlus],
    ['Tổng lượt check-in', nonnegativeInt(report.checkins), "showPage('checkins')", ICONS.scan],
    ['Đang trong phòng', nonnegativeInt(report.inside_now), "showPage('checkins')", ICONS.activity],
  ];
  $('#reportStats').innerHTML = stats.map(([label, value, action, icon]) => `<article class="stat ${action ? 'clickable' : ''}" ${action ? `onclick="${action}"` : ''}><div class="stat-top"><span>${label}</span><div class="stat-icon">${icon}</div></div><strong>${esc(value)}</strong></article>`).join('');
  $('#reportByPlan').innerHTML = byPlan.length ? byPlan.map((item) => { const planName = cleanLegacyText(item.plan_name) || 'Không rõ gói'; return `<div class="list-item"><strong>${planName === 'Không rõ gói' ? esc(planName) : `Gói ${esc(planName)}`}</strong><span>${nonnegativeInt(item.invoices)} hóa đơn · <strong>${money(item.revenue_vnd)}</strong></span></div>`; }).join('') : '<p class="empty-state">Chưa có doanh thu theo gói trong kỳ này.</p>';
  const maxHour = Math.max(...peakHours.map((item) => nonnegativeInt(item.total)), 1);
  $('#reportPeakHours').innerHTML = peakHours.length ? peakHours.map((item) => `<div class="peak-row"><strong>${String(nonnegativeInt(item.hour)).padStart(2, '0')}:00</strong><span class="peak-bar-track"><span class="peak-bar" style="width:${Math.max(Math.round(nonnegativeInt(item.total) / maxHour * 100), 8)}%"></span></span><strong>${nonnegativeInt(item.total)} lượt</strong></div>`).join('') : '<p class="empty-state">Chưa có dữ liệu giờ cao điểm.</p>';
  $('#reportAtRisk').innerHTML = atRisk.length ? atRisk.map((item) => `<div class="list-item">${memberCell(item.full_name, item.code, item.avatar_path, item.last_checkin ? `Lần cuối ${legacyDateTimeText(item.last_checkin).slice(0, 10)}` : 'Chưa check-in')}<button class="secondary small-btn" onclick="openMemberDetail(${legacyId(item.id)})">Hồ sơ</button></div>`).join('') : '<p class="empty-state">Tuyệt vời — không có hội viên đang tập nào nghỉ quá 14 ngày.</p>';
  const isAdmin = canonicalRole(state.user?.role) === 'admin';
  table($('#expensesTable'), ['Ngày chi', 'Danh mục', 'Số tiền', 'Ghi chú', 'Thao tác'], asObjectList(report.expenses).map((e) => `
    <tr>
      <td>${esc(legacyDateText(e.spent_on) || cleanLegacyText(e.spent_on) || '—')}</td>
      <td><strong>${esc(cleanLegacyText(e.category) || 'Chi phí không tên')}</strong></td>
      <td><span class="text-danger">${money(e.amount_vnd)}</span></td>
      <td>${esc(cleanLegacyText(e.note) || '—')}</td>
      <td>${isAdmin ? `<button class="danger small-btn" onclick="deleteExpense(${legacyId(e.id)})">Xóa</button>` : '—'}</td>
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
  box.innerHTML = `
    <span class="summary-pill paid">Toàn vẹn SQLite: <strong>${esc(integrity)}</strong></span>
    <span class="summary-pill">Dung lượng DB: <strong>${sizeKb(h.db_size_kb)} KB</strong></span>
    <span class="summary-pill">Ảnh mặt tách riêng: <strong>${nonnegativeInt(h.faces_count)} ảnh (${sizeKb(h.faces_size_kb)} KB)</strong></span>
    <span class="summary-pill">Sao lưu tự động: <strong>${nonnegativeInt(h.backups_count)} bản${latestBackup ? ` · mới nhất ${esc(latestBackup)}` : ''}</strong></span>
    <span class="summary-pill">Bản ghi: <strong>${nonnegativeInt(h.counts?.members)} HV · ${nonnegativeInt(h.counts?.checkins)} ra vào · ${nonnegativeInt(h.counts?.invoices)} HĐ</strong></span>`;
}

async function runOptimizeDb() {
  const btn = $('#optimizeDbBtn');
  if (btn?.disabled) return;
  if (btn) { btn.disabled = true; btn.textContent = 'Đang tối ưu...'; }
  try {
    const res = await api('/api/data/optimize', { method: 'POST', body: '{}' });
    state.dbHealth = res.health;
    renderDbHealth();
    const sizeKb = Math.max(finiteNumber(res.health?.db_size_kb), 0)
      .toLocaleString('vi-VN', { maximumFractionDigits: 1 });
    toast(`Đã tối ưu DB (${sizeKb} KB) & tạo bản sao lưu ${cleanLegacyText(res.backup_file)}`);
  } catch (error) {
    toast(error.message, true);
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
  $('#auditList').innerHTML = state.auditLogs.length ? state.auditLogs.map((item) => {
    const action = cleanLegacyText(item.action).replace(/ /g, '_');
    return `<div class="list-item"><div><strong>${esc(auditActionText[action] || action)}</strong><br><small class="text-muted">${esc(cleanLegacyText(item.detail))}</small></div><span style="text-align:right"><strong>${esc(cleanLegacyText(item.username) || 'Hệ thống')}</strong><br><small class="text-muted">${esc(fmtUtcToLocal(legacyDateTimeText(item.created_at)))}</small></span></div>`;
  }).join('') : '<p class="empty-state">Chưa có nhật ký thao tác.</p>';
  renderDbHealth();
}

function productForm(product = {}) {
  return `<input type="hidden" name="expected_version" value="${product.version === null || product.version === undefined ? '' : nonnegativeInt(product.version)}" /><label>Tên sản phẩm<input name="name" value="${esc(cleanLegacyText(product.name))}" required /></label><label>Giá<input name="price_vnd" type="text" inputmode="numeric" data-money value="${nonnegativeInt(product.price_vnd)}" /></label><label>Tồn kho<input name="stock" type="number" min="0" value="${nonnegativeInt(product.stock)}" /></label><label class="checkbox full"><input name="is_active" type="checkbox" ${productIsActive(product) ? 'checked' : ''} /> Đang bán sản phẩm này</label>`;
}
function newProduct() { openModal('Thêm sản phẩm', productForm(), (data) => api('/api/products', { method: 'POST', body: JSON.stringify({ name: data.name, price_vnd: nonnegativeInt(data.price_vnd), stock: nonnegativeInt(data.stock), is_active: data.is_active === true }) })); }
function editProduct(id) { const productId = legacyId(id); const p = state.products.find((item) => legacyId(item.id) === productId && productId > 0); if (!p) { toast('Chưa có dữ liệu sản phẩm, bấm Làm mới rồi thử lại', true); return; } openModal('Sửa sản phẩm', productForm(p), (data) => api(`/api/products/${productId}`, { method: 'PUT', body: JSON.stringify({ name: data.name, price_vnd: nonnegativeInt(data.price_vnd), stock: nonnegativeInt(data.stock), is_active: data.is_active === true, expected_version: data.expected_version }) })); }
async function deleteProduct(id) { const productId = legacyId(id); const p = (state.products || []).find((item) => legacyId(item.id) === productId && productId > 0); if (!confirm(p ? `Xóa sản phẩm ${cleanLegacyText(p.name) || 'Sản phẩm không tên'} (tồn ${nonnegativeInt(p.stock)})?` : 'Xóa sản phẩm này?')) return; await runActionOnce(`delete-product-${productId}`, async () => { try { await api(`/api/products/${productId}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa'); } catch (error) { if (state.token) toast(error.message, true); } }); }
function newSale(productId = '') {
  // Ngưng bán/hết tồn mà vẫn nằm trong dropdown thì chọn vào chỉ bị
  // server từ chối; không còn gì bán được thì báo rõ thay vì form trống.
  const sellable = state.products.filter((p) => productIsActive(p) && nonnegativeInt(p.stock) > 0);
  if (!sellable.length) { toast('Chưa có sản phẩm đang bán còn tồn kho', true); return; }
  const options = sellable.map((p) => `<option value="${legacyId(p.id)}" data-stock="${nonnegativeInt(p.stock)}" ${legacyId(p.id) === legacyId(productId) && legacyId(productId) > 0 ? 'selected' : ''}>${esc(cleanLegacyText(p.name) || 'Sản phẩm không tên')} - ${money(p.price_vnd)} (còn ${nonnegativeInt(p.stock)})</option>`).join('');
  const selected = sellable.find((p) => legacyId(p.id) === legacyId(productId) && legacyId(productId) > 0) || sellable[0];
  openModal('Bán hàng', `<label>Sản phẩm<select name="product_id" onchange="this.form.elements.quantity.max = this.selectedOptions[0].dataset.stock">${options}</select></label><label>Số lượng<input name="quantity" type="number" min="1" step="1" max="${nonnegativeInt(selected.stock)}" value="1" /></label><label>Hội viên<select name="member_id"><option value="">Khách lẻ</option>${memberOptions()}</select></label><label>Phương thức<select name="method"><option value="cash">Tiền mặt</option><option value="transfer">Chuyển khoản</option></select></label>`, (data) => {
    const product = sellable.find((p) => legacyId(p.id) === legacyId(data.product_id));
    return api('/api/sales', { method: 'POST', body: JSON.stringify({ product_id: legacyId(data.product_id), quantity: nonnegativeInt(data.quantity) || 1, member_id: data.member_id ? legacyId(data.member_id) : null, method: data.method, expected_price_vnd: product ? nonnegativeInt(product.price_vnd) : null }) });
  });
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
    link.download = `qlgym-backup-${localDateText(new Date())}.db`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch { if (state.token === token) toast('Không tải được bản sao lưu, kiểm tra app còn đang chạy không', true); }
  });
}
function startTrialPrompt(memberId) {
  openModal('Cho tập thử', `<label>Số ngày tập thử<input name="days" type="number" min="1" max="30" value="1" /></label>`, async (data) => {
    const result = await api(`/api/members/${legacyId(memberId)}/trial`, { method: 'POST', body: JSON.stringify({ days: Number(data.days || 1) }) });
    scheduleAfterModal(() => openMemberDetail(legacyId(memberId)));
    return result;
  });
}
function addMeasurementPrompt(memberId) {
  openModal('Nhập chỉ số cơ thể', `<label>Ngày đo<input name="measured_on" type="date" value="${localDateText(new Date())}" /></label><label>Cân nặng (kg)<input name="weight_kg" type="number" step="0.1" min="0" /></label><label>Chiều cao (cm)<input name="height_cm" type="number" step="0.1" min="0" /></label><label>Mỡ cơ thể (%)<input name="body_fat_percent" type="number" step="0.1" min="0" /></label><label class="full">Ghi chú<input name="note" /></label>`, async (data) => {
    const result = await api(`/api/members/${legacyId(memberId)}/measurements`, { method: 'POST', body: JSON.stringify(data) });
    scheduleAfterModal(() => openMemberDetail(memberId));
    return result;
  });
}
function printReceipt(invoiceId) {
  const invoice = state.invoices.find((item) => legacyId(item.id) === legacyId(invoiceId) && legacyId(invoiceId) > 0);
  if (!invoice) return;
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
  win.document.write(`<html><head><title>Biên nhận ${esc(cleanLegacyText(invoice.code))}</title><style>body{font-family:Inter,'Segoe UI',Arial,sans-serif;padding:28px;color:#0f172a;max-width:480px;margin:0 auto}.box{border:1.5px solid #cbd5e1;border-radius:14px;padding:22px}h2{margin:0;font-size:20px;letter-spacing:.02em}.sub{margin:4px 0 16px;color:#64748b;font-size:13px;border-bottom:1px dashed #cbd5e1;padding-bottom:12px}.row{display:flex;justify-content:space-between;padding:7px 0;border-bottom:1px solid #f1f5f9;font-size:14px}.row.total{border-top:1.5px dashed #cbd5e1;border-bottom:0;margin-top:6px;padding-top:10px;font-size:15px}.foot{margin-top:16px;font-size:12px;color:#64748b;text-align:center}</style></head><body><div class="box"><h2>CLUB GYM BẮC CƯỜNG</h2><p class="sub">Biên nhận thanh toán dịch vụ phòng tập</p><div class="row"><span>Mã hóa đơn</span><strong>${esc(cleanLegacyText(invoice.code))}</strong></div><div class="row"><span>Hội viên</span><strong>${esc(cleanLegacyText(invoice.member_name))} (${esc(cleanLegacyText(invoice.member_code))})</strong></div><div class="row"><span>Gói tập</span><span>${esc(cleanLegacyText(invoice.plan_name))}</span></div><div class="row"><span>Tổng giá gói</span><span>${money(totalVnd)}</span></div><div class="row"><span>Giảm giá</span><span>${money(promoDiscountVnd)}</span></div>${creditVnd > 0 ? `<div class="row"><span>Trừ giá trị gói cũ</span><span>${money(creditVnd)}</span></div>` : ''}${cancelWipeVnd > 0 ? `<div class="row"><span>Giảm nợ khi hủy gói</span><span>${money(cancelWipeVnd)}</span></div>` : ''}<div class="row"><span>Đã thu</span><strong>${money(paidVnd)}</strong></div>${paidVnd > 0 && invoice.last_paid_at && legacyDateTimeText(invoice.last_paid_at).slice(0, 10) <= localDateText(new Date()) ? `<div class="row"><span>Ngày thanh toán</span><span>${esc(legacyDateTimeText(invoice.last_paid_at).slice(0, 10))}</span></div>` : ''}<div class="row total"><span>Còn nợ</span><strong>${money(debtVnd)}</strong></div><p class="foot">Ngày in: ${new Date().toLocaleString('vi-VN')} · Cảm ơn quý hội viên!</p></div><script>window.print()</` + `script></body></html>`);
  win.document.close();
}

function newExpense() {
  openModal('Thêm chi phí', `<label>Ngày chi<input name="spent_on" type="date" value="${localDateText(new Date())}" required /></label><label>Danh mục<input name="category" placeholder="Điện, nước, lương, sửa chữa..." required /></label><label>Số tiền<input name="amount_vnd" type="text" inputmode="numeric" data-money required /></label><label>Ghi chú<input name="note" /></label>`, (data) => api('/api/expenses', { method: 'POST', body: JSON.stringify({ ...data, amount_vnd: Number(data.amount_vnd) }) }));
}
async function deleteExpense(id) { const expenseId = legacyId(id); if (!confirm('Xóa chi phí này?')) return; await runActionOnce(`delete-expense-${expenseId}`, async () => { try { await api(`/api/expenses/${expenseId}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa'); } catch (error) { if (state.token) toast(error.message, true); } }); }
async function exportCsv(kind) {
  // Kind toàn giác/vô hình là cùng loại xuất với dạng thường: gửi
  // nguyên văn thì server báo loại không hợp lệ, tên file thành data.
  const exportKind = cleanLegacyText(kind).toLowerCase().replace(/[^a-z0-9_-]/g, '') || 'data';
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
  openModal('Thêm tài khoản', `<label>Tên đăng nhập<input name="username" required /></label><label>Họ tên<input name="full_name" /></label><label>Mật khẩu<input name="password" type="password" required /></label><label>Vai trò<select name="role"><option value="staff">Nhân viên</option><option value="trainer">PT</option><option value="admin">Quản trị viên</option></select></label><p class="device-info full">Quản trị viên: mọi quyền. Nhân viên: hội viên, gói, thu tiền, điểm danh; không xem được tài khoản và chi phí. PT: chỉ xem lịch dạy và điểm danh, không xem tiền.</p>`, (data) => api('/api/users', { method: 'POST', body: JSON.stringify(data) }));
}
function editUser(id) {
  const userId = legacyId(id);
  const found = state.users.find((item) => legacyId(item.id) === userId && userId > 0);
  const u = found ? (normalizeStoredUser(found) || found) : null;
  if (!u) { toast('Chưa có dữ liệu tài khoản, bấm Làm mới rồi thử lại', true); return; }
  const role = canonicalRole(u.role) || 'trainer';
  openModal('Sửa tài khoản', `<input type="hidden" name="expected_version" value="${nonnegativeInt(u.version)}" /><label>Họ tên<input name="full_name" value="${esc(cleanLegacyText(u.full_name))}" /></label><label>Vai trò<select name="role"><option value="staff" ${role === 'staff' ? 'selected' : ''}>Nhân viên</option><option value="trainer" ${role === 'trainer' ? 'selected' : ''}>PT</option><option value="admin" ${role === 'admin' ? 'selected' : ''}>Quản trị viên</option></select></label><label class="full">Mật khẩu mới (để trống nếu không đổi)<input name="password" type="password" /></label><p class="device-info full">Quản trị viên: mọi quyền. Nhân viên: hội viên, gói, thu tiền, điểm danh; không xem được tài khoản và chi phí. PT: chỉ xem lịch dạy và điểm danh, không xem tiền.</p><label class="checkbox full"><input name="is_active" type="checkbox" ${userIsActive(u.is_active) ? 'checked' : ''} /> Đang dùng</label>`, (data) => api(`/api/users/${userId}`, { method: 'PUT', body: JSON.stringify({ ...data, is_active: data.is_active === 'on' || data.is_active === true }) }));
}

function freezeSubscription(id) {
  openModal('Bảo lưu gói', `<label>Số ngày bảo lưu<input name="days" type="number" min="1" required /></label><label>Lý do<input name="reason" placeholder="Đi công tác, chấn thương..." /></label><p class="device-info full">Trong thời gian bảo lưu hội viên không check-in được; ngày hết hạn tự cộng thêm số ngày bảo lưu.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${legacyId(id)}/freeze`, { method: 'POST', body: JSON.stringify({ days: Number(data.days), reason: data.reason }) });
    scheduleAfterModal(() => openMemberDetail(result.member_id));
    return result;
  });
}
async function resumeSubscription(id) { await runActionOnce(`resume-subscription-${legacyId(id)}`, async () => { const token = state.token; const capturedModalSeq = state.modalSeq; try { const result = await api(`/api/subscriptions/${legacyId(id)}/resume`, { method: 'POST', body: '{}' }); if (state.token !== token) return; await reloadAfterAction('Đã mở bảo lưu'); if (state.token === token && state.modalSeq === capturedModalSeq) openMemberDetail(result.member_id); } catch (error) { if (state.token === token) toast(error.message, true); } }); }
function cancelSubscription(id) {
  openModal('Hủy gói & hoàn tiền', `<label class="full">Lý do hủy<input name="reason" /></label><p class="device-info full">App tự tính phần đã dùng theo ngày/buổi; phần tiền đã trả vượt phần đã dùng sẽ ghi hoàn tiền và hủy hóa đơn.</p>`, async (data) => {
    const result = await api(`/api/subscriptions/${legacyId(id)}/cancel`, { method: 'POST', body: JSON.stringify({ reason: data.reason }) });
    scheduleAfterModal(() => { toast(`Đã hủy gói, hoàn ${money(result.refund_vnd || 0)}`); openMemberDetail(result.member_id); });
    return result;
  });
}
function transferSubscription(id) {
  openModal('Chuyển nhượng gói', `<label class="full">Hội viên nhận<select name="to_member_id">${memberOptions()}</select></label><p class="device-info full">Gói và hóa đơn chuyển sang hội viên nhận, giữ nguyên ngày hết hạn và số buổi còn lại.</p>`, async (data) => {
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
  state.page = page;
  document.querySelectorAll('.nav').forEach((btn) => btn.classList.toggle('active', btn.dataset.page === page));
  document.querySelectorAll('.page').forEach((el) => el.classList.add('hidden'));
  $(`#${page}Page`)?.classList.remove('hidden');
  $('#pageTitle').textContent = pageMeta[page][0];
  $('#pageSubtitle').textContent = pageMeta[page][1];
  renderActivePage();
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
  const myModalSeq = ++modalSeq;
  state.modalSeq = myModalSeq;
  $('#modalTitle').textContent = title;
  const form = $('#modalForm');
  form.innerHTML = `<div class="form-grid">${fieldsHtml}</div>${showSubmit ? '<div class="modal-actions"><button class="secondary" type="button" onclick="closeModal()">Đóng</button><button class="primary" type="submit">Lưu thông tin</button></div>' : ''}`;
  $('#modal').classList.remove('hidden');
  form.querySelectorAll('[data-money]').forEach((input) => {
    const format = () => { const digits = input.value.replace(/\D/g, ''); input.value = digits ? Number(digits).toLocaleString('vi-VN') : ''; };
    format();
    input.addEventListener('input', format);
  });
  form.querySelector('input:not([type="hidden"]), select, textarea')?.focus();
  let saving = false;
  form.onsubmit = async (event) => {
    event.preventDefault();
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
    form.querySelectorAll('[data-money]').forEach((input) => { data[input.name] = input.value.replace(/\D/g, ''); });
    document.querySelectorAll('#modalForm input[type="checkbox"]').forEach((input) => { data[input.name] = input.checked; });
    try { await onSubmit(data); }
    catch (error) { if (state.token === saveToken) toast(error.message, true); saving = false; modalSaving = false; if (saveButton) { saveButton.disabled = false; saveButton.textContent = 'Lưu thông tin'; } return; }
    // Đăng xuất (hoặc đổi phiên) lúc đang lưu: kết quả phiên cũ không
    // đóng modal/tải lại/toast trên màn đăng nhập hay phiên người sau.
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

let enrollStream = null;
let enrollTimer = null;
let enrollGen = 0;
function stopEnrollCamera() {
  enrollGen++;
  enrollStream?.getTracks().forEach((track) => track.stop());
  enrollStream = null;
  if (enrollTimer) { clearInterval(enrollTimer); enrollTimer = null; }
}

function closeModal() {
  modalSeq++;
  state.modalSeq = modalSeq;
  // Đóng modal đăng ký mặt là hủy chờ gắn mặt: lượt lạ quét sau đó
  // không tự gắn cho hội viên này nữa.
  state.pendingFaceMemberId = null;
  state.pendingFaceModalSeq = null;
  vietqrSeq++;
  if (vietqrTimer) { clearInterval(vietqrTimer); vietqrTimer = null; }
  if (vietqrRefreshTimer) { clearTimeout(vietqrRefreshTimer); vietqrRefreshTimer = null; }
  stopEnrollCamera();
  document.querySelector('.modal-card')?.classList.remove('wide');
  $('#modal').classList.add('hidden');
}

function memberOptions(selected = '') { return state.members.map((m) => `<option value="${legacyId(m.id)}" ${legacyId(m.id) === legacyId(selected) && legacyId(selected) > 0 ? 'selected' : ''}>${esc(cleanLegacyText(m.full_name) || 'Hội viên không tên')} (${esc(cleanLegacyText(m.code))})</option>`).join(''); }
function planOptions(selected = '') { return state.plans.filter((p) => planIsActive(p)).map((p) => `<option value="${legacyId(p.id)}" ${legacyId(p.id) === legacyId(selected) && legacyId(selected) > 0 ? 'selected' : ''}>${esc(planDisplayName(p))} - ${money(p.price_vnd)}</option>`).join(''); }
function invoiceOptions(selected = '') { return state.invoices.filter((i) => invoiceDebt(i) > 0).map((i) => `<option value="${legacyId(i.id)}" ${legacyId(i.id) === legacyId(selected) && legacyId(selected) > 0 ? 'selected' : ''}>${esc(cleanLegacyText(i.code))} · ${esc(cleanLegacyText(i.member_name))} - còn nợ ${money(invoiceDebt(i))}</option>`).join(''); }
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
  const chosen = selected === '' ? bestPromotionId(memberId, planId, keepPromotionId) : selected;
  return `<option value="">Không áp dụng</option>` + eligiblePromotions(memberId, planId, keepPromotionId).map((p) => `<option value="${legacyId(p.id)}" ${legacyId(p.id) === legacyId(chosen) && legacyId(chosen) > 0 ? 'selected' : ''}>${esc(promotionDisplayName(p))} - ${esc(promotionBenefit(p))} (${promotionAudienceLabel(p)})</option>`).join('');
}
function planOptionsWithAll(selected = '', selectedLabel = '') {
  // Khuyến mại gắn gói đã xóa: gói không còn trong state.plans, thiếu
  // option thì select về "Tất cả gói" và lưu là mở rộng chương trình.
  const missing = legacyId(selected) && !state.plans.some((p) => legacyId(p.id) === legacyId(selected))
    ? `<option value="${legacyId(selected)}" selected>${esc(cleanLegacyText(selectedLabel) || 'Gói đã xóa')}</option>` : '';
  return `<option value="">Tất cả gói</option>` + missing + state.plans.map((p) => `<option value="${legacyId(p.id)}" ${legacyId(p.id) === legacyId(selected) && legacyId(selected) > 0 ? 'selected' : ''}>${esc(planDisplayName(p))}</option>`).join('');
}

function memberForm(member = {}) {
  return `
    <input type="hidden" name="expected_version" value="${member.version === null || member.version === undefined ? '' : nonnegativeInt(member.version)}" />
    <label>Họ tên<input name="full_name" value="${esc(cleanLegacyText(member.full_name))}" required /></label>
    <label>Số điện thoại<input name="phone" value="${esc(cleanLegacyText(member.phone))}" required /></label>
    <label>Ngày sinh<input name="birth_date" type="date" value="${esc(legacyDateText(member.birth_date))}" /></label>
    <div class="avatar-field full">
      ${avatarHtml(member.full_name || '?', member.avatar_path, 'member-avatar large')}
      <label>Ảnh mặt hội viên<small>${safeAvatarPath(member.avatar_path) ? 'Ảnh đã nhận từ máy quét. Chỉ cần hỏi tên và số điện thoại rồi lưu.' : 'Bảo khách đưa mặt vào máy quét trước, ảnh sẽ tự nhảy vào đây. Chưa quét thì lưu xong app sẽ chờ quét.'}</small></label>
      <input name="avatar_path" type="hidden" value="${esc(safeAvatarPath(member.avatar_path))}" />
    </div>
    <details class="full more-fields"><summary>Thông tin thêm (Email, Giới tính, Địa chỉ, Ghi chú)</summary><div class="form-grid">
      <label>Email<input name="email" value="${esc(cleanLegacyText(member.email))}" /></label>
      <label>Giới tính<input name="gender" value="${esc(cleanLegacyText(member.gender))}" placeholder="Nam/Nữ" /></label>
      <label class="full">Địa chỉ<input name="address" value="${esc(cleanLegacyText(member.address))}" /></label>
      <label class="full">Ghi chú<textarea name="note">${esc(cleanLegacyNote(member.note))}</textarea></label>
    </div></details>
    ${member.id ? '' : `<label>Gói tập đăng ký ngay<select name="plan_id" onchange="togglePaidAmount(this)"><option value="">Chưa chọn gói</option>${planOptions()}</select></label><label id="paidAmountField" style="display:none">Thu tiền ngay<input name="paid_amount" data-money inputmode="numeric" placeholder="0" /></label><p id="memberPromoPreview" class="device-info full" style="display:none"></p><label>Cho tập thử (số ngày, 0 = không)<input name="trial_days" type="number" min="0" max="30" value="0" /></label>`}
    <label class="checkbox full"><input name="is_locked" type="checkbox" ${legacyBool(member.is_locked) ? 'checked' : ''} /> Tạm khóa hội viên</label>`;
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
  const promotion = state.promotions.find((p) => legacyId(p.id) === legacyId(bestPromotionId('', plan.id)) && legacyId(p.id) > 0);
  const benefitType = promotion ? promotionBenefitType(promotion) : '';
  const bonus = benefitType === 'bonus_days' ? nonnegativeInt(promotionNumber(promotion.bonus_days)) : 0;
  const price = Math.max(promotionNumber(plan.price_vnd), 0);
  const total = promotion && benefitType !== 'bonus_days'
    ? price - promotionValue(promotion, plan) : price;
  const end = subscriptionEndDate(localDateText(new Date()), nonnegativeInt(promotionNumber(plan.duration_months)), bonus);
  preview.textContent = promotion
    ? `Khuyến mại tự áp dụng: ${promotionDisplayName(promotion)} · ${promotionBenefit(promotion)} · Phải thu ${money(total)} · Hết hạn ${end}`
    : `Không có khuyến mại đang chạy cho gói này · Phải thu ${money(total)} · Hết hạn ${end}`;
  preview.style.display = '';
}

let detailMember = null;
let memberDetailSeq = 0;
function showFaceEnroll(member) {
  if (!legacyId(member?.id)) { toast('Chưa có dữ liệu hội viên, bấm Làm mới rồi thử lại', true); return; }
  state.pendingFaceMemberId = legacyId(member.id);
  openModal('Đăng ký mặt DAH-1017', `
    <div class="face-enroll full">
      ${avatarHtml(member.full_name, member.avatar_path, 'member-avatar large')}
      <div>
        <strong>${esc(cleanLegacyText(member.full_name) || 'Hội viên không tên')}</strong>
        <p>Bảo hội viên đưa mặt vào máy DAH-1017 để đăng ký mặt. Máy tự tạo mã theo khuôn mặt, không cần nhập mã tay.</p>
        <p>Đăng ký xong cho hội viên quét thử một lần. App đang chờ, nhận được mã máy gửi về sẽ tự gắn cho hội viên này và từ giờ quét là tự điểm danh.</p>
      </div>
    </div>`, async () => {}, false);
  state.pendingFaceModalSeq = state.modalSeq;
}
function latestUnknownFace() {
  const cutoff = Date.now() - 120000;
  const found = state.faceEvents.find((event) => {
    if (faceResult(event) !== 'rejected' || !cleanLegacyText(event.external_member_id)) return false;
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
  return found ? { ...found, external_member_id: cleanLegacyText(found.external_member_id) } : found;
}
async function createMemberWithPlan(data) {
  const planId = data.plan_id;
  const paidAmount = Number(String(data.paid_amount || '0').replace(/\D/g, '')) || 0;
  delete data.plan_id;
  delete data.paid_amount;
  // Chọn gói đăng ký ngay thì gói thay thế tập thử: gửi kèm trial_days
  // chỉ đốt lượt tập thử duy nhất vào trial_until không dùng được.
  if (planId) delete data.trial_days;
  const member = await api('/api/members', { method: 'POST', body: JSON.stringify(data) });
  if (planId) {
    let subscription;
    try {
      subscription = await api('/api/subscriptions', { method: 'POST', body: JSON.stringify({ member_id: member.id, plan_id: Number(planId) }) });
    } catch (error) {
      await api(`/api/members/${member.id}`, { method: 'DELETE' }).catch(() => {});
      throw error;
    }
    // Hội viên + gói đã tạo xong: tải lại lỗi không được báo như tạo
    // thất bại (lễ tân tạo lại sẽ trùng số điện thoại).
    await loadAll().catch(() => {});
    let invoice = state.invoices.find((item) => legacyId(item.subscription_id) === legacyId(subscription.id) && legacyId(subscription.id) > 0);
    if (!invoice) {
      // loadAll lượt này bị lượt tải mới hơn chen ngang nên state chưa có
      // hóa đơn vừa tạo: tra thẳng để còn thu tiền ngay/mở QR đúng.
      const invoices = await api('/api/invoices').catch(() => []);
      invoice = asObjectList(invoices).find((item) => legacyId(item.subscription_id) === legacyId(subscription.id) && legacyId(subscription.id) > 0);
    }
    const payable = invoice ? Math.min(paidAmount, invoiceDebt(invoice)) : 0;
    if (invoice && payable > 0) {
      try {
        await api('/api/payments', { method: 'POST', body: JSON.stringify({ invoice_id: legacyId(invoice.id), amount_vnd: payable }) });
      } catch (error) {
        // Gói đã đăng ký, chỉ thu tiền ngay hỏng: cảnh báo riêng sau khi
        // modal đóng, không báo tạo hội viên thất bại.
        scheduleAfterModal(() => toast(`Đã tạo hội viên và gói, nhưng thu tiền ngay lỗi: ${error.message} — thu lại ở trang Thanh toán`, true), 450);
      }
    } else if (invoice && invoiceDebt(invoice) > 0) {
      scheduleAfterModal(() => newPayment(legacyId(invoice.id)), 400);
    }
  }
  return member;
}
function newMemberFromFace(eventId) {
  const event = state.faceEvents.find((item) => legacyId(item.id) === legacyId(eventId)) || latestUnknownFace();
  const image = event ? faceEventImage(event) : '';
  openModal('Thêm hội viên', memberForm({ avatar_path: image }), async (data) => {
    const hadPlanOrTrial = Boolean(data.plan_id || Number(data.trial_days || 0) > 0);
    const member = await createMemberWithPlan(data);
    if (cleanLegacyText(event?.external_member_id)) {
      try {
        await api(`/api/members/${member.id}/face-code`, { method: 'POST', body: JSON.stringify({ external_member_id: cleanLegacyText(event.external_member_id) }) });
      } catch (error) {
        // Hội viên đã tạo xong, chỉ gắn mã mặt hỏng: cảnh báo riêng,
        // không báo thêm hội viên thất bại khiến lễ tân tạo lại trùng SĐT.
        scheduleAfterModal(() => toast(`Đã tạo hội viên, nhưng gắn mã mặt lỗi: ${error.message} — gắn lại ở trang Điểm danh`, true), 450);
        return member;
      }
      if (hadPlanOrTrial) {
        await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: cleanLegacyText(event.external_member_id), attenImage: image }) }).catch(() => null);
      }
      state.consumedFaceEvents = state.consumedFaceEvents || new Set();
      state.consumedFaceEvents.add(event.id);
      toast('Đã gắn ảnh và mã mặt từ máy quét cho hội viên');
    }
    return member;
  });
}
function frameQuality(video) {
  if (!video.videoWidth || video.readyState < 2) return { ok: false, message: 'Camera chưa bật, kiểm tra quyền camera trên trình duyệt' };
  const canvas = document.createElement('canvas');
  canvas.width = 160; canvas.height = 120;
  const ctx = canvas.getContext('2d');
  ctx.drawImage(video, 0, 0, 160, 120);
  const pixels = ctx.getImageData(0, 0, 160, 120).data;
  let brightness = 0; let edges = 0; let count = 0;
  for (let y = 0; y < 120; y += 2) {
    for (let x = 0; x < 160; x += 2) {
      const i = (y * 160 + x) * 4;
      const gray = (pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3;
      brightness += gray; count += 1;
      if (x + 2 < 160) {
        const j = (y * 160 + x + 2) * 4;
        edges += Math.abs(gray - (pixels[j] + pixels[j + 1] + pixels[j + 2]) / 3);
      }
    }
  }
  brightness /= count;
  const sharpness = edges / count;
  if (brightness < 55) return { ok: false, message: 'Thiếu sáng, đưa mặt ra chỗ sáng hơn' };
  if (brightness > 225) return { ok: false, message: 'Quá sáng, tránh ngược sáng' };
  if (sharpness < 6) return { ok: false, message: 'Mặt chưa nét, đưa mặt gần camera hơn và giữ yên' };
  let cBright = 0, cEdge = 0, cCount = 0;
  for (let y = 0; y < 120; y += 2) {
    for (let x = 0; x < 160; x += 2) {
      const i = (y * 160 + x) * 4;
      const gray = (pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3;
      const inCenter = x >= 48 && x < 112 && y >= 24 && y < 96;
      if (inCenter && x + 2 < 160) {
        const j = (y * 160 + x + 2) * 4;
        cEdge += Math.abs(gray - (pixels[j] + pixels[j + 1] + pixels[j + 2]) / 3);
      }
      if (inCenter) { cBright += gray; cCount += 1; }
    }
  }
  const centerSharp = cEdge / Math.max(cCount, 1);
  const centerBright = cBright / Math.max(cCount, 1);
  if (centerBright < 55 || centerBright > 225) return { ok: false, message: 'Đưa mặt vào giữa khung, tránh tối hoặc chói ở giữa' };
  if (centerSharp < 6) return { ok: false, message: 'Đưa mặt vào chính giữa khung và giữ yên cho nét' };
  return { ok: true, message: 'Mặt đã nét, đang chụp…' };
}
async function showCameraEnroll() {
  openModal('Quét mặt hội viên mới', `
    <div class="full">
      <div class="face-frame"><video id="enrollVideo" autoplay playsinline muted style="width:100%;border-radius:16px;background:#0f172a"></video><div class="face-guide"></div></div>
      <p id="enrollStatus" class="device-info" style="margin:12px 0">Đang mở camera… Đưa mặt vào giữa khung, đủ sáng và giữ yên để ảnh nét, sau này máy mới nhận diện đúng.</p>
      <div class="actions"><button class="primary" type="button" onclick="skipCameraEnroll()">Nhập tay không quét camera</button><button class="secondary" type="button" onclick="closeModal()">Hủy</button></div>
    </div>`, async () => {}, false);
  const video = $('#enrollVideo');
  const status = $('#enrollStatus');
  const myEnrollGen = ++enrollGen;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: true });
    if (myEnrollGen !== enrollGen) { stream.getTracks().forEach((track) => track.stop()); return; }
    enrollStream = stream;
    video.srcObject = enrollStream;
    enrollStream.getTracks().forEach((track) => track.addEventListener('ended', () => {
      if (enrollTimer) { clearInterval(enrollTimer); enrollTimer = null; }
      status.textContent = 'Camera đã tắt, bật lại camera rồi bấm Thêm hội viên để quét lại.';
    }));
  } catch {
    status.textContent = 'Không mở được camera trên máy này. Bấm "Nhập tay không quét camera", hoặc bảo khách đưa mặt vào máy DAH-1017.';
    return;
  }
  let goodFrames = 0;
  enrollTimer = setInterval(async () => {
    if (!video.videoWidth) return;
    const quality = frameQuality(video);
    status.textContent = quality.message;
    goodFrames = quality.ok ? goodFrames + 1 : 0;
    if (goodFrames >= 3) {
      const canvas = document.createElement('canvas');
      canvas.width = 480; canvas.height = 360;
      canvas.getContext('2d').drawImage(video, 0, 0, 480, 360);
      const image = canvas.toDataURL('image/jpeg', 0.85);
      stopEnrollCamera();
      // Mã đủ dài để không trùng mã mặt đã gắn (trùng là quét camera
      // thành điểm danh cho hội viên khác), và chỉ lấy đúng lượt vừa
      // chụp theo mã, không vớ mặt lạ khác vừa quét ở máy DAHAHI.
      const code = `FACE-${Date.now().toString(36)}-${Math.floor(100000 + Math.random() * 900000)}`;
      await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: code, attenImage: image }) }).catch(() => null);
      try { await loadAll(); } catch { /* báo rõ ở dưới thay vì unhandled rejection */ }
      if (!state.token) return;
      const event = state.faceEvents.find((item) => item.external_member_id === code);
      if (event) newMemberFromFace(event.id);
      else { status.textContent = 'Chưa nhận được ảnh vừa chụp do lỗi tải dữ liệu, bấm Thêm hội viên để chụp lại.'; toast('Chưa nhận được ảnh vừa chụp, bấm Thêm hội viên để chụp lại', true); }
    }
  }, 500);
}
function skipCameraEnroll() {
  stopEnrollCamera();
  openModal('Thêm hội viên', memberForm(), async (data) => {
    const member = await createMemberWithPlan(data);
    scheduleAfterModal(() => showFaceEnroll(member));
    return member;
  });
}
function newMember() {
  const unknown = latestUnknownFace();
  if (unknown) { newMemberFromFace(unknown.id); return; }
  showCameraEnroll();
}
function editMember(id) { const memberId = legacyId(id); const m = state.members.find((x) => legacyId(x.id) === memberId && memberId > 0) || (detailMember && legacyId(detailMember.id) === memberId && memberId > 0 ? detailMember : null); if (!m) { toast('Chưa có dữ liệu hội viên, bấm Làm mới rồi thử lại', true); return; } openModal('Sửa hội viên', memberForm(m), (data) => api(`/api/members/${memberId}`, { method: 'PUT', body: JSON.stringify(data) })); }
async function deleteMember(id) { const memberId = legacyId(id); if (!confirm('Xóa hội viên này? Lịch sử vẫn được giữ.')) return; await runActionOnce(`delete-member-${memberId}`, async () => { try { await api(`/api/members/${memberId}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa'); } catch (error) { if (state.token) toast(error.message, true); } }); }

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
async function deletePlan(id) { const planId = legacyId(id); if (!confirm('Xóa gói tập này?')) return; await runActionOnce(`delete-plan-${planId}`, async () => { try { await api(`/api/plans/${planId}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa'); } catch (error) { if (state.token) toast(error.message, true); } }); }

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
  const isActive = promotion.is_active === undefined || legacyBool(promotion.is_active);
  return `
    <input type="hidden" name="expected_version" value="${nonnegativeInt(promotionNumber(promotion.version))}" />
    <label>Tên chương trình<input name="name" value="${esc(cleanLegacyText(promotion.name))}" required /></label>
    <label>Áp dụng cho gói<select name="plan_id">${planOptionsWithAll(promotion.plan_id || '', cleanLegacyText(promotion.plan_name))}</select></label>
    <label>Từ ngày<input name="start_date" type="date" value="${esc(legacyDateText(promotion.start_date))}" required /></label>
    <label>Đến ngày<input name="end_date" type="date" value="${esc(legacyDateText(promotion.end_date))}" required /></label>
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
}
function normalizePromotion(data) { data.plan_id = data.plan_id === '' || data.plan_id == null ? null : legacyId(data.plan_id); data.benefit_type = promotionBenefitType(data); data.applies_to = promotionAppliesTo(data); data.discount_value = nonnegativeInt(promotionNumber(data.discount_value)); data.bonus_days = nonnegativeInt(promotionNumber(data.bonus_days)); data.usage_limit = data.usage_limit === '' || data.usage_limit == null ? null : nonnegativeInt(promotionNumber(data.usage_limit)); if (data.benefit_type === 'bonus_days') data.discount_value = 0; else data.bonus_days = 0; return data; }
function newPromotion() { openModal('Thêm khuyến mại', promotionForm(), (data) => api('/api/promotions', { method: 'POST', body: JSON.stringify(normalizePromotion(data)) })); togglePromotionFields(document.querySelector('#modalForm select[name="benefit_type"]')); }
function editPromotion(id) { const p = state.promotions.find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0); if (!p) { toast('Chưa có dữ liệu khuyến mại, bấm Làm mới rồi thử lại', true); return; } openModal('Sửa khuyến mại', promotionForm(p), (data) => api(`/api/promotions/${legacyId(id)}`, { method: 'PUT', body: JSON.stringify(normalizePromotion(data)) })); togglePromotionFields(document.querySelector('#modalForm select[name="benefit_type"]')); }
async function deletePromotion(id) { if (!confirm('Xóa chương trình khuyến mại này?')) return; await runActionOnce(`delete-promotion-${legacyId(id)}`, async () => { try { await api(`/api/promotions/${legacyId(id)}`, { method: 'DELETE' }); await reloadAfterAction('Đã xóa'); } catch (error) { if (state.token) toast(error.message, true); } }); }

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
  if (!Number.isInteger(monthCount) || monthCount < 1 || monthCount > 600 || !Number.isInteger(bonus) || bonus < 0 || bonus > 3650) return '';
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
  if (refreshPromotions) form.elements.promotion_id.innerHTML = promotionOptions(keepPromotionId, memberId, planId);
  const plan = state.plans.find((p) => legacyId(p.id) === legacyId(planId) && legacyId(planId) > 0);
  const promotion = state.promotions.find((p) => legacyId(p.id) === legacyId(form.elements.promotion_id.value) && legacyId(form.elements.promotion_id.value) > 0);
  const preview = $('#subscriptionPreview');
  if (!plan || !preview) return;
  const benefitType = cleanLegacyText(promotion?.benefit_type).toLowerCase();
  const discount = promotion ? promotionValue(promotion, plan) : 0;
  const bonus = benefitType === 'bonus_days' ? nonnegativeInt(promotion.bonus_days) : 0;
  const planPrice = Math.max(finiteNumber(plan.price_vnd), 0);
  const total = benefitType === 'bonus_days' ? planPrice : planPrice - discount;
  // Mua thêm khi gói cũ còn hạn thì server xếp hàng sau chuỗi chồng
  // chéo: preview phải hiện ngày bắt đầu/hết hạn thật của gói xếp
  // hàng, không phải ngày chọn trên form.
  const chosenStart = legacyDateText(form.elements.start_date.value) || localDateText(new Date());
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
}

function newSubscription(memberId = '', planId = '', promotionId = '') {
  if (!state.members.length) { toast('Chưa có hội viên nào, hãy thêm hội viên trước'); newMember(); return; }
  if (!state.plans.filter((p) => planIsActive(p)).length) { toast('Chưa có gói tập đang mở bán, hãy tạo gói tập trước'); showPage('plans'); newPlan(); return; }
  openModal('Đăng ký gói', `<label>Hội viên<select name="member_id" onchange="updateSubscriptionPreview(true, this.form.dataset.promotionId || '')">${memberOptions(memberId)}</select></label><label>Gói tập<select name="plan_id" onchange="updateSubscriptionPreview(true, this.form.dataset.promotionId || '')">${planOptions(planId)}</select></label><label>Ngày bắt đầu<input name="start_date" type="date" value="${localDateText(new Date())}" onchange="updateSubscriptionPreview()" /></label><label>Khuyến mại (tự chọn ưu đãi tốt nhất)<select name="promotion_id" onchange="this.form.dataset.promotionId = this.value; updateSubscriptionPreview()">${promotionOptions(promotionId, memberId, planId)}</select></label><p id="subscriptionPreview" class="device-info full"></p>`, async (data) => {
    const created = await api('/api/subscriptions', { method: 'POST', body: JSON.stringify({ member_id: Number(data.member_id), plan_id: Number(data.plan_id), start_date: data.start_date, promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) });
    scheduleAfterModal(() => openMemberDetail(created.member_id));
    return created;
  });
  // Đăng ký từ thẻ khuyến mại: giữ chương trình đã bấm khi đổi hội
  // viên (hội viên mặc định có thể không thuộc đối tượng chương
  // trình), đổi sang hội viên áp dụng được là chương trình hiện lại.
  const form = $('#modalForm');
  if (form) form.dataset.promotionId = promotionId ? String(promotionId) : '';
  updateSubscriptionPreview(true, promotionId);
}
function renewSubscription(id) { const s = state.subscriptions.find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0); if (!s) { toast('Chưa có dữ liệu gói, bấm Làm mới rồi thử lại', true); return; } const selectedPlanId = state.plans.some((p) => planIsActive(p) && legacyId(p.id) === legacyId(s.plan_id)) ? legacyId(s.plan_id) : (state.plans.find((p) => planIsActive(p)) ? legacyId(state.plans.find((p) => planIsActive(p))?.id) : ''); openModal('Gia hạn gói', `<label>Gói gia hạn<select name="plan_id" onchange="this.form.elements.promotion_id.innerHTML = promotionOptions('', ${legacyId(s.member_id)}, this.value)">${planOptions(selectedPlanId)}</select></label><label>Khuyến mại<select name="promotion_id">${promotionOptions('', legacyId(s.member_id), selectedPlanId)}</select></label>`, async (data) => { const created = await api(`/api/subscriptions/${legacyId(id)}/renew`, { method: 'POST', body: JSON.stringify({ plan_id: Number(data.plan_id), promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) }); scheduleAfterModal(() => openMemberDetail(legacyId(created.member_id) || legacyId(s.member_id))); return created; }); }
function changeSubscription(id) { const s = state.subscriptions.find((x) => legacyId(x.id) === legacyId(id) && legacyId(id) > 0); if (!s) { toast('Chưa có dữ liệu gói, bấm Làm mới rồi thử lại', true); return; } const selectedPlanId = legacyId(state.plans.find((p) => planIsActive(p) && legacyId(p.id) !== legacyId(s.plan_id))?.id) || ''; if (!selectedPlanId) { toast('Chưa có gói khác đang mở bán để đổi', true); return; } openModal('Đổi gói', `<label>Gói mới<select name="plan_id" onchange="this.form.elements.promotion_id.innerHTML = promotionOptions('', ${legacyId(s.member_id)}, this.value, ${legacyId(s.promotion_id) || "''"})">${planOptions(selectedPlanId)}</select></label><label>Khuyến mại<select name="promotion_id">${promotionOptions('', legacyId(s.member_id), selectedPlanId, legacyId(s.promotion_id) || '')}</select></label><p class="device-info full">Giá trị phần chưa dùng của gói cũ sẽ được trừ vào hóa đơn gói mới.</p>`, async (data) => { const created = await api(`/api/subscriptions/${legacyId(id)}/change`, { method: 'POST', body: JSON.stringify({ plan_id: Number(data.plan_id), promotion_id: data.promotion_id === '' ? null : Number(data.promotion_id) }) }); scheduleAfterModal(() => openMemberDetail(legacyId(created.member_id) || legacyId(s.member_id))); return created; }); }

function syncPaymentAmount(select) {
  // Đổi hóa đơn thì số tiền phải theo công nợ hóa đơn mới, không giữ
  // số tiền của hóa đơn cũ (QR/thu tay sẽ thu thừa hoặc bị server chặn).
  const invoice = state.invoices.find((item) => legacyId(item.id) === legacyId(select.value) && legacyId(select.value) > 0);
  const amount = select.form?.amount_vnd;
  if (invoice && amount) amount.value = invoiceDebt(invoice).toLocaleString('vi-VN');
}
function newPayment(invoiceId = '') {
  const unpaid = state.invoices.filter((i) => invoiceDebt(i) > 0);
  if (!unpaid.length) { toast('Hiện không có hóa đơn nào còn công nợ'); return; }
  const invoice = unpaid.find((item) => legacyId(item.id) === legacyId(invoiceId) && legacyId(invoiceId) > 0) || unpaid[0];
  openModal('Thu tiền', `<label class="full">Hóa đơn<select name="invoice_id" onchange="syncPaymentAmount(this); refreshVietqr()">${invoiceOptions(invoice?.id || invoiceId)}</select></label><label>Số tiền<input name="amount_vnd" type="text" inputmode="numeric" data-money oninput="refreshVietqr()" onchange="refreshVietqr()" value="${esc(invoiceDebt(invoice) || '')}" required /></label><label>Phương thức<select name="method" onchange="toggleVietqr(this)"><option value="cash">Tiền mặt</option><option value="transfer">Chuyển khoản (quét QR)</option></select></label><p class="device-info full">Có thể thu một phần, phần còn nợ vẫn hiện lại ở bảng công nợ.</p><div id="vietqrBox" class="full"></div><label class="full">Ghi chú<input name="note" /></label>`, async (data) => {
    const payment = await api('/api/payments', { method: 'POST', body: JSON.stringify({ invoice_id: Number(data.invoice_id), amount_vnd: Number(data.amount_vnd), method: data.method, note: data.note }) });
    return payment;
  });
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
    box.innerHTML = `<div style="text-align:center;padding:12px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:16px"><img src="${esc(qr.url)}" alt="Mã QR chuyển khoản" style="width:220px;border-radius:14px"><p style="margin:8px 0 0">Khách quét mã này, nội dung <strong>${esc(qr.code)}</strong>. Đang chờ tiền về…</p><p id="vietqrStatus" style="margin:6px 0 0;font-weight:700;color:#059669"></p></div>`;
    let vietqrPolling = false;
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
          if (statusEl) statusEl.textContent = 'Hóa đơn đã hủy — không thu QR cho hóa đơn này nữa, khách đã chuyển thì hoàn lại.';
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
        } else if (legacyBool(status.paid)) {
          // Nhận một phần: giữ khung + tiếp tục chờ phần còn lại, không
          // báo đã thanh toán đủ khi hóa đơn còn nợ.
          if (statusEl) statusEl.textContent = `Đã nhận một phần, còn nợ ${nonnegativeInt(status.debt_vnd).toLocaleString('vi-VN')}đ — đang chờ tiếp…`;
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
  vietqrSaving = true;
  const token = state.token;
  const payload = { bank: $('#vietqrBank').value.trim(), account: $('#vietqrAccount').value.trim(), account_name: $('#vietqrName').value.trim(), sepay_token: $('#vietqrSepay').value.trim(), expected_version: $('#vietqrBank').dataset.version || '' };
  try {
    const saved = await api('/api/settings/vietqr', { method: 'PUT', body: JSON.stringify(payload) });
    if (state.token !== token) return;
    state.vietqr = saved;
    state.vietqrSettings = state.vietqr;
    ['#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].forEach((sel) => { const el = $(sel); if (el) delete el.dataset.dirty; });
    $('#vietqrSepay').value = '';
    fillVietqrForm();
    toast('Đã lưu thông tin VietQR');
  } catch (error) { if (state.token === token) toast(error.message, true); }
  finally { vietqrSaving = false; }
}
function fillVietqrForm() {
  const v = state.vietqrSettings || state.vietqr || {};
  // Tài khoản lưu dạng số thực "123456.0" hiện nguyên văn thì bấm
  // lưu bị server từ chối vì có dấu chấm, badge cũng sai số.
  const account = cleanLegacyText(v.account).replace(/^(\d+)\.0$/, '$1').replace(/[\s.\-]+/g, '');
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
  const items = asObjectList(state.notifications);
  const badgeEl = $('#bellBadge');
  if (badgeEl) { badgeEl.textContent = items.length; badgeEl.classList.toggle('hidden', items.length === 0); }
  const panel = $('#bellPanel');
  if (panel) panel.innerHTML = items.length ? items.map((item) => `<button class="bell-item" onclick="openNotification(${legacyId(item.member_id)}, '${pageMeta[item.page] ? item.page : 'dashboard'}')"><strong>${esc(cleanLegacyText(item.title))}</strong><small>${esc(cleanLegacyText(item.detail))}</small></button>`).join('') : '<p class="bell-empty">Không có thông báo mới.</p>';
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
  if (!state.members.length) { toast('Chưa có hội viên để check-in'); return; }
  openModal('Check-in', `<label>Hội viên<select name="member_id">${memberOptions(memberId)}</select></label><label>Nguồn<select name="source"><option value="manual">Thủ công</option><option value="face">Quét mặt</option></select></label><p class="device-info full">Máy quét tự ghi lượt quét, không cần bấm ở đây. Chọn Thủ công khi tự bấm check-in cho khách; chỉ chọn Quét mặt khi ghi lại một lượt quét từ máy.</p>`, async (data) => {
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
  const actionKey = `checkout-${id}`;
  if (inFlightActions.has(actionKey)) return;
  inFlightActions.add(actionKey);
  try {
  const token = state.token;
  let done;
  try { done = await api(`/api/checkins/${id}/checkout`, { method: 'POST', body: '{}' }); }
  catch (error) { if (state.token === token) toast(error.message, true); return; }
  try { await loadAll(true); } catch { if (state.token === token) toast('Đã check-out nhưng tải lại dữ liệu lỗi — bấm Làm mới để xem bản mới nhất', true); }
  if (state.token !== token) return; // đăng xuất/đăng nhập lại lúc chờ: không hiện toast phiên cũ
  showScanToast({
    id: `manual-out-${id}-${Date.now()}`,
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
  if (member && !member.active_subscription && memberStatusValue(member) !== 'trial') { toast('Hội viên chưa có gói hợp lệ, đăng ký gói trước'); newSubscription(id); return; }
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
  const subs = state.subscriptions.filter((s) => legacyId(s.plan_id) === legacyId(planId) && legacyId(planId) > 0);
  const rows = subs.map((s) => `<div class="list-item">${memberCell(s.member_name, s.member_code, s.member_avatar, `${legacyDateText(s.start_date)} → ${legacyDateText(s.end_date)}`)}<div class="actions"><button class="secondary small-btn" type="button" onclick="closeModal(); openMemberDetail(${legacyId(s.member_id)})">Hồ sơ</button>${subscriptionStatus(s.status) === 'active' ? `<button class="secondary small-btn" type="button" onclick="closeModal(); renewSubscription(${legacyId(s.id)})">Gia hạn</button>` : ''}</div></div>`).join('') || '<p class="empty-state">Chưa có hội viên dùng gói này.</p>';
  openModal(`Hội viên dùng gói ${plan ? planDisplayName(plan) : ''}`, `<div class="list full">${rows}</div>`, async () => {}, false);
}

function openPromotionUsage(promotionId) {
  const promotion = state.promotions.find((p) => legacyId(p.id) === legacyId(promotionId) && legacyId(promotionId) > 0);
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
    status: cleanLegacyText(rawMember.status).toLowerCase(),
    trial_until: legacyDateText(rawMember.trial_until),
    debt_vnd: Math.max(finiteNumber(rawMember.debt_vnd), 0),
  };
  detailMember = m;
  const sub = m.current_subscription || m.active_subscription;
  const isTrainer = canonicalRole(state.user?.role) === 'trainer';
  const debtInvoice = asObjectList(detail.invoices).find((invoice) => invoiceDebt(invoice) > 0);
  const recentCheckins = asObjectList(detail.checkins).slice(0, 5).map((c) => { const source = checkinSource(c); return `<div class="list-item"><span>${esc(legacyDateTimeText(c.checkin_at))} → ${esc(checkoutValue(c) || (isInsideNow(c) ? 'Đang trong phòng' : 'Chưa tới giờ'))}</span><span class="badge ${source === 'face' ? 'frozen' : 'partial'}">${source === 'face' ? 'Quét mặt' : 'Thủ công'}</span></div>`; }).join('') || '<p class="empty-state">Chưa có lịch sử ra vào.</p>';
  const recentPayments = asObjectList(detail.payments).slice(0, 5).map((p) => `<div class="list-item"><span>${esc(fmtUtcToLocal(legacyDateTimeText(p.paid_at)))}${cleanLegacyText(p.invoice_code) ? ` · ${esc(cleanLegacyText(p.invoice_code))}` : ''}${cleanLegacyText(p.invoice_status).toLowerCase() === 'cancelled' ? ' · hóa đơn đã hủy' : ''}</span><strong>${money(p.amount_vnd)}</strong></div>`).join('') || '<p class="empty-state">Chưa có thanh toán.</p>';
  const subscriptionList = asObjectList(detail.subscriptions).map((s) => {
    const status = cleanLegacyText(s.status).toLowerCase();
    const startDate = legacyDateText(s.start_date);
    const endDate = legacyDateText(s.end_date);
    const promotionName = cleanLegacyText(s.promotion_name);
    const missed = (Array.isArray(s.missed_promotions) ? s.missed_promotions : [])
      .map((name) => cleanLegacyText(name)).filter(Boolean);
    const statusLabel = status !== 'active' ? (statusText[status] || status)
      : startDate > localDateText(new Date()) ? 'xếp hàng'
      : endDate < localDateText(new Date()) ? 'Hết hạn' : (statusText[status] || status);
    return `<div class="list-item"><div><strong>${esc(cleanLegacyText(s.plan_name) || 'Không rõ gói')}</strong><br><small class="text-muted">${esc(startDate)} → ${esc(endDate)} · ${esc(statusLabel)}</small><br><span class="promo-chip${promotionName ? '' : (missed.length ? ' missed' : '')}">${promotionName ? `${ICONS.tag} Ngày khuyến mại: ${esc(promotionName)}${nonnegativeInt(s.bonus_days_applied) ? ` · +${nonnegativeInt(s.bonus_days_applied)} ngày tập` : ''}` : (missed.length ? `${ICONS.alert} Ngày có khuyến mại nhưng chưa áp dụng: ${esc(missed.join(', '))}` : 'Ngày thường · không có khuyến mại')}</span></div>${status === 'active' ? `<div class="actions"><button class="secondary small-btn" type="button" onclick="closeModal(); renewSubscription(${legacyId(s.id)})">Gia hạn</button><button class="secondary small-btn" type="button" onclick="closeModal(); changeSubscription(${legacyId(s.id)})">Đổi gói</button></div>` : ''}</div>`;
  }).join('') || '<p class="empty-state">Chưa đăng ký gói.</p>';
  const invoiceList = asObjectList(detail.invoices).map((invoice) => {
    const cancelled = cleanLegacyText(invoice.status).toLowerCase() === 'cancelled';
    const debt = invoiceDebt(invoice);
    const paid = Math.max(finiteNumber(invoice.paid_vnd), 0);
    const lastPaid = legacyDateTimeText(invoice.last_paid_at).slice(0, 10);
    const paidNote = cancelled ? ' · hóa đơn đã hủy'
      : debt <= 0 && lastPaid && lastPaid <= localDateText(new Date()) ? ` · Đã thanh toán ngày ${esc(lastPaid)}`
      : paid > 0 && lastPaid && lastPaid <= localDateText(new Date()) ? ` · Trả gần nhất ${esc(lastPaid)}` : '';
    return `<div class="list-item"><div><strong>${esc(cleanLegacyText(invoice.code))}</strong><br><small class="text-muted">Tổng ${money(invoice.total_vnd)} · Đã trả ${money(paid)}${paidNote}</small></div><div class="actions"><span class="${debt > 0 ? 'text-danger' : 'text-muted'}">${money(debt)}</span>${debt > 0 ? `<button class="primary small-btn" type="button" onclick="closeModal(); newPayment(${legacyId(invoice.id)})">Thu tiền</button>` : ''}</div></div>`;
  }).join('') || '<p class="empty-state">Chưa có hóa đơn.</p>';
  const faceList = asObjectList(detail.face_events).slice(0, 5).map((event) => { const result = faceResult(event); return `<div class="list-item"><span>${esc(legacyDateTimeText(event.occurred_at))}</span><span class="badge ${result === 'rejected' ? 'expired' : 'active'}">${result === 'rejected' ? 'Bị từ chối' : 'Đã nhận'}</span></div>`; }).join('') || '<p class="empty-state">Chưa có lượt quét mặt.</p>';
  const attendance = (detail.attendance && typeof detail.attendance === 'object' && !Array.isArray(detail.attendance)) ? detail.attendance : { total_days: 0, total_visits: 0, days_this_month: 0, visits_this_month: 0, current_streak_days: 0, dates: [] };
  const attendanceList = asObjectList(attendance.dates).slice(0, 14).map((item) => { const firstIn = legacyDateTimeText(item.first_in); const lastOut = legacyDateTimeText(item.last_out); const hasOpen = legacyBool(item.has_open); return `<div class="list-item"><span><strong>${esc(legacyDateText(item.day))}</strong></span><span>${nonnegativeInt(item.visits)} lượt${firstIn ? ` · vào ${esc(firstIn.slice(11, 16))}` : ''}${hasOpen ? ' · đang trong phòng' : lastOut ? ` · ra ${esc(lastOut.slice(11, 16))}` : ' · đang trong phòng'}</span></div>`; }).join('') || '<p class="empty-state">Chưa có ngày đi tập.</p>';
  const measurements = asObjectList(detail.measurements);
  const salesList = asObjectList(detail.sales).map((item) => `<div class="list-item"><span>${esc(cleanLegacyText(item.product_name) || 'Sản phẩm')} × ${nonnegativeInt(item.quantity) || 1}</span><strong>${money(item.total_vnd)}</strong></div>`).join('') || '<p class="empty-state">Chưa mua hàng.</p>';
  const measurementList = measurements.slice(0, 6).map((item, index) => {
    const prev = measurements[index + 1];
    const weight = finiteNumber(item.weight_kg);
    const prevWeight = prev ? finiteNumber(prev.weight_kg) : 0;
    const diff = prev && weight > 0 && prevWeight > 0 ? ` (${weight - prevWeight >= 0 ? '+' : ''}${(weight - prevWeight).toFixed(1)}kg)` : '';
    return `<div class="list-item"><span><strong>${esc(legacyDateText(item.measured_on))}</strong></span><span>${finiteNumber(item.weight_kg) > 0 ? `${finiteNumber(item.weight_kg)}kg${diff}` : ''}${finiteNumber(item.height_cm) > 0 ? ` · ${finiteNumber(item.height_cm)}cm` : ''}${finiteNumber(item.bmi) > 0 ? ` · BMI ${finiteNumber(item.bmi)}` : ''}${finiteNumber(item.body_fat_percent) > 0 ? ` · mỡ ${finiteNumber(item.body_fat_percent)}%` : ''}</span></div>`;
  }).join('') || '<p class="empty-state">Chưa có chỉ số cơ thể.</p>';
  openModal('Hồ sơ hội viên', `
    <div class="member-detail full">
      <div class="member-detail-head">
        ${avatarHtml(m.full_name, m.avatar_path, 'member-avatar large')}
        <div>
          <strong>${esc(m.full_name)}</strong> ${badge(m.status)}
          <p>${esc(m.code)} · ${esc(m.phone)} · ${esc(m.face_status)}${m.email ? ` · ${esc(m.email)}` : ''}</p>
        </div>
      </div>
      <div class="profile-stats">
        <div class="profile-stat"><span>Gói hiện tại</span><strong>${sub ? esc(cleanLegacyText(sub.plan_name) || 'Không rõ gói') : 'Chưa có'}</strong></div>
        <div class="profile-stat"><span>Còn lại</span><strong>${sub ? esc(memberRemaining(m)) : '—'}</strong></div>
        <div class="profile-stat"><span>Hết hạn</span><strong>${sub ? esc(legacyDateText(sub.end_date)) : '—'}</strong></div>
        <div class="profile-stat debt"><span>Công nợ</span><strong>${isTrainer ? '—' : money(m.debt_vnd || 0)}</strong></div>
      </div>
      <div class="actions">
        <button class="primary small-btn" type="button" onclick="closeModal(); newSubscription(${legacyId(m.id)})">Đăng ký / gia hạn gói</button>
        ${isTrainer ? '' : `<button class="secondary small-btn" type="button" onclick="closeModal(); ${debtInvoice ? `newPayment(${legacyId(debtInvoice.id)})` : `toast('Hội viên không còn công nợ')`}">Thu tiền</button>`}
        <button class="secondary small-btn" type="button" onclick="closeModal(); ${detail.open_checkin ? `checkout(${legacyId(detail.open_checkin.id)})` : `quickCheckinMember(${legacyId(m.id)})`}">${detail.open_checkin ? 'Check-out' : 'Check-in'}</button>
        <button class="secondary small-btn" type="button" onclick="showFaceEnroll(detailMember)">Đăng ký mặt</button>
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
  loadAll().catch((error) => { toast(error.message, true); if (error.message === 'Chưa đăng nhập') logout(); });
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
  // Camera quầy cũng tắt, không để đèn camera sáng ở màn đăng nhập.
  cameraGen++;
  cameraStream?.getTracks().forEach((track) => track.stop());
  cameraStream = null;
  $('#cameraBox')?.classList.add('hidden');
  Object.assign(state, {
    members: [], plans: [], promotions: [], subscriptions: [], invoices: [],
    payments: [], checkins: [], faceEvents: [], trainers: [], ptSessions: [],
    classes: [], products: [], sales: [], report: null, users: [],
    auditLogs: [], notifications: [], deviceInfo: null, dahahiSettings: null,
    vietqrSettings: null, dbHealth: null, memberSearchResults: null,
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
  ['#globalSearch', '#memberSearch', '#checkinSearch', '#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].forEach((sel) => {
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
  $('#globalSearchResults')?.classList.add('hidden');
  $('#scanToast')?.classList.add('hidden');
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
    const result = await api('/api/login', { method: 'POST', body: JSON.stringify(data) });
    state.token = result.token; state.user = normalizeStoredUser(result.user) || result.user;
    storeText('qlgym_token', state.token); storeText('qlgym_user', JSON.stringify(state.user));
    enterApp();
  } catch (error) { toast(error.message, true); }
  finally { loginSaving = false; if (submitButton) submitButton.disabled = false; }
});
document.querySelectorAll('.nav').forEach((btn) => btn.addEventListener('click', () => showPage(btn.dataset.page)));
$('#refreshBtn').addEventListener('click', () => runActionOnce('refresh', async () => { try { await loadAll(); if (state.token) toast('Đã cập nhật dữ liệu mới nhất'); } catch (e) { if (state.token) toast(e.message, true); } }));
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
  globalSearchResults = asObjectList(globalSearchResults);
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
  $('#globalSearchResults').classList.add('hidden');
  $('#globalSearch').value = '';
  globalSearchQuery = '';
  globalSearchResultsQuery = '';
  globalSearchSeq++;
  openMemberDetail(memberId);
}
$('#globalSearch').addEventListener('input', (event) => {
  const query = event.target.value.trim();
  globalSearchQuery = query;
  const mySearchSeq = ++globalSearchSeq;
  globalSearchResultsQuery = '';
  clearTimeout(globalSearchTimer);
  if (!query) { globalSearchResults = []; renderGlobalSearchResults(); return; }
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
  if (event.key === 'Enter' && globalSearchResults.length && globalSearchResultsQuery === globalSearchQuery) selectGlobalSearchMember(globalSearchResults[0].id);
});
document.addEventListener('click', (event) => {
  if (!event.target.closest('.global-search')) $('#globalSearchResults').classList.add('hidden');
});
['#vietqrBank', '#vietqrAccount', '#vietqrName', '#vietqrSepay'].forEach((sel) => $(sel)?.addEventListener('input', (event) => { event.target.dataset.dirty = '1'; }));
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
  data.enabled = form.elements.enabled.checked;
  data.poll_minutes = nonnegativeInt(data.poll_minutes) || 10;
  data.expected_version = form.dataset.version || '';
  try {
    const saved = await api('/api/settings/dahahi', { method: 'PUT', body: JSON.stringify(data) });
    if (state.token !== token) return;
    state.dahahiSettings = saved;
    delete form.dataset.dirty;
    renderKiosk();
    toast('Đã lưu kết nối DAHAHI');
  } catch (error) { if (state.token === token) toast(error.message, true); }
  finally { dahahiSaving = false; }
}
$('#dahahiForm').addEventListener('submit', saveDahahi);
$('#simulateScanBtn').addEventListener('click', () => runActionOnce('simulate-scan', async () => {
  const member = state.members.find((m) => Number(m.id) === Number($('#simulateMember').value));
  if (!member) { toast('Chưa có hội viên để quét thử'); return; }
  try {
    await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: member.face_code || member.code }) });
    await pollFaceEvents().catch(() => toast('Đã ghi lượt quét nhưng tải thông báo lỗi — bấm Làm mới', true));
  } catch (error) { if (state.token) toast(error.message, true); }
}));
$('#simulateCheckoutBtn')?.addEventListener('click', () => runActionOnce('simulate-checkout', async () => {
  const member = state.members.find((m) => Number(m.id) === Number($('#simulateMember').value));
  if (!member) { toast('Chưa có hội viên để quét thử'); return; }
  const open = (state.checkins || []).find((c) => c.member_id === member.id && isInsideNow(c));
  if (!open) {
    try {
      await api('/api/checkins', { method: 'POST', body: JSON.stringify({ member_id: member.id, source: 'face' }) });
    } catch (error) {
      toast(error.message, true);
      return;
    }
  }
  try {
    await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: member.face_code || member.code, direction: 'checkout' }) });
    await pollFaceEvents().catch(() => toast('Đã ghi lượt quét nhưng tải thông báo lỗi — bấm Làm mới', true));
  } catch (error) { if (state.token) toast(error.message, true); }
}));
$('#simulateUnknownBtn').addEventListener('click', () => runActionOnce('simulate-unknown', async () => {
  const code = `FACE-${Date.now().toString(36)}-${Math.floor(100000 + Math.random() * 900000)}`;
  try {
    await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: code }) });
    await pollFaceEvents().catch(() => toast('Đã ghi lượt quét nhưng tải thông báo lỗi — bấm Làm mới', true));
  } catch (error) { if (state.token) toast(error.message, true); }
}));
let cameraStream = null;
let cameraGen = 0;
$('#openCameraBtn').addEventListener('click', async () => {
  if (cameraStream) { $('#cameraBox').classList.remove('hidden'); return; }
  const myCameraGen = ++cameraGen;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: true });
    if (myCameraGen !== cameraGen) { stream.getTracks().forEach((track) => track.stop()); return; }
    cameraStream = stream;
    $('#cameraVideo').srcObject = cameraStream;
    $('#cameraBox').classList.remove('hidden');
  } catch {
    if (myCameraGen === cameraGen) toast('Không mở được camera. Kiểm tra quyền camera của trình duyệt.');
  }
});
$('#closeCameraBtn').addEventListener('click', () => {
  cameraGen++;
  cameraStream?.getTracks().forEach((track) => track.stop());
  cameraStream = null;
  $('#cameraBox').classList.add('hidden');
});
$('#captureScanBtn').addEventListener('click', () => runActionOnce('capture-scan', async () => {
  const video = $('#cameraVideo');
  if (!video.videoWidth) { toast('Camera chưa sẵn sàng'); return; }
  const canvas = document.createElement('canvas');
  canvas.width = 320; canvas.height = 240;
  canvas.getContext('2d').drawImage(video, 0, 0, 320, 240);
  const image = canvas.toDataURL('image/jpeg', 0.8);
  const member = state.members.find((m) => Number(m.id) === Number($('#simulateMember').value));
  const code = member ? (member.face_code || member.code) : `FACE-${Date.now().toString(36)}-${Math.floor(100000 + Math.random() * 900000)}`;
  try {
    await api('/api/face-events', { method: 'POST', body: JSON.stringify({ external_member_id: code, attenImage: image }) });
    await pollFaceEvents().catch(() => toast('Đã ghi lượt quét nhưng tải thông báo lỗi — bấm Làm mới', true));
  } catch (error) { if (state.token) toast(error.message, true); }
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
  if (kind === 'today') { form.elements.from.value = iso(now); form.elements.to.value = iso(now); }
  if (kind === 'month') { form.elements.from.value = iso(new Date(now.getFullYear(), now.getMonth(), 1)); form.elements.to.value = iso(now); }
  if (kind === 'year') { form.elements.from.value = iso(new Date(now.getFullYear(), 0, 1)); form.elements.to.value = iso(now); }
  form.requestSubmit();
}
$('#reportForm').addEventListener('submit', async (event) => {
  event.preventDefault();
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
if (state.token && state.user) enterApp();
else if (state.token || state.user) { state.token = ''; state.user = null; removeStored('qlgym_token'); removeStored('qlgym_user'); }
