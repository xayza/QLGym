// Vòng 228 — đồng thời JS: loadAll scanOnly tải lại vé ngày (trạng thái
// trong phòng không cũ), lưu giá vé/trạng thái chăm sóc gửi version.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grab(re) { const m = src.match(re); if (!m) throw new Error('missing ' + re); return m[0]; }
function grabFn(name) {
  let start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('missing fn ' + name);
  if (src.slice(start - 6, start) === 'async ') start -= 6;
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('unclosed ' + name);
}
const helpers = [
  grabFn('cleanLegacyText'), grabFn('cleanLegacyKey'), grabFn('faceCodeText'),
  grabFn('faceCodeKey'),
  grab(/const legacyNumber = [^\n]+/), grab(/const nonnegativeInt = [^\n]+/),
  grab(/function legacyId\(value\) \{[^\n]+\}/), grabFn('canonicalRole'),
  grabFn('legacyBool'), grab(/const asObjectList = [^\n]+/),
  grabFn('moneyDigits'), grabFn('esc'),
].join('\n');
let failures = 0;
function check(name, cond, detail) {
  console.log((cond ? 'OK: ' : 'FAIL: ') + name + (cond ? '' : ' — ' + detail));
  if (!cond) failures++;
}

(async () => {
  // A: scanOnly (poll mặt/check-out vé ngày) phải tải lại vé ngày
  {
    global.document = { querySelector: () => null };
    globalThis.__a = {
      state: { token: 't1', user: { role: 'admin' }, members: [], checkins: [],
        faceEvents: [], notifications: [], lastFaceEventId: 0,
        dayTickets: { price_vnd: 50000, version: 3,
          today_tickets: [{ id: 1, member_id: 3, inside: 1 }], leads: [] } },
      calls: [],
    };
    const pieces = [helpers, 'let loadAllSeq = 0; let bellSeq = 0;',
      grabFn('loadAll')].join('\n');
    eval(pieces + `
      const state = globalThis.__a.state; const $ = () => null;
      const renderAll = () => {}; const loadReport = async () => true;
      const api = async (p) => {
        globalThis.__a.calls.push(p);
        if (p === '/api/day-tickets') return { price_vnd: 50000, version: 3,
          today_tickets: [{ id: 1, member_id: 3, inside: 0 }], leads: [] };
        return [];
      };
      globalThis.__a.run = loadAll(true);
    `);
    await globalThis.__a.run;
    check('A1 scanOnly tải lại vé ngày',
      globalThis.__a.calls.includes('/api/day-tickets'),
      JSON.stringify(globalThis.__a.calls));
    check('A2 trạng thái trong phòng vé ngày hết cũ sau check-out',
      globalThis.__a.state.dayTickets.today_tickets[0].inside === 0,
      JSON.stringify(globalThis.__a.state.dayTickets));
  }

  // B: lưu giá vé gửi expected_version của bản đang hiện
  {
    globalThis.__b = {
      state: { token: 't1',
        dayTickets: { price_vnd: 50000, version: 3, today_tickets: [], leads: [] } },
      calls: [], input: { value: '60.000', dataset: { dirty: '1' } },
    };
    const pieces = [helpers, 'const inFlightActions = new Set();',
      grabFn('runActionOnce'), grabFn('saveDayTicketPrice')].join('\n');
    eval(pieces + `
      const state = globalThis.__b.state;
      const $ = () => globalThis.__b.input;
      const toast = () => {};
      const reloadAfterAction = async () => {};
      const api = async (p, opts) => {
        globalThis.__b.calls.push({ p, body: JSON.parse(opts.body) });
        return { price_vnd: 60000, version: 4 };
      };
      globalThis.__b.run = saveDayTicketPrice();
    `);
    await globalThis.__b.run;
    check('B1 lưu giá vé gửi expected_version',
      globalThis.__b.calls.length === 1
        && globalThis.__b.calls[0].body.expected_version === 3
        && globalThis.__b.calls[0].body.price_vnd === 60000,
      JSON.stringify(globalThis.__b.calls));
  }

  // C: đổi trạng thái chăm sóc hai lượt liên tiếp gửi version nối tiếp
  {
    globalThis.__c = {
      state: { token: 't1',
        dayTickets: { price_vnd: 50000, version: 1, today_tickets: [],
          leads: [{ member_id: 3, lead_status: '', version: 5 }] } },
      calls: [],
    };
    const pieces = [helpers, 'const leadStatusChains = new Map(); const leadStatusVersions = new Map();',
      grabFn('setLeadStatus')].join('\n');
    eval(pieces + `
      const state = globalThis.__c.state;
      const toast = () => {}; const renderDayTickets = () => {};
      const reloadAfterAction = async () => {};
      const api = async (p, opts) => {
        const body = JSON.parse(opts.body);
        globalThis.__c.calls.push(body);
        return { lead_status: body.lead_status,
          version: body.expected_version + 1 };
      };
      globalThis.__c.run = (async () => {
        const first = setLeadStatus(3, 'contacted');
        const second = setLeadStatus(3, 'not_interested');
        await Promise.all([first, second]);
      })();
    `);
    await globalThis.__c.run;
    check('C1 trạng thái chăm sóc gửi version nối tiếp 5 rồi 6',
      globalThis.__c.calls.length === 2
        && globalThis.__c.calls[0].expected_version === 5
        && globalThis.__c.calls[1].expected_version === 6,
      JSON.stringify(globalThis.__c.calls));
  }

  // D: bán vé gửi giá đã báo trên form để server chặn giá đã đổi
  {
    globalThis.__d = {
      state: { token: 't1',
        dayTickets: { price_vnd: 50000, version: 3, today_tickets: [], leads: [] } },
      submit: null, calls: [],
    };
    const pieces = [helpers, grabFn('sellDayTicket')].join('\n');
    eval(pieces + `
      const state = globalThis.__d.state; const toast = () => {};
      const showPage = () => {}; const money = (v) => String(v);
      const openModal = (t, h, fn) => { globalThis.__d.submit = fn; };
      const scheduleAfterModal = () => {};
      const api = async (p, opts) => {
        globalThis.__d.calls.push(JSON.parse(opts.body));
        return { id: 1, invoice_id: 2, is_paid: true };
      };
      sellDayTicket();
      globalThis.__d.run = globalThis.__d.submit(
        { full_name: 'A', phone: '0901', method: 'cash', paid: true });
    `);
    await globalThis.__d.run;
    check('D1 bán vé gửi expected_price_vnd theo giá trên form',
      globalThis.__d.calls.length === 1
        && globalThis.__d.calls[0].expected_price_vnd === 50000,
      JSON.stringify(globalThis.__d.calls));
  }

  console.log(failures ? `FAIL ${failures} check` : 'OK audit228 concurrency');
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
