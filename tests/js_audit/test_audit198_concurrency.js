// Vòng 198: loadAll lượt cũ lỗi về sau không được ném lỗi toast đè
// lượt mới đã thành công; lượt mới nhất lỗi thì vẫn báo như cũ.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');

const failures = [];
function check(name, fn) {
  try { fn(); } catch (e) { failures.push(`${name}: ${e.message}`); }
}
function grab(re) {
  const m = src.match(re);
  if (!m) throw new Error('không tìm thấy: ' + re);
  return m[0];
}

(async () => {
  const state = {
    token: 'tok198',
    user: { role: 'staff' },
    members: [], checkins: [], faceEvents: [], notifications: [],
    deviceInfo: null, vietqrSettings: null, dahahiSettings: null,
    trainers: [], ptSessions: [], users: [], auditLogs: [],
    classes: [], products: [], sales: [],
    lastFaceEventId: 0,
  };
  function canonicalRole(role) { return String(role || '').toLowerCase(); }
  function $(sel) {
    if (sel === '#memberSearch' || sel === '#checkinSearch') return { value: '' };
    return null;
  }
  let rendered = 0;
  function renderAll() { rendered += 1; }
  async function loadReport() { return true; }

  let memberCalls = 0;
  let rejectFirst = null;
  async function api(path) {
    if (path === '/api/members') {
      memberCalls += 1;
      if (memberCalls === 1) {
        return new Promise((resolve, reject) => { rejectFirst = reject; });
      }
      if (memberCalls === 3) throw new Error('lỗi lượt mới nhất');
      return [];
    }
    if (path.includes('settings') || path === '/api/device-info') return {};
    return [];
  }

  eval(grab(/let loadAllSeq = 0;[\s\S]*?\n\}\n(?=\nlet dashboardSeq)/));

  const first = loadAll();
  let firstError = null;
  first.catch((e) => { firstError = e; });
  await loadAll();
  check('lượt mới thành công render', () => {
    if (!rendered) throw new Error('chưa render lượt mới');
  });
  rejectFirst(new Error('lỗi lượt cũ'));
  await first.catch(() => {});
  await new Promise((r) => setTimeout(r, 10));
  check('lỗi lượt cũ bị nuốt', () => {
    if (firstError) throw new Error('vẫn ném lỗi lượt cũ: ' + firstError.message);
  });

  let latestError = null;
  await loadAll().catch((e) => { latestError = e; });
  check('lỗi lượt mới nhất vẫn báo', () => {
    if (!latestError || latestError.message !== 'lỗi lượt mới nhất') {
      throw new Error('không báo lỗi lượt mới nhất');
    }
  });

  check('renderDashboard lượt cũ lỗi bị nuốt', () => {
    const body = grab(/async function renderDashboard\(\) \{[\s\S]*?\n\}/);
    if (!/catch[\s\S]*?myDashboardSeq !== dashboardSeq/.test(body)) {
      throw new Error('renderDashboard chưa xét seq khi lỗi');
    }
  });

  if (failures.length) {
    console.error('FAIL\n' + failures.join('\n'));
    process.exit(1);
  }
  console.log('OK audit198 concurrency');
})();
