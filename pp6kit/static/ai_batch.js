/* ==========================================================================
   批量分析（表清单 → 逐张串行 → 合并成一份底稿）
   --------------------------------------------------------------------------
   场景：一份 Excel 里有 26 张同类表（科技创新成果、立项申请…），用户要的是
   「一次全选、全部读完、出一个包」，而不是一张一张点。

   设计口径（2026-12-17，PM + 架构师已定）：
   - 表清单来自 POST /api/ai/sheet/list（零模型调用，只解析）；
   - 分析按表串行调 /api/ai/sheet?sheet=…&keepOnConflict=1（撞库时后端回
     ok:false + conflict:true + 完整 payload，改编码不必重跑模型）；
   - 状态机：pending / running / ok / failed / skipped；
     汇总恒等式 成功 N + 失败 M + 未跑 K = 勾选总数（不允许估算）；
   - 续跑：localStorage["pp6.aiBatch.v1"]，**全存或全不存 + 明确告知**；
   - 单张失败只影响那一张（失败隔离）；合并走 /api/ai/bo/apply {items}，
     响应头 X-Apply-Notices / X-Apply-Skipped 用 decodeHeaderJson 解并在界面渲染。
   ========================================================================== */

const AI_BATCH_KEY = "pp6.aiBatch.v1";
const AI_BATCH_TTL = 24 * 3600 * 1000;       // 24h 过期
const AI_BATCH_STORE_MAX = 2 * 1024 * 1024;  // 超过就整批不存（不全存就不留半截）

/* 批量状态（不挂在 state 上：它只在第 2 步这一条链里用） */
const aiBatch = {
  file: null,           // File（当前批次的源文件）
  inventory: [],        // [{name, kind, fieldCount, title}]
  emptyCount: 0,
  notices: [],          // 读表提示（截断等）
  crossDupes: [],
  selected: new Set(),  // 勾选的表名
  items: [],            // [{sheet, status, error, conflict, data, code?}]
  running: false,
  abort: null,          // AbortController
  viewIdx: -1,          // 预览页签当前指向哪一张（items 下标）
  loaded: false,        // 清单是否已加载
  listError: "",
  // 上一批存档（关掉 App 再打开还在，localStorage 刷新不丢）：
  //   { ts, fileName, fileSize, inventory, selected, items } —— 只在「用户重新选了
  //   同一份文件」时恢复，绝不拿旧结果冒充新文件的分析结果（防串文件）。
  saved: null,
  // 分析成功但还没合并/出包：闸门挡住「去出包 / 导出 Excel」的裸按钮
  // （以前只 toast「还没有预览内容，先生成」，点了等于没反应），并就地给出出口。
  gate: "",             // "" | "analyzing" | "need-run" | "need-merge"
  gateWhat: "",         // "pack" | "xlsx"（决定出口按钮是「去出包」还是「导出 Excel」）
};

/* 批次指纹：同一份文件 = 同名 + 同字节数（File 对象每次选择都是新的，
   不能比对象身份；也不比 lastModified —— 拷来拷去会变，用户不认它）。
   老存档（2026-12-18 之前）没存这两个字段 → fingerprint 为空串，
   只能按「用户重新选了一份多表文件」推断是同一份，不卡死。 */
function aiBatchFileKey(file) {
  return file ? `${file.name || ""}|${file.size || 0}` : "";
}

function aiBatchSavedKey(saved) {
  if (!saved) return "";
  if (!saved.fileName && !saved.fileSize) return "";
  return `${saved.fileName || ""}|${saved.fileSize || 0}`;
}

/* 未跑口径 = 勾选里既没成功也没失败的（pending / skipped / running 都算未跑）：
   恒等式 成功 + 失败 + 未跑 = 当前勾选总数，不允许出现「未跑 0 但剩 8 张待分析」。 */
function aiBatchCounts() {
  const c = { ok: 0, failed: 0, other: 0, pending: 0, running: 0, skipped: 0, total: 0 };
  aiBatch.items.forEach((it) => {
    c.total += 1;
    if (it.status === "ok") c.ok += 1;
    else if (it.status === "failed") c.failed += 1;
    else if (it.status === "pending") c.pending += 1;
    else if (it.status === "running") c.running += 1;
    else { c.skipped += 1; }
  });
  c.other = c.pending + c.running + c.skipped;
  c.unrun = c.other;      // 展示口径：未跑 = 非终态的全部
  return c;
}

