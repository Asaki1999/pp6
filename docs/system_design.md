# PP6 Studio · 多对象批量导出 zip —— 系统设计与任务分解

> 架构师：高见远（software-architect）
> 输入：产品经理许清楚的增量 PRD（多表 Excel → 一次分析 → 一次核对 → 一个导入包）
> 代码基线：`5fec43b`（条目清单型规格表识别器）
> 边界：本文只做设计与任务分解，**未改动任何产品代码**。
> 配套图：`docs/system_design.class.mermaid`、`docs/system_design.sequence.mermaid`
> （**没有覆盖**仓库里已有的 `docs/class-diagram.mermaid` / `docs/sequence-diagram.mermaid`——那两份属于 2026-11-12「zip 相关功能」增量，覆盖会毁掉既有文档。）

---

## 0. 结论摘要（8 行）

1. **批量分析走前端逐张串行**（同意 PM）：后端**不**新增批量分析接口。天然拿到中断 / 续跑 / 单张失败隔离 / 进度，且服务端不留长任务。
2. **对象级筛选新增独立请求头 `X-Objects`**（JSON 数组，percent-encoded），在 `webui.build_zip()` 里调**新增**的 `builder.slice_by_objects()`，与 `slice_by_mode()` 同层；**绝不复用** `X-Object-Scope` 三档语义；`build()` / `_pack_all()` 一行不改。
3. **合并底稿**：`ai_apply_bo()` 扩展出 `items: [{sheet,bo,form,list,valueSources}]`，把现有单对象主体抽成 `_apply_ai_item()` 循环调用；`template.build_workbook()` 本来就支持多对象，**不用改**。
4. **26 次重复读整本工作簿**：新增 `ai_sheet._parse_workbook()` 进程内缓存（key = sha1(data)，最多 2 份）+ 新增轻量接口 `POST /api/ai/sheet/list`（零模型调用，只出清单）。`summarize()` 输出必须逐字不变（加回归用例锁死）。
5. **冲突串联**：撞库 → 单张失败（既有文案）；批内对象编码重复 → 剔除后者 + `X-Apply-Skipped` 指明与哪张撞；表单/列表/数据集 key 撞车 → 合并前预检加对象编码后缀 + 提示（不等到 `builder` 报错）；字典 key → 新增 `avoid_dict_key_clash_batch()` 跨对象共享 `used`；`crossDupes` 由清单接口一次给出，结果页汇总「会建成两个字段」。
6. **默认只勾第一张**（与今天一致）；**全选必须显式点**；N≥2 才做成本确认。
7. **与 PM 的两处关键分歧**：① 第 3 步对象区**默认全选但不发 `X-Objects` 头**（只有用户动过才发），这样老行为逐字节不变；② 带 `X-Objects` 时**对切片后的 project 校验**，未勾选对象的错误不该挡住整批（`slice_by_mode` 保持「整份校验」不变）。
8. **不加任何第三方依赖**；回归编号从 **BO90 / WEB62 / BLD27** 起（已核实最大值 BO89 / WEB61 / BLD26）。

---

## Part A · 系统设计

### 1. 实现方案与关键取舍

#### 1.1 难点与选型

| 难点 | 结论 | 理由 |
|---|---|---|
| 26 张表 × 每张约 3 次模型调用 | 前端串行 + 进度 + 停止 + 续跑 | 单张失败隔离在「一张一个请求」时是白送的；服务端长任务要额外做任务表/轮询/SSE，PRD P1-1 明确「不做服务端长任务」 |
| 26 次请求每次重传文件 + 重解析整本工作簿 | 进程内解析缓存 + 轻量清单接口 | 解析是纯函数（`data` 字节 → parsed/inventory/notices），缓存不改变任何输出；清单只解析一次 |
| 出包端不能改 | 新增 `slice_by_objects()`，与 `slice_by_mode()` 同层 | `build()` / `_pack_all()` 保持原样，条目跨目录连续编号的既有行为不动 |
| 合并 N 个对象进一份模板 Excel | 抽 `_apply_ai_item()` 循环 + 合并前预检 | `template.sheet_data()` 已经是「遍历 `proj.bos` 逐个 append」，多对象天然支持 |
| 跨对象 key 撞车会让 `builder` 直接报错、整批出不来 | 合并**前**预检，加对象编码后缀 + 提示 | PRD 风险 5；`validate` 与 `builder._check_template_keys` 都是「error 即整批中止」 |
| 老行为不能回退 | 所有新通道都是「缺省即旧行为」 | 不带 `items` → 走旧 `bo/form/list`；不带 `X-Objects` → 不筛选；`state.objPickTouched=false` → 不发头 |

**技术栈**：不新增任何框架/依赖。前端仍是原生 JS（`app.js`），后端仍是 Python + openpyxl（已在 `requirements.txt`）。架构模式沿用现有的「后端 view model + 前端零业务规则」：判据只放后端一处（如对象切片规则只在 `builder._slice_project` 一处）。

#### 1.2 决策 D1：前端串行 vs 后端批量接口

**结论：前端逐张调既有 `POST /api/ai/sheet?sheet=…`，后端不新增批量分析接口。**

| 维度 | 前端串行（采用） | 后端批量接口 |
|---|---|---|
| 中断 | `AbortController` 直接断当前请求，停止后不再发起新调用 | 需要任务表 + 取消端点 + 轮询 |
| 续跑 | 浏览器本地保存已完成清单，刷新后只跑失败/未跑 | 需要服务端会话存储，PRD 明确不做 |
| 单张失败隔离 | 一张一个请求，天然隔离 | 需要在服务端循环里自己 catch 并逐张记账 |
| 进度 | 每张返回即刷新一行 + 顶部汇总 | 需要 SSE 或轮询 |
| 服务端改动 | **零**（`/api/ai/sheet` 一行不改） | 新增接口 + 状态机 + 并发控制 |
| 代价 | 26 次 HTTP + 26 次重传文件字节 | 一次请求 |

代价可接受：本地回环 HTTP，文件几百 KB ~ 几 MB；重解析由 D4 的缓存消掉。**唯一需要额外处理的是「26 次 `objects.ensure()` / `code_taken()` 会各拉一次 `iform_bo_def`」——只读查询，符合硬约束，26×2 次毫秒级查询不构成风险。**

补充：`analyzeSheet()` 单张老路保留，内部把 fetch 段抽成 `analyzeOnce(file, sheet, hint, signal)`，老调用与批量调用共用同一个函数 → 单张行为逐字不变。

#### 1.3 决策 D2：对象级筛选落在哪一层

**结论：新增请求头 `X-Objects`（percent-encoded JSON 字符串数组），在 `webui.build_zip()` 内、projlink 对齐之后 / `validate` 之前，调用新增的 `builder.slice_by_objects()`。**

```python
# pp6kit/builder.py（新增；slice_by_mode 一行不改，只把它的函数体抽成 _slice_project）
def _slice_project(project: Project, keep: list) -> Project:
    """slice_by_mode 与 slice_by_objects 共用的连带规则（纯提取，行为不变）。"""
    codes = {b.code for b in keep}
    tables = {(b.tbl_name or "").lower() for b in keep if b.tbl_name}
    out = copy.copy(project)
    out.bos = keep
    out.forms = [f for f in project.forms if f.bo_code in codes]
    form_keys = {f.key for f in out.forms}
    out.lists = [l for l in project.lists if l.bo_code in codes]
    out.datasets = [
        d for d in project.datasets
        if (d.from_table or "").lower() in tables or (d.from_table or "") in codes
    ]
    out.workflows = [w for w in project.workflows if w.bo_code in codes]
    out.form_scripts = {k: v for k, v in project.form_scripts.items() if k in form_keys}
    return out


def slice_by_objects(project: Project, codes: list[str]) -> Project:
    """按对象编码切一刀：只留这些对象及其表单/列表/数据集/流程/表单脚本。

    与 slice_by_mode 的差别只有「keep 怎么算」；连带规则完全共用，
    少带一样导入端就会报「找不到对象」。
    编码不在本份 Excel 里 → 抛 ValueError（不静默丢）。
    """
    want = {str(c).strip() for c in codes if str(c).strip()}
    have = {b.code for b in project.bos}
    missing = sorted(want - have)
    if missing:
        raise ValueError("这份 Excel 里没有这些对象：" + "、".join(missing))
    keep = [b for b in project.bos if b.code in want]      # 保持 Excel 原始顺序
    return _slice_project(project, keep)
```

> ⚠ `slice_by_mode` 里 `out.workflows = [...] if flow else []` 的「普通侧不带流程」语义**不能**被 `_slice_project` 吃掉：抽公共函数时，`slice_by_mode` 保留 `out.workflows = [...] if flow else []` 这一行覆盖，公共函数里给的是「按 codes 过滤」。回归用例 BLD27 专门锁这一点。

`webui.build_zip()` 的改动（新增**最后一个**关键字参数，位置在 `workflow_all` 之后，**不改变现有位置参数顺序**）：

```python
def build_zip(data, codes=None, relations_header=None, object_scope="all",
              projlink_header=None, workflow_all=False,
              objects_header: str | None = None):        # ← 新增
    ...
    # （既有）relations → projlink 对齐，顺序不动
    sel = _parse_objects_header(objects_header)          # None = 不筛选（老行为）
    if sel is not None:
        from .builder import slice_by_objects
        proj = slice_by_objects(proj, sel)
        if not proj.bos:
            raise ValueError("没有勾选任何对象：请在对象区至少勾一个对象")
    issues = [Issue("error", "读取", e) for e in read_errors] + validate(proj)
    ...
    # （既有）scope in ("plain","workflow") → slice_by_mode，顺序不动
```

路由层（`/api/build`）新增：

```python
body, name = build_zip(source, _codes(self.headers),
                       _relations_header(self.headers),
                       _object_scope(self.headers),
                       _projlink_header(self.headers),
                       _workflow_all(self.headers),
                       _objects_header(self.headers))     # ← 新增
```

`_objects_header(headers)`：取 `X-Objects`，`%` 存在则 `unquote`（与 `_projlink_header` 同口径，因为对象编码可能被前端 encodeURIComponent）。头非法（不是 JSON 数组 / 元素不是字符串）→ 抛 `ValueError` → 路由层统一 400，**不静默当成没勾**。

zip 报告（`X-Build-Report` 与 zip comment）新增一行：`对象筛选: 3 / 26`，让用户一眼确认「包里对象数 = 勾选数」。

**为什么不复用 `X-Object-Scope`**：那是「按选择模式分普通/流程」的语义，三档枚举，装不下「任意对象子集」；混用会出现「两个头都带、谁优先」的口径问题（`X-Project-Link` 当年就因为 `X-Align` 并存踩过）。两者正交：都带时**先按对象切、再按模式切**。

**为什么在 `validate` 之前切**（与 `slice_by_mode` 不同）：判据 2 要求「未勾选对象不留任何残留条目」；若先整份校验，未勾选对象的错误会挡住整批，用户勾 3 个却因为第 20 个对象有错而出不来包。预览页（`/api/parse`）仍按整份 Excel 校验，用户看得到全部问题。**PM 2026-12-17 已拍板采用此方案**，但要求配套三条护栏（见 §9.2 / §9.3 / §9.4）——缺任何一条，这个设计在界面上就落地不了。

#### 1.4 决策 D3：合并 N 个对象写一份模板 Excel

现有写模板的代码在 `pp6kit/template.py::sheet_data()` + `build_workbook()`，调用点在 `pp6kit/webui.py::ai_apply_bo()`（第 2869 行 `wb = build_workbook(proj)`）。

**关键事实（已读代码确认）**：`sheet_data()` 是「`for bo in proj.bos:` 逐个 append 到 `S_BO` / `S_FIELD` / `S_TABLE_COL`，再 `for form in proj.forms`、`for lst in proj.lists`、`for ds in proj.datasets`」——**本来就是多对象形状**，所以合并不需要改 `template.py` 一行。

改动全在 `webui.py`：

1. **抽取**：把 `ai_apply_bo()` 里「`data = payload.get("bo")` → 构造 `Bo` / `BoField` → 链接字段 → `_apply_source_configs` → 表单 → 列表」这一大段，抽成
   ```python
   def _apply_ai_item(proj: Project, item: dict, ctx: ApplyCtx) -> Bo
   ```
   `ctx` 持有 `link_target` / `link_decisions` / `notices` / `src_cfgs`，避免每张表重解一次决策头。
   ⚠ 抽取时**保留全部既有注释与顺序**：`inject_link` 的「范式链接字段摘出去按 sn=max+1 重注入」、`src_of` 的「dic 一律用 `dict_key()`，绝不采信 `object_type`」、详情表单补张、`valueSources` 的「`is not None` 才走」判据——这些是历史 bug 的修复点，一条都不能丢。
