// Lịch chọn ngày tiếng Việt (2026-12-14): ô hiện dd/mm/yyyy, hidden
// cùng tên gốc giữ yyyy-mm-dd gửi backend; chọn từ lịch, gõ tay,
// ngày sai (31/04, 29/02 năm không nhuận), chọn năm sinh xa, Esc /
// bấm ngoài đóng, Hôm nay/Xóa, ngày sinh không chọn tương lai.
const fs = require('fs');
const path = require('path');
const src = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/app.js'), 'utf8');
const html = fs.readFileSync(
  path.resolve(__dirname, '../../app/static/index.html'), 'utf8');

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

// DOM giả lập tối thiểu đủ cho enhance/open/render/choose của lịch.
class FakeEl {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.parentNode = null;
    this.dataset = {};
    this.style = {};
    this.attributes = {};
    this.listeners = {};
    this.value = '';
    this.name = '';
    this.type = '';
    this.disabled = false;
    this.selectionStart = 0;
    this.offsetHeight = 380;
    this.validationMessage = '';
    this.focused = false;
    this._classes = new Set();
    this._innerHTML = '';
    const self = this;
    this.classList = {
      add: (...names) => names.forEach((n) => self._classes.add(n)),
      remove: (...names) => names.forEach((n) => self._classes.delete(n)),
      toggle: (name, force) => {
        const on = force === undefined ? !self._classes.has(name) : Boolean(force);
        if (on) self._classes.add(name); else self._classes.delete(name);
        return on;
      },
      contains: (name) => self._classes.has(name),
    };
  }

  get className() { return [...this._classes].join(' '); }

  set className(value) {
    this._classes = new Set(String(value).split(/\s+/).filter(Boolean));
  }

  set innerHTML(value) {
    this._innerHTML = String(value);
    this.children = [];
    const buttonRe = /<button[^>]*>/g;
    let match;
    while ((match = buttonRe.exec(this._innerHTML)) !== null) {
      const tag = match[0];
      const button = new FakeEl('button');
      const cls = tag.match(/class="([^"]*)"/);
      if (cls) button.className = cls[1];
      const iso = tag.match(/data-date-iso="([^"]*)"/);
      if (iso) button.dataset.dateIso = iso[1];
      const action = tag.match(/data-date-action="([^"]*)"/);
      if (action) button.dataset.dateAction = action[1];
      const month = tag.match(/data-date-month="([^"]*)"/);
      if (month) button.dataset.dateMonth = month[1];
      button.disabled = /\sdisabled(\s|>)/.test(tag);
      this.appendChild(button);
    }
    const year = this._innerHTML.match(
      /<input class="date-picker-year"[^>]*value="(\d+)"/);
    if (year) {
      const input = new FakeEl('input');
      input.className = 'date-picker-year';
      input.value = year[1];
      this.appendChild(input);
    }
  }

  get innerHTML() { return this._innerHTML; }

  appendChild(child) {
    if (child.parentNode) {
      child.parentNode.children = child.parentNode.children
        .filter((item) => item !== child);
    }
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  insertBefore(node, ref) {
    const index = this.children.indexOf(ref);
    node.parentNode = this;
    if (index < 0) this.children.push(node);
    else this.children.splice(index, 0, node);
    return node;
  }

  setAttribute(name, value) { this.attributes[name] = String(value); }

  getAttribute(name) { return this.attributes[name] ?? null; }

  removeAttribute(name) {
    delete this.attributes[name];
    if (name === 'name') this.name = '';
  }

  addEventListener(type, fn) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
  }

  dispatch(type, event = {}) {
    (this.listeners[type] || []).forEach((fn) => fn({ target: this, ...event }));
  }

  dispatchEvent(event) { this.dispatch(event.type, event); return true; }

  descendants() {
    return this.children.flatMap((child) => [child, ...child.descendants()]);
  }

  querySelectorAll(selector) {
    const all = this.descendants();
    if (selector.includes('[data-date-picker]')) {
      return all.filter((el) => el.tagName === 'INPUT'
        && el.dataset.datePicker !== undefined && !el.dataset.dateEnhanced);
    }
    if (selector.includes('[data-date-enhanced]')) {
      return all.filter((el) => el.tagName === 'INPUT' && el.dataset.dateEnhanced);
    }
    if (selector === '[data-date-iso]') {
      return all.filter((el) => el.dataset.dateIso);
    }
    if (selector === '[data-date-month]') {
      return all.filter((el) => el.dataset.dateMonth);
    }
    if (selector === '[data-date-action]') {
      return all.filter((el) => el.dataset.dateAction);
    }
    return [];
  }

  querySelector(selector) {
    const all = this.descendants();
    if (selector === '.date-picker-year') {
      return all.find((el) => el.classList.contains('date-picker-year')) || null;
    }
    const iso = selector.match(/\[data-date-iso="([^"]*)"\]/);
    if (iso) return all.find((el) => el.dataset.dateIso === iso[1]) || null;
    const action = selector.match(/\[data-date-action="([^"]*)"\]/);
    if (action) return all.find((el) => el.dataset.dateAction === action[1]) || null;
    return null;
  }

  closest(selector) {
    let node = this;
    while (node) {
      if (selector.startsWith('.') && node.classList?.contains(selector.slice(1))) {
        return node;
      }
      node = node.parentNode;
    }
    return null;
  }

  contains(target) {
    let node = target;
    while (node) {
      if (node === this) return true;
      node = node.parentNode;
    }
    return false;
  }

  focus() { this.focused = true; }

  select() {}

  setCustomValidity(message) { this.validationMessage = message; }

  reportValidity() { return !this.validationMessage; }

  getBoundingClientRect() {
    return { left: 100, top: 100, bottom: 143, right: 320 };
  }
}

