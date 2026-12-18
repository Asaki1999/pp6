# PP6 Studio · UI 设计规范（v18 · 2026-12-17）

> 本规范是「现状 + 目标」的统一口径。实现层落在 `pp6kit/static/style.css` 末尾的 **v18 统一层**
> （删掉该段即完整回退），可访问性修复落在 `pp6kit/static/index.html` 与 `query.js`。
> 回归：`WEB83`（v18 层结构）、`WEB84`（可访问性修复）、`WEB85`（浏览器实测，需 `--browser`）。

---

## 1. 页面与区域清单

应用是一套「固定侧栏 + 上下文栏 + 独立滚动工作区 + 状态栏」的桌面壳，共 5 个工作区、14 个区域。

| # | 工作区 / 区域 | 入口 | 主要任务 | 关键组件 |
|---|---|---|---|---|
| 1 | 侧栏导航 | 常驻 | 切换工作区 | `.mode` ×5（生成 2 + 验证 1 + 设置 1 + 隐藏的存量包修订） |
| 2 | 顶栏（上下文） | 常驻 | 当前工作区标题 / AI 状态 / 快捷键 | `.ctx`、`.ai-pill`、`.iconbtn`、`#helpPop` |
| 3 | 第 1 步 描述需求 | 新建业务配置 | 说需求 / 传文件 → 生成 | `.composer`、`.file-tile`、`.chip-btn`、`.excelbar`、`.pl-pre` |
| 4 | 第 2 步 核对字段 | 生成后 | 改字段、对话修改 | `.ai-result`、`.chat`、`#aiChatSend` |
| 5 | 第 3 步 下载导入包 | 核对完成 | 勾模块、校验、出包 | `.tabs`、`.mod-row`、`.rail3`、`#btnPackTop` |
| 6 | 新建流程配置 | 侧栏 2 | 同 3–5，多一份固定流程 XML | `#flowModeBar`、`#btnFlowXml` |
| 7 | 存量包修订（可恢复隐藏） | 侧栏 3 | 原 zip 改名 / 加字段 → 新包 | `.vstep`、`.v5a-*`、`#patchBuild` |
| 8 | 数据查询 | 侧栏 4 | 一句话查库（只读） | `.qbox`、`.q-act`、`.q-hist`、`.ex-grid`、`.q-result` |
| 9 | 系统设置 · 大模型 | 侧栏设置 | 配 Key / 模型 / 全局指令 | `.set-tab`、`.v3-form`、`#qSaveLlm` |
| 10 | 系统设置 · 数据库连接 | 同上 | 连接开关 + 连接串 + 测试 | `.db-switch`、`#qTest` |
| 11 | 系统设置 · 关于 | 同上 | 版本 / 升级 | `.up-box`、`#btnCheckUpdate` |
| 12 | 弹窗群（5 个） | 流程中触发 | 导入 zip / 克隆 / 移植 / 引入 / 相近字段确认 | `.pl-modal`、`.pl-modal-close` |
| 13 | 状态栏 | 常驻 | 就绪态 / 时钟 | `.statusbar` |
| 14 | 反馈层 | 全局 | toast / banner / loading / 空态 | `.toast`、`.banner`、`.loading`、`.hist-empty` |

---

## 2. 设计 Token（唯一来源：v13 + v6 已声明，v18 只做引用与补齐）

### 2.1 颜色

| 用途 | Token | 值 | 备注 |
|---|---|---|---|
| 工作区底 | `--bg` | `#f5f6f9` | 冷灰，略偏蓝 |
| 面板 | `--surface` / `--surface-2` / `--surface-3` | `#fff` / `#fafbfc` / `#eef1f5` | 白面板 + 两级浅底 |
| 边框 | `--border` / `--border-strong` / `--line` | `#e3e7ee` / `#cdd4df` / `#edf0f4` | 分隔线最浅 |
| 文字 | `--text` / `--text-2` / `--muted` / `--faint` | `#111827` / `#475467` / `#6b7686` / `#98a2b3` | 四级，`--faint` 仅装饰 |
| 主色 | `--accent` / `--accent-2` | `#1677ff` / `#126efa` | 链接用 `#0958d9`，按钮实心用 `#126efa` |
| 语义 | `--ok` / `--warn` / `--danger` | `#067a3c` / `#a0420b` / `#c21f27` | 各有 `-soft` 浅底 |
| 侧栏 | `--v13-side` | `#f7f8fa` | 浅色，v18 不改 |