/* ---------------- 本地存储：全存或全不存 ---------------- */
function aiBatchSave() {
  try {
    if (!window.localStorage) return { ok: false, reason: "浏览器不支持本地存储" };
    const payload = {
      ts: Date.now(),
      fileName: aiBatch.file ? aiBatch.file.name : "",
      fileSize: aiBatch.file ? aiBatch.file.size : 0,
      inventory: aiBatch.inventory,
      emptyCount: aiBatch.emptyCount,
      notices: aiBatch.notices,
      crossDupes: aiBatch.crossDupes,
      selected: Array.from(aiBatch.selected),
      items: aiBatch.items.map((it) => ({
        sheet: it.sheet, status: it.status, error: it.error || "",
        conflict: !!it.conflict, code: it.code || "",
        data: it.status === "ok" && it.data ? it.data : null,
      })),
    };
    const text = JSON.stringify(payload);
    if (text.length > AI_BATCH_STORE_MAX) {
      // 超过阈值：整批不存，明确告知（绝不只存一部分让续跑「以为已完成」）
      return { ok: false, reason: "结果太大，本次未保存，刷新后需重新分析" };
    }
    window.localStorage.setItem(AI_BATCH_KEY, text);
    return { ok: true };
  } catch (err) {
    return { ok: false, reason: "本次结果未保存，刷新后需重新分析" };
  }
}

function aiBatchClearStore() {
  try { if (window.localStorage) window.localStorage.removeItem(AI_BATCH_KEY); } catch (_) {}
}

function aiBatchRestore() {
  try {
    if (!window.localStorage) return null;
    const raw = window.localStorage.getItem(AI_BATCH_KEY);
    if (!raw) return null;
    const obj = JSON.parse(raw);
    if (!obj || !obj.ts || Date.now() - obj.ts > AI_BATCH_TTL) {
      aiBatchClearStore(); return null;
    }
    return obj;
  } catch (_) { return null; }
}

/* 本次批次的存档（从 localStorage 读，不要求同名文件）——只用于引导与恢复 */
function aiBatchPeekSaved() {
  return aiBatchRestore();
}

/* 把一份存档装回 aiBatch（调用方保证 inventory 与当前文件匹配）。
   成功结果的 data 原样带回（含用户的编辑），已成功的表不重跑。 */
function aiBatchApplySaved(saved, file, { silent = false } = {}) {
  if (!saved || !Array.isArray(saved.inventory)) return false;
  aiBatch.file = file || aiBatch.file;
  aiBatch.inventory = saved.inventory.slice();
  aiBatch.emptyCount = saved.emptyCount || 0;
  aiBatch.notices = saved.notices || [];
  aiBatch.crossDupes = saved.crossDupes || [];
  aiBatch.selected = new Set(Array.isArray(saved.selected) && saved.selected.length
    ? saved.selected : aiBatch.inventory.map((x) => x.name));
  aiBatch.loaded = true;
  aiBatch.listError = "";
  // items 只保留还在清单里的表
  const names = new Set(aiBatch.inventory.map((x) => x.name));
  aiBatch.items = (Array.isArray(saved.items) ? saved.items : [])
    .filter((it) => it && names.has(it.sheet))
    .map((it) => ({
      sheet: it.sheet,
      status: it.status === "ok" && it.data ? "ok" : (it.status === "failed" ? "failed" : "pending"),
      error: it.error || "",
      conflict: !!it.conflict,
      code: it.code || "",
      data: it.status === "ok" && it.data ? it.data : null,
    }));
  aiBatch.viewIdx = -1;
  aiBatch.viewName = "";
  // 存档里没有但勾选了的表 → 补 entries 到 items（续跑才跑得到）
  aiBatchSyncItems();
  if (!silent) {
    const firstOk = aiBatch.items.findIndex((it) => it.status === "ok" && it.data);
    if (firstOk >= 0) aiBatchShowItem(firstOk);
  }
  return true;
}

/* 存档还没装回时：先装回（没有当前文件也能看结果、恢复编辑），返回是否成功 */
function aiBatchResumeSaved(saved) {
  const s = saved || aiBatchRestore();
  if (!s) return false;
  return aiBatchApplySaved(s, aiBatch.file);
}

/* 存档里的成功张数（给首屏/面板的引导文案用） */
function aiBatchSavedOk(saved) {
  return (Array.isArray(saved && saved.items) ? saved.items : [])
    .filter((it) => it && it.status === "ok" && it.data).length;
}

function aiBatchSavedTotal(saved) {
  return (Array.isArray(saved && saved.selected) ? saved.selected : []).length ||
    (Array.isArray(saved && saved.items) ? saved.items.length : 0);
}