const documentHandlers = {};
global.document = {
  body: new FakeEl('body'),
  createElement: (tag) => new FakeEl(tag),
  addEventListener: (type, fn) => {
    (documentHandlers[type] = documentHandlers[type] || []).push(fn);
  },
};
global.window = {
  innerWidth: 1366,
  innerHeight: 768,
  addEventListener: () => {},
};
global.Event = class Event {
  constructor(type, options = {}) { this.type = type; this.bubbles = options.bubbles; }
};

function grab(name) {
  const match = src.match(new RegExp(`function ${name}\\([\\s\\S]*?\\n\\}`));
  if (!match) throw new Error(`missing ${name}`);
  return match[0];
}
const api = eval([
  'localDateText', 'makeIsoDate', 'isoDateParts', 'formatDateDisplay',
  'parseDateDisplay', 'maskDateDisplayText', 'datePickerTitle',
  'datePickerMonthGrid', 'dateValueError', 'dateFieldLimits',
  'syncDateFieldFromDisplay', 'setDateFieldValue', 'validateDateFields',
  'ensureDatePickerEl', 'positionDatePicker', 'closeDatePicker',
  'chooseDateValue', 'renderDatePicker', 'openDatePicker',
  'enhanceDatePickers',
].map(grab).join('\n')
  + '\nvar datePickerState = null; var datePickerEl = null;'
  + '\n({ parseDateDisplay, formatDateDisplay, maskDateDisplayText,'
  + ' datePickerTitle, datePickerMonthGrid, enhanceDatePickers,'
  + ' openDatePicker, closeDatePicker, setDateFieldValue,'
  + ' validateDateFields, getState: () => datePickerState,'
  + ' getEl: () => datePickerEl })');

function makeField(name, value, extra = {}) {
  const form = new FakeEl('form');
  const label = new FakeEl('label');
  const input = new FakeEl('input');
  input.name = name;
  input.type = 'text';
  input.value = value;
  input.dataset.datePicker = '';
  Object.assign(input.dataset, extra);
  if (extra.required) input.required = true;
  label.appendChild(input);
  form.appendChild(label);
  api.enhanceDatePickers(form);
  const wrap = input.parentNode;
  const hidden = wrap.children.find((el) => el.type === 'hidden');
  const toggle = wrap.children.find((el) => el.classList.contains('date-toggle'));
  return { form, input, hidden, toggle, wrap };
}
const todayIso = (() => {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
})();
const shiftIso = (iso, days) => {
  const [y, m, d] = iso.split('-').map(Number);
  const date = new Date(y, m - 1, d + days);
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
};