2. **入口扩展**：
   ```python
   items = payload.get("items")
   if items is None:                       # 老调用：单对象，行为逐字不变
       items = [{"sheet": "", "bo": payload.get("bo"),
                 "form": payload.get("form"), "list": payload.get("list"),
                 "valueSources": payload.get("valueSources")}]
   ```
   `items` 存在时以它为准，顶层 `bo/form/list` 忽略。
3. **逐个撞库闸**（不能只靠分析阶段）：`objects.code_taken(bo.code)` 命中 → **该张按「单张失败」处理**（PM 2026-12-17 拍板，**不整批 400**）：从 `items` 里剔除，记进 `X-Apply-Skipped`（`{sheet, reason: code_conflict_message(hit)}`），其余对象继续合并。理由：26 张跑 5~10 分钟、模型调用已经花钱，因为一张撞库把 24 张成功结果一起丢掉不可接受；这与 P0-3「单张失败隔离」是同一条原则。
   - 汇总区必须**指名道姓**：「因与「X」撞编码被跳过」，不写「有 1 张失败」。
   - 出路沿用 `code_conflict_message` 的「请换一个编码」口径；失败那张必须能**改编码后单张重试**（见 §9.5）。
   - **不做自动合并**：两张表生成同名对象但字段不同，也保持「后者失败 + 提示」——合并是用户决定的事。
4. **合并前预检 `_precheck_batch(proj, items)`**（新增）——在 `build_workbook()` 之前跑：

   | 冲突 | 处理 | 提示 |
   |---|---|---|
   | 批内对象编码重复 | **剔除后者**，`skipped` 里记 `{sheet, reason:"对象编码 X 与第 k 张「表名」重复"}` | `X-Apply-Skipped` + 顶部汇总，**指名道姓** |
   | 表单 key 重复（含 `create_{code}` / 详情表单） | 后者加 `_{bo.code}` 后缀，仍撞则 `_2`、`_3` | notice：`表单 key「X」与「表名」撞车，已改成 Y` |
   | 列表 key 重复 | 同上 | notice |
   | 数据集 / 值来源 key 重复（含 `ensure_self_value_sources` 会生成的 `{code}_value`） | 同上 | notice |
   | 字典 key 撞车（库内 + 批内） | `ai_sheet.avoid_dict_key_clash_batch(proj.bos)` | 既有文案口径 |
   | 对象 0 字段 | 剔除 + skipped | `X-Apply-Skipped` |
   | 预检后仍无法消解 | 抛 `ValueError` → 400，**绝不静默覆盖** | — |

   ⚠ **改名后必须先归一化派生 key**：`builder.normalize_derived_keys(project)`（`builder.py` 第 820 行）已经把「对象编码改了之后，表单/列表 key 还带着旧编码」这件事处理掉了（并会改掉以表单 key 为外键的控件/隐藏规则/脚本/对象 options/流程节点）。用户在前端改编码后重新合并时，**先调它再跑冲突检查**，否则预检会按旧 key 判冲突。

   为什么必须预检：`validate` 里「表单key 重复 / 列表key 重复 / 数据集key 重复 / 对象编码重复」都是 `error`，`builder._check_template_keys` 直接 `raise ValueError` —— 不预检就是「整批出不来」（PRD 风险 5）。
5. **文件名**（不与单对象命名混淆）：
   - N=1 → `PP6-{对象名}.xlsx`（**逐字不变**）
   - N≥2 → `PP6-批量{N}个对象-{YYYYMMDD-HHMM}.xlsx`（用 `builder.safe_filename` 清洗）
6. **提示通道**：响应是二进制 xlsx，HTTP 那条路没有提示位 → 新增两个响应头（与既有 `X-Build-Report` 同模式）：
   - `X-Apply-Notices`：percent-encoded JSON 字符串数组
   - `X-Apply-Skipped`：percent-encoded JSON 数组 `[{sheet, reason}]`
   同时写进 `applog`（与既有 `src_notices` 的落日志口径一致）。

#### 1.5 决策 D4：26 张表重复读整本工作簿

**结论：两者都做（互补）。**

1. **新增轻量接口 `POST /api/ai/sheet/list`**（零模型调用）：
   - `ai_sheet.inventory(data) -> dict`：复用现有解析循环，只返回 `{inventory, sheetCount, crossDupes, notices, emptyCount}`，**不做 pick、不调模型**。
   - 路由：`elif self.path.split("?")[0] == "/api/ai/sheet/list": self._json(ai_sheet_list(self._body()))`
   - 注意 `/api/ai/sheet` 用的是 `self.path.startswith(...)`，**新路由必须写在它前面**，否则会被吞掉。
   - `notices` 这里返回**全部 sheet** 的读表提示（清单页要能标出哪张表被截断）；单张分析仍只返回被选中那张的提示（不变）。
2. **新增进程内解析缓存**（真正解决 26×26 次解析）：
   ```python
   _PARSE_CACHE: dict[str, dict] = {}      # sha1(data) -> 解析结果
   _PARSE_CACHE_MAX = 2

   def _parse_workbook(data: bytes) -> dict:
       key = hashlib.sha1(data).hexdigest()
       hit = _PARSE_CACHE.get(key)
       if hit: return hit
       ... # 现有 for ws in wb.worksheets 循环原样搬进来
       if len(_PARSE_CACHE) >= _PARSE_CACHE_MAX:
           _PARSE_CACHE.pop(next(iter(_PARSE_CACHE)))
       _PARSE_CACHE[key] = got
       return got
   ```
   `summarize(data, only)` 改成 `p = _parse_workbook(data)` + **原样的 pick / notices 过滤逻辑**；`inventory(data)` 只读 `p`。
   **纯函数缓存，输出必须逐字不变** → 加回归用例：同一份 data 连续调两次 `summarize()`（第二次命中缓存），断言两次结果 `==`；再断言 `only` 不同的两次调用互不污染。
   内存：26 张表的 parsed 结构量级 MB 级，上限 2 份，可接受。

#### 1.6 决策 D5：批量场景下四个冲突/识别点怎么串

| 点 | 批量下的串法 |
|---|---|
| `objects.code_taken`（撞库） | **分析阶段逐张拦**（`ai_from_sheet` 既有逻辑，抛 `ValueError` → 400 → 前端把这一张标 `failed`，用既有撞库文案）；**合并阶段再拦一次**（逐个查，命中 → 整批 400，文案带对象名/表名）。不静默丢。 |
| 批内对象编码重复 | 分析阶段不拦（两张表各自都成功）；**合并阶段** `_precheck_batch` 剔除后者，`X-Apply-Skipped` 指明与哪一张撞；前端汇总「成功 N · 失败 M · 未跑 K」并逐条列出。 |
| `_avoid_dict_key_clash`（字典 key） | 单张路径**不动**。新增 `avoid_dict_key_clash_batch(bos)`：`existing = objects.dics()` ∪ `used`（**跨对象共享**），按对象顺序逐个处理；命中则 `f.object_type = f"{bo.code}_{key}"`（仍撞则加序号）+ 既有文案。合并阶段对 `proj.bos` 调一次。 |
| `cross_sheet_dupes`（跨表重复字段） | 清单接口一次返回全量 `crossDupes`（`summarize` 本来就对**全部 parsed** 算，不受 `only` 影响）；前端在表清单面板与结果页顶部汇总展示，文案：「这 3 组字段很像，可能会建成两个字段」。**不自动合并**（解析层不替用户判断）。 |
| `relations.analyze`（关系识别） | P1-4：新增 `POST /api/ai/relations/batch`，body `{items:[成功项]}` → 内部 `ai_apply_bo({items}, probe={})` 拿到完整 `proj`（**probe 模式已存在**，不落 Excel）→ `relations.analyze(proj)`。因为 `proj` 里有本批次全部对象，对象 A 的字段指向对象 B 时会被识别为关联对象，而不是「对象库中不存在」。单张路径不变（`ai_from_sheet` 里仍是单 bo 的 `_rel_proj`）。 |

#### 1.7 前端状态机与续跑

```js
// 状态机（每张表一行）
// pending ──开始──▶ running ──成功──▶ ok
//                        └──失败──▶ failed ──重试──▶ running
// pending ──停止/未跑──▶ skipped ──继续──▶ running
// ok 不重跑（除非用户显式「重新分析这张表」）

state.aiBatch = {
  v: 1,
  batchId: "20261217-153012-ab12",
  fingerprint: `${name}|${size}|${lastModified}`,   // 同一文件判定
  fileName, createdAt, hint,
  running: false, aborted: false, ctl: null,
  items: [{ sheet, kind, fieldCount, title,
            status: "pending"|"running"|"ok"|"failed"|"skipped",
            data: null, error: "", seconds: 0, startedAt: 0, finishedAt: 0 }],
};
state.pickedSheets = new Set();     // 勾选的表名（默认只有第一张）
state.sheetFilter = "";             // 表名关键字
state.aiObjIdx = 0;                 // 预览当前对象页签（P1-3）
state.pickedObjects = new Set();    // 第 3 步对象区
state.objPickTouched = false;       // 用户动过对象区才发 X-Objects
```

**「触碰」口径（PM 2026-12-17 拍板，只有两态，不引入第三态）**
- **显式点「全选」也算触碰** → 发 `X-Objects`（值 = 全部对象编码）。
- **「全不选」也发头** → 空选必须**禁用主按钮**（`#btnPack` / `#btnPackTop` / `#btnFlowXml`），不能发出一个空包。
- 语义只有「动过 / 没动过」两态，**不存在「显式全选但不发头」**。
- **硬断言**：发头全选（`X-Objects` = 全部对象）产出的 zip 与不发头**逐字节一致**（含 zip comment）→ 因此「对象筛选: k / N」这行**只在 k < N 时写**。加回归用例锁死。

- **续跑（P1-1）**：`localStorage["pp6.aiBatch.v1"]`，`createdAt + 24h < now` 即清。重新进入时若 `fingerprint` 匹配 → 恢复 `items`（含 `data`），`ok` 的不重跑。
  **体积兜底**：`setItem` 抛 `QuotaExceededError` 时，降级为「只存表名 + 状态，`data` 置空并把该行改回 `skipped`」，同时给一条提示。26 个对象的完整 payload 有可能超过 5MB —— 见待明确事项 §8.3。
- **成本预估（P1-2）**：N=1 不打扰；N≥2 显示「已选 N 张表，约需 m 分钟、约 n 次模型调用」+ 内联确认（**不用弹窗**，PRD 要求表清单不新增弹窗）。`m = ceil(N × avgSeconds / 60)`，`avgSeconds` 初始 12（单张实测约 10 秒 + 读表），跑起来后用已完成项的平均值动态修正。
- **停止**：置 `aborted = true` + `ctl.abort()`；循环不再发起新调用；未跑的标 `skipped`；按钮文案变「继续未完成的表」。
- **预览按对象切换（P1-3）**：每个 `item.data` 就是今天 `renderAiBo(d)` 吃的形状；切换页签时 `state.aiData = items[idx].data` 再重渲染。`bindAiEdit()` 是**直接改 `d.bo.fields`**（已读代码确认），所以「切换不丢已编辑内容」天然成立——**前提是切换时只换 `state.aiData` 指针、不重新拉数据**。

#### 1.8 UI 落点（沿用既有结构，不新增弹窗）

- 表清单面板：复用 `#aiSheetPick`（`renderAiBo()` 里第 2407 行那个 div），`bindAiSheetPick()` 升级为 `SheetPickPanel.render()`。26 行可滚动；行 = `勾选框 + 表名｜表单/数据表｜N 项｜状态`；区头「全选」「全不选」（link/ghost 文字按钮）+「已选 n / N 张」+ 表名搜索框；底部「另有 k 张空表未列出」。
  **兼容性**：`d.formSheets` 少于 2 张时今天的代码会 `box.hidden = true`；批量版改为「≥2 张才显示面板，1 张时保持隐藏（老行为）」。
