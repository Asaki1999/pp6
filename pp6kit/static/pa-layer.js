/* ==========================================================================
   v12 设计补丁 · 手动引入关联对象字段（pa- 层 · 交互）
   --------------------------------------------------------------------------
   用法：与 pa-layer.css 一起落地；在 index.html 里加 <script src="/static/pa-layer.js">
         并在 #plAddMask 骨架上挂事件。
   上游：docs/设计-手动引入关联对象字段-20261216.md §4.2 / §4.6

   v12 相对 v11 的改动（起因：设计文档 §4.2 的 addable 补了 objectType 键）
     1. metaText：对象字段的摘要由「对象 X」改为「指向 X」——类型列已经写了「对象」，
        同一行不重复同一个词；
     2. 不可引入行也显示定义摘要（原因为主、摘要次要）：v11 只让可引入行受益，
        不可引入的对象字段同样要看清指向哪个对象（尤其 occupied / conflict，
        用户要判断「值不值得把认领让出来」）；
     3. 搜索范围加 objectType / dictRef，占位符同步改文案；
     4. 对象字段缺 objectType 时**不静默退化**：定义列显示琥珀「指向对象未提供」，
        前后端联调期应消失（契约自检 contractIssues）；
     5. 「已引入」区块兼容结构化键（typeLabel/objectType/dictRef/length），
        旧的 type 字符串仍可用 —— 后端补键前后都能跑。

   口径（与 projlink.js 完全一致）：
     · **不复制业务规则** —— status / reason / 是否可引入全部由后端算好，
       这里只负责画与收集勾选；
     · 勾选态放内存不放 DOM：搜索过滤、全选/清空、重渲染都只认这一份；
     · 传给后端的只有「目标字段编码数组」，定义由服务端从快照取（不信任前端）。
   ========================================================================== */
