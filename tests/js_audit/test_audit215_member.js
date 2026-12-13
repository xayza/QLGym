// Vòng 215 — avatar /FACES/ + credential, khóa hội viên tiếng Việt,
// mã mặt chữ số Ả Rập/dấu tổ hợp khớp server.
const fs = require('fs');
const src = fs.readFileSync('app/static/app.js', 'utf8');
eval(['cleanLegacyText', 'cleanLegacyKey', 'faceCodeText', 'faceCodeKey',
  'legacyBool', 'memberLockedBool', 'safeAvatarPath']
  .map((n) => {
    const m = src.match(new RegExp('function ' + n + '\\([\\s\\S]*?\\n\\}'));
    return m ? m[0] : '';
  }).join('\n'));

let failed = 0;
function check(name, got, want) {
  if (got !== want) {
    console.log('FAIL', name, JSON.stringify(got), 'want', JSON.stringify(want));
    failed += 1;
  }
}

check('avatar faces upper', safeAvatarPath('/FACES/x.jpg'), '/faces/x.jpg');
check('avatar query kept', safeAvatarPath('/faces/x.jpg?v=1'), '/faces/x.jpg?v=1');
check('avatar credential rejected', safeAvatarPath('https://user:pass@h/x.jpg'), '');
check('avatar backslash rejected', safeAvatarPath('https://h\\x.jpg'), '');
check('avatar https ok', safeAvatarPath('https://h/x.jpg'), 'https://h/x.jpg');
check('legacyBool combining true', legacyBool('true\u0301'), true);
check('legacyBool bat', legacyBool('bật'), true);
check('legacyBool dang bat', legacyBool('đang bật'), true);
check('legacyBool tat', legacyBool('tắt'), false);
check('locked khoa', typeof memberLockedBool === 'function' && memberLockedBool('khóa'), true);
check('locked tam khoa', typeof memberLockedBool === 'function' && memberLockedBool('tạm khóa'), true);
check('locked locked', typeof memberLockedBool === 'function' && memberLockedBool('locked'), true);
check('locked mo khoa', typeof memberLockedBool === 'function' && memberLockedBool('mở khóa'), false);
check('locked bat', typeof memberLockedBool === 'function' && memberLockedBool('bật'), true);
check('face key arabic', faceCodeKey('FACE١٢٣'), 'face123');
check('face key combining', faceCodeKey('COMB\u0301INE'), 'combine');
check('face key plain guard', faceCodeKey('FACE-123'), 'face-123');

if (failed) process.exit(1);
console.log('audit215 member OK');
