// Vòng 131: cài đặt DAHAHI chưa tải được (state null, form trắng)
// mà bấm Lưu thì không gửi form trắng xóa domain/app key/thiết bị
// đã cấu hình trên server.
const fs = require("fs");
const assert = require("assert");
const src = fs.readFileSync(
  require("path").resolve(__dirname, "../../app/static/app.js"), "utf8");
function grab(name) {
  let start = src.indexOf(`function ${name}(`);
  if (src.slice(start - 6, start) === "async ") start -= 6;
  assert.ok(start >= 0, `missing ${name}`);
  let depth = 0;
  for (let i = src.indexOf("{", start); i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}" && --depth === 0) {
      return src.slice(start, i + 1);
    }
  }
  throw new Error(`unclosed ${name}`);
}
function grabConst(name) {
  const match = src.match(new RegExp(`const ${name} = .*;`));
  assert.ok(match, `missing const ${name}`);
  return match[0];
}

const state = { token: "tok", dahahiSettings: null };
let dahahiSaving = false;
let apiCalls = 0;
const api = async () => { apiCalls++; return {}; };
const toasts = [];
const toast = (msg, err) => toasts.push([msg, err]);
const renderKiosk = () => {};
global.FormData = class {
  entries() {
    return Object.entries({
      domain: "", api_url: "", app_key: "", secret_key: "",
      device_code: "", poll_minutes: "",
    });
  }
};
const form = {
  dataset: {},
  elements: { enabled: { checked: false } },
};

eval([
  grab("cleanLegacyText"), grab("cleanLegacyKey"), grab("memberStatusValue"),
  grabConst("legacyNumber"), grabConst("nonnegativeInt"),
  grab("saveDahahi"),
].join("\n"));

saveDahahi({ preventDefault() {}, target: form }).then(() => {
  assert.strictEqual(apiCalls, 0,
    "chưa tải cài đặt vẫn gửi form trắng xóa cấu hình DAHAHI");
  assert.ok(toasts.length && toasts[0][1],
    "không báo lỗi khi chưa tải được cài đặt DAHAHI");
  console.log("audit131 dahahi settings ok");
}).catch((error) => {
  console.error(error);
  process.exit(1);
});
