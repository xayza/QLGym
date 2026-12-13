// Vòng 226 — tìm khách vé ngày JS: đảo thứ tự từ / mã HV / tên+SĐT.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grabFn(name) {
  let start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('missing fn ' + name);
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('unclosed ' + name);
}
let failures = 0;
function check(name, cond, detail) {
  console.log((cond ? 'OK: ' : 'FAIL: ') + name + (cond ? '' : ' — ' + detail));
  if (!cond) failures++;
}
const els = { '#dayTicketPrice': { value: '', dataset: {} }, '#dayTicketSearch': { value: '' } };
globalThis.__s = {
  state: {
    dayTickets: {
      price_vnd: 50000,
      today_tickets: [{ id: 1, member_id: 3, member_name: 'Phạm Khách Vé', member_phone: '0933334444', member_code: 'HV0003', member_kind: 'lead', price_vnd: 50000, is_paid: 1, inside: 0 }],
      leads: [{ member_id: 3, full_name: 'Phạm Khách Vé', phone: '0933334444', code: 'HV0003', member_kind: 'lead', lead_status: '', ticket_count: 1, last_ticket_date: '2026-12-13', total_spent_vnd: 50000, has_ticket_today: 1 }],
    },
    checkins: [],
  },
  els, lastRows: [],
};
eval([
  grabFn('cleanLegacyText'), grabFn('cleanLegacyKey'), grabFn('faceCodeText'),
  grabFn('faceCodeKey'), grabFn('dayTicketSearchText'), grabFn('renderDayTickets'),
].join('\n') + `
const state = globalThis.__s.state;
const $ = (s) => globalThis.__s.els[s] || null;
const document = { activeElement: null };
const table = (el, cols, rows) => { globalThis.__s.lastRows = rows; };
const nonnegativeInt = (v) => Math.max(0, parseInt(v) || 0);
const legacyId = (v) => nonnegativeInt(v);
const legacyBool = (v) => !!v && v !== '0';
const asObjectList = (v) => (Array.isArray(v) ? v : []);
const isInsideNow = () => false;
const money = (v) => String(v);
const esc = (v) => String(v ?? '');
const memberCellButton = (n) => String(n || '');
const legacyDateText = (v) => String(v || '');
globalThis.__s.render = renderDayTickets;`);
function leadRows(query) {
  els['#dayTicketSearch'].value = query;
  globalThis.__s.render();
  return globalThis.__s.lastRows.length;
}
check('tên đúng thứ tự', leadRows('pham khach') === 1, leadRows('pham khach'));
check('tên đảo thứ tự', leadRows('khach pham') === 1, leadRows('khach pham'));
check('mã HV đầy đủ', leadRows('HV0003') === 1, leadRows('HV0003'));
check('mã HV bỏ số 0', leadRows('hv3') === 1, leadRows('hv3'));
check('tên + SĐT', leadRows('pham 0933') === 1, leadRows('pham 0933'));
check('SĐT +84', leadRows('+84933334444') === 1, leadRows('+84933334444'));
check('không khớp người khác', leadRows('nguyen van') === 0, leadRows('nguyen van'));
check('mã người khác', leadRows('HV0004') === 0, leadRows('HV0004'));
if (failures) { console.log(failures + ' FAIL'); process.exit(1); }
console.log('ALL OK');