/* 存档与当前所选文件是否同一份。老存档没有文件名（2026-12-18 之前写的不带
   fileName/fileSize）→ 返回 "unknown"（视为同一份，自动装回；界面文案实话实说
   「上次的批次」而不是报一个假文件名）。
   mismatch 才是不装回（换了另一份文件）：清单面板给引导，不自动套用。 */
function aiBatchSavedMatch(saved) {
  const k = aiBatchSavedKey(saved);
  if (!k) return "unknown";
  return k === aiBatchFileKey(aiBatch.file) ? "match" : "mismatch";
}

/* ---------------- 汇总（恒等式只认 items 实际状态） ---------------- */
function aiBatchSummary() {
  const s = { ok: 0, failed: 0, skipped: 0, pending: 0, running: 0, total: aiBatch.items.length };
  aiBatch.items.forEach((it) => {
    if (it.status === "ok") s.ok += 1;
    else if (it.status === "failed") s.failed += 1;
    else if (it.status === "skipped") s.skipped += 1;
    else if (it.status === "running") s.running += 1;
    else s.pending += 1;
  });
  return s;
}

/* 勾选总数 = 清单里被选中的表（含尚未进 items 的） */
function aiBatchSelectedCount() { return aiBatch.selected.size; }

/* ---------------- 清单加载 ---------------- */
async function aiBatchLoadList(file) {
  aiBatch.file = file;
  aiBatch.listError = "";
  aiBatch.loaded = false;
  try {
    const res = await fetch("/api/ai/sheet/list", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: await file.arrayBuffer(),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok || d.ok === false) throw new Error(d.error || `读取表清单失败 ${res.status}`);
    aiBatch.inventory = (d.inventory || []).filter((x) => (x.fieldCount || 0) > 0);
    aiBatch.emptyCount = d.emptyCount || 0;
    aiBatch.notices = d.notices || [];
    aiBatch.crossDupes = d.crossDupes || [];
    aiBatch.loaded = true;
    // 默认只勾第一张（老行为：N=1 时界面与今天一致）
    aiBatch.selected = new Set(aiBatch.inventory.length ? [aiBatch.inventory[0].name] : []);
    // 同一份文件（同名同大小；老存档没有指纹 → 视为同一份）→ 自动装回上一批：
    // 已成功的表不用重跑，勾选保留用户上次的选择。文件名不同 → 不装回，界面给引导。
    const sv = aiBatchRestore();
    if (sv && aiBatchSavedMatch(sv) !== "mismatch" && aiBatchSavedOk(sv) > 0) {
      aiBatch.saved = sv;
      // 先不渲染（调用方还会调 renderSheetPanel / 清空 #aiResult），
      // 只把状态装回来；首个成功项的预览由调用方渲染。
      aiBatchApplySaved(sv, file, { silent: true });
    }
    return aiBatch.inventory;
  } catch (err) {
    aiBatch.listError = String(err.message || err);
    aiBatch.inventory = [];
    aiBatch.loaded = false;
    return [];
  }
}

/* 选哪几张 → items（保留已有的成功结果，别让用户重跑一遍）。
   勾选变化后立刻调 renderBatchFoot()：页脚统计与合并按钮必须跟着勾选走，
   否则用户取消了几张、页脚还写着旧的「共 26 张」；全不选后还能点「合并」把已取消的表交上去。 */
function aiBatchSyncItems() {
  const old = new Map(aiBatch.items.map((it) => [it.sheet, it]));
  const next = [];
  aiBatch.selected.forEach((name) => {
    const prev = old.get(name);
    if (prev) next.push(prev);
    else next.push({ sheet: name, status: "pending", error: "", conflict: false, data: null });
  });
  aiBatch.items = next;
  // 预览当前指向哪一张：按表名重定位（items 下标会随勾选变化）
  if (aiBatch.viewName) {
    const i = aiBatch.items.findIndex((it) => it.sheet === aiBatch.viewName);
    aiBatch.viewIdx = i;
    if (i < 0 || aiBatch.items[i].status !== "ok") {
      // 当前预览的那张被取消勾选了：别让 #aiResult 还停在一张已不在勾选里的表上
      const firstOk = aiBatch.items.findIndex((it) => it.status === "ok" && it.data);
      if (firstOk >= 0) {
        aiBatch.viewIdx = firstOk;
        aiBatch.viewName = aiBatch.items[firstOk].sheet;
        const box = $("#aiResult");
        if (box) box.innerHTML = renderAiBo(aiBatch.items[firstOk].data);
        renderAiActions(aiBatch.items[firstOk].data);
      } else {
        aiBatch.viewIdx = -1;
        aiBatch.viewName = "";
      }
    }
  } else if (aiBatch.viewIdx >= aiBatch.items.length) {
    aiBatch.viewIdx = aiBatch.items.length - 1;
  }
  renderBatchFoot();
  // 顶栏「去出包 / 导出」文案随勾选走：全不选 → 禁用并提示先勾选
  if (typeof syncAiNextLabel === "function") syncAiNextLabel();
}

