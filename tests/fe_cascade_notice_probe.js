/* 级联详情类型 / 降级提示前端行为探针：真跑 app.js 的 renderAiList() /
 * bindDetailFieldPicker() / renderScopeNotices() / renderBuildReport()。
 * 用法：node tests/fe_cascade_notice_probe.js pp6kit/static/app.js
 * 输出一行 JSON（由 tests/test_webui.py WEB98 / WEB99 断言）。不引第三方依赖。 */
const fs = require("fs");
const vm = require("vm");

const FILE = process.argv[2];
const src = fs.readFileSync(FILE, "utf8");

function makeEl(sel) {
  return {
    _sel: sel, innerHTML: "", textContent: "", hidden: false, className: "",
    checked: false, disabled: false, value: "", dataset: {}, style: {}, title: "",
    selectedOptions: [{ textContent: "名称" }],
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    appendChild() {}, insertAdjacentHTML() {}, remove() {},
    querySelector: (s) => makeEl("nested:" + s),
    querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    setAttribute(k, v) { this[k] = v; }, getAttribute(k) { return this[k] ?? null; },
    focus() {}, blur() {}, click() {}, closest: () => null, contains: () => false,
    scrollIntoView() {},
    getBoundingClientRect: () => ({ top: 0, left: 0, width: 0, height: 0 }),
  };
}
const els = new Map();
const q = (sel) => { if (!els.has(sel)) els.set(sel, makeEl(sel)); return els.get(sel); };

