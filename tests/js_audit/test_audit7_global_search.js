// Vòng 7: tìm kiếm toàn app gõ không ra ai thì phải báo rõ "Không tìm thấy",
// thay vì chỉ ẩn khung kết quả khiến nhân viên không biết là chưa có kết quả hay đang tải.
const fs = require('fs');
const src = fs.readFileSync(require('path').resolve(__dirname, '../../app/static/app.js'), 'utf8');
function grabFn(name) {
  const start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('không tìm thấy hàm ' + name);
  let depth = 0, i = src.indexOf('{', start);
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('không đóng được hàm ' + name);
}
const box = { innerHTML: '', hidden: true, classList: { add: (c) => { if (c === 'hidden') box.hidden = true; }, remove: (c) => { if (c === 'hidden') box.hidden = false; } } };
global.$ = () => box;
global.memberCell = (name) => name;
global.esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;');
let globalSearchResults = [];
let globalSearchQuery = 'nguyen van khong ton tai';
eval(src.match(/const asObjectList = [^\n]+/)[0] + '\n' + grabFn('renderGlobalSearchResults'));
renderGlobalSearchResults();
if (box.hidden) throw new Error('gõ không ra ai mà khung kết quả vẫn ẩn — nhân viên không biết là không có kết quả');
if (!box.innerHTML.includes('Không tìm thấy')) throw new Error('phải hiện dòng "Không tìm thấy hội viên nào", thực tế: ' + box.innerHTML);
// Khi chưa gõ gì thì khung vẫn ẩn như cũ.
globalSearchResults = [];
globalSearchQuery = '';
renderGlobalSearchResults();
if (!box.hidden) throw new Error('chưa gõ gì mà khung kết quả lại hiện');
console.log('global search OK: không ra ai thì báo rõ, chưa gõ thì ẩn');
process.exit(0);