- 进度：行内状态（等待灰 / 分析中转圈 / 成功对勾 / 失败红 / 未跑灰虚）+ 顶部「已完成 x/N · 预计还需 m 分钟」；「停止」是 ghost。
- 失败：行内红色 + 原因摘要（截断一行，`title` 悬停看全文）+「重试」；结果页顶部「成功 24 · 失败 1 · 未跑 1」，失败表名逐条列出不折叠；「合并并进入出包」旁必须写「将跳过 2 张未成功的表」。
- 第 3 步对象区：`#objPick` 放在 `#modList`（`index.html` 第 597 行）**上方**，视觉同级；chip 列表（对象名 + 编码 + 字段数）；区头「全选/全不选」+「已选 k / N 个对象」；底部「已选 5 个对象 · 3 个模块」；`#barHint` 的「未选择模块」扩成「未选择对象或模块」；`flowDriven` 对象标出属于哪一包，不混进同步包。
- 一屏只一个实心主按钮：批量分析页 =「开始分析」；预览页 =「合并并进入出包」（N=1 回退为今天的「套用并下载 Excel / 去出包」）；第 3 步 = 现有 `#btnPack`「下载导入包」。
- 覆盖工作区前提示：`applyAiBoBatch()` 在 `state.file` 非空时先出内联确认「将替换当前工作区」。

---

### 2. 文件清单

| 相对路径 | 改动 | 函数级说明 |
|---|---|---|
| `pp6kit/ai_sheet.py` | 修改 | 新增 `_parse_workbook(data)`（把 `summarize` 里的 `for ws in wb.worksheets` 解析循环搬进去 + sha1 缓存）；`summarize(data, only)` 改为「取缓存 + 原样 pick/notices 过滤」（**输出逐字不变**）；新增 `inventory(data)`；新增 `avoid_dict_key_clash_batch(bos)`；`_avoid_dict_key_clash` / `analyze` / `cross_sheet_dupes` **不动** |
| `pp6kit/webui.py` | 修改 | 新增 `ai_sheet_list(data)`；`ai_from_sheet()` 新增 `keep_on_conflict` 参数（撞库时返回 payload 而非抛异常）；`ai_apply_bo()` 抽出 `_apply_ai_item(proj, item, ctx)`、新增 `items` 分支、逐个 `code_taken`（**命中按单张失败剔除，不整批 400**）、新增 `_precheck_batch(proj, items)`（含先调 `builder.normalize_derived_keys`）、文件名分支、响应头（`_header_json` base64）；新增 `ai_relations_batch(payload)`；`build_zip()` 新增 `objects_header` 关键字参数 + `slice_by_objects` 调用 + `dangling_object_refs` 提示 + `_downgrade_dropped_refs` + zip 报告「对象筛选」行（**仅 k<N 才写**）；新增 `_objects_header(headers)` / `_parse_objects_header(raw)` / `_attribute_issues(proj, issues)`；`parse_excel()` 给 `issues[]` 补 `boCode`；路由新增 `/api/ai/sheet/list`（**必须写在 `/api/ai/sheet` 的 `startswith` 之前**）、`/api/ai/relations/batch`；`/api/ai/bo/apply` 路由加响应头；`/api/build` 路由多传一个参数 + `X-Objects` 记进 `history` 的 `params` |
| `pp6kit/builder.py` | 修改（**仅新增**） | 抽出 `_slice_project(project, keep)`；新增 `slice_by_objects(project, codes)`；新增 `dangling_object_refs(project, dropped_codes)`（护栏 B）；`build()` / `_pack_all()` / `slice_by_mode()` 的对外行为**一行不变** |
| `pp6kit/template.py` | **不改** | `sheet_data()` / `build_workbook()` 已支持多对象（已读代码确认） |
| `pp6kit/objects.py` | **不改** | `code_taken` / `dics` / `ensure` 沿用 |
| `pp6kit/relations.py` | **不改** | `analyze(project)` 本来就吃多对象 project |
| `pp6kit/static/app.js` | 修改 | 新增 `BatchRunner`（`loadInventory` / `start` / `stop` / `retry` / `resume` / `analyzeOnce` / `persist` / `restore` / `summary`）；`analyzeSheet()` 抽出 fetch 段为 `analyzeOnce()`（老路行为不变）并支持 `keepOnConflict=1`；`bindAiSheetPick()` 升级为 `SheetPickPanel.render()`；`renderAiBo()` 增加对象页签（P1-3）与失败项的**内联编码输入框**（改编码后重试）；新增 `applyAiBoBatch()`（**必须解码并渲染 `X-Apply-Notices` / `X-Apply-Skipped`**）；新增 `renderObjectPick()`（`#objPick`）+ `errorsInScope()`（护栏 A）；`buildZip()` 按 `state.objPickTouched` 加 `X-Objects`；`updateBar()` 的 `btn.disabled` / `xmlBtn.disabled` 改成按**勾选对象范围内**的 error（护栏 A）+ 空选禁用；banner（第 857 行 `const errCount = d.errorCount`）同改；`renderCheckRail()` 按范围算；`renderIssues()`（校验结果页签）**保持整份展示**；`updateBar()` 文案扩「未选择对象或模块」+ 底部「已选 k 个对象 · m 个模块」；`renderAll()` 里初始化 `state.pickedObjects`；`importOne()` 的按钮 title 改文案（§9.6） |
| `pp6kit/static/preflight.js` | 修改 | `renderPreflight(d, picked)` 改为接收**范围内**的 issues（护栏 A）。⚠ 这个函数不在 `app.js` 里，容易漏改 |
| `pp6kit/static/index.html` | 修改 | `#modList` 上方新增 `<div class="objpick" id="objPick" hidden></div>`；`#aiSheetPick` 容器不变 |
| `pp6kit/static/style.css` | 修改 | 新增 `.ai-sheetlist` / `.ai-sheet-row` / `.ai-batch-bar` / `.objpick` / `.obj-chip` 样式；主色走 `var(--accent)`；**若确实需要新弹窗，宽度必须用 id 提权**（`#xxxModal.pl-modal{width:min(560px,100%)}`、`#xxxModal .pl-modal-body{padding:0}`）——`body.v3 .pl-modal` 单类选择器压不过，且 `.pl-modal-body` 自带内边距要显式归零 |
| `tests/_harness.py` | 修改 | 新增 `itemlist_xlsx(sheets: dict[str, list[list]])`：造「条目序号｜待填写条目｜功能设置｜选项」条目清单型多表工作簿（批量用例的公共样本） |
| `tests/test_webui.py` | 修改 | 新增 **WEB62+**：`/api/ai/sheet/list` 返回清单且零模型调用；`summarize` 缓存命中前后输出相等；`items` 合并出 N 个对象且各表行数正确；`X-Apply-Notices` / `X-Apply-Skipped`；撞库 400；批内编码重复剔除；不带 `items` 时产物逐字不变 |
| `tests/test_bo.py` | 修改 | 新增 **BO90+**：多对象底稿 → 出包后 `bo/` 下对象数 = 勾选数；只勾 3 个时未勾选对象不留任何残留条目（forms/lists/datasets 全无） |
| `tests/test_builder.py` | 修改 | 新增 **BLD27+**：`slice_by_objects` 连带规则（表单/列表/数据集/流程/表单脚本）；编码不存在抛错；`slice_by_mode` 行为未变（尤其普通侧不带流程） |
| `docs/system_design.md` | 新增 | 本文档 |
| `docs/system_design.class.mermaid` | 新增 | 类图 |
| `docs/system_design.sequence.mermaid` | 新增 | 时序图 |
| `docs/测试用例清单.md` | 重写 | `python tools/regress.py --report docs/测试用例清单.md` |

---

### 3. 数据结构与接口

#### 3.1 类图

见 `docs/system_design.class.mermaid`（要点：`AiSheet` / `Webui` / `Builder` 三个模块的函数级签名、`ApplyCtx` / `PrecheckResult` / `ParseCache` / `BatchItem` / `AiBatch` 五个新结构、以及它们与 `Project` / `Bo` / `BoField` 的关系）。

#### 3.2 HTTP 接口

##### ① `POST /api/ai/sheet/list`（新增 · 零模型调用）

- 请求：body = xlsx 原始字节（与 `/api/ai/sheet` 同口径）；不需要任何 query。
- 响应 200：
```json
{
  "ok": true,
  "sheetCount": 26,
  "emptyCount": 0,
  "inventory": [
    {"name": "科技创新成果", "kind": "form", "fieldCount": 18, "title": "科技创新成果"}
  ],
  "crossDupes": [
    {"level": "high", "sim": 0.92,
     "a": "立项申请单位", "sheetA": "A表", "b": "立项申报单位", "sheetB": "B表"}
  ],
  "notices": ["「X」有 120 行，只读到前 60 行，后面的条目没进概要，请分批处理或精简这张表"],
  "seconds": 1.83
}
```
- 错误：`{"ok": false, "error": "..."}` + 400。

##### ② `POST /api/ai/sheet?sheet=…`（**默认不变**；新增一个可选 query）

响应形状与今天完全一致（`bo` / `form` / `list` / `notices` / `steps` / `types` / `objects` / `objectSource` / `existObject` / `relationships` / `linkTarget` / `model` / `sourceColumns` / `sheets` / `formSheets` / `sheetCount` / `seconds`）。

**新增可选 query `keepOnConflict=1`**（仅批量调用带；不带 = 老行为逐字不变）：
- 撞库时**不抛异常**，改为 HTTP **200** + `{"ok": false, "conflict": true, "error": <code_conflict_message>, "bo": {...}, "form": {...}, "list": {...}, "notices": [...], "sourceColumns": {...}}`
- 目的：让前端**保留模型已经产出的 payload**，用户改编码后**不必重跑模型**（10~30 秒 + 3 次调用）即可重试。这是 PM「失败那张必须能改编码后单张重试」的落地前提。
- ⚠ 老调用（单张流程）不带该参数 → 仍然 400 + `code_conflict_message`，逐字不变。

##### ③ `POST /api/ai/bo/apply`（扩展）

- 请求（兼容旧形状）：
```json
{
  "items": [
    {"sheet": "科技创新成果", "bo": {...}, "form": {...}, "list": {...}, "valueSources": [...]}
  ]
}
```
  `items` 缺省 → 走旧顶层 `bo` / `form` / `list` / `valueSources`（**逐字不变**）。
- 响应 200：xlsx 二进制 + 头
  | 头 | 含义 |
  |---|---|
  | `X-Filename` | N=1 → `PP6-{对象名}.xlsx`；N≥2 → `PP6-批量{N}个对象-{YYYYMMDD-HHMM}.xlsx`（`quote()` 编码，前端 `decodeURIComponent`） |
  | `X-Apply-Notices` | **base64 of UTF-8 JSON** `string[]`（key 加后缀、字典另建等提示） |
  | `X-Apply-Skipped` | **base64 of UTF-8 JSON** `[{sheet, reason}]`（被剔除的表） |

  ⚠ **编码口径（纠正早期草稿）**：这两个头必须用既有的 `webui._header_json()`（`base64(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))`），前端用既有的 `decodeHeaderJson()`（`app.js` 第 2025 行：`atob` → `Uint8Array` → `TextDecoder("utf-8")` → `JSON.parse`）。
  `_header_json` 的原注释写死了两条禁令：**严禁 `JSON.parse(atob(raw))`**（中文必乱码）、**不得与 `X-Filename` 的 `quote()/decodeURIComponent()` 混用**。不要自己发明 percent-encoding。
- 400：`{"ok": false, "error": "..."}`（缺对象信息 / 全部被剔除 / 预检无法消解）。
  **撞库与批内编码重复不再走 400**（PM 2026-12-17 拍板）——按单张失败剔除 + `X-Apply-Skipped`。

##### ④ `POST /api/ai/relations/batch`（新增 · P1-4）

- 请求：`{"items": [{"sheet": "...", "bo": {...}, "form": {...}, "list": {...}}]}`
- 响应：`{"ok": true, "relationships": {"status": "...", "notice": "...", "parentOptions": [], "items": []}}`（与 `/api/parse` 的 `relationships` 同形状，前端 `renderAiRelations` 直接复用）

##### ⑤ `POST /api/build`（扩展）

- 新增请求头 `X-Objects`：percent-encoded JSON 字符串数组（对象编码）。**缺省 = 不筛选（老行为逐字节不变）**。
- 非法（不是 JSON 数组 / 元素不是字符串）→ 400。
- 编码不在本份 Excel → 400（不静默丢）。
- 与 `X-Object-Scope` 正交：先按对象切、再按模式切。
- `X-Build-Report` / zip comment 新增一行：`对象筛选: 3 / 26`。
  ⚠ **只在真的发生筛选（k < N）时才写这一行**。k == N（发头全选）时 zip 的 comment 必须与不发头**逐字节一致**——PM 明确要求加这条断言，否则「今天等价、以后加一处对象相关逻辑就漂移」，而这种漂移在回归里最难抓。
