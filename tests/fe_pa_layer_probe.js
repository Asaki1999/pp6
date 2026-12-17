/* 前端探针：真跑 static/pa-layer.js（window.ProjLinkAdd）的纯函数/状态机。
 *
 * 用法（零依赖，不引 jsdom）：
 *     node tests/fe_pa_layer_probe.js pp6kit/static/pa-layer.js
 * 结果以一行 JSON 打到 stdout（字段见文件末尾 build 的 out 对象）。
 *
 * 为什么真跑：PL101 只钉了「源码里有这些字符串」，证明不了
 *   - 入口按钮在 未关联 / 快照不可用 / 可引入为 0 / 正常 / 降级 五档里到底长什么样；
 *   - 对象字段缺 objectType 时**不静默**（指向对象未提供 + contractIssues 点名）；
 *   - 页脚主按钮真的按 勾选 0 / 更新模式未确认 / 超 50 三种状态禁用；
 *   - collect() 只回收「当前可引入」的编码（不可引入的残留勾选不许发出去）。
 */

const fs = require("fs");
const vm = require("vm");

const file = process.argv[2];
if (!file) {
  console.error("usage: node tests/fe_pa_layer_probe.js <pa-layer.js>");
  process.exit(2);
}
const src = fs.readFileSync(file, "utf8");

/* 最小 DOM stub：pa-layer.js 顶层不碰 DOM；openPicker 里会读 getElementById /
 * querySelector / document.body.classList —— 都给空桩即可。 */
const win = {};
const doc = {
  getElementById: () => null,
  querySelector: () => null,
  querySelectorAll: () => [],
  body: { classList: { add() {}, remove() {} } },
  addEventListener() {},
};
const sandbox = { window: win, document: doc, console };
vm.createContext(sandbox);
vm.runInContext(src, sandbox);

const P = win.ProjLinkAdd;
if (!P) {
  console.error("pa-layer.js 没有导出 window.ProjLinkAdd");
  process.exit(3);
}

const avail = (code, extra) => Object.assign({
  code, name: code, typeNew: "varchar", typeLabel: "字符串",
  fieldName: code + "_", length: 32, dictRef: "", dictItemCount: 0,
  tableColumnCount: 0, status: "available", reason: "",
}, extra || {});

const ctx = {
  linked: true,
  objectCode: "contract",
  objectName: "合同",
  targetName: "项目",
  targetCode: "project",
  snapshot: { status: "ok", label: "上传的项目包", date: "2026-12-16" },
  addable: [
    avail("gradeId", { name: "项目级别", typeNew: "object", typeLabel: "对象",
                       objectType: "project_grade", length: 64 }),
    avail("huiBaoLeiXing", { name: "汇报类型", typeNew: "dic", typeLabel: "选项",
                             dictRef: "report_type", dictItemCount: 6 }),
    avail("badObj", { name: "缺键对象", typeNew: "object", typeLabel: "对象" }),
    avail("stateId", { name: "项目状态", typeNew: "object", typeLabel: "对象",
                       objectType: "project_state", status: "occupied",
                       reason: "已被本对象「项目状态」对齐认领" }),
    avail("createTime", { name: "创建时间", typeNew: "datetime", typeLabel: "日期时间",
                          status: "system", reason: "系统字段" }),
  ],
  added: [
    { code: "gradeId", name: "项目级别", fieldName: "grade_id_", type: "对象",
      typeNew: "object", typeLabel: "对象", objectType: "project_grade",
      dictRef: "", length: 64, tableColumnCount: 0 },
    { code: "huiBaoLeiXing", name: "汇报类型", fieldName: "hui_bao_lei_xing_",
      type: "选项", typeNew: "dic", typeLabel: "选项", dictRef: "report_type",
      dictItemCount: 6, length: 32, tableColumnCount: 0 },
  ],
};

const out = {};
out.exports = Object.keys(P).sort();

/* ① 入口五档：entryHtml(item, opts) —— item 带 linked/addable/added，
 * opts 带 targetName + snapshot（projlink.js 的 addOpts 就是这两个来源） */
const snapOf = (status, label = "上传的项目包", date = "2026-12-16") =>
  ({ status, label, date });
const opts = (snapshot) => ({ targetName: "项目", targetCode: "project",
  snapshot, updateMode: false });
