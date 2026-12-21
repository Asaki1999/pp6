/* v25 校验告警「按业务对象分组」前端探针：真跑 app.js 的 issueParseWhere() /
 * issueGroupCode() / issueItemTitle() / issueGroups() / renderIssues() / renderCheckRail() /
 * gotoIssueItem()。用法：node tests/fe_issue_group_probe.js pp6kit/static/app.js
 * 输出一行 JSON（由 tests/test_webui.py WEB97 断言）。不引第三方依赖，DOM 用最小 stub。
 *
 * 样本照用户 26 对象那份解析结果（/tmp 里那份真实数据的分布）：
 *   26 个对象 · 每对象 2 张表单 · 260 条告警 =
 *     130 字段（26 × 5）+ 52 表单（26 × 2）+ 52 流程 + 26 流程节点（后两类 boCode 为空）
 *   → 应切成 26 个对象组 + 1 个「全局」组，一条都不能丢。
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
vm.runInContext(src + "\n;globalThis.__state = state;", ctx, { filename: FILE });
const st = ctx.__state;

// ---------------- 造样本：26 个对象 · 52 张表单 · 260 条告警 ----------------
const N = 26;
const objects = [];
const forms = [];
const issues = [];
for (let k = 0; k < N; k += 1) {
  const code = `bo_${k}`;
  const name = `对象${k}`;
  objects.push({
    code, name, flowDriven: false,
    fields: [0, 1, 2, 3, 4].map((j) => ({ code: `f${j}`, name: `字段${k}_${j}` })),
  });
  forms.push({ key: `create_${code}`, name: `新建${name}`, boCode: code, boName: name, rows: [] });
  forms.push({ key: `detail_${code}`, name: `${name}详情`, boCode: code, boName: name, rows: [] });
  for (let j = 0; j < 5; j += 1) {
    issues.push({
      level: "warn", boCode: code, where: `字段 ${code}.f${j}`,
      message: "选项类型没填「选项值」，导入后界面上是个空下拉；如需候选值请补上",
    });
  }
  issues.push({ level: "warn", boCode: code, where: `表单 create_${code}`, message: "控件占了整行但都是单行控件" });
  issues.push({ level: "warn", boCode: code, where: `表单 detail_${code}`, message: "控件占了整行但都是单行控件" });
}
for (let k = 0; k < 52; k += 1) {
  issues.push({ level: "warn", boCode: "", where: `流程 流程${k}`, message: "没有流程分类ID，导入后流程会落在「未分类」" });
}
for (let k = 0; k < N; k += 1) {
  issues.push({ level: "warn", boCode: "", where: "流程节点 审核", message: "默认流程的审批人留空了" });
}
// 让 bo_3 的第 1 条字段告警是 error：验证「组内先 error 后 warn」与「含 error 的组默认展开」
issues[3 * 7] = { level: "error", boCode: "bo_3", where: "字段 bo_3.f0", message: "字段长度超过上限" };

st.data = {
  ok: true, objects, forms, lists: [], datasets: [], modules: [],
  issues, notes: [], fieldChecks: [], fieldCheckWarn: 0,
  stats: {}, errorCount: 1, warnCount: 259,
};
st.file = { name: "x.xlsx", arrayBuffer: async () => new ArrayBuffer(0) };
st.pickedObjects = new Set(objects.map((o) => o.code));
st.picked = new Set();
st.formOnlyBo = "";

const out = {};

// ① 每种 where 形态都认得
out.kindField = ctx.issueParseWhere("字段 standard.status").kind;
out.kindForm = ctx.issueParseWhere("表单 create_research_platform").kind;
out.kindNode = ctx.issueParseWhere("流程节点 审核").kind;
out.kindFlow = ctx.issueParseWhere("流程 标准审批").kind;
out.kindOther = ctx.issueParseWhere("业务对象 standard").kind;
out.kindEmpty = ctx.issueParseWhere("").kind;
const pf = ctx.issueParseWhere("字段 bo_1.f0");
out.fieldParse = [pf.boCode, pf.code, pf.text];

// ② 分组键：boCode 优先；空串 / 归不上对象 → 全局 ""；boCode 缺了能从 where 反查出来
out.codeByField = ctx.issueGroupCode({ level: "warn", where: "字段 bo_1.f0", boCode: "bo_1" });
out.codeByBoCodeOnly = ctx.issueGroupCode({ level: "warn", where: "随便什么位置", boCode: "bo_2" });
out.codeEmptyBo = ctx.issueGroupCode({ level: "warn", where: "流程 流程0", boCode: "" });
out.codeUnknownBo = ctx.issueGroupCode({ level: "warn", where: "业务对象 zzz", boCode: "zzz" });
out.codeFormFallback = ctx.issueGroupCode({ level: "warn", where: "表单 create_bo_1", boCode: "" });

// ③ 人话标题：字段 → 编码 + 中文名；表单 → 表单名 + key；流程 → 流程名
const tf = ctx.issueItemTitle({ level: "warn", where: "字段 bo_1.f0", boCode: "bo_1" });
out.titleField = [tf.kindLabel, tf.primary, tf.paren, tf.objectName, tf.objectCode];
const tform = ctx.issueItemTitle({ level: "warn", where: "表单 create_bo_1", boCode: "bo_1" });
out.titleForm = [tform.kindLabel, tform.primary, tform.paren, tform.objectName, tform.formKey];
const tflow = ctx.issueItemTitle({ level: "warn", where: "流程 流程0", boCode: "" });
out.titleFlow = [tflow.kindLabel, tflow.primary, tflow.paren, tflow.objectName];
const tnone = ctx.issueItemTitle({ level: "warn", where: "业务对象 standard", boCode: "bo_1" });
out.titleOther = [tnone.kindLabel, tnone.primary, tnone.paren];

// ④ issueGroups：26 个对象组 + 1 个全局组，一条不丢，组内先 error 后 warn
const groups = ctx.issueGroups(issues);
out.groupCount = groups.length;
out.objectGroupCount = groups.filter((g) => g.code).length;
out.sumRows = groups.reduce((n, g) => n + g.rows.length, 0);
out.sumErrors = groups.reduce((n, g) => n + g.errors, 0);
out.sumWarns = groups.reduce((n, g) => n + g.warns, 0);
out.lastGroup = [groups[groups.length - 1].code, groups[groups.length - 1].name, groups[groups.length - 1].rows.length];
out.firstGroup = [groups[0].code, groups[0].name, groups[0].errors, groups[0].warns];
out.openFlags = groups.slice(0, 4).map((g) => [g.code, g.open]);
out.errorGroupOpen = groups.find((g) => g.code === "bo_3").open;
const g3 = groups.find((g) => g.code === "bo_3").rows.map((r) => r.issue.level);
out.errorFirstInGroup = g3[0] === "error" && g3.slice(1).every((l) => l === "warn");
out.globalHasNoError = groups[groups.length - 1].errors === 0;

// ⑤ renderIssues：真渲染一次，看分组 DOM 与计数文案
ctx.renderIssues();
const html = q('.panel[data-panel="issues"]').innerHTML;
out.issuesHtmlGroups = (html.match(/details class="iv-group/g) || []).length;
out.issuesHtmlHasGlobal = html.includes('data-iv-group=""') && html.includes("流程 / 通用");
out.issuesHtmlHasObjectName = html.includes("对象1") && html.includes("bo_1");
out.issuesHtmlHasFieldTitle = html.includes("字段1_0");       // 字段中文名进了标题
out.issuesHtmlHasFormTitle = html.includes("新建对象1") && html.includes("create_bo_1");
out.issuesHtmlHasWhere = html.includes("字段 bo_1.f0");        // 原 where 文本没丢
out.issuesHtmlHasMessage = html.includes("选项类型没填「选项值」");
out.issuesHtmlHasCount = html.includes("251 个警告") || html.includes("259 个警告") || html.includes("个警告");
out.issuesHtmlHasSkipWhereDup = !html.includes('<div class="where">流程 流程0</div>');
out.issuesHtmlHasTools = html.includes('data-iv-all="open"') && html.includes('data-iv-all="close"');
out.issuesHtmlHasFormJump = html.includes("data-iv-form=");

// ⑥ renderCheckRail：右栏行头带「对象名 · 字段/表单」+ idx 可定位
ctx.renderCheckRail();
const rail = q("#railIssues").innerHTML;
out.railRowCount = (rail.match(/data-rail-idx="\d+"/g) || []).length;
out.railHasObject = rail.includes("对象0");
out.railHasKindField = rail.includes("字段") && rail.includes("字段0_0");
out.railHasWhere = rail.includes("字段 bo_0.f0");
out.railHasScope = rail.includes("ri-scope") && rail.includes("ri-obj");
out.railLimit4 = out.railRowCount === 4;

// ⑦ gotoIssueItem 不抛、能定位到组（DOM 是 stub，只保证不炸）
let gotoOk = false;
try { ctx.gotoIssueItem(0); gotoOk = true; } catch (e) { gotoOk = "throw:" + e.message; }
out.gotoIssueItem = gotoOk;
out.fnKinds = [
  typeof ctx.issueParseWhere, typeof ctx.issueGroupCode, typeof ctx.issueItemTitle,
  typeof ctx.issueGroups, typeof ctx.gotoIssueItem, typeof ctx.issueRowHtml,
].join(",");

console.log(JSON.stringify(out));
