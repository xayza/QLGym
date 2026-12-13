// Vòng 116: form DAHAHI với cài đặt đời cũ toàn giác/vô hình.
// Domain/api_url/app_key/device_code hiện canonical, poll/version là số,
// trạng thái và mốc đồng bộ sạch; lưu form gửi poll toàn giác thành số.
const fs = require("fs");
const assert = require("assert");
const src = fs.readFileSync("app/static/app.js", "utf8");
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

function field() {
  return { value: "", checked: false, textContent: "", innerHTML: "",
           dataset: {}, placeholder: "", classList: { toggle() {} },
           querySelectorAll: () => [] };
}
const form = field();
form.elements = {
  domain: field(), api_url: field(), app_key: field(),
  secret_key: field(), device_code: field(), poll_minutes: field(),
  enabled: field(),
};
const elements = {
  "#deviceInfo": field(), "#dahahiForm": form, "#dahahiStatus": field(),
  "#simulateMember": field(), "#unknownFaces": field(),
  "#unknownFaceCard": field(),
};
const $ = (selector) => elements[selector] || null;
const document = { getElementById: () => null };
const state = {
  token: "tok",
  deviceInfo: null,
  dahahiSettings: {
    enabled: "ｙｅｓ",
    domain: "ｈｔｔｐｓ://ｅｘａｍｐｌｅ.com",
    api_url: "https://example.com/api\u200b",
    app_key: "ａｐｐｋｅｙ",
    secret_set: "ｔｒｕｅ",
    device_code: "Ｄ１",
    poll_minutes: "１５",
    version: "３",
    last_status: "Đồng bộ\u200b xong",
    last_sync_at: "２０２６-１２-０９ １０:００:００",
  },
  faceEvents: [],
  members: [],
};
let dahahiSaving = false;
let savedPayload = null;
const api = async (path, options) => {
  savedPayload = JSON.parse(options.body);
  return state.dahahiSettings;
};
const toast = () => {};
const dedupeUnknownFaces = (items) => items || [];
const memberOptions = () => "";
global.FormData = class {
  entries() {
    return Object.entries({
      domain: "https://example.com", api_url: "", app_key: "app",
      secret_key: "", device_code: "D1", poll_minutes: "１５",
    });
  }
};

eval([
  grab("cleanLegacyText"), grab("cleanLegacyKey"), grab("memberStatusValue"), grab("legacyBool"), grab("esc"),
  grabConst("legacyNumber"), grabConst("nonnegativeInt"),
  grab("legacyId"), grab("legacyDateTimeText"),
  grab("renderKiosk"), grab("saveDahahi"),
].join("\n"));

renderKiosk();
assert.strictEqual(form.elements.domain.value, "https://example.com");
assert.strictEqual(form.elements.api_url.value, "https://example.com/api");
assert.strictEqual(form.elements.app_key.value, "appkey");
assert.strictEqual(form.elements.device_code.value, "D1");
assert.strictEqual(String(form.elements.poll_minutes.value), "15");
assert.strictEqual(String(form.dataset.version), "3");
assert.strictEqual(elements["#dahahiStatus"].textContent, "Đồng bộ xong");
state.dahahiSettings.last_status = "";
renderKiosk();
assert.strictEqual(
  elements["#dahahiStatus"].textContent,
  "Đồng bộ gần nhất: 2026-12-09 10:00:00");

form.elements.enabled.checked = true;
saveDahahi({ preventDefault() {}, target: form }).then(() => {
  assert.strictEqual(savedPayload.poll_minutes, 15);
  console.log("audit116 dahahi settings ok");
}).catch((error) => {
  console.error(error);
  process.exit(1);
});