const unlinked = Object.assign({}, ctx, { linked: false });
const unavail = Object.assign({}, ctx, { linked: true });
const zero = Object.assign({}, ctx, { linked: true, addable: [ctx.addable[3]] });
const optsOk = opts(snapOf("ok"));
const optsUn = opts(snapOf("unavailable", "无", ""));
const optsDeg = opts(snapOf("degraded"));
out.entry_unlinked = P.entryHtml(unlinked, optsOk);
out.entry_unavail = P.entryHtml(unavail, optsUn);
out.why_unavail = P.entryWhyHtml(unavail, optsUn);
out.entry_unavail_disable = P.entryHtml(unavail, optsUn).match(/<button[^>]*>/)[0];
out.entry_zero = P.entryHtml(zero, optsOk);
out.why_zero = P.entryWhyHtml(zero, optsOk);
out.entry_ok = P.entryHtml(ctx, optsOk);
out.why_ok = P.entryWhyHtml(ctx, optsOk);
out.why_degraded = P.entryWhyHtml(ctx, optsDeg);
out.entry_degraded = P.entryHtml(ctx, optsDeg);

/* ② 定义摘要与契约自检 */
const byCode = {};
ctx.addable.forEach((a) => { byCode[a.code] = a; });
out.meta_object = P.metaText(byCode.gradeId);
out.meta_dict = P.metaText(byCode.huiBaoLeiXing);
out.meta_missing = P.metaText(byCode.badObj);
out.meta_plain = P.metaText(byCode.createTime);
out.contract_issues = P.contractIssues(ctx);
out.meta_warn_bad = P.metaWarn(byCode.badObj);
out.meta_warn_ok = P.metaWarn(byCode.gradeId);
out.is_object_bad = P.isObjectField(byCode.badObj);
out.is_object_dic = P.isObjectField(byCode.huiBaoLeiXing);

/* ③ 状态表：只有 available 可勾 */
out.pickable = out.exports && ctx.addable.map((a) => [a.code, P.isPickable(a)]);
out.status_texts = ctx.addable.map((a) => [a.code, P.statusOf(a).text]);

/* ④ 页脚状态机 */
out.foot_none = P.footState(ctx, { picked: new Set() });
out.foot_two = P.footState(ctx, { picked: new Set(["gradeId", "huiBaoLeiXing"]) });
const big = new Set();
for (let i = 0; i < 51; i++) big.add("f" + i);
out.foot_over = P.footState(ctx, { picked: big });
const upd = Object.assign({}, ctx, { updateMode: true });
out.foot_update_locked = P.footState(upd, { picked: new Set(["gradeId"]), ack: false });
out.foot_update_ok = P.footState(upd, { picked: new Set(["gradeId"]), ack: true });
out.body_update = P.bodyHtml(upd, { picked: new Set(["gradeId"]), query: "", ack: false });
out.body_update_acked = P.bodyHtml(upd, { picked: new Set(["gradeId"]), query: "", ack: true });

/* ⑤ 已引入区块 */
const addedHtml = P.addedHtml(ctx);
out.added_has_remove = addedHtml.includes('data-pa-remove="gradeId"')
  && addedHtml.includes('data-pa-object="contract"');
out.added_meta_obj = P.addedMeta(ctx.added[0]);
out.added_meta_dic = P.addedMeta(ctx.added[1]);
out.added_empty = P.addedHtml(Object.assign({}, ctx, { added: [] }));

/* ⑥ 弹窗主体：分组 / 搜索（含 objectType、dictRef）/ 空态 / 缺键提示 */
const body = P.bodyHtml(ctx, { picked: new Set(["gradeId"]), query: "", ack: false });
out.body_has_groups = body.includes("可引入（3）") && body.includes("不可引入（2）");
out.body_has_reason = body.includes("已被本对象「项目状态」对齐认领")
  && body.includes("系统字段");
out.body_missing_mark = body.includes("指向对象未提供")
  && /pa-col-meta warn/.test(body);
out.body_checked_one = /data-pa-pick="gradeId"\s+checked/.test(body)
  || body.includes('data-pa-pick="gradeId"\n          checked');
out.body_off_disabled = (body.match(/class="pa-off"[^]*?<input type="checkbox" disabled/g) || []).length;
out.body_query_obj = P.bodyHtml(ctx, { picked: new Set(), query: "project_grade", ack: false });
out.body_query_dict = P.bodyHtml(ctx, { picked: new Set(), query: "report_type", ack: false });
out.body_query_none = P.bodyHtml(ctx, { picked: new Set(), query: "zzzz", ack: false });

/* ⑦ 弹窗状态：keepPicked 保留勾选、collect 只回收可引入的编码 */
P.openPicker(Object.assign({}, ctx, { keepPicked: true,
  keepCodes: ["gradeId", "stateId"] }));
out.collect_after_keep = P.collect();
out.ctx_error_body = P.bodyHtml(Object.assign({}, ctx, { error: "冲突：引入字段 gradeId 已中止" }),
  { picked: new Set(["gradeId"]), query: "", ack: false });
P.reset();

out.MAX = P.MAX;
process.stdout.write(JSON.stringify(out) + "\n");