对比度：正文 `--text` 对白 16.1:1；`--text-2` 7.4:1；`--muted` 4.9:1；按钮 L3 `#0958d9` 6.2:1；
**`--faint` 2.6:1 不达 AA，只用于装饰分隔，不承载可读信息**（v18 把 `.ft-sub` 从 `--faint` 提回 `--muted`）。

### 2.2 字体与字号

- 字体栈：`--sans`（系统字体 + PingFang SC + Microsoft YaHei）；等宽 `--mono`。
- **字号只用五档：12 / 14 / 16 / 20 / 24**。`WEB59/60/61` 自检会拦截越界字号。
- 字重 400 / 500 / 600；正文行高 1.55，标题 1.3。

### 2.3 间距与圆角、阴影

- 间距按 4 的倍数：4 / 8 / 12 / 16 / 20 / 24 / 32 / 48。
- 圆角：`--radius-sm` 8 / `--radius` 12 / `--radius-lg` 16；按钮 9、输入框 8、卡片 12。
- 阴影：`--shadow-1` 静态卡片；`--shadow-2` 浮层；`--shadow-3` 弹窗/菜单。
- 动效：`--v13-dur: 140ms`、`--v13-ease: cubic-bezier(.2,.8,.2,1)`；全站只用这两个值。

---

## 3. 按钮分级与六态矩阵

### 3.1 分级（显眼度从高到低，一屏一个 L1）

| 级别 | 选择器 | 用途 | 底色 | 文字 |
|---|---|---|---|---|
| L1 主按钮 | `.btn.primary` | 当前画面唯一主角动作 | `#126efa` | 白 |
| L2 次按钮 | `.btn` / `.btn.ghost` | 必须点的次要动作 | 白 + 描边 `#cdd4df` | `--text` |
| L3 文字按钮 | `.link` / `.linkbtn` | 行内低频动作 | 无 | `#0958d9` |
| L4 危险 | `.btn.danger` / `.btn.danger-solid` | 删除类 | 白 + 红描边 / 实心红 | `--danger` / 白 |
| L5 嵌入 | `.chip-btn` / `.v5a-chip` / `.ex` | 建议、候选、模板 | 白 + 浅边 | `--text-2` |
| 图标按钮 | `.iconbtn` / `.rh-refresh` / `.pl-modal-close` | 关闭 / 刷新 / 帮助 | 透明 | `--muted` |
| 导航选中 | `.tab` / `.step` / `.seg` / `.set-tab` | 「我在哪」不是动作 | 选中 `--accent-soft` 底 | `#0958d9` |

### 3.2 六态（全站统一，v18 补齐）

| 状态 | 视觉规则 | 实现位置 |
|---|---|---|
| 默认 | 见上表 | v3 / v6 / v13 层 |
| 悬停 | 提亮：L1 加深、L2 蓝边浅底、L3 浅蓝底、L5 蓝边、图标按钮浅灰底 | v6 层已有 |
| 点击 | 整体 `translateY(1px)` + 底色再深一档（L2 → `#eef5ff`） | v6 层已有，v18 补齐非 `:disabled` 限定 |
| 禁用 | 统一灰化：`#f2f4f7` 底 + `#e4e8f0` 边 + `#98a2b3` 字，`cursor:not-allowed`，**不再像可点** | v6 层已有；v18 覆盖 `aria-disabled="true"` |
| 加载 | `aria-busy="true"` 或 `.is-loading`：保留主色、锁交互（`.busy` 状态遮罩 + 转圈） | v18 新增 |
| 选中 | 导航类 `--accent-soft` + `#0958d9`；结构化选项（`.pc-obj.on` / `.q-act-item.on` / `.pt-src-tabs .on`）浅蓝底 + 主色边 | v6 层已有，v18 补过渡 |

### 3.3 焦点与键盘