window.ProjLinkAdd = (function () {
  const MAX = 50;                       // 单对象上限（与服务端校验同值）

  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));

  /* 状态 → 标签。后端给 status，这里只翻译成人话，不做判定。
   * available 用中性色：绿色按 C1 是「来自别的对象」的专属语义（.v5a-src.transplant /
   * 「已引入」区块），不能拿它去表示「可选」这种普通状态，否则语义被稀释。 */
  const STATUS = {
    available:  { cls: "",     text: "可引入" },
    already:    { cls: "",     text: "已有" },
    occupied:   { cls: "",     text: "已认领" },
    conflict:   { cls: "bad",  text: "冲突" },
    system:     { cls: "dim",  text: "系统" },
    self:       { cls: "dim",  text: "链接" },
    incomplete: { cls: "warn", text: "缺列" },
  };

  let _ctx = null;                      // 当前打开的上下文
  const _picked = new Set();            // 已选的目标字段编码
  let _query = "";                      // 搜索词
  let _ack = false;                     // 更新模式二次确认

  /* ---------------------------------------------------------------- 纯函数 */

  function statusOf(f) { return STATUS[f && f.status] || { cls: "", text: (f && f.status) || "" }; }

  function isPickable(f) { return !!f && f.status === "available"; }

  /* 对象字段判定：只认后端给的稳定枚举 typeNew，不猜 typeLabel 的中文文案
   * （typeLabel 来自 _ft.ui_label()，跨版本可能改字；projlink 内部也一律用
   * type_new == "object" 判定，见 _decide / plan_link_field）。 */
  function isObjectField(f) { return !!f && f.typeNew === "object"; }

  /* 契约自检（设计文档 §4.2）：typeNew=object 必须带 objectType。
   * 只读、不改数据、不阻断勾选 —— 缺键是后端问题，但不能让用户在看不见
   * 指向对象的情况下点头，所以要在界面上显形。 */
  function metaWarn(f) { return isObjectField(f) && !f.objectType && !f.dictRef; }

  function contractIssues(ctx) {
    return ((ctx && ctx.addable) || []).filter(metaWarn).map((f) => f.code);
  }

  /* 定义摘要：只拼后端给的键，不推断类型含义。
   * 「指向 X」而不是「对象 X」：类型列的标记已经写了「对象」，同一行不重复。 */
  function metaText(f) {
    const out = [];
    if (f.dictRef) {
      out.push(`全局字典 ${f.dictRef}` + (f.dictItemCount != null ? ` · ${f.dictItemCount} 项` : ""));
    } else if (f.objectType) {
      out.push(`指向 ${f.objectType}`);
    } else if (isObjectField(f)) {
      out.push("指向对象未提供");
    }
    if (f.length) out.push(`长度 ${f.length}`);
    if (f.tableColumnCount) out.push(`表格 · ${f.tableColumnCount} 列`);
    return out.join(" · ");
  }

  /* 搜索命中范围：字段名 / 编码 / 物理列 / 指向对象 / 全局字典编码。
   * 加后两者是因为「我要找指向 pp_user 的那个字段」是真实诉求，
   * 而对象字段的名字（合同负责人）里看不出指向谁。 */
  function matches(f, q) {
    if (!q) return true;
    const hay = [f.name, f.code, f.fieldName, f.objectType, f.dictRef]
      .filter(Boolean).join(" ").toLowerCase();
    return hay.includes(q.toLowerCase());
  }

  function availableList(ctx) { return (ctx.addable || []).filter(isPickable); }
  function blockedList(ctx) { return (ctx.addable || []).filter((f) => !isPickable(f)); }
  function pickedValid(ctx) {
    const ok = new Set(availableList(ctx).map((f) => f.code));
    return [..._picked].filter((c) => ok.has(c));
  }

  /* ---------------------------------------------------------------- 入口 */

  /* 对象块头右侧的入口按钮。
   * N = available 条数；N=0 或快照不可用时禁用，并在**下方**给可见原因
   * （title 在触摸/无鼠标下看不到）。 */
  function entryHtml(item, opts) {
    const o = opts || {};
    const target = o.targetName || "目标对象";
    const snap = o.snapshot || {};
    const avail = (item.addable || []).filter(isPickable).length;
    const added = (item.added || []).length;

    if (!item.linked) return "";                       // 未勾「关联」：入口不出现
    if (snap.status === "unavailable") {
      return `<button type="button" class="pa-btn" disabled
        title="先核对或上传${esc(target)}包"><span class="pa-n">0</span>从${esc(target)}引入字段</button>`;
    }
    if (!avail) {
      return `<button type="button" class="pa-btn" disabled
        title="${esc(target)}的字段本对象都已覆盖或不可引入">从${esc(target)}引入字段<span class="pa-n">0</span></button>`;
    }
    return `<button type="button" class="pa-btn" data-pa-open="${esc(item.objectCode)}">
      <svg class="i" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>
      从${esc(target)}引入字段<span class="pa-n">${avail}</span>${
  added ? `<span class="pa-added-tag">已引入 ${added}</span>` : ""}</button>`;
  }

  /* 入口下方的说明行：禁用原因 / 快照降级 / 跳转第 1 步 */
  function entryWhyHtml(item, opts) {
    const o = opts || {};
    const target = o.targetName || "目标对象";
    const snap = o.snapshot || {};
    if (!item.linked) return "";
    if (snap.status === "unavailable") {
      return `<div class="pa-why">需要${esc(target)}的字段快照才能引入。
        <button type="button" class="linkbtn" data-pa-goto="1">去核对或上传${esc(target)}包</button></div>`;
    }
    if (snap.status === "degraded") {
      return `<div class="pa-why warn">快照字段数偏少，清单可能不完整。</div>`;
    }
    const avail = (item.addable || []).filter(isPickable).length;
    if (!avail) {
      return `<div class="pa-why">${esc(target)}的字段本对象都已覆盖或不可引入。</div>`;
    }
    return "";
  }

  /* ---------------------------------------------------------------- 已引入 */

  /* 「已引入」行的摘要：结构化键优先（与选择器同一份 metaText），
   * 旧契约只给 type 字符串（_type_label 的中文标签）时照旧能显示。
   * 两套键都认，是为了后端补键前后都不用改前端。 */
  function addedMeta(f) {
    const parts = [];
    const label = f.typeLabel || f.type;
    if (label) parts.push(label);
    const m = metaText(f);
    if (m) parts.push(m);
    if (f.fieldName) parts.push(`物理列 ${f.fieldName}`);
    return parts.join(" · ");
  }

  function addedHtml(item) {
    const rows = item.added || [];
    if (!rows.length) return "";
    const body = rows.map((f) => `
      <div class="pa-added-row">
        <span class="pa-fname">${esc(f.name)}</span>
        <code>${esc(f.code)}</code>
        <span class="pa-fmeta">${esc(addedMeta(f))}</span>
        <button type="button" class="linkbtn danger" data-pa-remove="${esc(f.code)}"
          data-pa-object="${esc(item.objectCode)}">移除</button>
      </div>`).join("");
    return `<details class="pa-added" open>
      <summary>已引入字段 <span class="pa-added-tag">${rows.length}</span>
        <span class="pa-added-note">定义与目标对象完全一致；移除后重新解析即消失</span></summary>
      <div class="pa-added-list">${body}</div>
    </details>`;
  }

  /* ---------------------------------------------------------------- 弹窗 */

  function rowHtml(f, pickable, picked) {
    const st = statusOf(f);
    const meta = metaText(f);
    const warn = metaWarn(f) ? " warn" : "";
    if (pickable) {
      const on = picked.has(f.code);
      return `<tr class="pa-row${on ? " on" : ""}" data-pa-code="${esc(f.code)}">
        <td class="pa-col-pick"><input type="checkbox" data-pa-pick="${esc(f.code)}"
          ${on ? "checked" : ""} aria-label="引入 ${esc(f.name)}"></td>
        <td class="pa-col-name"><span class="pa-fname">${esc(f.name)}</span><code>${esc(f.code)}</code></td>
        <td class="pa-col-type"><span class="pa-tag ${esc(st.cls)}">${esc(f.typeLabel || st.text)}</span></td>
        <td class="pa-col-meta${warn}">${esc(meta)}</td>
      </tr>`;
    }
    /* 不可引入行：原因在上（要读的），定义摘要在下（次要）。
     * 摘要不是装饰 —— occupied / conflict 的对象字段，用户要判断
     * 「值不值得把认领让出来」，看不见指向谁就没法判断。 */
    return `<tr class="pa-off" aria-disabled="true">
      <td class="pa-col-pick"><input type="checkbox" disabled aria-hidden="true" tabindex="-1"></td>
      <td class="pa-col-name"><span class="pa-fname">${esc(f.name)}</span><code>${esc(f.code)}</code></td>
      <td class="pa-col-type"><span class="pa-tag ${esc(st.cls)}">${esc(st.text)}</span></td>
      <td class="pa-col-meta">
        <span class="pa-reason">${esc(f.reason || "不可引入")}</span>
        ${meta ? `<span class="pa-meta-sub${warn}">${esc(meta)}</span>` : ""}
      </td>
    </tr>`;
  }

  function groupRow(title, count, right) {
    return `<tr class="pa-group"><th colspan="4">${esc(title)}（${count}）
      <span class="pa-group-r">${right || ""}</span></th></tr>`;
  }

  /* 弹窗主体。st = { picked:Set, query, ack } —— 纯函数：
   * 实时弹窗传当前内存态，静态快照/探针传任意态，两边共用同一份渲染。 */
  function bodyHtml(ctx, st) {
    const picked = (st && st.picked) || _picked;
    const query = st && st.query != null ? st.query : _query;
    const ack = st && st.ack != null ? st.ack : _ack;
    const avail = availableList(ctx).filter((f) => matches(f, query));
    const blocked = blockedList(ctx).filter((f) => matches(f, query));
    const totalAvail = availableList(ctx).length;

    const alerts = [];
    if (ctx.error) {
      alerts.push(`<div class="pa-alert bad" role="alert">
        <svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
          stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16.5v.5"/></svg>
        <div><b>引入失败：${esc(ctx.error)}</b><br>勾选已保留，调整后可直接重试。</div>
      </div>`);
    }
    if (ctx.updateMode) {
      alerts.push(`<div class="pa-alert warn">
        <svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
          stroke-linecap="round"><path d="M12 4 3 20h18L12 4Z"/><path d="M12 10v4M12 17v.5"/></svg>
        <div><b>该对象在系统里已存在。</b>引入字段会新增物理列（ALTER TABLE），导入后不能自动回退。
          <div class="pa-alert-acts">
            <label><input type="checkbox" data-pa-ack ${ack ? "checked" : ""}>我已知晓，新增物理列</label>
          </div>
        </div>
      </div>`);
    }
    if (ctx.snapshot && ctx.snapshot.status === "degraded") {
      alerts.push(`<div class="pa-alert">快照字段数偏少，清单可能不完整。</div>`);
    }

    const bar = `<div class="pa-bar">
      <div class="pa-search">
        <svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
          stroke-linecap="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
        <input type="search" data-pa-search value="${esc(query)}"
          placeholder="搜索字段名、编码或指向对象" aria-label="搜索字段名、编码或指向对象">
      </div>
      <span class="pa-count${picked.size > MAX ? " over" : ""}" aria-live="polite">
        已选 <b>${picked.size}</b> / 可引入 <b>${totalAvail}</b></span>
    </div>`;

    if (!avail.length && !blocked.length) {
      return `${alerts.join("")}${bar}<div class="pa-fields"><div class="pa-empty">
        <b>没有匹配的字段</b>换个关键词，或清空搜索看全部。
        <div><button type="button" class="linkbtn" data-pa-clear>清空搜索</button></div>
      </div></div>`;
    }

    const rows = [];
    if (avail.length) {
      rows.push(groupRow("可引入", avail.length,
        `<button type="button" class="linkbtn" data-pa-all>全选</button>
         <button type="button" class="linkbtn" data-pa-none>清空</button>`));
      rows.push(avail.map((f) => rowHtml(f, true, picked)).join(""));
    }
    if (blocked.length) {
      rows.push(groupRow("不可引入", blocked.length, "灰色行不可勾选，原因见右列"));
      rows.push(blocked.map((f) => rowHtml(f, false, picked)).join(""));
    }

    return `${alerts.join("")}${bar}
      <div class="pa-fields"><table>
        <colgroup><col class="pa-col-pick"><col class="pa-col-name">
          <col class="pa-col-type"><col class="pa-col-meta"></colgroup>
        <thead><tr><th class="pa-col-pick"></th><th>字段</th><th>类型</th><th>定义 / 原因</th></tr></thead>
        <tbody>${rows.join("")}</tbody>
      </table></div>`;
  }

  /* 页脚状态。st = { picked, ack }，与 bodyHtml 同一份入参口径。 */
  function footState(ctx, st) {
    const picked = (st && st.picked) || _picked;
    const ack = st && st.ack != null ? st.ack : _ack;
    const n = picked.size;
    const over = n > MAX;
    const needAck = !!ctx.updateMode && !ack;
    if (over) {
      return { disabled: true, text: `引入 ${n} 个字段`,
        note: `一次最多引入 ${MAX} 个字段，请分批（当前已选 ${n}）`, bad: true };
    }
    if (!n) {
      return { disabled: true, text: "引入 0 个字段", note: "勾选要引入的字段", bad: false };
    }
    if (needAck) {
      return { disabled: true, text: `引入 ${n} 个字段`, note: "先勾选上方的确认项", bad: false };
    }
    return { disabled: false, text: `引入 ${n} 个字段`,
      note: `引入的字段定义与「${ctx.targetName || "目标对象"}」完全一致`, bad: false };
  }

  function renderBody() {
    const body = document.getElementById("plAddBody");
    if (!body || !_ctx) return;
    const scroll = body.scrollTop;
    body.innerHTML = bodyHtml(_ctx);
    body.scrollTop = scroll;
    const s = footState(_ctx);
    const go = document.getElementById("plAddGo");
    const note = document.getElementById("plAddFootNote");
    if (go) { go.textContent = s.text; go.disabled = s.disabled; }
    if (note) { note.textContent = s.note; note.className = `pa-foot-note${s.bad ? " bad" : ""}`; }
  }

  function headText(ctx) {
    const snap = (ctx && ctx.snapshot) || {};
    return {
      title: `从「${(ctx && ctx.targetName) || "目标对象"}」引入字段到「${(ctx && (ctx.objectName || ctx.objectCode)) || ""}」`,
      sub: `目标对象：${(ctx && ctx.targetCode) || "-"}`
        + ` · 字段快照：${snap.label || "无"}${snap.date ? ` ${snap.date}` : ""}`,
    };
  }

  function openPicker(ctx) {
    _ctx = ctx || _ctx;
    if (!_ctx) return;
    _query = "";
    _ack = false;
    // 失败重开时保留勾选：ctx.keepPicked 由调用方决定
    if (!_ctx.keepPicked) _picked.clear();
    else _picked.clear(), (_ctx.keepCodes || []).forEach((c) => _picked.add(c));
    const mask = document.getElementById("plAddMask");
    const title = document.getElementById("plAddTitle");
    const sub = document.getElementById("plAddSub");
    const h = headText(_ctx);
    if (title) title.textContent = h.title;
    if (sub) sub.textContent = h.sub;
    renderBody();
    if (mask) mask.hidden = false;
    document.body.classList.add("pl-modal-open");
    const first = document.querySelector("#plAddBody [data-pa-search]");
    if (first && first.focus) first.focus();
  }

  function closePicker() {
    const mask = document.getElementById("plAddMask");
    if (mask) mask.hidden = true;
    document.body.classList.remove("pl-modal-open");
  }

  /* 交给 app.js：{ 对象编码: [目标字段编码, ...] } */
  function collect() {
    if (!_ctx) return {};
    return { [_ctx.objectCode]: pickedValid(_ctx) };
  }

  function reset() { _ctx = null; _picked.clear(); _query = ""; _ack = false; }

  /* ---------------------------------------------------------------- 事件 */

  /* 一次性委托绑定：挂在 document 上，弹窗重渲染不会丢事件 */
  function bind() {
    if (bind._done) return;
    bind._done = true;
    document.addEventListener("click", (e) => {
      const t = e.target;
      if (!t || !t.closest) return;
      const row = t.closest("tr.pa-row");
      if (row && !t.closest("[data-pa-search]")) {
        const code = row.getAttribute("data-pa-code");
        if (_picked.has(code)) _picked.delete(code); else _picked.add(code);
        renderBody();
        return;
      }
      if (t.closest("[data-pa-all]")) {
        availableList(_ctx).filter((f) => matches(f, _query))
          .forEach((f) => _picked.add(f.code));
        renderBody(); return;
      }
      if (t.closest("[data-pa-none]")) { _picked.clear(); renderBody(); return; }
      if (t.closest("[data-pa-clear]")) { _query = ""; renderBody(); return; }
      if (t.closest("#plAddClose") || t.closest("#plAddCancel")) { closePicker(); return; }
    });
    document.addEventListener("input", (e) => {
      const t = e.target;
      if (t && t.matches && t.matches("[data-pa-search]")) {
        _query = t.value || "";
        const pos = t.selectionStart;
        renderBody();
        const again = document.querySelector("#plAddBody [data-pa-search]");
        if (again) { again.focus(); try { again.setSelectionRange(pos, pos); } catch (_) { /* search 型可能不支持 */ } }
      }
    });
    document.addEventListener("change", (e) => {
      const t = e.target;
      if (t && t.matches && t.matches("[data-pa-ack]")) { _ack = !!t.checked; renderBody(); }
    });
    document.addEventListener("keydown", (e) => {
      const mask = document.getElementById("plAddMask");
      if (e.key === "Escape" && mask && !mask.hidden) closePicker();
    });
  }

  return {
    MAX, entryHtml, entryWhyHtml, addedHtml,
    openPicker, closePicker, collect, reset, bind,
    // 纯函数：静态快照 / 探针 / 设计稿画廊共用同一份渲染
    bodyHtml, footState, headText, metaText, statusOf, isPickable, matches,
    // 契约相关：对象字段判定 / 缺键自检 / 「已引入」摘要
    isObjectField, metaWarn, contractIssues, addedMeta,
  };
})();