- `history.save()` 的 `params` 增加 `X-Objects`（与既有 `X-Modules` / `X-Relations` / `X-Object-Scope` / `X-Project-Link` / `X-Workflow-All` 并列）。

##### ⑥ `POST /api/parse`（扩展 · 护栏 A 的前提）

- `issues[]` 每条新增一个字段 **`boCode`**（归不上 = `""`，表示全局问题）。**向后兼容**：老前端不认这个字段也不受影响。
- 归因规则（新增 `webui._attribute_issues(proj, issues)`，**不动 `validate.py`**）——已核实 `Issue.where` 的全部形态：

  | `where` 形态 | 归因 |
  |---|---|
  | `业务对象 {code}` | `code` |
  | `字段 {bo.code}.{f.code}` | `bo.code` |
  | `表单 {key}` | 反查 `proj.forms` 的 `bo_code` |
  | `列表 {key}` | 反查 `proj.lists` 的 `bo_code` |
  | `数据集 {key}` | 反查 `proj.datasets` 的 `from_table` → 对象 code / tbl_name |
  | 纯表名（`1_业务对象` / `2_字段` / `9_流程` / `10_流程节点` / `6_数据集` / `6.1_值来源` / `{sheet} {key}`） | **`""`（全局）** |

- **全局错误（`boCode === ""`）在对象筛选下永远计入**——保守方向，宁可多拦不可漏放（它可能影响每一个对象，如 `0_项目设置` 缺模块 ID）。
- ⚠ 前端的范围过滤只是**必要条件**：后端对切片后的 project 重新 `validate`，可能报出整份校验里没有的新错误。前端范围过滤通过、后端仍可能 400 —— 这种情况由 `buildZip()` 既有的 `setZipPhase("build","error",…)` 兜住，**不要**为了「前端说能出就一定出」去改后端校验。

#### 3.3 状态机

| 状态 | 含义 | 行内样式 | 可迁移到 |
|---|---|---|---|
| `pending` | 等待 | 灰 | `running` / `skipped` |
| `running` | 分析中 | 转圈 | `ok` / `failed` |
| `ok` | 成功 | 对勾 | （仅「重新分析这张表」可回 `running`） |
| `failed` | 失败（模型超时 / JSON 截断 / 编码撞库） | 红 + 原因摘要 + 「重试」 | `running` |
| `skipped` | 未跑（用户停止 / 续跑时未完成） | 灰虚 | `running` |

汇总恒等式：`成功 N + 失败 M + 未跑 K = 勾选总数`，任何时刻前端展示的三个数字必须与 `items` 实际状态一致（**不允许估算**）。

---

### 4. 程序调用流程

见 `docs/system_design.sequence.mermaid`（覆盖：读表清单 → 批量串行分析/停止/续跑/失败隔离 → 关系识别 → 合并底稿 → 第 3 步对象级勾选 → 一个 zip）。

---

### 5. 任务列表（按依赖排序）

> 规则：最多 5 个任务；每个任务 ≥3 个文件；T01 必须是基础设施；尽量并行。

#### T01 · 基线与脚手架（P0，无产品代码风险）

- **源文件**：`docs/system_design.md`、`docs/system_design.class.mermaid`、`docs/system_design.sequence.mermaid`、`tests/_harness.py`、`tools/regress.py`
- **依赖**：无
- **做什么**
  1. 校对本文档与两张图（工程师通读，标注与代码不符处回报架构师）。
  2. `tests/_harness.py` 新增 `itemlist_xlsx(sheets)`：造「条目序号｜待填写条目｜功能设置｜选项」条目清单型多表工作簿（≥3 张表，含 1 张空表），供后续所有批量用例复用。
  3. `tools/regress.py`：确认 `MODULES` 列表无需新增（本次复用 `bo` / `webui` / `builder` 三个既有模块，**不新增测试模块**，避免「写了没跑」）。
  4. 跑一次 `python tools/regress.py` 记录**当前全绿基线**（截图/文本留档），后续任何红都能立刻归因。
- **验收**：基线全绿并留档；`itemlist_xlsx` 能造出 3 张表 + 1 张空表的样本，且 `ai_sheet.summarize()` 能识别出 3 张 `kind=form`。

#### T02 · 后端读表清单 + 解析缓存 + 批量冲突工具（P0）

- **源文件**：`pp6kit/ai_sheet.py`、`pp6kit/webui.py`、`tests/test_webui.py`
- **依赖**：T01
- **做什么**
  1. `ai_sheet.py`：新增 `_parse_workbook(data)`（sha1 缓存，上限 2）；`summarize()` 改为「取缓存 + 原样 pick/notices 过滤」；新增 `inventory(data)`；新增 `avoid_dict_key_clash_batch(bos)`。
  2. `webui.py`：新增 `ai_sheet_list(data)` 与路由 `POST /api/ai/sheet/list`（**必须写在 `self.path.startswith("/api/ai/sheet")` 之前**）。
  3. `tests/test_webui.py` 新增 **WEB62+**：
     - WEB62：`/api/ai/sheet/list` 返回 `inventory` / `crossDupes` / `emptyCount`，且**不调模型**（monkeypatch `llm.chat_any` 抛异常仍成功）。
     - WEB63：同一份 data 连续两次 `summarize()`（第二次命中缓存）结果 `==`；`only=A` 与 `only=B` 两次调用互不污染。
     - WEB64：`inventory()` 与 `summarize()` 的 `inventory` 字段一致。
     - WEB65：`avoid_dict_key_clash_batch` 跨对象撞 key 时后者加对象编码前缀，且 `used` 跨对象共享。
- **验收**：WEB62–WEB65 全绿；`summarize()` 对现有样本的输出与改动前**逐字相同**（用 `git stash` 前后对比或直接断言字符串）。

#### T03 · 后端合并底稿 + 对象级筛选（P0）

- **源文件**：`pp6kit/webui.py`、`pp6kit/builder.py`、`tests/test_bo.py`、`tests/test_builder.py`、`tests/test_webui.py`
- **依赖**：T01（**可与 T02 并行**）
- **做什么**
  1. `builder.py`：抽出 `_slice_project(project, keep)`；新增 `slice_by_objects(project, codes)`；新增 `dangling_object_refs(project, dropped_codes)`（护栏 B，五类引用见 §9.3）；`slice_by_mode` 对外行为不变（保留「普通侧不带流程」）。
  2. `webui.py`：
     - `ai_from_sheet()` 新增 `keep_on_conflict` 参数 + 路由读 `keepOnConflict=1`（撞库返回 payload；**不带该参数时行为逐字不变**）。
     - `ai_apply_bo()` 抽出 `_apply_ai_item(proj, item, ctx)`；新增 `items` 分支；逐个 `code_taken`（**命中按单张失败剔除 + `X-Apply-Skipped`，不整批 400**）；新增 `_precheck_batch()`（**先调 `builder.normalize_derived_keys`**，再对象编码重复剔除 / 表单·列表·数据集 key 加后缀 / 0 字段剔除）；文件名分支；响应头 `X-Apply-Notices` / `X-Apply-Skipped`（**用 `_header_json()` base64**）+ 落 `applog`。
     - `build_zip()` 新增 `objects_header` 关键字参数（**放在参数表最后**）+ 切片**前**算 `dropped` + `slice_by_objects` 调用（在 projlink 对齐之后、`validate` 之前）+ **护栏 B**（`dangling_object_refs` + 显式 `resolve_object_fields` 比对 + `_downgrade_dropped_refs`）+ **护栏 C**（报告写「未勾选对象存在 m 个错误，未处理」）+ zip 报告「对象筛选: k / N」（**仅 k < N 才写**）；新增 `_objects_header` / `_parse_objects_header` / `_attribute_issues`；`parse_excel()` 给 `issues[]` 补 `boCode`。
     - `/api/build` 路由多传一个参数；`history` 的 `params` 加 `X-Objects`。
     - 新增 `ai_relations_batch(payload)` + 路由 `POST /api/ai/relations/batch`（P1-4，内部走 `ai_apply_bo(probe=...)`）。
  3. 测试：
     - **BLD27+**：`slice_by_objects` 连带规则（表单/列表/数据集/流程/表单脚本都跟着对象走）；编码不存在 → 抛错；`slice_by_mode` 行为未变；`dangling_object_refs` 五类引用都能扫出来。
     - **BO90+**：多对象底稿出包后 `bo/` 下对象数 = 勾选数；只勾 3 个时未勾选对象**不留任何残留条目**（`form/`、`data_template/`、`dataset` 全无）；**指向未勾选对象的引用有 notice 且不阻断**（护栏 B）；父对象被切掉时 error 已降级（不整批中止）。
     - **WEB66+**：`items` 合并出 N 个对象，`1_业务对象`/`2_字段`/`3_表单`/`4_表单控件`/`5_列表` 行数正确且互不串行；不带 `items` 时产物与改动前逐字节一致；批内编码重复 → 后者进 `X-Apply-Skipped` 且**指名道姓**；**撞库 → 该张剔除 + `X-Apply-Skipped`，不 400**；`keepOnConflict=1` 返回 payload、不带时仍 400；`X-Objects` 非法 → 400；不带 `X-Objects` → 产物逐字节不变；**发头全选（`X-Objects` = 全部对象）的 zip 与不发头逐字节一致（含 comment）**；`issues[].boCode` 五类归因各一条。
- **验收**：BLD27+ / BO90+ / WEB66+ 全绿；单对象路径与不带 `X-Objects` 的出包**逐字节不变**；护栏 B 的提示在 zip comment「提示:」小节里看得到。

#### T04 · 前端批量分析与预览（P0）

- **源文件**：`pp6kit/static/app.js`、`pp6kit/static/index.html`、`pp6kit/static/style.css`、`pp6kit/static/preflight.js`
- **依赖**：T02 + T03
- **做什么**
  1. `app.js`：
     - `analyzeSheet()` 抽出 fetch 段为 `analyzeOnce(file, sheet, hint, signal, {keepOnConflict})`（**老路不带 `keepOnConflict`，行为不变**）。
     - 新增 `BatchRunner`：`loadInventory` / `start` / `stop` / `retry` / `resume` / `persist` / `restore` / `summary`；状态机按 §3.3；`localStorage["pp6.aiBatch.v1"]`，24h 过期，体积超限降级。
     - `bindAiSheetPick()` 升级为 `SheetPickPanel.render()`：勾选框 + 表名｜表单/数据表｜N 项｜状态；「全选/全不选」文字按钮；「已选 n / N 张」；表名搜索；底部「另有 k 张空表未列出」；**默认只勾第一张**；`<2` 张时保持隐藏（老行为）。
     - 进度：行内状态 + 顶部「已完成 x/N · 预计还需 m 分钟」；「停止」ghost，停止后文案「继续未完成的表」。
     - 失败：行内红 + 原因摘要（截断一行，`title` 全文）+「重试」；结果页顶部「成功 N · 失败 M · 未跑 K」，失败表名逐条列出不折叠；**撞码类失败必须指名道姓**（「因与「X」撞编码被跳过」），不写「有 1 张失败」。
     - **失败项的内联编码输入框**（PM 要求「改编码后单张重试」）：`conflict` 类失败行内展开 `编码 [____] [改好重试]`；改完**不重跑模型**，直接把改好的 `item` 送进合并（`keepOnConflict=1` 已保留 payload，见 §9.5）。
     - 成本确认（N≥2）：「已选 N 张表，约需 m 分钟、约 n 次模型调用」内联确认，N=1 不打扰。
     - 预览对象页签（P1-3）：`renderAiBo()` 支持 `state.aiData` 指向不同 `item.data`；切换只换指针、不重拉。
     - `applyAiBoBatch()`：收集成功项 → 覆盖工作区确认「将替换当前工作区」+「将跳过 M 张未成功的表」→ `POST /api/ai/bo/apply {items}` → **必须用 `decodeHeaderJson()` 解码并在界面上渲染 `X-Apply-Notices` / `X-Apply-Skipped`**（头里有、界面没有 = 静默丢，P0-7 不通过）→ `handleFile(file, {fromAi:true})`。
  2. `index.html`：`#modList` 上方新增 `#objPick` 容器（本任务只占位，T05 接逻辑）。
  3. `style.css`：`.ai-sheetlist` / `.ai-sheet-row` / `.ai-batch-bar` / `.objpick` 样式，主色 `var(--accent)`，浅色界面。