// Hàm thuần: parse/format/mask/tiêu đề/lưới tháng.
check('parse dd/mm/yyyy', api.parseDateDisplay('09/12/2026'), '2026-12-09');
check('parse d/m/yyyy', api.parseDateDisplay('9/12/2026'), '2026-12-09');
check('parse iso paste', api.parseDateDisplay('2026-12-09'), '2026-12-09');
check('parse 8 digits', api.parseDateDisplay('09122026'), '2026-12-09');
check('parse leap ok', api.parseDateDisplay('29/02/2024'), '2024-02-29');
check('parse leap bad', api.parseDateDisplay('29/02/2026'), '');
check('parse 31/04 bad', api.parseDateDisplay('31/04/2026'), '');
check('parse garbage', api.parseDateDisplay('hôm nay'), '');
check('format display', api.formatDateDisplay('2026-12-09'), '09/12/2026');
check('mask digits', api.maskDateDisplayText('09122026'), '09/12/2026');
check('mask partial', api.maskDateDisplayText('0912'), '09/12');
check('title', api.datePickerTitle(2026, 12), 'Tháng 12 năm 2026');
const decGrid = api.datePickerMonthGrid(2026, 12);
check('grid 42 cells', decGrid.length, 42);
check('grid monday first', decGrid[0].iso, '2026-11-30');
check('grid dec 1', decGrid[1].iso, '2026-12-01');
check('grid leap day', api.datePickerMonthGrid(2024, 2)
  .some((cell) => cell.iso === '2024-02-29'), true);

// Không còn lịch native trong app/báo cáo; đủ 9 ô data-date-picker.
check('no native date app.js', src.includes('type="date"'), false);
check('no native date index', html.includes('type="date"'), false);
check('picker fields app.js', (src.match(/data-date-picker/g) || []).length >= 7, true);
check('picker fields index', (html.match(/data-date-picker/g) || []).length, 2);

// Enhance: hiện dd/mm/yyyy, hidden giữ tên gốc + yyyy-mm-dd.
const birth = makeField('birth_date', '1990-05-15', { dateMax: 'today' });
check('birth display', birth.input.value, '15/05/1990');
check('birth hidden name', birth.hidden.name, 'birth_date');
check('birth hidden iso', birth.hidden.value, '1990-05-15');
check('birth display unnamed', birth.input.name, '');

// Mở lịch tháng 12/2026: tiêu đề + thứ tiếng Việt, chọn ngày.
const start = makeField('start_date', '2026-12-14');
let changeCount = 0;
start.input.addEventListener('change', () => { changeCount += 1; });
api.openDatePicker(start.input);
check('picker open', Boolean(api.getState()), true);
check('picker title html', api.getEl().innerHTML.includes('Tháng 12 năm 2026'), true);
check('picker weekdays vi', api.getEl().innerHTML.includes('>Hai<')
  && api.getEl().innerHTML.includes('>CN<'), true);
check('picker no english', /December|Monday/.test(api.getEl().innerHTML), false);
const day20 = api.getEl().querySelector('[data-date-iso="2026-12-20"]');
day20.dispatch('click');
check('choose day hidden', start.hidden.value, '2026-12-20');
check('choose day display', start.input.value, '20/12/2026');
check('choose closes', api.getState(), null);
check('choose fires change', changeCount >= 1, true);

// Chuyển tháng qua năm mới.
api.openDatePicker(start.input);
api.getEl().querySelector('[data-date-action="next"]').dispatch('click');
check('next month title', api.getEl().innerHTML.includes('Tháng 1 năm 2027'), true);
api.getEl().querySelector('[data-date-action="prev"]').dispatch('click');
check('prev month title', api.getEl().innerHTML.includes('Tháng 12 năm 2026'), true);

// Esc đóng lịch; bấm ngoài đóng lịch; nút lịch đóng/mở.
let escPrevented = false;
documentHandlers.keydown.forEach((fn) => fn({
  key: 'Escape',
  preventDefault: () => { escPrevented = true; },
  stopPropagation: () => {},
}));
check('esc closes', api.getState(), null);
check('esc prevented', escPrevented, true);
api.openDatePicker(start.input);
documentHandlers.mousedown.forEach((fn) => fn({ target: new FakeEl('div') }));
check('outside closes', api.getState(), null);
start.toggle.dispatch('click', { preventDefault: () => {} });
check('toggle opens', Boolean(api.getState()), true);
start.toggle.dispatch('click', { preventDefault: () => {} });
check('toggle closes', api.getState(), null);