/* ---------------- 串行执行 ---------------- */
async function aiBatchStart() {
  if (aiBatch.running) return;
  if (!aiBatch.file) { toast("请先选择一份 Excel"); return; }
  if (!aiBatch.selected.size) { toast("请至少勾选一张表"); return; }
  aiBatchSyncItems();
  // 续跑/重跑时，把上次没成功的标回 pending
  aiBatch.items.forEach((it) => {
    if (it.status !== "ok") { it.status = "pending"; it.error = ""; }
  });
  aiBatch.running = true;
  aiBatch.gate = "analyzing";
  aiBatch.abort = new AbortController();
  // 用户重新开始一批之前：上一批的存档已经没有意义（防止「恢复上次批次」把旧结果装回来）
  if (aiBatch.saved) { aiBatch.saved = null; aiBatchClearStore(); }
  if (typeof syncAiNextLabel === "function") syncAiNextLabel();
  renderSheetPanel();
  renderBatchFoot();
  try {
    for (const it of aiBatch.items) {
      if (it.status === "ok") continue;           // 续跑：已成功的跳过
      if (aiBatch.abort.signal.aborted) {
        if (it.status === "pending") it.status = "skipped";
        continue;
      }
      it.status = "running";
      it.error = "";
      renderSheetPanel();
      renderBatchFoot();
      try {
        const d = await analyzeOnce(aiBatch.file, it.sheet, aiHintText(),
          aiBatch.abort.signal, { keepOnConflict: true });
        // analyzeOnce 带 keepOnConflict 时，撞库返回 {conflict:true,error,data}
        if (d && d.conflict === true) {
          it.status = "failed";
          it.conflict = true;
          it.error = d.error || "对象编码已被占用";
          it.data = d.data || null;           // 保留 payload：改编码后不重跑模型
        } else {
          it.status = "ok";
          it.data = d;
        }
      } catch (err) {
        if (err && err.name === "AbortError") {
          it.status = "skipped"; it.error = "已停止";
        } else {
          it.status = "failed";
          it.error = String((err && err.message) || err);
        }
      }
      aiBatchSave();
      // 即时反馈：第一张成功后立刻给出预览（用户不用盯着空页面等 26 张全跑完）；
      // 之后跑完的表只在「当前还没有在看任何一张」时自动切过去，不打扰正在看的人。
      const idx = aiBatch.items.indexOf(it);
      if (it.status === "ok" && it.data) {
        if (aiBatch.viewIdx < 0) aiBatchShowItem(idx);
        else renderSheetPanel();
      } else {
        renderSheetPanel();
      }
      renderBatchFoot();
    }
  } finally {
    aiBatch.running = false;
    aiBatch.abort = null;
    aiBatch.gate = "";
    renderSheetPanel();
  }
  const c = aiBatchCounts();
  if (c.ok || c.failed) {
    toast(`分析完成：成功 ${c.ok} 张` +
      (c.failed ? `，失败 ${c.failed} 张` : "") +
      (c.unrun ? `，未跑 ${c.unrun} 张` : ""), 5000);
  }
  // 兜底：全部跑完还没有任何预览（如恢复后直接合并前的状态）→ 预览第一张成功项
  if (aiBatch.viewIdx < 0) {
    const firstOk = aiBatch.items.findIndex((it) => it.status === "ok" && it.data);
    if (firstOk >= 0) aiBatchShowItem(firstOk);
  }
  renderBatchFoot();
  if (typeof syncAiNextLabel === "function") syncAiNextLabel();
}

/* 批量结果页脚：成功/失败/未跑 三个数字（恒等式）+ 合并按钮。
   挂在 #aiResult 之后（由 app.js 的 renderAiActions 末尾调用）。
   数字只认当前勾选（items 由 aiBatchSyncItems 按 selected 重建）：
     成功 + 失败 + 未跑 = 勾选总数；未跑 = pending / running / skipped 全部。 */