- **验收**：26 张表全选点一次 → 逐张串行、进度可见、可停止可续跑；单张失败只影响那一张；`X-Apply-Skipped` 在界面上看得到；N=1 时界面与今天一致（默认只分析第一张、文件名 `PP6-{对象名}.xlsx`）。

#### T05 · 集成：第 3 步对象区 + 出包 + 文案收口 + 全量回归（P0）

- **源文件**：`pp6kit/static/app.js`、`pp6kit/static/preflight.js`、`pp6kit/static/index.html`、`pp6kit/static/style.css`、`tests/test_webui.py`、`docs/测试用例清单.md`
- **依赖**：T04
- **做什么**
  1. `app.js`：
     - `renderObjectPick()`：渲染 `#objPick`（在 `#modList` 上方，视觉同级）；chip = 对象名 + 编码 + 字段数；区头「全选/全不选」+「已选 k / N 个对象」；`flowDriven` 对象标出属于哪一包，不混进同步包。
     - `renderAll()` 里初始化 `state.pickedObjects` = 全部对象编码，`state.objPickTouched = false`。
     - **触碰口径**（§9.1）：**显式点「全选」也算触碰**（发头）；**「全不选」也发头**且空选**禁用主按钮**；只有「从未动过」才不发头。
     - `buildZip()`：`if (state.objPickTouched) headers["X-Objects"] = encodeURIComponent(JSON.stringify([...state.pickedObjects]))`。
     - **护栏 A（阻塞级）**——禁用条件跟着对象范围走。新增 `errorsInScope()` = `issues.filter(i => i.level === "error" && (!i.boCode || state.pickedObjects.has(i.boCode)))`（**全局错误永远计入**；⚠️ 写成 `i.boCode && picked.has(...)` 是**错的**，会把全局错误全放掉，§11.3-2），然后改这五处：
       | 位置 | 现状 | 改成 |
       |---|---|---|
       | `updateBar()` 第 943 行 `btn.disabled` | `d.errorCount > 0 \|\| !picked.length` | `scopeErrors.length > 0 \|\| !picked.length \|\| !state.pickedObjects.size` |
       | `updateBar()` 第 968 行 `xmlBtn.disabled` | 同上口径 | 同上 |
       | banner 第 857 行 `const errCount = d.errorCount` | 整份 | `scopeErrors.length` |
       | `renderPreflight(d, picked)`（第 940 行调用，实现在 `preflight.js`） | status 与 chip 用整份 | **status 与 chip 计数改 `errorsInScope()`**；「校验问题」明细**仍整份展示**（§11.2） |
       | `renderCheckRail()`（第 4065 行） | 整份 | 按范围算「N 个错误」 |
       `renderIssues()`（校验结果页签）**保持整份展示，不隐藏**（护栏 C）。
     - **护栏 B/C 主通道**：`renderScopeNotices(report)` 渲染**独立容器 `#scopeNotices`**（**不塞进既有 `renderPreflight()`**，§11.2）；调 `POST /api/build/preflight`（`X-Objects` 等头与 `/api/build` 同口径）；勾选变化 → **旧结果立即失效**（先清空再拉，不留过期内容）+ debounce 约 400ms 重拉；点「下载导入包」前若已过期则强制刷新（§11.3-1）。
     - **preflight 失败降级**：**不阻断出包**，但在 `#scopeNotices` 里**可见地**说明「预检未完成，悬空引用未核对」——**绝不能**渲染成空面板或「无」（§11.3-3）。此时 `X-Scope-Notices` 兜底通道仍会给真实结果。
     - **护栏 C**：出包前提示一行「本次只出勾选的 k 个对象；另有 n 个未勾选对象存在 m 个错误，未处理」（`n` = 有 error 的未勾选对象数去重，`m` = 这些对象的 error 条数）。**由前端用 `state.data.issues[].boCode` 算，零额外请求**。
     - `buildZip()` 成功后**必须解码渲染 `X-Scope-Notices`**（`decodeHeaderJson()`；头里有、界面没有 = 静默丢）。
     - `updateBar()`：`#barHint` 的「未选择模块」→「未选择对象或模块」；底部提示「已选 k 个对象 · m 个模块」；`#btnPack` 文案不变（仍是「下载导入包」）。
     - `importOne()`（模块行「单独出包」）**不带** `X-Objects`（保持老行为，PM 已确认）；按钮 title 改成「只打这一个模块，不受对象勾选影响」（§9.6）。
  2. `preflight.js`：`renderPreflight(d, picked)` 的 **status 判据与 chip 计数改 `errorsInScope()`**；「校验问题」明细**仍整份展示**（护栏 C：不隐藏）。
     ⚠️ 这是**既有文件**（`test0.04` 起就在），渲染的是「出包前检查报告」卡片 `#preflightReport`，与新的 `/api/build/preflight` **同名不同义**——**不要**把新 JSON 塞进这个函数（§11.2）。
  3. `index.html` / `style.css`：新增 `#scopeNotices` 容器与样式（对象区下方）；对象区样式收口；确认「一屏只一个实心主按钮」。
  4. `tests/test_webui.py`：补 **WEB** 用例锁前端契约里能测的部分（`X-Objects` 头解析、非法头 400、`X-Apply-*` / `X-Scope-Notices` 头 base64 解码、`issues[].boCode` 归因）。
  5. `python tools/regress.py --report docs/测试用例清单.md` 重写清单。
- **验收**：
  - 判据 1：26 张全选 → 一个 zip，`bo/` 下对象数 = 勾选数。
  - 判据 2：只勾 3 个 → zip 里只有这 3 个对象及其表单/列表/数据集，无残留；**指向未勾选对象的引用有可见提示且不阻断**（护栏 B）。
  - 判据 3：批量结束明确给出「成功 N / 失败 M / 未跑 K」，失败/跳过的表写清表名与原因；单张流程行为逐字不变。
  - **护栏 A 生效**：未勾选对象有错误时，勾选范围内无错误 → 主按钮可点。
  - **护栏 B 主通道生效**：出包**前**在 `#scopeNotices` 看到悬空引用提示（不依赖 zip comment）。
  - **护栏 C 生效**：出包前能看到「另有 n 个未勾选对象存在 m 个错误，未处理」。
  - **§11.3 三条**：勾选变化不留过期内容；`boCode === ""` 的全局错误永远计入；preflight 失败可见说明「预检未完成」。
  - **§11.2 命名分离**：新面板是 `renderScopeNotices` / `#scopeNotices`，既有 `renderPreflight` 没被塞进新概念。
  - **发头全选 == 不发头**（逐字节，含 comment）。
  - **4 条回归红线**（PM 指定）：单张流程逐字不变 / 发头全选逐字节一致 / 被跳过的表在界面可见 / 误吸（`resolve` 包含匹配）必须提示。
  - 全量回归绿（含 T01 记录的基线）。

#### 依赖图

```
T01 ──┬──▶ T02 ──┐
      │          ├──▶ T04 ──▶ T05
      └──▶ T03 ──┘
```
（T02 与 T03 可并行；T04 必须等两者完成。）

---

### 6. 依赖包

**本次不新增任何第三方依赖。**

- 后端：`openpyxl`（已在 `requirements.txt`）承担全部 Excel 读写；`hashlib` / `json` / `copy` 均为标准库。
- 前端：原生 JS，无框架；`AbortController` / `localStorage` / `File` 均为浏览器原生能力（与现有 `app.js` 用法一致）。

---

### 7. 共享知识（跨文件约定）

**命名**
- 新增请求头：`X-Objects`（对象编码数组，percent-encoded JSON，与 `X-Project-Link` 同口径）。**不得**复用 `X-Object-Scope`。
- 新增响应头：`X-Apply-Notices`、`X-Apply-Skipped` —— **必须用 `webui._header_json()`（base64 of UTF-8 JSON）**，前端用既有 `decodeHeaderJson()`（`app.js` 第 2025 行）。**严禁** `JSON.parse(atob(raw))`（中文必乱码），**严禁**与 `X-Filename` 的 `quote()/decodeURIComponent()` 混用。
- 前端 state：`state.aiBatch` / `state.pickedSheets` / `state.sheetFilter` / `state.aiObjIdx` / `state.pickedObjects` / `state.objPickTouched`。
- localStorage key：`pp6.aiBatch.v1`（24h 过期）。
- 后端新函数：`ai_sheet.inventory` / `ai_sheet._parse_workbook` / `ai_sheet.avoid_dict_key_clash_batch` / `webui.ai_sheet_list` / `webui._apply_ai_item` / `webui._precheck_batch` / `webui.ai_relations_batch` / `webui._objects_header` / `webui._parse_objects_header` / `webui._attribute_issues` / `webui._downgrade_dropped_refs` / `builder.slice_by_objects` / `builder._slice_project` / `builder.dangling_object_refs`。

**状态字段**
- 每张表一行：`status ∈ {pending, running, ok, failed, skipped}`；恒等式 `成功 + 失败 + 未跑 = 勾选总数`，展示数字必须从 `items` 实算，禁止估算。
- 失败必须带 `error`（原因摘要，前端截断一行、`title` 给全文）；撞码类失败必须**指名道姓**（「因与「X」撞编码被跳过」）。
- 失败项可带 `conflict: true` + 保留的 `data`（`keepOnConflict=1`），供「改编码后不重跑模型直接重试」。

**提示文案口径**
- 祈使句无主语；常态提示 ≤30 字；术语固定用「导入包」（不写「zip」「压缩包」）；引号只用「」。
- 标准文案：
  - 「已选 26 张表，约需 8 分钟」
  - 「第 9 张分析失败：模型超时」
  - 「因与「X」撞编码被跳过」
  - 「将跳过 2 张未成功的表」
  - 「将替换当前工作区」
  - 「成功 24 · 失败 1 · 未跑 1」
  - 「另有 3 张空表未列出」
  - 「已选 5 个对象 · 3 个模块」
  - 「未选择对象或模块」
  - 「继续未完成的表」
  - 「本次只出勾选的 3 个对象；另有 2 个未勾选对象存在 5 个错误，未处理」
  - 「对象 A 的字段「X」指向未勾选对象 B，导入后是空下拉框」
  - 「只打这一个模块，不受对象勾选影响」（`importOne` 按钮 title）
  - 「合并并进入出包」/「套用并下载 Excel」/「去出包」
- 不得静默丢：任何被跳过、失败、截断的表都要有可见提示（沿用读表阶段 `notices` 的既有口径）。**响应头里有、界面没有 = 静默丢，P0-7 不通过。**

**回归用例编号**（已 grep 确认当前最大值）
- `BO` 最大 **89** → 新增从 **BO90** 起（`tests/test_bo.py`）
- `WEB` 最大 **61** → 新增从 **WEB62** 起（`tests/test_webui.py`）
- `BLD` 最大 **26** → 新增从 **BLD27** 起（`tests/test_builder.py`）
- 编号一旦发布不再复用；**不新增测试模块**（避免漏登记 `tools/regress.py::MODULES`）。

**硬约束**
- 对真实库（8112 及任何非本地实例）**只读**，禁一切写操作。
- 不 `git push`、不建远程分支、不发 PR。
- 导入 8112 由用户自己做，产品不做自动导入。
- `builder.build()` / `_pack_all()` 保持原样。
- 单张流程行为逐字不变；不带 `items` / 不带 `X-Objects` / 不带 `keepOnConflict` / `objPickTouched=false` 四条缺省路径必须逐字节不变。
- **发头全选（`X-Objects` = 全部对象）产出的 zip 必须与不发头逐字节一致（含 comment）** → 「对象筛选」行只在 k < N 时写。
- **不做自动合并**：两张表生成同名对象时保持「后者失败 + 提示」，合并是用户决定的事。

**UI 约定**
- 浅色界面，主色 `var(--accent)`；「全选」「全不选」「停止」是 link/ghost 文字按钮，**不是实心按钮**；一屏只一个实心主按钮。
- 表清单面板沿用 `#aiSheetPick` 位置，**不新增弹窗**；26 行可一屏滚动看完。
- 新弹窗（若确实需要）宽度必须用 **id 提权**：`#xxxModal.pl-modal{width:min(560px,100%)}` + `#xxxModal .pl-modal-body{padding:0}`（`body.v3 .pl-modal` 单类选择器压不过，且 `.pl-modal-body` 自带 20px 内边距要显式归零）。

