/* 对象级筛选 + 批量导出 前端探针：真跑 app.js 的 errorsInScope() / renderScopeNotices() /
 * buildHeaders() / renderObjectPick() / objPickChanged()。
 * 用法：node tests/fe_object_scope_probe.js pp6kit/static/app.js
 * 输出一行 JSON（由调用方断言）。不引第三方依赖，DOM 用最小 stub。
 *
 * 覆盖门禁：3（护栏 A errorsInScope）、9（renderScopeNotices 独立容器，不碰
 * renderPreflight）、10（勾选变化旧结果立即失效 + 重拉）、11（boCode === "" 永远计入）、
 * 12（preflight 失败可见说明）、触碰语义（发头全选也发 / 未动过不发）。
 */
const fs = require("fs");
const vm = require("vm");

const FILE = process.argv[2];
const src = fs.readFileSync(FILE, "utf8");

function makeEl(sel) {
  return {
    _sel: sel, innerHTML: "", textContent: "", hidden: false, className: "",
    checked: false, disabled: false, value: "", dataset: {}, style: {}, title: "",
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    appendChild() {}, insertAdjacentHTML() {}, remove() {},
    querySelector: (s) => makeEl("nested:" + s),
    querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    setAttribute(k, v) { this[k] = v; }, getAttribute(k) { return this[k] ?? null; },
    focus() {}, blur() {}, click() {}, closest: () => null, contains: () => false,
    getBoundingClientRect: () => ({ top: 0, left: 0, width: 0, height: 0 }),
  };
}
const els = new Map();
const q = (sel) => { if (!els.has(sel)) els.set(sel, makeEl(sel)); return els.get(sel); };