// Hôm nay / Xóa.
api.openDatePicker(start.input);
api.getEl().querySelector('[data-date-action="today"]').dispatch('click');
check('today hidden', start.hidden.value, todayIso);
check('today display', start.input.value, api.formatDateDisplay(todayIso));
api.openDatePicker(start.input);
api.getEl().querySelector('[data-date-action="clear"]').dispatch('click');
check('clear hidden', start.hidden.value, '');
check('clear display', start.input.value, '');

// Gõ tay: hợp lệ, 8 số liền tự chèn /, ngày sai bị chặn.
start.input.value = '29/02/2024';
start.input.selectionStart = start.input.value.length;
start.input.dispatch('input');
check('type leap hidden', start.hidden.value, '2024-02-29');
start.input.value = '09122026';
start.input.selectionStart = 8;
start.input.dispatch('input');
check('type digits masked', start.input.value, '09/12/2026');
check('type digits hidden', start.hidden.value, '2026-12-09');
start.input.value = '31/04/2026';
start.input.selectionStart = start.input.value.length;
start.input.dispatch('input');
check('type invalid hidden cleared', start.hidden.value, '');
check('type invalid message', start.input.validationMessage.includes('dd/mm/yyyy'), true);
check('validate blocks invalid', api.validateDateFields(start.form), false);
start.input.value = '9/12/2026';
start.input.dispatch('input');
start.input.dispatch('blur');
check('blur normalizes', start.input.value, '09/12/2026');

// Ngày sinh: tương lai bị chặn cả gõ tay lẫn trên lịch.
const tomorrow = shiftIso(todayIso, 1);
birth.input.value = api.formatDateDisplay(tomorrow);
birth.input.dispatch('input');
check('birth future message', birth.input.validationMessage.includes('không được sau'), true);
api.setDateFieldValue(birth.input, todayIso);
api.openDatePicker(birth.input);
const tomorrowBtn = api.getEl().querySelector(`[data-date-iso="${tomorrow}"]`);
check('birth future day disabled', tomorrowBtn ? tomorrowBtn.disabled : 'missing', true);
api.closeDatePicker();

// Chọn năm sinh xa: tiêu đề -> gõ 1990 -> Tháng 5 -> ngày 15.
api.setDateFieldValue(birth.input, '2026-12-14');
api.openDatePicker(birth.input);
api.getEl().querySelector('[data-date-action="jump"]').dispatch('click');
const yearInput = api.getEl().querySelector('.date-picker-year');
check('jump year shows current', yearInput.value, '2026');
yearInput.value = '1990';
yearInput.dispatch('change');
const month5 = api.getEl().querySelectorAll('[data-date-month]')
  .find((el) => el.dataset.dateMonth === '5');
month5.dispatch('click');
check('jump month title', api.getEl().innerHTML.includes('Tháng 5 năm 1990'), true);
api.getEl().querySelector('[data-date-iso="1990-05-15"]').dispatch('click');
check('jump birth hidden', birth.hidden.value, '1990-05-15');
check('jump birth display', birth.input.value, '15/05/1990');

// Min/max cũ được giữ: ngoài khoảng disabled + gõ tay báo lỗi.
const promo = makeField('start_date', '2026-12-15',
  { dateMin: '2026-12-10', dateMax: '2026-12-20' });
api.openDatePicker(promo.input);
check('min day disabled',
  api.getEl().querySelector('[data-date-iso="2026-12-09"]').disabled, true);
check('max day disabled',
  api.getEl().querySelector('[data-date-iso="2026-12-21"]').disabled, true);
api.closeDatePicker();
promo.input.value = '09/12/2026';
promo.input.dispatch('input');
check('min typed message', promo.input.validationMessage.includes('phải từ'), true);

// Code cũ gán ISO qua hidden (báo cáo preset/render) đồng bộ ô hiện.
const report = makeField('from', '');
api.setDateFieldValue(report.hidden, '2026-01-31');
check('report preset display', report.input.value, '31/01/2026');
check('report preset hidden', report.hidden.value, '2026-01-31');
api.setDateFieldValue(report.hidden, 'rác');
check('report garbage cleared', report.hidden.value, '');

if (failed) { console.log(`${failed} check(s) failed`); process.exit(1); }
console.log('date picker vi harness OK');