---

### 8. 待明确事项

**已拍板（PM 2026-12-17）**

| # | 事项 | 结论 |
|---|---|---|
| 1 | 带 `X-Objects` 时校验范围 | ✅ **先切后校验**（`slice_by_objects` 在 `validate` 之前）。必须配套护栏 A/B/C，见 §9.2–§9.4 |
| 2 | 批内对象编码重复 | ✅ **该张失败、其余继续**，不整批 400；剔除后者 + 指名道姓 + 可改编码重试；**不做自动合并** |
| 3 | 续跑结果的本地存储体积 | ✅ **只能全存或全不存 + 明确告知**，绝不静默丢一部分（PM 产品红线，2026-12-17）。超阈值时**整批不存**并显式提示「本次结果未保存，刷新后需重新分析」。⚠️ 这条**推翻了我 v1 的方案**（v1 是「超限时只存表名、该行回退 `skipped`」——那会让续跑时「以为已完成」，正是 P0-7 要防的形态） |
| 4 | 「单独出包」是否带 `X-Objects` | ✅ **不带**，保持老行为，不改 `import_module`；但按钮 title 必须说清「不受对象勾选影响」 |
| 5 | 合并底稿文件名 | ✅ `PP6-批量{N}个对象-{YYYYMMDD}.xlsx`；**N == 1 时仍用今天的 `PP6-{对象名}.xlsx`**（P0-8 不回归）。沿用既有「业务名-内容-日期」命名族，避免 26 个对象名拼成 200 字文件名 |
| 6 | 是否新增回归前缀 | ✅ **不新增**，复用 `BO` / `WEB` / `BLD`（PM 不越界，工程决策）。但回归**必须覆盖 4 条红线**：① 单张流程逐字不变；② 发头全选 == 不发头逐字节一致；③ 被跳过的表在界面可见；④ 误吸（`resolve` 包含匹配）必须提示 |
| — | 「未触碰不发头」 | ✅ 确认，但补两条口径：显式「全选」也算触碰、「全不选」也发头且空选禁用主按钮；并加「发头全选 == 不发头逐字节一致」断言 |

**已全部拍板，无待确认项。**

---

### 9. PM 口径修订与护栏（2026-12-17，v2）

> 本节是 PM 对设计 v1 的回复落地。**每一条都是实现约束，不是建议。**

#### 9.1 「触碰」口径（只有两态）

- **显式点「全选」也算触碰** → 发 `X-Objects`（值 = 全部对象编码）。
- **「全不选」也发头** → 空选必须**禁用主按钮**（`#btnPack` / `#btnPackTop` / `#btnFlowXml`），不能发出一个空包。
- 语义只有「动过 / 没动过」两态，**不引入「显式全选但不发头」这第三态**。
- **硬断言**：发头全选（`X-Objects` = 全部对象）产出的 zip 与不发头**逐字节一致**（含 zip comment）。
  → 因此 zip 报告里的「对象筛选: k / N」**只在 k < N 时才写**。加回归用例锁死（这条漂移在回归里最难抓）。

#### 9.2 护栏 A（阻塞级）——前端禁用条件要跟着对象范围走

后端切了、前端仍按整份 `errorCount` 禁用，设计等于没生效。必须改这五处（行号已核实）：

| 位置 | 现状 | 改成 |
|---|---|---|
| `app.js::updateBar()` 第 943 行 | `btn.disabled = d.errorCount > 0 \|\| !picked.length` | `scopeErrors.length > 0 \|\| !picked.length \|\| !state.pickedObjects.size` |
| `app.js::updateBar()` 第 968 行 | `xmlBtn.disabled = … d.errorCount > 0 …` | 同上口径 |
| `app.js` banner 第 857 行 | `const errCount = d.errorCount;` | `scopeErrors.length` |
| `app.js` 第 940 行 `renderPreflight(d, picked)` | 实现在 **`pp6kit/static/preflight.js`**，用整份 `d.issues` | 传范围内 issues（⚠ 最容易漏改） |
| `app.js::renderCheckRail()` 第 4065 行 | 整份 | 按范围算「N 个错误」 |

- `errorsInScope()` = `issues.filter(i => i.level === "error" && (!i.boCode || state.pickedObjects.has(i.boCode)))`
- **全局错误（`boCode === ""`）永远计入** —— 保守方向，宁可多拦不可漏放。
- 前提：后端 `/api/parse` 给 `issues[]` 补 `boCode`（§3.2 ⑥，归因规则已核实 `Issue.where` 的全部形态）。
- `renderIssues()`（校验结果页签）**保持整份展示，不隐藏**（护栏 C）。

#### 9.3 护栏 B（阻塞级）——引用未勾选对象必须显式提示，不得静默降级

**这是 PM 补上的 PRD 疏漏**：勾选对象的字段 `objectType`、或数据集 `from_table` 指向「本批次内存在但未勾选」的对象时，切完就变成指向包内不存在的对象，导入后是空下拉框。现有 `demote_unavailable_links` 只处理「没勾选择器模块」，**不覆盖「对象被切掉」**。批量场景下几乎必然发生（26 张表互相引用很常见）。**提示即可，不阻断。**

已核实的现状（决定了实现方式）：

| 现状 | 结论 |
|---|---|
| `validate._check_object_ref` 对指向不存在对象的 object 字段报 **warn** | ✅ 不阻断，无需降级 |
| `objects.resolve_object_fields`（`builder.build()` 第 1250 行调用）对不上就**保持原值 + 提示** | ✅ 不静默改写 |
| `relations.validate_explicit_relations`（`validate` 第 423 行调用）对 `parent_obj ∉ 本包 ∧ ∉ 系统` 报 **error** | ❌ **会整批中止**，与「提示即可，不阻断」冲突，**必须降级** |
| `objects.resolve(raw, pool)` 第 3 步是**包含匹配**，切片后 dropped 不在 pool，raw 可能被误吸到别的系统对象 | ⚠ 必须检测并如实提示 |
| `_slice_project` 会**静默过滤掉** `from_table` 指向 dropped 的数据集 | ❌ 静默丢，必须提示 |

实现（`build_zip()` 内）：

1. 切片**前**算 `dropped = {b.code for b in proj.bos} - set(sel)`。
2. 新增 `builder.dangling_object_refs(project, dropped_codes) -> list[dict]`，**在切片前的 project 上扫**（切片后就看不见了），覆盖五类：
   - 字段 `type_new == "object"` 且 `object_type` 归一后 ∈ dropped
   - `bo.parent_obj` ∈ dropped
   - 表单控件 `value_source` ∈ dropped
   - 数据集 `from_table` ∈ dropped（按 code 或 tbl_name 两种写法都认）
   - 值来源 `datasetKey` 指向被切掉的数据集
3. 切片后**显式调用一次** `objects.resolve_object_fields(proj)`（`build()` 内部会再调，幂等 memo 生效不会重复），比对 `dangling` 列表里每个字段 resolve 前后的 `object_type`：
   - **未变** → notice：「对象 A 的字段「X」指向未勾选对象 B，导入后是空下拉框」
   - **变了** → notice：「对象 A 的字段「X」原指向未勾选对象 B，已按系统对象 C 归一」（**不静默**）
4. 新增 `webui._downgrade_dropped_refs(issues, dropped)`：把 `relations.validate_explicit_relations` 产出的「父对象 X 既不在本包内…」**error 降级为 warn**（判据：message 含 dropped code **且**含「既不在本包内」）。**其余 error 一律不动。**
5. 所有 notice 进 `res.notices` → zip comment 的「提示:」小节 + `X-Build-Report`。

#### 9.4 护栏 C——未勾选对象的错误不阻断，但必须可见

- 出包前（前端第 3 步）提示一行：**「本次只出勾选的 k 个对象；另有 n 个未勾选对象存在 m 个错误，未处理」**
  （`n` = 有 error 的未勾选对象数**去重**，`m` = 这些对象的 error 条数）
- 预览页 / 校验结果页签仍按整份 Excel 展示全部问题，**不隐藏**。
- 出包后 zip 报告同样写一行（写进 `lines`，不混进 `res.notices`，避免与护栏 B 的提示混在一起）。
- 判据 2 保持原样：未勾选对象不留任何残留条目。

#### 9.5 撞库 / 批内编码重复 —— 一律按单张失败，不整批 400

**PM 拍板**：26 张跑 5~10 分钟、模型调用已经花钱，因为两张撞码整批 400 会把 24 张成功结果一起丢掉；「26 张同类表生成同名对象」是可预见的高频情况，不是致命错误。这与 P0-3「单张失败隔离」是同一条原则。

- **撞库**（与系统已有对象，`objects.code_taken`）→ 该张失败，其余继续。**分析阶段**与**合并阶段**都按此处理。
- **批内对象编码重复** → 后者失败，其余继续。
- 汇总区必须**指名道姓**：「因与「X」撞编码被跳过」，不写「有 1 张失败」。
- **失败那张必须能改编码后单张重试**，出路沿用 `code_conflict_message` 的「请换一个编码」口径。
  - 合并阶段被剔除的：payload 已在 `items` 里 → 前端在失败行内展开**编码输入框**，改完**不重跑模型**直接重新合并（合并前先调 `builder.normalize_derived_keys` 归一化派生 key）。
  - 分析阶段被拦的：需要 payload 才能改编码 → 新增可选 query **`keepOnConflict=1`**（§3.2 ②），后端撞库时返回 HTTP 200 + `ok:false` + `conflict:true` + `bo/form/list` payload。**不带该参数 = 老行为 400，逐字不变。**
- **不做自动合并**：两张表生成同名对象但字段不同，也不要自动合成一个——保持「后者失败 + 提示」，合并是用户决定的事。

#### 9.6 「单独出包」保持老行为 + UI 说清楚

- `importOne()` **不带** `X-Objects`，不改 `import_module` 链路（语义正交；符合「出包端尽量不改」；P0-8）。
- 但按钮 title 必须改，否则用户会误判。从「只把这一个模块打成导入包（不进整包）」改成：
  **「只打这一个模块，不受对象勾选影响」**（16 字，祈使句无主语，≤30 字）。

#### 9.7 `X-Apply-Skipped` 必须解码并渲染

- 二进制响应头里的东西**必须在前端解码并渲染出来**，不能只落在头里没人看。
- 参考现有 `X-Build-Report` + `decodeHeaderJson()` 的口径（`app.js` 第 2025 行 / `buildZip()`）。
- **头里有、界面没有 = 静默丢，P0-7 不通过。**

---

## 附：与 PM 方案的关键分歧（v1 → v2 状态）

| # | PM 倾向 | 架构结论 | 状态 |
|---|---|---|---|
| 1 | 对象区默认全选 | 默认全选，但**未触碰时不发 `X-Objects` 头** | ✅ PM 确认，并补「显式全选也算触碰」+ 逐字节断言（§9.1） |
| 2 | 对象级筛选与 `slice_by_mode` 同层 | 同层，但**在 `validate` 之前**切 | ✅ PM 采纳，配套护栏 A/B/C（§9.2–§9.4） |
| 3 | 批量分析前端串行 | **同意**，并补两条缓解：进程内解析缓存 + 轻量清单接口 | ✅ 无异议 |
| 4 | （PM 补）撞库是否整批 400 | v1 我设计为合并阶段整批 400 | ⚠️ **PM 推翻**，改为单张失败 + 可改编码重试（§9.5），设计已改 |
| 5 | （PM 补）`X-Apply-*` 编码 | v1 我写的是 percent-encoded | ⚠️ **已纠正**为 `_header_json()` base64 + `decodeHeaderJson()`（§3.2 ③） |

---

### 10. PM 复核后的 P0 缺口与修复（v3，2026-12-17）

> PM 复核实现后提了 2 个 P0 + 2 个口径风险 + 2 个小问题。我逐条核实了代码，**全部成立**（护栏 C 的实际情况比 PM 判断的略好，见 §10.1 末）。本节是合并前的**阻塞清单**。

#### 10.1 P0-A：护栏 B / C 的提示在前端必然看不到（违反 P0-7）

**已核实的链路**（`webui.py` 当前实现）：

