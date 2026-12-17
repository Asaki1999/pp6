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
};

/* ---------------- 本地存储：全存或全不存 ---------------- */
function aiBatchSave() {
  try {
    if (!window.localStorage) return { ok: false, reason: "浏览器不支持本地存储" };
    const payload = {
      ts: Date.now(),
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
    return aiBatch.inventory;
  } catch (err) {
    aiBatch.listError = String(err.message || err);
    aiBatch.inventory = [];
    aiBatch.loaded = false;
    return [];
  }
}

/* 选哪几张 → items（保留已有的成功结果，别让用户重跑一遍） */
function aiBatchSyncItems() {
  const old = new Map(aiBatch.items.map((it) => [it.sheet, it]));
  const next = [];
  aiBatch.selected.forEach((name) => {
    const prev = old.get(name);
    if (prev) next.push(prev);
    else next.push({ sheet: name, status: "pending", error: "", conflict: false, data: null });
  });
  aiBatch.items = next;
  if (aiBatch.viewIdx >= aiBatch.items.length) aiBatch.viewIdx = aiBatch.items.length - 1;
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
  aiBatch.abort = new AbortController();
  renderSheetPanel();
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
      renderSheetPanel();
      aiBatchSave();
    }
  } finally {
    aiBatch.running = false;
    aiBatch.abort = null;
    renderSheetPanel();
  }
  const s = aiBatchSummary();
  if (s.ok || s.failed) {
    toast(`分析完成：成功 ${s.ok} 张` +
      (s.failed ? `，失败 ${s.failed} 张` : "") +
      (s.skipped ? `，未跑 ${s.skipped} 张` : ""), 5000);
  }
  // 有成功的结果 → 预览第一张，并给出「合并为底稿」入口
  const firstOk = aiBatch.items.findIndex((it) => it.status === "ok" && it.data);
  if (firstOk >= 0) aiBatchShowItem(firstOk);
  renderBatchFoot();
}

/* 批量结果页脚：成功/失败/未跑 三个数字（恒等式）+ 合并按钮。
   挂在 #aiResult 之后（由 app.js 的 renderAiActions 末尾调用）。 */
function renderBatchFoot() {
  const box = $("#aiBatchFoot");
  if (!box) return;
  if (!aiBatch.items.some((it) => it.status === "ok" || it.status === "failed")) {
    box.hidden = true; box.innerHTML = ""; return;
  }
  const s = aiBatchSummary();
  const failedRows = aiBatch.items.filter((it) => it.status !== "ok");
  box.hidden = false;
  box.innerHTML = `<div class="ai-batch-foot">
    <div class="ai-batch-sum">
      <b>成功 ${s.ok} · 失败 ${s.failed} · 未跑 ${s.skipped}</b>
      <span class="hint">共 ${s.total} 张勾选的表</span>
    </div>
    ${failedRows.length ? `<ul class="ai-batch-fail-list">${failedRows.map((it) =>
      `<li>「${esc(it.sheet)}」：${esc(it.error || "未完成")}</li>`).join("")}</ul>` : ""}
    <div class="ai-batch-act">
      <button type="button" class="btn primary sm" id="aiBatchApply"
        ${s.ok ? "" : "disabled"}>合并为底稿（${s.ok} 张）</button>
    </div>
  </div>`;
  const btn = $("#aiBatchApply");
  if (btn) btn.onclick = () => applyAiBoBatch({ thenBuild: false });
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
  return aiBatch.items
    .filter((it) => it.status === "ok" && it.data && it.data.bo)
    .map((it) => ({ sheet: it.sheet, bo: it.data.bo, form: it.data.form,
                    list: it.data.list }));
}

async function applyAiBoBatch({ thenBuild = false } = {}) {
  const items = aiBatchApplyItems();
  if (!items.length) { toast("没有分析成功的表可合并"); return false; }
  const s = aiBatchSummary();
  const skippedNames = aiBatch.items
    .filter((it) => it.status !== "ok")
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
    if (thenBuild) { const b = $("#btnToPack"); if (b) b.textContent = "核对完成，去出包 →"; }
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
  const progress = s.ok + s.failed + s.skipped + s.running;
  const total = s.total || selN;
  const est = aiBatchEstimate(selN);
  box.innerHTML = `
    <div class="ai-sheetlist-head">
      <span class="ai-sheetlist-title">这个文件里有 <b>${list.length}</b> 张表</span>
      <span class="hint">已选 ${selN} / ${list.length} 张</span>
      <span class="grow"></span>
      <button type="button" class="linkbtn" id="sbAll">全选</button>
      <button type="button" class="linkbtn" id="sbNone">全不选</button>
    </div>
    <div class="ai-sheet-search"><input id="sbSearch" type="search" placeholder="按表名筛选…"></div>
    <div class="ai-sheetlist" id="sbList">${rows}</div>
    ${aiBatch.emptyCount ? `<div class="hint ai-sheet-empty">另有 ${aiBatch.emptyCount} 张空表未列出</div>` : ""}
    ${aiBatch.notices.length ? `<div class="ai-batch-notices">${aiBatch.notices.map((n) => `<div>· ${esc(n)}</div>`).join("")}</div>` : ""}
    <div class="ai-batch-bar">
      ${aiBatch.running
        ? `<span class="ai-batch-progress"><span class="spinner"></span>已完成 ${progress} / ${total}${est ? ` · 预计还需 ${est}` : ""}</span>
           <button type="button" class="btn ghost sm" id="sbStop">停止</button>`
        : `<span class="ai-batch-progress">${s.ok ? `成功 ${s.ok} 张` : ""}${s.failed ? ` · 失败 ${s.failed} 张` : ""}${s.skipped ? ` · 未跑 ${s.skipped} 张` : ""}</span>
           <button type="button" class="btn ghost sm" id="sbRun">${s.ok || s.failed || s.skipped ? "继续未完成的表" : "开始分析"}</button>`}
    </div>
    ${!aiBatch.running && (s.failed || s.skipped) ? `<div class="ai-batch-failed">
      ${aiBatch.items.filter((it) => it.status !== "ok").map((it) => `
        <div class="ai-batch-fail-row">
          <span>「${esc(it.sheet)}」${it.conflict ? "因撞编码被跳过" : (it.status === "skipped" ? "未跑" : "失败")}：${esc(it.error || "")}</span>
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
  host.innerHTML = `<div class="ai-batch-switch">
    <span class="hint">换一张看：</span>
    ${okItems.map(({ it, i }) => `<button type="button" class="chip-btn${i === aiBatch.viewIdx ? " on" : ""}" data-bswitch="${i}">${esc(it.sheet)}</button>`).join("")}
  </div>`;
  $$("#aiBatchSwitch [data-bswitch]").forEach((b) => {
    b.onclick = () => aiBatchShowItem(Number(b.dataset.bswitch));
  });
}