function renderBatchFoot() {
  const box = $("#aiBatchFoot");
  if (!box) return;
  const c = aiBatchCounts();
  // 没有任何进度（还没开始、也没失败）时页脚不占位 —— 合并按钮此时也不该出现
  if (!c.ok && !c.failed && !c.running && !aiBatch.running) {
    box.hidden = true; box.innerHTML = ""; return;
  }
  const failedRows = aiBatch.items.filter((it) => it.status === "failed");
  box.hidden = false;
  box.innerHTML = `<div class="ai-batch-foot">
    <div class="ai-batch-sum">
      <b>成功 ${c.ok} · 失败 ${c.failed} · 未跑 ${c.unrun}</b>
      <span class="hint">共 ${c.total} 张勾选的表${aiBatch.running ? " · 分析中…" : ""}</span>
    </div>
    ${failedRows.length ? `<ul class="ai-batch-fail-list">${failedRows.map((it) =>
      `<li>「${esc(it.sheet)}」：${esc(it.error || "分析失败")}</li>`).join("")}</ul>` : ""}
    <div class="ai-batch-act">
      <button type="button" class="btn primary sm" id="aiBatchApply"
        ${c.ok && !aiBatch.running ? "" : "disabled"}>合并为底稿（${c.ok} 张）</button>
      ${c.unrun && !aiBatch.running ? `<span class="hint ai-batch-unrun-hint">还有 ${c.unrun} 张未跑，可回到上方「继续未完成的表」</span>` : ""}
    </div>
  </div>`;
  const btn = $("#aiBatchApply");
  // 「合并为底稿并出包」：合并后直接进第 3 步出包页（不再只是下载一份底稿 Excel，
  // 让用户再回去重选一次文件）。导出 Excel 的入口是预览页的「导出 Excel 线下改」。
  if (btn) btn.onclick = () => applyAiBoBatch({ thenBuild: true });
}

function aiBatchStop() {
  if (aiBatch.abort) aiBatch.abort.abort();
}

/* 撞码类失败：改编码后不重跑模型，直接重新合并（走 /api/ai/bo/apply {items}） */
function aiBatchFixCode(index, newCode) {
  const it = aiBatch.items[index];
  if (!it || !it.data || !it.data.bo) return;
  const code = String(newCode || "").trim();
  if (!code) { toast("请填一个对象编码"); return; }
  it.data.bo.code = code;
  // 撞库标记解除，这一行重新并入合并（payload 已保留，不再调模型）
  it.status = "ok";
  it.conflict = false;
  it.error = "";
  renderSheetPanel();
  aiBatchSave();
}

function aiHintText() {
  const d1 = $("#aiChatText1");
  return d1 ? d1.value.trim() : "";
}

/* ---------------- 合并底稿：POST /api/ai/bo/apply {items} ---------------- */
function aiBatchApplyItems() {
  // 只合并「当前勾选里」成功的表：用户取消勾选的表（包括之前已经跑出结果的）
  // 绝不能因为页脚/按钮状态同步不及时还被悄悄带进底稿。
  return aiBatch.items
    .filter((it) => aiBatch.selected.has(it.sheet) && it.status === "ok" && it.data && it.data.bo)
    .map((it) => ({ sheet: it.sheet, bo: it.data.bo, form: it.data.form,
                    list: it.data.list }));
}