| 提示 | 落点 | 命运 |
|---|---|---|
| 护栏 B `obj_notices` | `res.notices`（第 909 行）→ zip comment **末尾**的「提示:」段 | ❌ **100% 被截掉** |
| 护栏 C `scope_note_line` | `lines.insert(4, …)`（第 943 行）→ 报告前部 | ⚠️ 能进 512，但与「项目对齐」行、`obj_filter_line` 三者都 `insert(4)`，互相挤位 |

`_zip_report()`（第 4187 行）按 **`_ZIP_COMMENT_LIMIT = 512` 字符**截断 `comment` 字段。26 个对象的报告光「【怎么导入】」段就有 300+ 字符，「【包内清单】」每对象一行 —— **512 字符连清单都装不下，「提示:」段必然被截**。

结果：用户勾 3 个对象、另外 23 个里有引用悬空，**界面上一个字都看不到** —— 这正是 P0-7 要防的静默丢，而且比原场景更隐蔽（用户以为筛选成功了）。

**架构决策：三条通道，判据只有一处。**

| 通道 | 时机 | 载体 | 受 512 截断？ | 必须渲染 |
|---|---|---|---|---|
| ① **主通道** | **出包前** | 新增 `POST /api/build/preflight`（JSON） | 不适用 | ✅ 对象区下方 |
| ② **兜底通道** | 下载后 | 新增响应头 `X-Scope-Notices`（`_header_json()` base64） | ❌ 不受（512 只作用于 `comment` 字段） | ✅ `buildZip()` 成功后 |
| ③ 存档 | 下载后 | zip comment 原文 | ✅ 会被截 | ❌ **不再作为唯一通道**（给实施事后核对） |

**关键设计：判据只有一处，绝不在 JS 里重写第二套。**
把 `build_zip()` 第 845–881 行那段（切片前算 `dropped` → `dangling_object_refs` → 护栏 C 统计 → `slice_by_objects` → `resolve_object_fields` 比对）抽成
```python
def _scope_report(proj: Project, sel: list[str]) -> ScopeReport
```
返回结构化结果（`dropped` / `dangling` / `notices` / `filterLine` / `scopeNote` / `selected` / `total`）。
`build_zip()` 用它生成 `obj_notices` / `obj_filter_line` / `scope_note_line`；`/api/build/preflight` 用它**直接回 JSON**。
这个 codebase 的注释反复警告「两套判据早晚漂移」（`_object_pool` / `projlink.validate` / `builder._check_template_keys` 都写过同一句话），所以**不要**为了省一次请求让前端自己算悬空引用。

**preflight 的成本控制：不跑 `validate()`。**
护栏 C 的 `n` / `m` 前端自己就能算 —— `state.data.issues[].boCode` 已经由 `_issue_bo_code()` 归好因（`webui.py` 第 671–676 行已接进 `/api/parse` 响应）→ **零额外请求**。
preflight 只跑「悬空引用扫描 + resolve 比对」这一件轻活，避免第三次全量校验（PM 小问题 2 已指出当前已有两次）。

**`POST /api/build/preflight` 契约**

- 请求：body = xlsx 原始字节；头与 `/api/build` 同口径（`X-Objects` / `X-Object-Scope` / `X-Project-Link` / `X-Relations`）。
- 响应 200：
```json
{
  "ok": true,
  "selected": 3,
  "total": 26,
  "dropped": ["codeA", "codeB"],
  "filterLine": "对象筛选: 3 / 26",
  "dangling": [
    {"kind": "field", "owner": "A", "label": "所属项目",
     "target": "B", "targetName": "项目阶段", "rewrittenTo": ""}
  ],
  "notices": ["对象「A」的字段「所属项目」指向未勾选对象「项目阶段」（B），导入后是空下拉框：把它一起勾上，或把字段改成别的对象"],
  "canBuild": true
}
```
- 400：与 `/api/build` 同口径（`X-Objects` 非法 / 编码不存在 / 没有勾选任何对象）。
- **不写任何文件、不出包、不落 history**（纯只读预检）。

**`X-Scope-Notices` 响应头（兜底通道）**

- 值 = `_header_json({"notices": [...], "scopeNote": "...", "filterLine": "..."})`（base64 of UTF-8 JSON）。
- **不受 512 截断**；但受 `_ZIP_HEADER_LIMIT = 8192`（base64 后单头硬上限）约束 → 26 对象全悬空时可能超。
  **分级降级**（照 `_zip_report` 里 `entries` → `summaryOnly` 的既有套路）：超限时先砍 `dangling` 明细、保留 `notices` 文本；再超限只保留计数与 `scopeNote`。
- 前端 `buildZip()` 成功后**必须解码并渲染**（与 `X-Apply-Skipped` 同口径：头里有、界面没有 = 静默丢）。

**调用时机**：对象勾选变化后 debounce（约 400ms）调一次；点「下载导入包」前若结果已过期则强制刷新一次。`canBuild` 参与主按钮禁用判断。

**护栏 C 的实际情况比 PM 判断的略好**：`scope_note_line` 用 `insert(4)` 插在「读取概况」之前，确实落在前 512 字符内，**当前不会被截**。但它与「项目对齐」行、`obj_filter_line` 三者都 `insert(4)`、后插的排前面，顺序与直觉相反（见 §10.5）。即便如此，**仍然按 PM 要求做成独立通道**——因为它依赖「报告恰好够短」，这是不可靠的隐式契约。

#### 10.2 P0-B：前端 `app.js` 零改动 → 护栏 A 未落地 → 先切后校验在界面上不可达

**已核实**：`git diff --stat pp6kit/static/` 为空。`updateBar()` 第 943 行仍是 `btn.disabled = d.errorCount > 0 || !picked.length`（整份 `errorCount`）。

后果链：用户勾 3 个对象 → 后端先切后校验本可以出包 → 前端按整份 `errorCount` 禁用主按钮 → **用户永远点不到「下载导入包」**。先切后校验等于白做。

**后端弹药已备好**：`_issue_bo_code()`（第 686 行）+ `issues[].boCode`（第 671–676 行）已接进 `/api/parse` 响应。

**这是阻塞项，不是 P1。** T04 / T05（前端）必须在合并前完成，验收门禁见 §10.6。
⚠️ 注意：`/api/parse` 响应里的 `errorCount` / `warnCount` **仍是整份口径**，前端**不能**拿它们判禁用，必须走 `errorsInScope()`（§9.2）。

#### 10.3 口径风险 1：`_downgrade_dropped_refs` 的判据方向与 docstring 声明相反

**已核实**（`webui.py`）：docstring 写「其余 error 一律不动——**宁可多拦，不可漏放**」，但实现是
```python
any(c and c in msg for c in dropped_codes)   # 子串匹配
```
`relations.py:410` 的文案是 `业务对象 {bo.code}: 父对象 {bo.parent_obj} 既不在本包内…`。

子串匹配意味着：只要某个**被切对象编码是短串**（`bo` / `a` / `pp`），任何含该子串的**无关 error** 都会被降级成 warn —— 这是**漏放**，与声明的方向正好相反。

**修法：token 边界精确匹配 + 集合成员判定。**
```python
import re
# relations.validate_explicit_relations 的文案是：
#   f"业务对象 {bo.code}: 父对象 {bo.parent_obj} 既不在本包内，也不…"
# 只降级「父对象 {code}」这个 token 精确命中某个被切对象的那一条。
_PARENT_TOKEN = re.compile(r"父对象\s+([A-Za-z][A-Za-z0-9_]*)")

def _downgrade_dropped_refs(issues, dropped_codes):
    from .validate import Issue
    out = []
    for i in issues:
        msg = str(getattr(i, "message", "") or "")
        m = _PARENT_TOKEN.search(msg)
        if (getattr(i, "level", "") == "error"
                and "既不在本包内" in msg
                and m and m.group(1) in dropped_codes):     # ← 精确集合成员，不是子串
            out.append(Issue("warn", i.where,
                             msg + "（该对象本次未勾选，未随包生成）"))
        else:
            out.append(i)
    return out
```
方向：**宁可漏降级（多拦）也不误降级**。加回归用例：被切对象编码是 `bo` 时，一条 message 含 `project_bo` 的无关 error **不得**被降级。

#### 10.4 口径风险 2：`keepOnConflict` 的 payload 会被前端现有逻辑丢掉

**已核实**：`app.js::analyzeSheet()` 第 3594 行是 `if (!res.ok || d.ok === false) throw new Error(...)` —— 会把 `ok:false` + `conflict:true` + 完整 payload **当失败整个丢掉**，「改编码后单张重试不必重跑模型」这条 P0-6② 落不了地。

**修法：批量路径 `analyzeOnce()` 必须特判 `conflict:true`；单张老路一行不改。**
```js
const d = await res.json().catch(() => ({}));
if (d && d.conflict === true) {
  // 撞库但模型已经产出结果：保留 payload，这一行标 failed + conflict，
  // 行内展开「编码 [____] [改好重试]」——改完不重跑模型，直接重新合并。
  return { conflict: true, error: d.error || "", data: d };
}
if (!res.ok || d.ok === false) throw new Error(d.error || `分析失败 ${res.status}`);
```
`analyzeSheet()`（单张老路）**保持原样**，不带 `keepOnConflict`、不特判 —— P0-8。

**验收标准（写进 T04）**：**撞库那张表不重跑模型就能改完编码并进合并**。

#### 10.5 两个小问题

1. **`lines.insert(4, …)` 顺序反了**（第 936–943 行）。三处都 `insert(4)`，后插的排前面 → 实际顺序是 `scope_note_line` → `obj_filter_line` → 「项目对齐」，与直觉相反。
   **修法**：把第 943 行改成 `lines.insert(5, scope_note_line)`（排在 `obj_filter_line` 之后）。
   ⚠️ 改这个会动 zip comment —— 但 **k == N 时两行都不写**，所以不影响「发头全选 == 不发头逐字节一致」断言（§9.1）。请在改完后重跑那条回归用例确认。
2. **两次全量 `validate`**：切片前第 861 行（护栏 C 统计）+ 切片后第 883 行。26 张表 × 两次全量校验，出包会明显变慢。
   **先不动**（preflight 已决定不跑 validate，避免第三次），但**在验收里记一笔实测耗时**；若不可接受再把护栏 C 的统计挪到前端（`issues[].boCode` 已具备条件）。

#### 10.6 合并前门禁（全部满足才可合并）

| # | 门禁 | 归属 |
|---|---|---|
| 1 | `POST /api/build/preflight` 上线，护栏 B 提示**出包前**在界面上可见 | 后端 + 前端 |
| 2 | `X-Scope-Notices` 响应头上线，`buildZip()` 成功后解码渲染 | 后端 + 前端 |
| 3 | 护栏 A 落地：五处禁用/横幅改用 `errorsInScope()`（含 `preflight.js`） | 前端 |
| 4 | `_downgrade_dropped_refs` 改精确 token 匹配 + 短编码不误降级的回归用例 | 后端 |
| 5 | `analyzeOnce()` 特判 `conflict:true`，撞库那张**不重跑模型**即可改编码进合并 | 前端 |
| 6 | `scope_note_line` 改 `insert(5)`；重跑「发头全选 == 不发头」回归用例 | 后端 |
| 7 | 两次全量 `validate` 的实测耗时记进验收 | 后端 |
| 8 | 全量回归绿（含 T01 基线） | 全员 |

---

### 11. PM 复核 v3 实现（v4，2026-12-17）

> PM 复核后提了 1 个 P0（**经核实为误报**）+ 1 个命名冲突 + 3 条验收补充 + 3 条拍板。本节逐条给结论。

#### 11.1 「通道 ② 断链」—— 经核实为**误报**，实现已存在

PM 的判断是「`/api/build` 路由的 `extra` 里只有 `X-Build-Report`，没有任何一行写 `X-Scope-Notices`；全仓 grep 只命中两处 docstring（843、956）」。

**实际实现存在**（`pp6kit/webui.py` 4822–4842 行，工程师在 PM 复核之后落的）：

```python
# 护栏 B/C 的**兜底通道**：zip comment 会被 512 字符截断，
# 所以同一份提示再走一个不受截断的响应头（_header_json base64，
# 前端用 decodeHeaderJson 解码）。逐级降级：先砍明细，再只留计数。
try:
    if scope_out.get("notices") or scope_out.get("scopeNote"):
        payload = {
            "notices": list(scope_out.get("notices") or []),
            "scopeNote": scope_out.get("scopeNote") or "",
            "filterLine": scope_out.get("filterLine") or "",
        }
        if len(_header_json(payload)) > _ZIP_HEADER_LIMIT:
            payload["notices"] = payload["notices"][:10]
            payload["truncated"] = True
            payload["noticeTotal"] = len(scope_out.get("notices") or [])
        if len(_header_json(payload)) > _ZIP_HEADER_LIMIT:
            payload = {"noticeTotal": len(scope_out.get("notices") or []),
                       "scopeNote": payload["scopeNote"],
                       "summaryOnly": True}
        extra["X-Scope-Notices"] = _header_json(payload)
except Exception:
    pass                      # 头是纯附加，任何异常都不阻断下载
```