- `:focus-visible` 一律 `outline: 2px solid var(--accent); outline-offset: 1px`；v18 修复 `body.v3` 下输入控件被旧层 `:focus { outline:none }` 压掉的问题（输入控件保留 `:focus-visible` 可见焦点环）。
  注意：`.v3-form .fctl input` 的 `outline:none` 选择器权重 (0,3,1) 高于 `body.v3 :is(input,select,textarea):focus-visible` (0,1,1)，v18 必须复制同权重选择器（`body.v3 .v3-form .fctl input:focus-visible` 等三条）否则焦点环不会出现。
  v18 曾试过给 `.fctl input` 补 `border-style: solid`（想统一输入框描边），反而顶掉设置页 `.fctl` 容器自带的边框（input 本来是 `border:0`、容器画框）——**已整段移除，别再补回来**。
- 页签实现 roving tabindex：只有当前页签 `tabindex=0`，其余 `-1`；方向键 `←/→` 切换。
- 弹窗：`role="dialog" aria-modal="true"` 已有；v18 补关闭按钮 `aria-label`（文案 × 视觉不变）。

---

## 4. 可访问性标准（WCAG AA）

- 文本对比度 ≥ 4.5:1（`--faint` 不作信息色，已在上文约束）。
- 所有可交互元素有可访问名称：纯图标按钮必须有 `aria-label` 或可见文字。
  已修：5 个 `.pl-modal-close`（`×`）→ 加 `aria-label="关闭弹窗"`；查询页「删除这条常用」（`×`）→ 加 `aria-label`。
  存量 `#qDiffBar` 本就是 `<button>`，未改动。
- 页签语义：`role="tablist"` + `role="tab"` + `aria-selected`（`#tabs` / `#patchEditTabs` / `.set-tabs` / `#qActTabs` 已有）。
- 状态可感知：`aria-busy`（加载）、`aria-disabled`（不可用但可聚焦）、`aria-expanded`（折叠菜单）、`aria-controls`（页签 → 面板）。
- 减少动效：`@media (prefers-reduced-motion: reduce)` 关闭所有过渡与下压位移（v18 补齐剩余选择器）。
- 命中区：≥ 24px；主操作 ≥ 36px；窄屏次要图标 ≥ 28px（v18 把 `.q-saved-del` 从 18px 提到 24px，`.link-btn` 补内边距到 24px 高）。

---

## 5. 响应式断点

| 断点 | 行为 |
|---|---|
| ≥ 1240 | 三栏：主区 + 右栏 |
| ≤ 1240 | 右栏收窄（286 / 300 / 320） |
| ≤ 1120 | 单栏；右栏 `display:contents` 前置，校验卡排最前 |
| ≤ 1040 | 侧栏收成 72px 图标条；存量包步骤条横排 |
| ≤ 900 | 工作区 padding 收 18；步骤条只留圆点 |
| ≤ 720 | 卡片内边距、筛选项、历史/常用胶囊收窄 |

---

## 6. 反馈提示

| 类型 | 组件 | 出现时机 | 时长 |
|---|---|---|---|
| 成功 / 失败 | `.toast` | 动作完成 | 2.6s 自动消失 |
| 阻断错误 | `.banner.error` | 校验失败、出包失败 | 常驻直到修复 |
| 警告 | `.banner.warn` | 预检、范围外错误 | 常驻 |
| 成功条 | `.next-step` | 出包成功 | 常驻 |
| 加载 | `.loading` / `.spinner` | 解析、出包、查询中 | 随任务 |
| 空态 | `.hist-empty` / `.q-empty-wrap` | 无记录、未查询 | 常驻 |

---

## 7. v18 统一层的边界（为什么这么写）

- **只追加，不删不改** v3 / v6 / v13 的规则；v18 层删掉即回退到 v17 观感。
- **v18 之后不得再出现旧主色 `#1677ff` 字面量**（WEB58 同口径，注释里也不许）。
- 层内自带全部 `@media` 分支（含 1040 断点重申 `--side-w: 72px`），否则会盖掉上层的响应式取值。
- 层内声明字号也只允许 12 / 14 / 16 / 20 / 24。
- 回归 `WEB83` 钉住：v18 标记、作用域（只含 `body.v3`）、减少动效、焦点环、加载态、字号纪律。