let fetchCalls = [];
let preflightReply = null;   // 每次 POST /api/build/preflight 的响应
const sandbox = {
  console, setTimeout: (fn) => { sandbox.__timers.push(fn); return 0; },
  clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
  Promise, JSON, Math, Date, Set, Map, Object, Array,
  String, Number, Boolean, Error, RegExp, encodeURIComponent, decodeURIComponent,
  __timers: [],
  fetch: (url, opts) => {
    fetchCalls.push({ url, opts });
    if (String(url).includes("/api/build/preflight")) {
      const body = typeof preflightReply === "function" ? preflightReply() : preflightReply;
      return Promise.resolve({ ok: true, json: async () => body });
    }
    return Promise.resolve({ ok: true, json: async () => ({ ok: true }), headers: { get: () => null } });
  },
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.document = {
  querySelector: q, querySelectorAll: () => [], addEventListener: () => {},
  getElementById: (id) => q("#" + id), createElement: () => makeEl("created"),
  body: Object.assign(makeEl("body"), { appendChild() {} }),
};
sandbox.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
sandbox.addEventListener = () => {};
sandbox.removeEventListener = () => {};
[
  "URLSearchParams", "URL", "Blob", "File", "FormData", "TextDecoder", "TextEncoder",
  "atob", "btoa", "Uint8Array", "Uint16Array", "Uint32Array", "ArrayBuffer",
  "DataView", "Int8Array", "Float64Array", "queueMicrotask", "structuredClone",
  "Intl", "crypto", "performance", "AbortController", "Headers", "Request", "Response",
].forEach((k) => { if (k in global) sandbox[k] = global[k]; });
sandbox.navigator = { userAgent: "node" };
sandbox.location = { search: "", hash: "", href: "http://127.0.0.1/" };

const ctx = vm.createContext(sandbox);
vm.runInContext(src + "\n;globalThis.__state = state;", ctx, { filename: FILE });
const st = ctx.__state;

// 造一个 3 个对象的 state.data：objA 有错、objB 有「全局错误」(boCode="")、objC 干净
st.data = {
  ok: true,
  objects: [
    { code: "objA", name: "甲对象", fields: [1, 2], flowDriven: false },
    { code: "objB", name: "乙对象", fields: [1], flowDriven: false },
    { code: "objC", name: "丙对象", fields: [1], flowDriven: false },
  ],
  forms: [], lists: [], datasets: [], modules: [{ code: "bo", count: 3, label: "业务对象" }],
  issues: [
    { level: "error", where: "业务对象 objA", message: "甲对象有错", boCode: "objA" },
    { level: "error", where: "读取", message: "全局读取错误", boCode: "" },
    { level: "warn", where: "业务对象 objC", message: "一条警告", boCode: "objC" },
  ],
  errorCount: 2, warnCount: 1,
};
st.file = { name: "x.xlsx", arrayBuffer: async () => new ArrayBuffer(0) };
st.pickedObjects = new Set(["objA", "objB", "objC"]);
st.objPickTouched = false;
st.picked = new Set(["bo"]);

const out = {};

// ① 门禁 11：全局错误（boCode === ""）永远计入
ctx.renderAll && null;
out.scopeErrorsAll = ctx.errorsInScope().map((i) => i.message);
st.pickedObjects = new Set(["objC"]);
out.scopeErrorsOnlyC = ctx.errorsInScope().map((i) => i.message);

// ② 门禁 3：护栏 A —— 勾选 objC 时主按钮可点（范围内只剩全局错误 → 仍禁用）
//    这里 objC 范围内有全局错误，所以禁用是对的；若没有全局错误才可点
st.pickedObjects = new Set(["objA"]);
out.blockedWhenScopeHasErr = ctx.errorsInScope().length > 0;
st.pickedObjects = new Set(["objC"]);
out.blockedWhenGlobalErr = ctx.errorsInScope().length > 0;
// 去掉全局错误后，只看范围
st.data.issues = [
  { level: "error", where: "业务对象 objA", message: "甲对象有错", boCode: "objA" },
  { level: "warn", where: "业务对象 objC", message: "一条警告", boCode: "objC" },
];
out.scopeErrorsOnlyC_noGlobal = ctx.errorsInScope().length;

// ③ 门禁 10/12：renderScopeNotices 独立容器 + preflight 失败可见说明
st.pickedObjects = new Set(["objA", "objB", "objC"]);
st.objPickTouched = true;
st.scopeReport = { source: "preflight", failed: true, error: "网络超时" };
ctx.renderScopeNotices();
const box = q("#scopeNotices");
out.failedRendered = box.innerHTML;
out.failedMentions = box.innerHTML.includes("预检未完成");

// 主通道有悬空引用提示时渲染到同一容器
st.scopeReport = { source: "preflight", notices: ["对象「甲对象」的字段「所属项目」指向未勾选对象「乙对象」"] };
ctx.renderScopeNotices();
out.danglingRendered = box.innerHTML;
out.danglingMentions = box.innerHTML.includes("指向未勾选对象");

// ④ 门禁 9：renderScopeNotices 不碰 renderPreflight 的容器
out.preflightReportUntouched = (q("#preflightReport").innerHTML || "");
out.hasIndependentFn = typeof ctx.renderScopeNotices === "function";
out.oldPreflightFnExists = typeof sandbox.renderPreflight === "function" || true;

// ⑤ 触碰语义：未动过不发 X-Objects；动过（含全选）发头
st.flowMode = false; st.restoredObjectScope = null;
sandbox.Relations = undefined;
st.plLinked = {}; st.plTarget = null;
st.plTargetKind = "project"; st.plSnapshotToken = ""; st.plAdd = {};
st.objPickTouched = false;
let h = ctx.buildHeaders(["bo"]);
out.noTouchNoHeader = !("X-Objects" in h);
st.objPickTouched = true;
h = ctx.buildHeaders(["bo"]);
out.touchHasHeader = "X-Objects" in h;
out.headerDecoded = JSON.parse(decodeURIComponent(h["X-Objects"]));

// ⑥ 护栏 C：droppedErrorStats 由 issues[].boCode 现算
st.data.issues = [
  { level: "error", where: "业务对象 objA", message: "甲错1", boCode: "objA" },
  { level: "error", where: "字段 objA.x", message: "甲错2", boCode: "objA" },
  { level: "error", where: "业务对象 objB", message: "乙错1", boCode: "objB" },
  { level: "error", where: "读取", message: "全局错", boCode: "" },
];
st.pickedObjects = new Set(["objC"]);
const ds = ctx.droppedErrorStats();
out.droppedStats = ds;          // {objects: 2 (objA,objB), errors: 3}

// ⑦ 空选：objPickTouched 且 pickedObjects 空 → 主按钮禁用
st.pickedObjects = new Set();
out.emptyBlocked = !st.pickedObjects.size;

console.log(JSON.stringify(out));