**完整链路我逐段核过了，全部通**：

| 环节 | 位置 | 状态 |
|---|---|---|
| `build_zip(..., result=scope_out)` | 4788 | ✅ |
| `result` 填充（**无条件**，不在 `if dropped_codes` 里） | 997–1001 | ✅ |
| `_scope_report` 单判据（`sel is None` / `k == N` 都早返回 base） | 841– | ✅ |
| 路由读 `scope_out` 并写 `extra["X-Scope-Notices"]` | 4826–4840 | ✅ |
| `self._send(..., extra=extra)` 真正发出 | 4852 | ✅ |
| `/api/build/preflight` 路由 | 4768 | ✅ |

**结论：不需要改动。** 请工程师不要去「补」一个已经存在的实现——重复写一遍反而会造出第二个 `X-Scope-Notices` 赋值点。

**这次核对本身是有价值的**：它让我把整条链路从 `_scope_report` 一路验到 `self._send`，顺带发现一个**非阻塞的小观察**（不是缺陷）：

> 路由的发出条件是 `if scope_out.get("notices") or scope_out.get("scopeNote")`。当**只有 `filterLine`**（k < N，但既无悬空引用、未勾选对象也无错误）时不发这个头。
> 影响评估：`filterLine`（「对象筛选: 3 / 26」）已经在 zip comment 的**前部**（`insert(4)`，落在 512 字符内）且在 `X-Build-Report` 里，**不构成 P0-7 违规**。若后续想让兜底通道覆盖这种情况，把条件改成 `or scope_out.get("filterLine")` 即可——但注意这会让「发头全选」以外的每一次筛选都多一个头，属于可选优化，不进本次门禁。

#### 11.2 命名冲突：`preflight.js` 是既有文件，同名不同义（PM 判断成立）

**已核实**：`pp6kit/static/preflight.js` 是**既有文件**（`git log`：`d9e195e (tag: test0.04) feat(ui): 按 v3 设计稿重做界面`），不是本次新增。它的 `renderPreflight(d, picked)` 渲染的是**「出包前检查报告」卡片**（`#preflightReport`），口径是：

- `d.issues` **整份**（无 `boCode` 过滤）；
- `picked` 是**模块**级（`app.js:940` 调用）；
- status 文案 `errors.length ? "存在错误，暂不能出包"` —— **整份 errorCount**。

而新的 `/api/build/preflight` 是**对象级悬空引用**。两者只是名字撞车，语义完全不同。

**风险（PM 说得对）**：如果图省事把新 JSON 塞进既有 `renderPreflight()`，会 ① 两个不同概念混在一个面板，用户分不清「本地校验问题」和「对象筛选提示」；② **整份 errorCount 口径借尸还魂，P0-B 白做**。

**决定（写进 T05 验收）**：

| 要求 | 说明 |
|---|---|
| 新面板用**独立容器 + 独立函数名** | `renderScopeNotices(report)` + `<div id="scopeNotices">`，**不碰** `renderPreflight()` 的渲染职责 |
| 既有 `renderPreflight` 的 **status 判据改 `errorsInScope()`** | 它本来就在渲染 issues，改判据成本最低；`#preflightReport` 的「校验问题」明细**仍整份展示**（护栏 C：不隐藏），只有 status 与 chip 计数按范围 |
| 术语上区分 | 既有卡片叫「出包前检查报告」；新面板叫「对象筛选提示」，不叫「预检」 |

#### 11.3 三条验收补充（全部采纳，进门禁）

1. **勾选变化后必须重跑 preflight**。否则用户从 3 个改勾 5 个，面板上还挂着 3 个时的旧提示 = 误导。
   **要求**：对象区任何变化都使旧结果**立即失效**（先清空再拉，不留过期内容），debounce 约 400ms 后重拉；点「下载导入包」前若结果已过期则强制刷新一次。
2. **`errorsInScope()` 必须把 `boCode` 为空的「全局问题」永远计入**。后端 `_issue_bo_code` 的口径是「归不出来给空串 = 全局问题，宁可多拦不可漏放」，前端过滤时**不能**把空串当「不属于任何对象」放掉。
   ⚠️ 这是最容易写错的一处：`filter(i => i.boCode && picked.has(i.boCode))` 是**错的**（把全局错误全放掉了）；正确写法是 `filter(i => !i.boCode || picked.has(i.boCode))`。加回归/自测断言锁死。
3. **preflight 失败时的降级路径**：**不阻断出包**，但必须**可见地说明「预检未完成，悬空引用未核对」**，**绝不能静默当成「没有悬空引用」**。
   **要求**：失败/超时在 `#scopeNotices` 里渲染一条明确的降级说明（不是空面板、不是「无」）；此时 `X-Scope-Notices` 兜底通道仍会给出真实结果（§11.1 已确认链路通），所以降级只是「主通道没拿到」，不是「没有提示」。

#### 11.4 门禁更新（§10.6 追加 4 条，共 12 条）

| # | 门禁 | 归属 |
|---|---|---|
| 9 | 新面板用独立容器/函数名（`renderScopeNotices` / `#scopeNotices`），既有 `renderPreflight` 的 status 改 `errorsInScope()` | 前端 |
| 10 | 勾选变化使旧 preflight 结果**立即失效**并重拉，不留过期内容 | 前端 |
| 11 | `errorsInScope()` 把 `boCode === ""` 的全局错误**永远计入**（回归断言） | 前端 |
| 12 | preflight 失败时**可见地**说明「预检未完成，悬空引用未核对」，不静默当成「没有悬空引用」 | 前端 |

**回归必须覆盖的 4 条红线**（PM 提的，进门禁 8）：① 单张流程逐字不变；② 发头全选 == 不发头逐字节一致；③ 被跳过的表在界面可见；④ 误吸（`resolve` 包含匹配）必须提示。

#### 11.5 落地口径更新（§8 三条已拍板）

- **合并底稿文件名**：`PP6-批量{N}个对象-{YYYYMMDD}.xlsx`；**N == 1 仍是 `PP6-{对象名}.xlsx`**。
  ⚠️ 与我 v1 写的 `-{YYYYMMDD-HHMM}` 不同（PM 去掉了时分）——按 PM 的定。
- **续跑本地存储**：**只能全存或全不存 + 明确告知**。超阈值时**整批不存**，显式提示「本次结果未保存，刷新后需重新分析」。
  ⚠️ 这条**推翻了我 v1 的方案**（v1 是「超限时只存表名、该行回退 `skipped`」）。PM 的红线更严也更有道理：静默丢几张会让续跑时「以为已完成」，正是 P0-7 要防的形态。
- **回归前缀**：不新增，复用 `BO` / `WEB` / `BLD`。

---

### 12. 门禁逐条结论（12 条，2026-12-17 收尾）

全量回归 `tools/regress.py`：**781 条，通过 780，失败 0，跳过 1**（跳过项为需真库/真模型的既有用例）。
下面逐条给出「落点 + 回归编号 + 结论」。

| # | 门禁 | 落点 | 回归 | 结论 |
|---|---|---|---|---|
| 1 | `POST /api/build/preflight` 上线，护栏 B 提示**出包前**可见 | `webui.py::build_preflight`（906）/ 路由（4771）；前端 `runScopeCheck()` → `renderScopeNotices()` | **WEB75**、WEB73 | ✅ 通 |
| 2 | `X-Scope-Notices` 响应头上线，`buildZip()` 成功后解码渲染 | `webui.py::build_zip(result=...)` → 路由 `extra["X-Scope-Notices"]`（4843）；前端 `buildZip()` 里 `decodeHeaderJson` → `renderScopeNotices()` | **WEB76**、WEB74 | ✅ 通 |
| 3 | 护栏 A 落地：五处禁用/横幅改用 `errorsInScope()`（含 `preflight.js`） | `app.js::errorsInScope()`（944）→ banner / `updateBar()` / `renderCheckRail()` / `preflight.js::renderPreflight` | **WEB71** | ✅ 通 |
| 4 | `_downgrade_dropped_refs` 改精确 token 匹配 + 短编码不误降级 | `webui.py::_PARENT_TOKEN`（753）/ `_downgrade_dropped_refs`（756） | **WEB78** | ✅ 通 |
| 5 | `analyzeOnce()` 特判 `conflict:true`，撞库那张**不重跑模型**即可改编码进合并 | `app.js::analyzeOnce(..., {keepOnConflict})`（3798）→ `ai_batch.js::aiBatchFixCode` | **WEB69** | ✅ 通 |
| 6 | `scope_note_line` 改 `insert(5)`；重跑「发头全选 == 不发头」 | `webui.py:1060`；全选等价断言 | **WEB66**、BO90 | ✅ 通 |
| 7 | 两次全量 `validate` 的实测耗时记进验收 | 见下 | — | ✅ 已记 |
| 8 | 全量回归绿 | — | 781 条 | ✅ 781/780/0/1 |
| 9 | 新面板用独立容器/函数名（`renderScopeNotices` / `#scopeNotices`），既有 `renderPreflight` 的 status 改 `errorsInScope()` | `app.js::renderScopeNotices`（1061）；`index.html` `#scopeNotices` 与 `#objPick` **同级**（不是嵌套：嵌套会被 `renderObjectPick()` 重写 innerHTML 冲掉）；`preflight.js::renderPreflight` | **WEB72** | ✅ 通 |
| 10 | 勾选变化使旧 preflight 结果**立即失效**并重拉，不留过期内容 | `app.js::objPickChanged()`（1015）置 `scopeReport=null` + `scopeStale=true`；`scheduleScopeCheck(400)`；`buildZip()` 请求前 `if (state.scopeStale) await runScopeCheck()` 强制刷新 | **WEB77** | ✅ 通 |
| 11 | `errorsInScope()` 把 `boCode === ""` 的全局错误**永远计入** | `app.js:948` → `!i.boCode \|\| picked.has(i.boCode)` | **WEB71**（node 探针 `fs_scopeErrorsOnlyC == ["全局读取错误"]`） | ✅ 通 |
| 12 | preflight 失败时**可见地**说明「预检未完成，悬空引用未核对」，不静默当成没有悬空引用 | `app.js::renderScopeNotices` 降级分支（1076-1078） | **WEB73** | ✅ 通 |

#### 门禁 7 实测耗时（26 个对象规模，`.venv/bin/python`，Mac）

| 动作 | 平均耗时 |
|---|---|
| `validate(26 对象)` 单次 | 4.64 ms |
| `validate(26 对象)` 两次（护栏 C 需要） | 7.39 ms（多花 ≈2.8 ms） |
| `build_zip`（26 对象，无筛选，1 次 validate） | 175.0 ms/次 |
| `build_zip`（26 对象，勾 3 个，2 次 validate） | 127.9 ms/次 |
| `build_preflight`（26 对象，勾 3 个） | 4.4 ms/次 |

**结论：第二次全量 validate 占整次出包 < 3%，不构成性能问题；不改。**

#### 收尾时发现并修掉的 2 个真问题

1. **`#scopeNotices` 被嵌套在 `#objPick` 里 → 每次勾选都被冲掉**。
   `renderObjectPick()` 用 `box.innerHTML = ...` 重建整块；`#scopeNotices` 原先是它内部的一行 →
   勾一下就把提示连容器一起重建，`renderScopeNotices()` 之后拿不到节点，护栏 B/C 的提示**必然看不到**。
   修法：`index.html` 把 `#scopeNotices` 提成 `#objPick` 的**同级**（在 `#objPick` 与 `#modList` 之间）。
   WEB72 的断言随之改成「三者同级且顺序正确」。
2. **测试侧的非确定性**：`norm_zip()` 没归一化 XML 里的 `createTime/updateTime`
   （ISO 秒级）。两次出包恰好跨秒时 BO90 / WEB66 随机报「产物不一致」——**秒边界竞态**，
   不是产品回归，但会误报。`_TS_ATTR_RE` 已补进 `tests/_harness.py`。