const sandbox = {
  console, setTimeout: (fn) => { sandbox.__timers.push(fn); return 0; },
  clearTimeout: () => {}, setInterval: () => 0, clearInterval: () => {},
  requestAnimationFrame: (fn) => { try { fn(); } catch (_) { /* stub DOM */ } return 0; },
  Promise, JSON, Math, Date, Set, Map, Object, Array,
  String, Number, Boolean, Error, RegExp, encodeURIComponent, decodeURIComponent,
  __timers: [],
  fetch: () => Promise.resolve({ ok: true, json: async () => ({ ok: true }), headers: { get: () => null } }),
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
vm.runInContext(
  src + "\n;globalThis.__state = state; globalThis.__toasts = []; toast = (m) => { globalThis.__toasts.push(m); };",
  ctx, { filename: FILE });
const st = ctx.__state;
const { renderAiList, bindDetailFieldPicker } = ctx;

function selectedValueOf(html, id) {
  const m = html.match(new RegExp('<select id="' + id + '"[^>]*>([\\s\\S]*?)</select>'));
  if (!m) return null;
  const opts = [...m[1].matchAll(/<option value="([^"]*)"([^>]*)>/g)];
  const sel = opts.find((o) => o[2].includes("selected"));
  return sel ? sel[1] : null;
}

const fields = [
  { code: "mingCheng", name: "名称" },
  { code: "zhuangTai", name: "状态" },
  { code: "processInstanceId", name: "流程实例" },
];
function freshList(detailType) {
  return {
    key: "purchase_list", name: "采购申请列表", boCode: "purchase",
    views: ["grid"],
    columns: [{ code: "mingCheng", label: "名称" },
              { code: "processInstanceId", label: "流程实例" }],
    detailField: "mingCheng", detailType,
  };
}

// ---- ① renderAiList 两档互斥 + #aiListCols 过滤 processInstanceId ----
st.aiData = { bo: { fields }, list: freshList("") };
const formList = freshList("");
const formHtml = renderAiList(formList);
const flowList = freshList("flow");
const flowHtml = renderAiList(flowList);
const out = {
  formSelected: selectedValueOf(formHtml, "aiDetailType"),
  flowSelected: selectedValueOf(flowHtml, "aiDetailType"),
  formHasFormNote: formHtml.includes("生成两个表单"),
  formHasFlowNote: formHtml.includes("系统自带的流程详情弹窗"),
  flowHasFormNote: flowHtml.includes("生成两个表单"),
  flowHasFlowNote: flowHtml.includes("系统自带的流程详情弹窗"),
  formHasPidCol: formHtml.includes('data-col="processInstanceId"'),
  flowHasPidCol: flowHtml.includes('data-col="processInstanceId"'),
  flowKeptPid: flowList.columns.some((c) => c.code === "processInstanceId"),
  formKeptPid: formList.columns.some((c) => c.code === "processInstanceId"),
};

// ---- ② 真触发 #aiDetailType 的 onchange：写回 state、重渲染面板、重绑事件、toast ----
st.aiData = { bo: { fields }, list: freshList("") };
const panel = q('[data-ai-panel="list"]');
panel.innerHTML = renderAiList(st.aiData.list);
vm.runInContext("bindDetailFieldPicker()", ctx);

const dt1 = q("#aiDetailType");
dt1.value = "flow";
dt1.onchange();
out.afterFlowState = st.aiData.list.detailType;
out.afterFlowSelected = selectedValueOf(panel.innerHTML, "aiDetailType");
out.afterFlowHasFlowNote = panel.innerHTML.includes("系统自带的流程详情弹窗");
out.afterFlowHasFormNote = panel.innerHTML.includes("生成两个表单");
out.afterFlowHasPidCol = panel.innerHTML.includes('data-col="processInstanceId"');
out.afterFlowToast = sandbox.__toasts[sandbox.__toasts.length - 1];

// 级联字段下拉在 flow 档下的真实 toast 与写回
const dfFlow = q("#aiDetailField");
dfFlow.value = "zhuangTai";
dfFlow.selectedOptions = [{ textContent: "状态" }];
dfFlow.onchange();
out.flowDetailFieldAfter = st.aiData.list.detailField;
out.flowFieldToast = sandbox.__toasts[sandbox.__toasts.length - 1];

// 切回表单详情档：用**重绑后的**新 onchange（旧闭包若写死会露馅）
const dt2 = q("#aiDetailType");
dt2.value = "";
dt2.onchange();
out.afterFormState = st.aiData.list.detailType;
out.afterFormSelected = selectedValueOf(panel.innerHTML, "aiDetailType");
out.afterFormHasFormNote = panel.innerHTML.includes("生成两个表单");
out.afterFormHasFlowNote = panel.innerHTML.includes("系统自带的流程详情弹窗");
out.afterFormHasPidCol = panel.innerHTML.includes('data-col="processInstanceId"');
out.afterFormToast = sandbox.__toasts[sandbox.__toasts.length - 1];

const dfForm = q("#aiDetailField");
dfForm.value = "mingCheng";
dfForm.selectedOptions = [{ textContent: "名称" }];
dfForm.onchange();
out.formFieldToast = sandbox.__toasts[sandbox.__toasts.length - 1];

// ---- ③ P1：X-Scope-Notices → renderScopeNotices() 真渲染进 #scopeNotices ----
st.data = { objects: [{ code: "purchase" }], issues: [] };
st.pickedObjects = new Set(["purchase"]);
st.objPickTouched = false;
st.scopeReport = {
  source: "zip",
  notices: ["列表 purchase_list: 选了流程详情但没填级联详情字段，已按不开级联处理"],
  scopeNote: "",
};
vm.runInContext("renderScopeNotices()", ctx);
out.scopeBoxHtml = q("#scopeNotices").innerHTML;

// 空 notices 时要清空提示区，不残留上一轮的提示
st.scopeReport = { source: "preflight", notices: [] };
vm.runInContext("renderScopeNotices()", ctx);
out.scopeBoxAfterClear = q("#scopeNotices").innerHTML;

// ---- ④ X-Build-Report.notes → renderBuildReport() 真渲染且自动展开 ----
vm.runInContext(
  'renderBuildReport({status:"待导入", counts:{bo:1,form:1,data_template:1}, entryCount:3,'
  + ' notes:["列表 purchase_list: 级联详情字段不存在，已忽略"]}, "t.zip")', ctx);
out.buildReportHtml = q("#pp6zipBuildReport").innerHTML;

console.log(JSON.stringify(out));