async function applyAiBoBatch({ thenBuild = false } = {}) {
  const items = aiBatchApplyItems();
  if (!items.length) { toast("没有分析成功的表可合并"); return false; }
  const doneNames = new Set(items.map((x) => x.sheet));
  const skippedNames = aiBatch.items
    .filter((it) => !doneNames.has(it.sheet))
    .map((it) => `「${it.sheet}」`);
  // 覆盖确认：替换当前工作区 + 跳过未成功的表
  const msg = `将把 ${items.length} 张表的分析结果合并成一份底稿（替换当前工作区）` +
    (skippedNames.length ? `，并跳过 ${skippedNames.length} 张未成功的表：${skippedNames.join("、")}` : "") +
    "。继续吗？";
  if (typeof window.confirm === "function" && !window.confirm(msg)) return false;

  const btns = ["#aiApply", "#btnExportXlsx2", "#btnToPack"]
    .map((sel) => $(sel)).filter(Boolean);
  btns.forEach((b) => { b.disabled = true; });
  if (thenBuild) { const b = $("#btnToPack"); if (b) b.textContent = "正在生成预览…"; }
  try {
    const relHeader = window.Relations ? window.Relations.decisionsHeader("ai") : null;
    const headers = Object.assign({}, aiHeaders(),
      relHeader ? { "X-Relations": relHeader } : {});
    const res = await fetch("/api/ai/bo/apply", {
      method: "POST",
      headers: Object.assign({ "Content-Type": "application/json" }, headers),
      body: JSON.stringify({ items }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || "合并失败");
    }
    const blob = await res.blob();
    // 头里有、界面没有 = 静默丢（P0-7）：X-Apply-Notices / X-Apply-Skipped 必须解码渲染
    const appliedNotices = decodeHeaderJson(res.headers.get("X-Apply-Notices")) || [];
    const appliedSkipped = decodeHeaderJson(res.headers.get("X-Apply-Skipped")) || [];
    const name = decodeURIComponent(res.headers.get("X-Filename") || "PP6-批量.xlsx");
    renderApplyHeads({ name, appliedNotices, appliedSkipped, skippedNames });

    const file = new File([blob], name, { type: blob.type });
    if (thenBuild) {
      // 用这份底稿走原有解析 → 出包链路（预览里的改动不丢）
      await handleFile(file, { fromAi: true });
    } else if (await saveBlob(blob, name)) {
      toast(`已导出 ${name}；修改后可回到第 1 步重新导入`, 7000);
    }
    return true;
  } catch (err) {
    toast("合并失败：" + err.message, 7000);
    return false;
  } finally {
    btns.forEach((b) => { b.disabled = false; });
    const apply = $("#aiApply");
    if (apply) apply.textContent = "套用并下载 Excel";
    // 按钮文案归 syncAiNextLabel 管：它按 plPre 与批量闸门决定写「核对字段并出包 →」/
    // 「核对完成，去出包 →」还是「合并为底稿并出包（N 张）→」，这里不再硬写死字面量。
    if (typeof syncAiNextLabel === "function") syncAiNextLabel();
  }
}

/* 合并后的两条头信息：可见地渲染（不折叠、不吞） */
function renderApplyHeads({ name, appliedNotices, appliedSkipped, skippedNames }) {
  const box = $("#aiApplyHeads");
  if (!box) return;
  const lines = [];
  if (appliedSkipped.length) {
    appliedSkipped.forEach((x) => lines.push(
      `「${x.sheet || "未知表"}」被跳过：${x.reason || "原因未说明"}`));
  } else if (skippedNames && skippedNames.length) {
    lines.push(`未合并的失败表：${skippedNames.join("、")}`);
  }
  if (appliedNotices.length) appliedNotices.forEach((t) => lines.push(t));
  if (!lines.length) { box.innerHTML = ""; box.hidden = true; return; }
  box.hidden = false;
  box.innerHTML = `<div class="apply-heads">
    <div class="apply-heads-title">合并提示（${esc(name)}）</div>
    <ul>${lines.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>
  </div>`;
}

/* ---------------- 表清单面板：勾选 + 状态 + 进度 ---------------- */
function renderSheetPanel() {
  const box = $("#aiSheetPick");
  if (!box) return;
  if (!aiBatch.loaded) {
    if (aiBatch.listError) {
      box.hidden = false;
      box.innerHTML = `<div class="ai-sheetlist-err">读取表清单失败：${esc(aiBatch.listError)}</div>`;
    } else if (box.dataset.batch === "1") {
      box.hidden = false;
      box.innerHTML = `<div class="ai-sheetlist-loading"><div class="spinner"></div><span>正在读取表清单…</span></div>`;
    }
    return;
  }
  const list = aiBatch.inventory;
  if (list.length < 2) { box.hidden = true; return; }
  box.hidden = false;
  box.dataset.batch = "1";
  const s = aiBatchSummary();
  const c = aiBatchCounts();
  const selN = aiBatch.selected.size;
  const statusOf = (name) => {
    const it = aiBatch.items.find((x) => x.sheet === name);
    return it ? it.status : "pending";
  };
  const statusLabel = (name) => {
    const it = aiBatch.items.find((x) => x.sheet === name);
    if (!it) return "";
    if (it.status === "ok") return '<span class="chip ok">已完成</span>';
    if (it.status === "running") return '<span class="chip accent">分析中…</span>';
    if (it.status === "failed") return `<span class="chip warn" title="${esc(it.error || "")}">失败</span>`;
    if (it.status === "skipped") return '<span class="chip">未跑</span>';
    return '<span class="chip">待分析</span>';
  };
  // 上一批存档（24h 内）的引导条：没装回时提示「恢复上次批次」——
  // 用户上次跑到 18/26 关了 App / 刷新页面，不能让他以为全白跑了只能重来。
  // 文件名相同/老存档（无指纹）→ 主按钮「恢复上次批次」；文件名不同 → 说明这是一次新文件，
  // 旧存档只提示、不自动套用（防串文件）。
  const savedView = (() => {
    const sv = aiBatch.saved || aiBatchPeekSaved();
    if (!sv) return "";
    const savedOk = aiBatchSavedOk(sv);
    const savedTot = aiBatchSavedTotal(sv);
    if (!savedOk) return "";
    // 已经装回来（当前 items 里有成功项）就不再提示
    if (c.ok > 0) return "";
    const match = aiBatchSavedMatch(sv);
    const fname = sv.fileName || "上次的文件";
    if (match === "mismatch") {
      return `<div class="ai-batch-recover is-other">
        <span class="ai-batch-recover-text">检测到上次未跑完的批次（${esc(fname)}，已分析 ${savedOk}/${savedTot} 张）。重新选择同一份 Excel 可续跑，不重新分析已完成的表。</span>
      </div>`;
    }
    return `<div class="ai-batch-recover">
      <span class="ai-batch-recover-text">上次有未完成的批次（${esc(fname)}，已分析 <b>${savedOk}</b>/${savedTot} 张），已成功的表不用重跑。</span>
      <button type="button" class="btn ghost sm" id="sbRecover">恢复上次批次（${savedOk} 张已完成）</button>
    </div>`;
  })();
  const rows = list.map((x) => {
    const on = aiBatch.selected.has(x.name);
    const tag = x.kind === "form" ? "表单" : "数据表";
    return `<label class="ai-sheet-row${on ? " is-on" : ""}">
      <input type="checkbox" data-bsheet="${esc(x.name)}" ${on ? "checked" : ""}>
      <span class="ai-sheet-name">${esc(x.name)}</span>
      <span class="muted">${tag} ${x.fieldCount} 项</span>
      ${statusLabel(x.name)}
    </label>`;
  }).join("");
  const progress = c.ok + c.failed + c.running;
  const total = c.total || selN;
  const est = aiBatchEstimate(selN);
  box.innerHTML = `
    <div class="ai-sheetlist-head">
      <span class="ai-sheetlist-title">这个文件里有 <b>${list.length}</b> 张表</span>
      <span class="hint">已选 ${selN} / ${list.length} 张</span>
      <span class="grow"></span>
      <button type="button" class="linkbtn" id="sbAll">全选</button>
      <button type="button" class="linkbtn" id="sbNone">全不选</button>
    </div>
    ${savedView}
    <div class="ai-sheet-search"><input id="sbSearch" type="search" placeholder="按表名筛选…"></div>
    <div class="ai-sheetlist" id="sbList">${rows}</div>
    ${aiBatch.emptyCount ? `<div class="hint ai-sheet-empty">另有 ${aiBatch.emptyCount} 张空表未列出</div>` : ""}
    ${aiBatch.notices.length ? `<div class="ai-batch-notices">${aiBatch.notices.map((n) => `<div>· ${esc(n)}</div>`).join("")}</div>` : ""}
    <div class="ai-batch-bar">
      ${aiBatch.running
        ? `<span class="ai-batch-progress"><span class="spinner"></span>已完成 ${progress} / ${total}${est ? ` · 预计还需 ${est}` : ""}</span>
           <button type="button" class="btn ghost sm" id="sbStop">停止</button>`
        : `<span class="ai-batch-progress">${c.ok ? `成功 ${c.ok} 张` : ""}${c.failed ? ` · 失败 ${c.failed} 张` : ""}${c.unrun ? ` · 未跑 ${c.unrun} 张` : ""}</span>
           <button type="button" class="btn ghost sm" id="sbRun"${selN ? "" : " disabled"}>${c.ok || c.failed || c.skipped ? "继续未完成的表" : "开始分析"}${selN ? `（${selN} 张）` : ""}</button>`}
    </div>
    ${!aiBatch.running && (c.failed || c.unrun) ? `<div class="ai-batch-failed">
      ${aiBatch.items.filter((it) => it.status !== "ok").map((it) => `
        <div class="ai-batch-fail-row">
          <span>「${esc(it.sheet)}」${it.conflict ? "因撞编码被跳过" : (it.status === "failed" ? "" : "未跑：")}${esc(it.error || (it.status === "failed" ? "" : "还没分析，点「继续未完成的表」"))}</span>
          ${it.conflict ? `<span class="ai-batch-fix">
            <input type="text" data-fix="${aiBatch.items.indexOf(it)}" placeholder="新的对象编码" value="${esc((it.data && it.data.bo && it.data.bo.code) || "")}">
            <button type="button" class="btn ghost sm" data-fix-go="${aiBatch.items.indexOf(it)}">改好重试</button>
          </span>` : ""}
        </div>`).join("")}
    </div>` : ""}
    ${aiBatch.viewIdx >= 0 && aiBatch.items[aiBatch.viewIdx] && aiBatch.items[aiBatch.viewIdx].status === "ok" ? "" : ""}
  `;
  bindSheetPanel();
}

/* 预计耗时：按已完成的平均秒数估（没跑过就不估，别瞎猜） */
function aiBatchEstimate(selN) {
  const done = aiBatch.items.filter((it) => it.status === "ok" || it.status === "failed");
  if (!done.length) return "";
  const left = aiBatch.items.filter((it) => it.status !== "ok").length;
  if (!left) return "";
  // 每次分析约 20 秒（三调用），粗估
  const mins = Math.ceil(left * 20 / 60);
  return mins <= 1 ? "约 1 分钟" : `约 ${mins} 分钟`;
}

function bindSheetPanel() {
  const box = $("#aiSheetPick");
  if (!box) return;
  $$("#aiSheetPick input[data-bsheet]").forEach((cb) => {
    cb.onchange = () => {
      if (cb.checked) aiBatch.selected.add(cb.dataset.bsheet);
      else aiBatch.selected.delete(cb.dataset.bsheet);
      aiBatchSyncItems();
      renderSheetPanel();
    };
  });
  const all = $("#sbAll");
  if (all) all.onclick = () => {
    aiBatch.selected = new Set(aiBatch.inventory.map((x) => x.name));
    aiBatchSyncItems(); renderSheetPanel();
  };
  const none = $("#sbNone");
  if (none) none.onclick = () => {
    aiBatch.selected = new Set();
    aiBatchSyncItems(); renderSheetPanel();
  };
  const search = $("#sbSearch");
  if (search) search.oninput = () => {
    const q = search.value.trim().toLowerCase();
    $$("#sbList .ai-sheet-row").forEach((row) => {
      const name = (row.querySelector(".ai-sheet-name") || {}).textContent || "";
      row.hidden = !!q && name.toLowerCase().indexOf(q) < 0;
    });
  };
  const run = $("#sbRun");
  if (run) run.onclick = () => aiBatchStart();
  const stop = $("#sbStop");
  if (stop) stop.onclick = () => aiBatchStop();
  const recover = $("#sbRecover");
  if (recover) recover.onclick = () => {
    const sv = aiBatch.saved || aiBatchRestore();
    if (!sv || !aiBatchResumeSaved(sv)) { toast("没有可恢复的批次"); return; }
    aiBatch.saved = sv;
    renderSheetPanel();
    renderBatchFoot();
    const firstOk = aiBatch.items.findIndex((it) => it.status === "ok" && it.data);
    if (firstOk >= 0) aiBatchShowItem(firstOk);
    toast(`已恢复上次批次：${aiBatchCounts().ok} 张已完成，其余点「继续未完成的表」`, 5000);
  };
  $$("#aiSheetPick [data-fix-go]").forEach((btn) => {
    btn.onclick = () => {
      const i = Number(btn.dataset.fixGo);
      const input = $(`#aiSheetPick input[data-fix="${i}"]`);
      aiBatchFixCode(i, input ? input.value : "");
      toast("已改编码，点了「改好重试」的表会并入下一次合并", 4000);
    };
  });
}

/* 预览对象页签（P1-3）：指向不同的 item.data，只换指针不重拉。
   批量分析结束后，用户可以在表之间切换看每张表的字段预览。 */
function aiBatchShowItem(idx) {
  const it = aiBatch.items[idx];
  if (!it || !it.data || it.status !== "ok") return;
  aiBatch.viewIdx = idx;
  aiBatch.viewName = it.sheet;
  const box = $("#aiResult");
  if (box) box.innerHTML = renderAiBo(it.data);
  renderAiActions(it.data);
  renderSheetPanel();
}

/* 预览顶部的表切换条：只有 ≥2 张成功项时才出现（单张与今天完全一致） */
function renderBatchSwitcher() {
  const host = $("#aiBatchSwitch");
  if (!host) return;
  const okItems = aiBatch.items
    .map((it, i) => ({ it, i }))
    .filter(({ it }) => it.status === "ok" && it.data);
  if (okItems.length < 2) { host.hidden = true; host.innerHTML = ""; return; }
  host.hidden = false;
  const curName = aiBatch.items[aiBatch.viewIdx] ? aiBatch.items[aiBatch.viewIdx].sheet : "";
  host.innerHTML = `<div class="ai-batch-switch">
    <span class="hint">换一张看：</span>
    ${okItems.map(({ it, i }) => `<button type="button" class="chip-btn${(it.sheet === curName) ? " on" : ""}" data-bswitch="${i}">${esc(it.sheet)}</button>`).join("")}
  </div>`;
  $$("#aiBatchSwitch [data-bswitch]").forEach((b) => {
    b.onclick = () => aiBatchShowItem(Number(b.dataset.bswitch));
  });
}
