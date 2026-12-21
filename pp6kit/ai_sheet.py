"""项目经理自己整理的（非标准）Excel → 标准对象模型。

为什么要单独一条路
------------------
「一句话生成」拿到的信息太少，字段全靠猜。
而项目经理手上往往已经有一份自己整理的表格——列名、示例数据、枚举值都在里面，
这是**最贴近真实需求**的输入，比任何描述都准。

做法：把表格压成一份紧凑概要（表头 + 几行样例 + 每列的取值分布），
交给 AI 映射成业务对象；生成逻辑仍复用 ai_bo.build_bo，
保证和「一句话生成」走同一条校验/出包链路。

不把整张表塞给模型：几十列 × 几百行会撑爆上下文，也没必要——
判断字段类型只需要看列名和 3~6 个样例值。
"""
from __future__ import annotations

import hashlib
import io
import json
import re

from openpyxl import load_workbook

from . import ai_bo, naming, objects
from .nlq import llm

MAX_SHEETS = 4
MAX_COLS = 24
MAX_ROWS = 6
HEADER_SCAN = 8        # 前 8 行里找真表头（跳过标题行/空行）
CELL_CHARS = 48

SHEET_EXTRA = """

============ 本次输入不是一句话，而是一份「项目经理自己整理的 Excel 」 ============

下面会给你每张表的表头、样例数据和每列的取值情况。请把它映射成一个标准业务对象：

1. **先判断这张表想记录什么业务**，起一个准确的对象名（如「采购申请」「设备台账」）；
   如果一张表里明显混了主表 + 明细行（如订单头 + 多行物料），只做主表，明细字段名里带「明细」。
2. **字段名沿用表头的中文**，不要自己改叫法；表头是英文的翻成中文名，编码按规范生成。
3. 每个字段给出 `sourceColumn`，格式 `"sheet名!表头"`，便于用户核对来源。
4. **类型判断**（这条最重要，宁可保守）：
   - 表头含「日期/时间/截止/开始/完成」→ datetime
   - 含「金额/数量/单价/比例/进度/工时/分数」→ number
   - 含「负责人/经办人/审批人/创建人」→ user
   - 含「部门/组织」→ department
   - 含「编号/单号/流水」且值形如 NO2026001 → autoNumber
   - 含「附件/文件/图纸」→ attachment
   - **某列在样例里只有少数几个重复值（≤5 种），且是中文字词**（如 草稿/进行中/已完成）→ dic，
     并在 `values` 里列出这些值
   - 关联到本系统其它对象的（如「所属项目」「所属客户」）→ object，
     `objectType` 必须填**清单里给出的对象编码**（如 project / customer）；
     不要填中文名（「项目」）、不要自己拼（pp_project），填错导入后是空下拉框；
     指向「人」的用 user，不要用 object 指员工
   - **表头里出现候选对象的名字（客户、项目、合同、产品…）就给 object，不要因为
     样例值是人能看懂的汉字（「江城晶圆制造基地」）就判成 varchar**——
     这类对象在系统里是单独维护的，填文本会导致后面统计、关联全断
   - 长段落描述 → clob；其余 → varchar
5. 忽略：纯空列、只有一两个值的序号列、明显是 Excel 备注的行。
6. 不要编造表里没有的字段。表里只写了 8 列，就只输出 8 个字段。

字段额外支持两个键：
  "values": ["草稿", "进行中", "已完成"]     // 仅 dic 类型，取自表里实际出现的值
  "sourceColumn": "Sheet1!状态"             // 来源列，便于核对

============ 另一种输入：表单规格（【单行文本】这种标记） ============

如果概要里给的是「【表单 xxx】」加上一串 `字段｜【控件类型】说明`，说明这是
业务方填的表单搜集表，不是数据表。你要**自己读说明文字，判断每个字段该怎么生成**：

1. 字段类型照说明判断（**输出只能用字段层那 14 种类型代码：varchar / number /
   datetime / clob / user / department / attachment / i18n / dic / object /
   userGroupCate / table / autoNumber / formula**，不要输出「单行文本」「下拉框」
   「数据字典」这种控件层叫法）：
   - 【单行文本】【文本】→ varchar（字符串）；【多行文本】→ clob（大文本）；
     【日期/日期选择】→ datetime（日期时间）
   - **只要说明里出现「候选值」，一律判 dic**（选项），不管前面标记是【下拉选择】
     【单选】【自动带出】还是别的，取值写进 `values`
   - **判断顺序（从硬到软，前一条命中就停）**：
     1. 说明里写了「部门选择 / 组织选择」→ department；「人员选择 / 成员选择 / 用户」→ user
     2. 说明里写了「项目选择 / 关联项目 / 关联合同」`且` 名字能在对象清单里找到 → object
     3. **其他情况一律 dic**——尤其出现「候选值」时，「研发中心、华润三九（雅安）药业…」
        这种看着像公司/部门名的，也照样是 dic（选项），不是 department、不是 object
   - **反例（这些是错的，别学）**：「项目需求单位｜【下拉选择】候选值：研发中心、
     创新药物研究院…」不是 department、也不是 object，是 **dic**，values 填那些单位名。
     理由：文档给的是一串**固定取值**，系统里没有对应的组织对象/部门树，
     判成 department 或 object 导入后就是一个空下拉，用户啥也选不到。
   - 【附件上传】【附件】→ attachment（附件列表）；【自动编号】→ autoNumber；
     【人员】→ user（用户）；【部门】→ department（部门）；金额/数量 → number（数字）
   - 【只读文本】【自动带出】【自动识别】→ 类型照常，`readonly` 设 true
2. `readonly` 默认 false。**只有说明里明确出现「只读」「自动带出」「自动识别」「自动生成」
   「不可编辑/不可修改」时才设 true**；【多行文本】【日期选择】【下拉选择】这类
   要人填写/选择的，不要设只读。
3. `values` 只要真正的取值：说明里混着「候选值：」「半自动？可编辑」这类
   解释文字时，把它们剔掉，只留「立项中、待启动、在研」这样的值。
   **候选值是分组的（说明里出现「随"XX"字段联动」+ 每行「父值：子1、子2」）时，
   必须按分组原样保留**：一条 value 写「父值：子1、子2」（例如
   `"values": ["中药：OTC、RX、双跨、其他", "化药：OTC、RX、双跨、其他", "大健康：大健康"]`），
   同时给这个字段填 `cascadeParent` = 父字段编码（「随"品种类别"联动」→ 品种类别字段的编码）。
   不要把分组拍平成不相关的候选值——拍平后级联联动就没了。
   **概要里如果直接给了「· 级联父字段：…」或「· 分组候选值（父：子）：…」，
   原样照它填 `cascadeParent` 和 `values`**，不要自己再拆一遍；
   父值只属于父字段，不要写进子字段的 `values`。
4. 对象名用表单标题去掉公司简称和「表单」二字（「三九项目立项信息表单」→「项目立项信息」）。
5. **对象编码（`code`）必须由你按 SYSTEM 规范起：语义化英文小写+下划线，绝不用拼音。**
   例：产学研合作 → `industry_academia_cooperation`、科技奖项 → `tech_award`、
   软件著作 → `software_work`、高层次人才 → `high_level_talent`、
   企业科技创新成果转化情况 → `enterprise_tech_transfer`。
   （2026-12-17：词典没收录这些行业词，以前被悄悄退成了 `chanxueyanhezuo`
   这种拼音长串，用户直接骂了）
6. 分组〔提报信息〕〔品种基本信息〕保留：同组字段排相邻，顺序按文档。
7. **文档里出现的每个字段都要输出，一个都不能少**；字段多时宁可写得紧凑
   （不写 note、不加解释），也不要截断。

============ 第三种输入：无【】标记的字段清单 ============

如果概要里是「【表单 xxx】N 个字段」，但字段说明**不是**【控件类型】标记，
而是自然语言（表头是「字段/字段名/数据项」+「字段类型/说明」两列的清单表，
每行一个字段），这是**字段清单型规格表**。说明文字按下面口径映射：

- 「R1 / R2 / R3」这类斜杠/顿号枚举的取值 → dic，把枚举值填进 `values`
- 「毫秒时间戳 / 时间戳」→ datetime；「userId」→ user；
  「部门 ID / 部门」→ department；「文件对象数组 / 附件」→ attachment
- 「下拉选项：…」→ dic，冒号后面的值填进 `values`
- 字段名括号后缀「（必填）」→ 字段 JSON `required: true`；「（非必填）」→
  `required: false`；字段名没带这类后缀就**不要**设 required（没依据不要猜）；
  「自动识别 / 自动带出 / 自动生成 / 自动计算」→ `readonly: true`，且这类只读字段
  **一律不得**再设 required（系统带出的字段谈不上必填）；
  但说明里**同时**出现 核验 / 确认 / 修改 / 补充 / 更正 时**不要**设只读（人要能改）；
  其余括号内容（如「（编号+名称）」）是字段语义的一部分，**字段名里同样全部删掉**
  （概要里已经删好了，照抄即可；不要自己把括号加回去），删掉的内容放进 `desc`
- 说明里出现「数组 / 多个 / 清单」（如「userId 数组」「部门 ID 数组」「姓名数组」）
  且该字段判成 user / department 时，输出 `"options": {"isMultiple": true}`——
  不写的话用户/部门控件是单选，多个干系人、多个部门录不进去；
  没提数组/多个的字段保持单选，其他类型不要写 isMultiple
- 说明里混着的补充解释（「PMS 侧按此去重」「推送前建议转部门名」这类）
  不是类型也不是候选值，只参考、不要把它们当成取值填进 `values`

============ 第四种输入：条目清单型规格表（条目序号｜待填写条目｜功能设置｜选项） ============

如果概要里每个字段写成 `字段名｜功能设置：…｜候选值：…｜必填`，
说明这是**条目清单型规格表**：表格每一行是一个字段（不是一条数据），
`功能设置` 那一列写的是这个字段该怎么填。请按下面口径映射：

1. **类型完全由「功能设置」决定**（输出仍然只能用字段层那 14 种类型代码）：
   - 「下拉选项 / 单选 / 多选」→ dic，`values` 用概要里「候选值」给出的那些
   - 「手动输入 / 手动文字输入 / 文本」→ varchar
   - **例外（数量/金额语义优先）**：字段名或它所在〔分组〕明显是数量/金额
     （带 金额 / 万元 / 亿元 / 数量 / 人数 / 次数 / 年限 / 面积 / 比例 / % /
     个 / 件 / 份 / 台 / 套 / 项 / 种 / 家 等计量词，或字段名是 合计 / 累计 /
     总额 / 总数 且〔分组〕是「…金额」「…数量」这类），即便功能设置写的是
     「手动输入文本」也要判 `number`——文档常常把数字项写成「手动输入文本」
     （例：〔登记技术合同书〕输出技术（份数）、〔登记技术合同成交金额（万元）〕
     输出技术 → 都判 `number`）；纯文本（名称 / 地址 / 备注 / 描述）保持
     varchar / clob
   - 「无需限制字数 / 长段落 / 概况 / 描述」→ clob
   - 「弹出日历 / 日期 / 20XX-XX-XX」→ datetime
   - 「限定输入数字 / 金额 / 数量 / 万元」→ number
   - 「上传附件 / 上传证书附件 / 上传证明文件」→ attachment
   - 「自动带出 / 自动识别 / 自动生成 / 自动计算」→ 类型照常判断，**额外**给
     `readonly: true`；但如果说明里**同时**出现 核验 / 确认 / 修改 / 补充 / 更正
     （例如「AI自动识别，识别完成后请填报人核验」），说明人必须能改，
     **不要**设只读
   - 「关联其它对象」且对象名能在对象清单里找到 → object，否则 dic
   - 「关联上一选项」「若选择"是"，带出下方两条目」这类是**联动/条件显示**说明，
     只作参考：**不要**当类型、**不要**当候选值、也不要凭它新建字段
2. **候选值是文档给定的固定取值，原样填进 `values`**——不要改写、不要增删、
   不要自己补充「其他」这类文档里没有的值。
3. **概要里给的是「选项列：<原文>」时，由你判断它是不是候选值**（功能设置写的是
   「手动输入文本 / AI自动识别」时，枚举常常就写在选项列里）：
   - 选项列内容是**固定取值**（是/否、国家级/省部级/其他、原始取得/继受取得、
     未发表/具体日期、全部权利、第一/第二/…… 这类枚举）→ 判 `dic`，
     把这些值**原样**填进 `values`；
   - 选项列内容是**示例或格式提示**（`如张XX`、`例如，1、2`、`如：20xx年…`、
     `如无可填"/"`、`填写，如张XX`、`20xx-xx-xx`）→ **不是**候选值，只作参考，
     不要填进 `values`；
   - **拿不准就判 `dic` 并把原文里的值填进 `values`**，让用户在预览里改——
     宁可多给，不要丢；
   - 有时候枚举直接写在「功能设置」里（如 `X年/长期`、`是/否`），选项列是空的：
     这时同样按固定取值判 `dic`，把功能设置里列出的值填进 `values`。
4. 概要里候选值后面跟着 `〔其中 XX 疑似粘连，请核对〕` 的，说明源文档可能漏了分隔符
   把两个值粘在了一起：把 `XX` **原样**填进 `values`，不要自己猜着切开。
   **`〔…〕` 里的内容是给人看的提示，绝对不要写进 `values` 或字段名。**
5. **字段名清洗口径**（概要里的字段名已经洗好，**照抄，不要改写**）：
   - 括号连同里面的内容**全删**（全角/半角、嵌套的也删）：概要里
     「创新平台名称」「项目经费总额」「合作方」就是最终字段名，**不要**把
     「（万元）」「（签约时间）」「（参考附件2…）」加回 `name`；
   - 删掉的括号原文，概要里会以「说明：…」给出 → 原样放进该字段的 `desc`
     （字段说明）；**必填/只读标记不算说明**，不要写进 `desc`，也不要写回名字；
   - 剥掉必填标记（`*`、`*（必填）`、`（必填）`、`（必填项）`、`*（必填，…）`），
     概要里已经剥好了，不要自己再往字段名里加「必填」；
   - 「XX：包括但不限于…」这种前面是字段名、后面是解释的，字段名只取「XX」；
   - 概要里的「原写法：…」只用来判断 required / readonly，不要当字段名。
6. `required`：概要里标了「必填」→ `required: true`；标了「只读」的字段
   **一律不得**再设 required（系统带出的字段谈不上必填）。
7. 概要里带〔分组名〕的字段，同组排相邻，顺序按文档；并列多块（生产批件/临床批件）
   的同名字段按分组区分，不要合并成一个。
8. **文档里每个条目都要输出，一个都不能少**；字段多时宁可写得紧凑
   （不写 note、不加解释），也不要截断。
"""


# 候选值可能很长（「项目研发部门」列了 37 个公司名，900 多字），
# 截断会让 AI 只看到前几个，生成出来的选项就残缺了。给个宽上限。
OPTION_CAP = 1200


def _cell_text(v) -> str:
    if v is None:
        return ""
    # 换行保留成「、」而不是空格：这类表用换行分隔候选值（级别/选项各占一行），
    # 换成空格后 AI 会当成一句话，拆不出候选值。
    s = str(v).strip().replace("\n", " ")
    if "候选值" in s or len(s) > CELL_CHARS:
        # 带候选值的说明整段保留（上限放宽到 OPTION_CAP）
        return s[:OPTION_CAP]
    return s[:CELL_CHARS]


# 数行时最多再往后数这么多行（只为数出总行数，不存内容）
_SCAN_EXTRA_ROWS = 5000


def _read_grid_info(ws, max_rows: int = 60, max_cols: int = MAX_COLS) -> tuple[list[list[str]], dict]:
    """读一张表的前若干行，并如实报告**有没有被截断**。

    坑：WPS / 部分三方工具导出的 xlsx 会把工作表尺寸写成 `A1:A1`，
    openpyxl 的 read_only 模式**信任这个声明**，于是整张表只读出 1 行。
    「三九蝶变项目表单及流程图搜集表.xlsx」26 张表全是这样，
    表现就是「一张有效表格都没读到」。reset_dimensions() 让它重新扫描。

    返回 (grid, info)，info 里 rowTruncated / colTruncated 说明是否还有内容没读进来。
    条目清单把每一行当字段，静默截断 = 静默丢字段，所以必须如实报告。
    """
    try:
        ws.reset_dimensions()
    except Exception:
        pass
    grid: list[list[str]] = []
    col_truncated = False
    total_rows = 0
    beyond_has_content = False   # 上限之外**确实**还有非空内容（尾部空行不算）
    for row in ws.iter_rows(values_only=True):
        total_rows += 1
        if len(grid) >= max_rows:
            # 只数不存：尾部全是空行时不该报「截断」，否则用户会被误导去分批
            if any(v is not None and str(v).strip() for v in (row or [])):
                beyond_has_content = True
            if total_rows > max_rows + _SCAN_EXTRA_ROWS:
                break
            continue
        cells = [_cell_text(v) for v in (row or [])]
        if len(cells) > max_cols:
            col_truncated = True
            cells = cells[:max_cols]
        grid.append(cells)
    while grid and not any(grid[-1]):
        grid.pop()
    info = {"rowTruncated": beyond_has_content, "colTruncated": col_truncated,
            "totalRows": total_rows, "readRows": len(grid), "readCols": max_cols}
    return grid, info


def _read_grid(ws, max_rows: int = 60, max_cols: int = MAX_COLS) -> list[list[str]]:
    """读一张表的前若干行（不关心截断信息时用这个）。"""
    return _read_grid_info(ws, max_rows, max_cols)[0]


def _form_score(grid: list[list[str]]) -> int:
    """有多少个格子以【开头。≥3 就当表单规格，而不是数据表。"""
    return sum(1 for row in grid for c in row if c.startswith("【"))


def _cell(grid: list[list[str]], ri: int, ci: int) -> str:
    if 0 <= ri < len(grid):
        row = grid[ri]
        if 0 <= ci < len(row):
            return row[ci]
    return ""


def _find_label(grid: list[list[str]], ri: int, ci: int) -> str:
    """从一个【说明】格子反找它的标签。

    文档里三种排法都要认：
    - 同一行左边（项目名称 | 【自动带出】）
    - 上一行同列（横向表头，说明写在下一行）
    - 上一行左边（标签单独一行、说明挤在下一行开头）
    """
    for j in range(ci - 1, max(-1, ci - 4), -1):
        t = _cell(grid, ri, j)
        if t and not t.startswith("【"):
            return t
    if ri > 0:
        for j in range(ci, max(-1, ci - 4), -1):
            t = _cell(grid, ri - 1, j)
            if t and not t.startswith("【"):
                return t
    return ""


# 分组标题允许的长度。原来是 26，实测「预算计划（根据计划完成年度日期，
# 列出各年度所需费用概况）」28 字就被当成普通内容，整个分组丢了。
# 判断"是不是分组"靠的是「整行只有一个格子」这个结构特征，
# 长度只是防呆，放宽松一点更安全。
SECTION_MAX = 40


# 标签里夹带加载条件的特征词。命中就把第一个出现的位置之后全部当"条件说明"
_COND_WORDS = ("若", "仅", "需加载", "不需加载", "需要加载", "（", "(")


def _split_label_condition(raw: str) -> tuple[str, str]:
    """「MAH持有人 若战略类别为其他…」→ ("MAH持有人", "若战略类别为其他…")

    只按**第一个**条件词切，切出来的前半段必须是合理的字段名（≤20 字、非空）。
    否则原样返回——宁可留着，也不能把正常字段名切坏。
    """
    text = (raw or "").strip()
    if not text:
        return text, ""
    # 换行分隔是最明确的信号
    if "\n" in text:
        head, _, tail = text.partition("\n")
        head, tail = head.strip(), tail.strip()
        if head and len(head) <= 20:
            return head, tail
    # 「…项目来源为"外部引进"需加载」这种条件带主语，只有"需加载"三个字
    # 会切出「…项目来源为"外部引进"」当字段名。先把"条件句的起点"找出来。
    m = re.search(r"\s*(项目来源为|战略类别为|状态为|类型为|当|若|如果)", text)
    cut = m.start() if m and m.start() > 1 else len(text)

    for w in _COND_WORDS:
        i = text.find(w)
        # 条件词出现在开头（如"是否…"）不算，至少要在第 2 个字之后
        if not (1 < i < cut):
            continue
        # 括号里是单位的不算条件：「项目总预算（含税：万元）」的括号说明是单位口径
        if w in ("（", "("):
            tail_all = text[i:]
            if "元" in tail_all or "天" in tail_all or "%" in tail_all:
                continue
        cut = i
    if cut == len(text):
        return text, ""
    head, tail = text[:cut].strip(), text[cut:].strip()
    if head and len(head) <= 20:
        return head, tail
    return text, ""


# 这些名字表示"这里是一张子表"，同名出现多次是正常的（各属不同分组的子表）
_SUB_TABLE_LABELS = {"计划表格", "明细", "子表", "表格", "列表明细"}


def _group_above(grid: list[list[str]], ri: int, span: int = 6) -> str:
    """从第 ri 行往上找最近的一个「整行只有一格」的行，当分组标题。

    为什么要往上找而不是用循环里的 cur：
    「里程碑计划（…）」写在 R26，字段在 R27；但 cur 要等循环走到 R26 才更新，
    而 R27 的字段已经用上了 R26 的值——顺序上是对的。
    问题在于 R28「预算计划」标题和 R29 字段之间隔着一行表头说明，
    只看 cur 会把 R29 归到 R26 那组。往上扫最近的分组标题最稳。
    """
    for back in range(1, span + 1):
        r = ri - back
        if r < 0:
            break
        row = grid[r]
        solid = [c for c in row if c]
        if len(solid) == 1 and not solid[0].startswith("【") and len(solid[0]) <= SECTION_MAX:
            return solid[0]
    return ""


def _extract_form(grid: list[list[str]]) -> dict:
    """把「标签 | 【控件类型】说明」的表单规格拆成「标签 + 原始说明」。

    这里只做**结构识别**（哪个是字段名、哪个是它的说明），不做任何类型判断——
    类型、候选值、是否关联对象、是否只读，全部留给 AI 按说明文字去判。

    以【说明】格子为锚点反找标签，三种排版都能覆盖：
    - 同一行左边（项目名称 | 【自动带出】）
    - 上一行同列（横向表头，说明写在下一行）
    - 上一行左边（标签单独一行、说明挤在下一行开头）

    干扰自动跳过：
    - 右侧「序号|流程节点|责任角色」流程小表：没有【标记，不成为字段
    - 示例数据行（【项目1里程碑2】每完成一个…）：上一格也是说明，找不到标签
    """
    fields: list[dict] = []
    labels: dict[str, int] = {}
    sections: list[str] = []
    title = ""
    cur = ""
    dup = 0

    for ri, row in enumerate(grid):
        if ri == 0:
            for c in row:
                if c:
                    title = c
                    break

        solid = [(ci, c) for ci, c in enumerate(row) if c]
        if len(solid) == 1:
            _ci, text = solid[0]
            if ri > 0 and not text.startswith("【") and len(text) <= SECTION_MAX:
                cur = text
                sections.append(text)

        for ci, text in enumerate(row):
            if not text.startswith("【"):
                continue
            label = _find_label(grid, ri, ci).strip()
            if not label or label.startswith("【") or len(label) > SECTION_MAX:
                continue
            # 「计划表格」这类名字在搜集表里会重复出现三四次，每次是不同子表
            # （里程碑计划 / 预算计划 / 主要风险控制）。子表一律带上它上方的分组名，
            # 既避免被当成重复字段合并，也让"这是哪个子表"一眼可见。
            group = _group_above(grid, ri) or cur or title
            is_sub = label in _SUB_TABLE_LABELS
            if label in labels or (is_sub and group and group != label):
                merged = f"{group}·{label}" if group and group != label else label
                if merged in labels:
                    dup += 1
                    continue
                labels[merged] = len(fields)
                fields.append({"label": merged, "note": text, "section": cur,
                               "alias": label, "group": group})
                continue
            labels[label] = len(fields)
            fields.append({"label": label, "note": text, "section": cur})

    # 标签里常夹着加载条件（「MAH持有人 若战略类别为其他或N/A不需加载此字段」），
    # 直接拿去生成编码会得到 76 个字符的垃圾列名。这里把"说明部分"剥出来单独存。
    for f in fields:
        f["label"], f["cond"] = _split_label_condition(f["label"])
        # 括号连同内容全删（平台统一口径 naming.clean_field_name）：
        # 表单规格的「计划表格（明细）」→「计划表格」、「附注（必填）」→「附注」。
        # rawLabel 保留剥之前的原标签（required/readonly 判定与「原写法：」用）。
        f.setdefault("rawLabel", f["label"])
        cleaned = naming.clean_field_name(f["label"], strip_marks=True)
        if cleaned and cleaned != f["label"]:
            f["label"] = cleaned
        if f.get("alias"):
            a = naming.clean_field_name(f["alias"], strip_marks=True)
            if a:
                f["alias"] = a
        if f.get("parentLabel"):
            f["parentLabel"] = naming.clean_field_name(f["parentLabel"])

    _cascade_hints(fields)
    return {"title": title, "sections": sections, "fields": fields,
            "kind": "form", "dropped": dup}


# 「随“品种类别”字段联动」→ 父字段名
_LINK_RE = re.compile(r'随\s*[“"]([^”"]{1,24})[”"]\s*(?:字段)?\s*联动')
# 一行一个父值的分组写法：中药：OTC、RX、双跨、其他
_GROUP_LINE = re.compile(r"^([^：:>＞【】\s]{1,24})[：:>＞](.+)$")
# 单行形态：「中药：OTC、RX、双跨、其他 化药：OTC、RX…」——靠「空格 + 下一个父值：」断句
_INLINE_GROUP = re.compile(
    r"(?:^|\s)([^\s：:>＞【】]{1,24})[：:>＞]\s*([^：:>＞]+?)"
    r"(?=\s+[^\s：:>＞【】]{1,24}[：:>＞]|$)")


_NA_RE = re.compile(r"(?<![A-Za-z])N/A(?![A-Za-z])", re.I)


def _split_kids(text: str) -> list[str]:
    """子项分隔（、，,；;|/），N/A 保留完整，括号/书名号里的不动。"""
    from .reader import _split_outside_brackets

    marks: list[str] = []

    def _hold(m):
        marks.append(m.group(0))
        return f"\x00{len(marks) - 1}\x00"

    held = _NA_RE.sub(_hold, str(text or ""))
    return [re.sub(r"\x00(\d+)\x00", lambda m: marks[int(m.group(1))], x).strip()
            for x in _split_outside_brackets(held)]


def _add_group(groups: dict[str, list[str]], parent: str, kids_text: str) -> None:
    parent = str(parent).strip()
    kids = _split_kids(kids_text)
    if not parent or not kids:
        return
    bucket = groups.setdefault(parent, [])
    for k in kids:
        if k not in bucket:
            bucket.append(k)


def _cascade_hints(fields: list[dict]) -> None:
    """从表单规格的说明文字里提前抽出「级联父字段」和「父→子分组」。

    模型经常把「中药：OTC、RX…」拍平，或者把父值「中药」也算进子字段。
    这里先在 Python 侧把结构化信息抽出来，作为概要的一部分喂给模型；
    即使模型还是拍平，ai_bo 的分组解析 + 父字段推断也能兜住。

    只认简单的「父：子1、子2」行（父值不含空格/【】）。像
    「【中药】新品获得：中药1类…」这种多级写法不在这里猜，交给模型。
    """
    for f in fields:
        text = f"{f.get('note') or ''} {f.get('cond') or ''}"
        m = _LINK_RE.search(text)
        if m:
            f["parentLabel"] = m.group(1).strip()
        groups: dict[str, list[str]] = {}
        note = f.get("note") or ""
        # 概要里的换行在 _cell_text 已经压成空格，所以先按行解析，
        # 再对「候选值： 中药：OTC… 化药：OTC…」这种单行形态做一次配对。
        for line in re.split(r"[\n。；;]+", note):
            mm = _GROUP_LINE.match(line.strip())
            if mm:
                _add_group(groups, mm.group(1), mm.group(2))
        m = re.search(r"候选值[：:]\s*(.+)", note)
        body = m.group(1) if m else note
        for mm in _INLINE_GROUP.finditer(" " + body):
            _add_group(groups, mm.group(1), mm.group(2))
        # 多级写法（【中药】新品获得：…）不在这里猜，避免抽出一堆错父值；
        # 只给 parentLabel，让模型按原文处理。
        if "【" in body:
            groups = {}
        # 只有一个分组不算「分组写法」（防把「L1：创新药」当级联）
        if len(groups) >= 2:
            f["groups"] = groups


# --------------------------------------------------------------- 字段清单表
# 「问题管理表单.xlsx」这类规格表：表头两列是「字段 | 字段类型」，
# 每行一个字段、第二列是自然语言说明（「字符串，PMS 侧按此去重」）。
# 它没有【】标记，_form_score=0，过去会掉进数据表分支——
# render_summary 只给模型 3 个样例字段名，AI 建出来的对象残缺。
# 识别成 form 后每行一个字段，note 带整句说明，AI 才有足够信息判类型。

# 第一列表头：说明这一列放的是字段名
FIELDLIST_NAME_WORDS = ("字段", "数据项", "属性")
# 第二列表头：说明这一列放的是类型/校验口径（「对照表」的 名称|编码 不命中，天然排除）
FIELDLIST_TYPE_WORDS = ("类型", "控件", "说明", "校验", "备注")

# 第一列取值长度上限：字段名不会超过这个长度，超长的更像普通数据
FIELDLIST_LABEL_MAX = 40
# 第一列取值 distinct/行数 的下限：字段清单每行名字都不一样，
# 重复率高的（比如按月分组的数据）不是字段清单
FIELDLIST_DISTINCT_MIN = 0.8


def _fieldlist_from_grid(grid: list[list[str]]) -> dict | None:
    """识别「字段 | 字段类型」两列的字段清单表，每行转一个字段。

    防误判护栏（真数据表不能被劫持）：
    - 表头两列必须分别命中字段名类 / 类型说明类关键词；
    - 表头 ≥5 列的表不认（那是数据表的形态，见「里程碑激励计算汇总表」）；
    - 数据行 <5 不算；
    - 第一列取值要短（≤40 字）且高度唯一（distinct 比例 ≥0.8）。

    产物与 _extract_form 同构（label/note/section），kind="form"，
    让 analyze 的字段数核对、render_summary、inventory 全部自然工作。
    """
    hit = -1
    for i, cells in enumerate(grid[:HEADER_SCAN]):
        h0 = cells[0] if cells else ""
        h1 = cells[1] if len(cells) > 1 else ""
        if not any(w in h0 for w in FIELDLIST_NAME_WORDS):
            continue
        if not any(w in h1 for w in FIELDLIST_TYPE_WORDS):
            continue
        # 表头 ≥5 列更像数据表（护栏：表头≥5 列的表不得因本改动误判）
        if sum(1 for c in cells if c) >= 5:
            continue
        hit = i
        break
    if hit < 0:
        return None

    body = [r for r in grid[hit + 1:] if any(r)]
    if len(body) < 5:
        return None
    labels = [(r[0] if r else "").strip() for r in body]
    labels = [x for x in labels if x]
    if len(labels) < 5:
        return None
    if any(len(x) > FIELDLIST_LABEL_MAX for x in labels):
        return None
    if len(set(labels)) / len(labels) < FIELDLIST_DISTINCT_MIN:
        return None

    fields = []
    for r in body:
        label = (r[0] if r else "").strip()
        if not label:
            continue  # 空行/只有说明没有名字的行跳过
        # 括号连同内容全删（平台统一口径）；rawLabel 留原表写法供「原写法：」用
        raw = label
        cleaned = naming.clean_field_name(label, strip_marks=True)
        if cleaned:
            label = cleaned
        # 第三列起（若还有）拼进说明，不丢信息
        note = "；".join(c for c in r[1:] if c)
        fields.append({"label": label, "rawLabel": raw, "note": note, "section": ""})
    if len(fields) < 5:
        return None
    # 和 _extract_form 同构：说明里出现「随"XX"联动」「父：子」也能抽出级联提示，
    # analyze 的 _apply_cascade_hints 才能把关系盖回模型输出
    _cascade_hints(fields)
    return {"title": "", "sections": [], "fields": fields,
            "kind": "form", "dropped": 0}


# --------------------------------------------------------------- 条目清单型规格表
# 「科技创新成果数据配置项.xlsx」这类规格表：表头是
# 「条目序号 | 待填写条目 | 功能设置 | 选项」，**每行一个字段**。
# 它没有【】标记、也不是「字段|字段类型」两列清单，三个老识别器全不命中，
# 过去直接掉进数据表分支——AI 只看到 4 个「列」，把「待填写条目」这一列的
# 样例值当字段，于是既没有字段也没有选项。
#
# 判别靠的是**功能设置列**：这一列写的是控件口径（下拉选项/手动输入/上传附件…），
# 真数据表里不会有这么一列，更不会有 ≥50% 的行都命中**强**控件词汇。

# 字段名列 / 序号列 / 功能设置列 / 选项列 的表头关键词
ITEMLIST_NAME_WORDS = ("待填写条目", "条目", "字段名", "字段", "数据项", "项目名称", "名称")
ITEMLIST_SEQ_WORDS = ("序号", "编号")
ITEMLIST_FUNC_WORDS = ("功能设置", "功能", "控件类型", "控件", "填写方式", "类型", "说明")
# 这几个词单独出现就足够硬（数据表的「类型/说明」列不算）
ITEMLIST_FUNC_STRONG = ("功能设置", "功能", "控件", "填写方式")
ITEMLIST_OPT_WORDS = ("选项", "候选值", "取值", "枚举", "可选项")
# 字段名列的弱词：只说明「这一列放的是名字」，不足以证明这是规格表
ITEMLIST_NAME_WEAK = ("名称", "项目", "字段")
# 数据区里某格的取值**恰好等于**这些词 → 这一行是另一张表的表头
ITEMLIST_HEADER_TOKENS = frozenset(
    ITEMLIST_NAME_WORDS + ITEMLIST_FUNC_WORDS + ITEMLIST_OPT_WORDS
    + ITEMLIST_SEQ_WORDS
    + ("字段名称", "字段类型", "条目序号", "数据项名称"))

# 功能设置列的控件词汇，分两级。
# 强词：只有控件/规格表才会写（下拉/单选/上传/弹出日历/自动带出…）。
# 弱词：普通数据表的「类型」列也会写（文本/数字/日期/格式…），不能单独作判据。
ITEMLIST_CTRL_STRONG = ("下拉", "选项", "单选", "多选", "手动输入", "手动文字",
                        "手动选择", "上传", "附件", "弹出", "日历", "自动带出",
                        "自动识别", "自动生成", "自动计算", "关联", "检索",
                        "限定输入", "无需填写", "带出", "按钮", "文本框")
ITEMLIST_CTRL_WEAK = ("文本", "文字", "数字", "日期", "格式", "固定", "显示",
                      "计算", "选择", "填写", "输入", "字数", "字符", "无需", "限定")
# 找并列块时用的词表：强词去掉「附件/关联」——这两个词在**字段名**里也常见
# （批件附件 / 关联企业内项目名称），留着会把「序号列+字段名列」误认成一块。
ITEMLIST_ANCHOR_WORDS = tuple(w for w in ITEMLIST_CTRL_STRONG
                              if w not in ("附件", "关联"))
# 功能设置里出现这些词 → 这一行是选项字段，选项列就是候选值
ITEMLIST_CHOICE_WORDS = ("下拉", "单选", "多选")

# 选项列里「解释/示例」开始的标记。原文层截断用，**不依赖具体样本的措辞**。
ITEMLIST_EXPLAIN_MARKS = ("文本框后备注：", "文本框后备注:", "备注：", "备注:",
                          "说明：", "说明:", "注：", "注:", "例如：", "例如:",
                          "如：", "如:", "详见", "参考附件")
# 选项值开头的示例性前缀
ITEMLIST_EXAMPLE_PREFIX = re.compile(r"^(?:例如|示例|例|如|填写)[：:，,\s]*")
# 字段名里的必填标记（剥标记用）
ITEMLIST_REQUIRED_MARK = re.compile(r"\*?\s*[（(]\s*必填[^）)]*[）)]")
# 判 required 用的括号组：裸「必填」两字不算（是否必填 / 必填说明 / 必填项清单）
ITEMLIST_REQUIRED_BRACKET = re.compile(r"[（(]\s*必填[^）)]*[）)]")
# 字段名截断（「XX：解释」）时前半段的长度上限
ITEMLIST_LABEL_COLON_MAX = 20
ITEMLIST_COLON_TAIL_WORDS = ("包括但不限于", "例如", "如", "即", "指", "说明")
# 这些名字且功能设置/选项列都空 → 是备注行，不是字段
ITEMLIST_NOTE_LABELS = frozenset({"备注", "说明", "注", "注意事项", "填写说明"})
# 只读判定：命中前者、且**不**命中后者（人要能改）
ITEMLIST_READONLY_WORDS = ("自动带出", "自动识别", "自动生成", "自动计算")
ITEMLIST_EDITABLE_WORDS = ("核验", "确认", "修改", "补充", "更正")

# ---- 阈值（全部提成语义化常量，不留魔法值）
ITEMLIST_MIN_FIELDS = 5
# 表头是「功能设置/控件/填写方式」硬词、且强控件词命中率 ≥0.8 时放宽到 3
# （「国产产品应用」那张表确实只有 3 个条目）
ITEMLIST_MIN_FIELDS_STRONG = 3
ITEMLIST_CTRL_HIT_MIN = 0.5          # 功能设置列强控件词命中率下限
ITEMLIST_CTRL_HIT_STRONG = 0.8       # 放宽最小条目数 / 弱表头时要求的命中率
ITEMLIST_DISTINCT_MIN = 0.8          # 第一块字段名 distinct 比例下限
ITEMLIST_NUMERIC_RATIO = 0.5         # 一列里数字占比 ≥ 这个值就算序号/数量列
ITEMLIST_ANCHOR_MIN_PAIRS = 3        # 并列块：c 与 c+1 同时有值的行数下限
ITEMLIST_ANCHOR_HIT_MIN = 0.5        # 并列块：c+1 命中锚点词的比例下限
ITEMLIST_MIN_ROWS_ABOVE = 3          # 表头行之上 ≥3 行「像数据行」→ 不许劫持
ITEMLIST_MIN_CELLS_ABOVE = 3         # 「像数据行」= 非空格子 ≥3
# 表头之上那些行的非空格子数必须**彼此一致**：真数据表每行列数稳定，
# 「编制单位|华润集团|编制日期|2026-01-01」这种信息块/图例列数往往不齐。
ITEMLIST_HEADERLIKE_CELLS = 3        # 某行 ≥3 个非空格 + 不像条目行 → 疑似另一张表的表头
ITEMLIST_HEADERLIKE_RUN = 2          # 必须**连续** ≥2 行都像表头（单行块标题行绝不截断）
ITEMLIST_MIN_FIELDS_BEFORE_CUT = 3   # 截断前必须已经收集到 ≥3 个字段（第二张表一定在数据之后）
ITEMLIST_VALUE_MAX = 60              # 候选值长度上限：超长的基本是解释句
ITEMLIST_SUBPIECE_MAX = 15           # 顿号二次切分时，单段超过这个长度就算「长段」
ITEMLIST_SUBPIECE_MIN_COUNT = 3      # 子段数 ≥3 …
ITEMLIST_SUBPIECE_MIN_SHORT = 2      # …且短段（≤15）≥2 时，仍然切
ITEMLIST_SUSPECT_VALUE_LEN = 20      # 候选值长度 >它 且自身无分隔符 → 标疑似粘连
ITEMLIST_READ_ROWS = 1000            # 条目清单路径的行上限（每行一个字段，不能截）
ITEMLIST_READ_COLS = 64              # 条目清单路径的列上限（并列块可能在 24 列外）

_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")
_BRACKET_OPEN = "（(《【「"
_BRACKET_CLOSE = "）)》】」"


def _is_num(text: str) -> bool:
    return bool(_NUM_RE.match((text or "").strip()))


def _col_mostly_numeric(grid: list[list[str]], rows, ci: int) -> bool:
    vals = [_cell(grid, ri, ci) for ri in rows]
    vals = [v for v in vals if v]
    if not vals:
        return False
    return (sum(1 for v in vals if _is_num(v)) / len(vals)) >= ITEMLIST_NUMERIC_RATIO


def _ctrl_hit(text: str, words=ITEMLIST_CTRL_STRONG) -> bool:
    """功能设置格是否命中控件词。默认只认**强**词。"""
    return any(w in (text or "") for w in words)


def _solid_count(row: list[str]) -> int:
    return sum(1 for c in row if c)


def _itemlist_header(grid: list[list[str]]) -> tuple[int, dict] | None:
    """在前 HEADER_SCAN 行里找「字段名列 + 功能设置列」的表头行。

    列归类顺序：序号 → 选项 → 功能设置 → 字段名。
    「条目序号」含「条目」，必须先被序号规则吃掉，否则会被当成字段名列。
    """
    for ri in range(min(HEADER_SCAN, len(grid))):
        row = grid[ri]
        seq = name = func = opt = -1
        extras: list[int] = []
        for ci, h in enumerate(row):
            if not h:
                continue
            if seq < 0 and any(w in h for w in ITEMLIST_SEQ_WORDS):
                seq = ci
            elif opt < 0 and any(w in h for w in ITEMLIST_OPT_WORDS):
                opt = ci
            elif func < 0 and any(w in h for w in ITEMLIST_FUNC_WORDS):
                func = ci
            elif name < 0 and any(w in h for w in ITEMLIST_NAME_WORDS):
                name = ci
            else:
                extras.append(ci)
        if name < 0 or func < 0:
            continue
        # 变体 B：字段名列与功能设置列之间「表头为空」的那一列是子字段名列
        sub = -1
        lo, hi = sorted((name, func))
        between = [c for c in range(lo + 1, hi) if not _cell(grid, ri, c)]
        if len(between) == 1:
            sub = between[0]
        return ri, {"seq": seq, "name": name, "sub": sub,
                    "func": func, "opt": opt, "extras": extras}
    return None


def _itemlist_suspect(grid: list[list[str]]) -> bool:
    """这张表**看起来**像条目清单（表头有字段名列 + 功能设置列）。

    只做便宜判断，用来决定要不要为它重读整张表（行/列上限放宽）。
    """
    return _itemlist_header(grid) is not None


def _above_rows_are_kv(rows: list[list[str]]) -> bool:
    """这些行是不是「键值交替」的信息块（编制单位|华润集团|编制日期|2026-01-01）。

    判据：每行非空格子数为偶数，奇数位（0/2/4…）是短标签词、且标签词互不相同。
    真数据表每一列是同一类数据，不会呈现这种「标签、值、标签、值」的形态。
    """
    labels: list[str] = []
    for row in rows:
        cells = [c for c in row if c]
        if len(cells) < 2 or len(cells) % 2 != 0:
            return False
        labels.extend(cells[0::2])
    if not labels or len(set(labels)) != len(labels):
        return False
    return all(len(x) <= 8 and not _is_num(x) for x in labels)


def _itemlist_above_guard(grid: list[list[str]], hr: int) -> bool:
    """表头行之上如果还有一张数据表 → 不许劫持（混合表 A）。

    只有上面那些行**同时**满足下面全部条件才判成数据表：
    - ≥ITEMLIST_MIN_ROWS_ABOVE 行、每行 ≥ITEMLIST_MIN_CELLS_ABOVE 个非空格；
    - 非空格子数彼此一致（真数据表每行列数稳定）；
    - 行内**没有任何单元格命中控件词**（强+弱）——规格表特有的口径；
    - 首列不是纯数字；
    - **不是**「键值交替」形态（编制单位|华润集团|编制日期|2026-01-01 这种
      信息块每行都是「标签、值、标签、值」，标签词互不相同）。

    只靠「≥N 行 × ≥M 格」会把真规格表整张误拒：信息块换成 3 行以后同样中招，
    必须有反向判据。
    """
    rows = [grid[ri] for ri in range(0, hr)]
    rows = [r for r in rows if _solid_count(r) >= ITEMLIST_MIN_CELLS_ABOVE]
    if len(rows) < ITEMLIST_MIN_ROWS_ABOVE:
        return False
    if len({_solid_count(r) for r in rows}) != 1:
        return False
    # 控件词判据只查**最上面那一行以下**的部分：最上面一行是那张表自己的表头，
    # 表头里出现「日期 / 文本 / 数字 / 类型」是正常的列名，不算控件口径。
    all_ctrl = ITEMLIST_CTRL_STRONG + ITEMLIST_CTRL_WEAK
    if any(_ctrl_hit(c, all_ctrl) for r in rows[1:] for c in r if c):
        return False
    firsts = [r[0] for r in rows if r and r[0]]
    if firsts and all(_is_num(x) for x in firsts):
        return False
    if _above_rows_are_kv(rows):
        return False
    return True


def _row_is_headerlike(grid: list[list[str]], ri: int, cols: dict,
                       blocks: list[dict]) -> bool:
    """这一行像不像「另一张表的表头」。

    必须同时满足：
    - 整行 ≥ITEMLIST_HEADERLIKE_CELLS 个非空格；
    - 本块功能设置格**不是**控件词、字段名格有值、序号格不是数字
      （真正的条目行要么功能设置是控件口径、要么序号是数字）；
    - 或者整行 ≥2 个格子的取值**恰好等于**表头词（字段名称/功能设置/选项…）。

    块标题行一律放行——它的语义就是分组，变体 D 在块数 ≥5 时标题行会有 ≥5 个
    非空格，不能当表头。放行条件必须是「**所有块**的功能设置格都为空」**且**
    「**每个块的字段名格都有值**」（真正的块标题行字段名格是块名；外部表头行的
    字段名格是它自己的列名、未必落在每个块的字段名列上）。
    """
    row = grid[ri]
    if (all(not _cell(grid, ri, b["func"]) for b in blocks)
            and all(_cell(grid, ri, b["name"]) for b in blocks)):
        return False
    if sum(1 for c in row if c.strip() in ITEMLIST_HEADER_TOKENS) >= 2:
        return True
    if _solid_count(row) < ITEMLIST_HEADERLIKE_CELLS:
        return False
    name = _cell(grid, ri, cols["name"])
    if not name:
        return False
    if _ctrl_hit(_cell(grid, ri, cols["func"]),
                 ITEMLIST_CTRL_STRONG + ITEMLIST_CTRL_WEAK):
        return False
    seq = _cell(grid, ri, cols["seq"]) if cols["seq"] >= 0 else ""
    if _is_num(seq):
        return False
    return True


def _itemlist_cut_row(grid: list[list[str]], hr: int, cols: dict,
                      blocks: list[dict]) -> int | None:
    """数据区里「另一张表的表头」的起始行号（混合表 B）。没有则 None。

    三条同时满足才截断：
    1. 已经收集到 ≥ITEMLIST_MIN_FIELDS_BEFORE_CUT 个字段（第二张表一定在数据之后）；
    2. **连续** ≥ITEMLIST_HEADERLIKE_RUN 行都像表头（单行的块标题行/分组行绝不截断）；
    3. 每行都满足 `_row_is_headerlike`。

    刻意**不**用「比典型行宽」判据：并列多块（变体 C/D）的行天然就宽，
    变体 B 的行也会同时填满序号/分组/子字段/功能设置/选项五列。
    """
    data_rows = [ri for ri in range(hr + 1, len(grid)) if any(grid[ri])]
    if not data_rows:
        return None
    collected = 0
    run = 0
    run_start = -1
    for ri in data_rows:
        row = grid[ri]
        if _solid_count(row) <= 1:
            continue  # 备注行
        if _row_is_headerlike(grid, ri, cols, blocks):
            if run == 0:
                run_start = ri
            run += 1
            if (run >= ITEMLIST_HEADERLIKE_RUN
                    and collected >= ITEMLIST_MIN_FIELDS_BEFORE_CUT):
                return run_start
            continue
        run = 0
        run_start = -1
        if _cell(grid, ri, cols["name"]) or (
                cols["sub"] >= 0 and _cell(grid, ri, cols["sub"])):
            collected += 1
    return None


def _scan_blocks(grid: list[list[str]], rows: list[int], start_col: int,
                 ncols: int, require_gap: bool) -> list[dict]:
    """从 start_col 往右找并列块。

    require_gap=True：必须隔至少一个整列全空的列才认（原来的逻辑）；
    require_gap=False：只要锚点条件成立就认（两块之间没有空列时的兜底）。
    """
    found_blocks: list[dict] = []
    used_end = start_col - 1
    pos = start_col
    while pos < ncols:
        if require_gap:
            j = pos
            while j < ncols and any(_cell(grid, ri, j) for ri in rows):
                j += 1
            if j >= ncols:
                break
            scan_from = j + 1
        else:
            scan_from = pos
        found = -1
        for c in range(scan_from, ncols - 1):
            if c <= used_end:
                continue
            if _col_mostly_numeric(grid, rows, c):
                continue
            pairs = [ri for ri in rows
                     if _cell(grid, ri, c) and _cell(grid, ri, c + 1)]
            if len(pairs) < ITEMLIST_ANCHOR_MIN_PAIRS:
                continue
            if _col_mostly_numeric(grid, rows, c + 1):
                continue
            hit = sum(1 for ri in pairs
                      if _ctrl_hit(_cell(grid, ri, c + 1), ITEMLIST_ANCHOR_WORDS))
            if hit / len(pairs) < ITEMLIST_ANCHOR_HIT_MIN:
                continue
            found = c
            break
        if found < 0:
            break
        opt = -1
        if found + 2 < ncols:
            vals = [_cell(grid, ri, found + 2) for ri in rows
                    if _cell(grid, ri, found + 2)]
            if vals and (sum(1 for v in vals
                             if _ctrl_hit(v, ITEMLIST_ANCHOR_WORDS)) / len(vals)
                         < ITEMLIST_ANCHOR_HIT_MIN):
                opt = found + 2
        seq = -1
        if found - 1 > used_end and _col_mostly_numeric(grid, rows, found - 1):
            seq = found - 1
        found_blocks.append({"seq": seq, "name": found, "sub": -1,
                             "func": found + 1, "opt": opt, "extras": []})
        used_end = opt if opt >= 0 else found + 1
        pos = used_end + 1
    return found_blocks


def _itemlist_blocks(grid: list[list[str]], hr: int, cols: dict,
                     rows: list[int]) -> tuple[list[dict], list[str]]:
    """找并列块（变体 C/D）。返回 (blocks, notices)。

    两轮扫描：
    1. 先按「隔一个整列全空的列」找（最稳）；
    2. 找不到再用**不要求空列**的锚点条件扫一遍——两块之间没有整列全空时，
       原来的逻辑会把第二块静默丢掉。

    扫完还有「看起来像块但没认出来」的列 → 出 notice，绝不静默丢。
    """
    ncols = max((len(r) for r in grid), default=0)
    blocks = [dict(cols)]
    notices: list[str] = []
    used_end = max(c for c in (cols["seq"], cols["name"], cols["sub"],
                               cols["func"], cols["opt"]) if c >= 0)
    extra = _scan_blocks(grid, rows, used_end + 1, ncols, require_gap=True)
    if not extra:
        extra = _scan_blocks(grid, rows, used_end + 1, ncols, require_gap=False)
        if extra:
            notices.append("检测到并列块，但两块之间没有整列全空的列，已按控件词锚点识别，"
                           "请核对列对齐是否正确")
    blocks.extend(extra)

    # 兜底提示：还有「c 与 c+1 同时有值 ≥3 行、c+1 大多命中控件词」却没进块的列
    taken = set()
    for b in blocks:
        for key in ("seq", "name", "sub", "func", "opt"):
            if b.get(key, -1) >= 0:
                taken.add(b[key])
    # 兜底：右侧还有「c 与 c+1 同时有值 ≥3 行」的列却没进块 → 出 notice。
    # 不强求锚点词：下半部分那张数据表（编码|数量）本来就不命中控件词，
    # 静默忽略会让用户以为概要已经覆盖了整张表。
    for c in range(used_end + 1, ncols - 1):
        if c in taken:
            continue
        pairs = [ri for ri in rows
                 if _cell(grid, ri, c) and _cell(grid, ri, c + 1)]
        if len(pairs) >= ITEMLIST_ANCHOR_MIN_PAIRS:
            notices.append(f"第 {c + 1} 列起还有内容没读进来，"
                           f"请核对这张表右侧是否还有第二块内容")
            break
    return blocks, notices


def _split_outside(text: str, seps: str) -> list[str]:
    """按 seps 切，但括号（（）《》【】「」）里的分隔符不动。

    「技术开发（委托研发/合作研发）」里的 / 是语义的一部分，切开就废了。
    """
    out: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in text or "":
        if ch in _BRACKET_OPEN:
            depth += 1
        elif ch in _BRACKET_CLOSE:
            depth = max(0, depth - 1)
        if depth == 0 and ch in seps:
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf))
    return [x.strip() for x in out if x.strip()]


def _strip_explain_tail(text: str) -> str:
    """原文层按解释标记截掉尾巴。

    「是/否 文本框后备注：国家级包含…」→ 只留「是/否」；
    整格就是「如：20xx年…」→ 返回空串（整格都是解释，丢弃）。
    截断后多出来的开括号（「甲/乙/丙（备注：…」）一并去掉。
    """
    s = (text or "").strip()
    cut = -1
    for mark in ITEMLIST_EXPLAIN_MARKS:
        i = s.find(mark)
        if i >= 0 and (cut < 0 or i < cut):
            cut = i
    if cut < 0:
        return s
    head = s[:cut].strip()
    while head and head[-1] in _BRACKET_OPEN:
        head = head[:-1].strip()
    return head


def _split_option_values(text: str) -> list[str]:
    """选项列原文 → 候选值片段。

    1. 先按强分隔符 / ； ; | 在**括号深度 0** 切；
    2. 每个段再按 、，切，但**只在下列任一条件成立时才切**（主理人 2026-12 定死）：
       - 切出的**所有**子段都 ≤ ITEMLIST_SUBPIECE_MAX(15)；**或**
       - 子段数 ≥ ITEMLIST_SUBPIECE_MIN_COUNT(3) **且** 短段（≤15）≥
         ITEMLIST_SUBPIECE_MIN_SHORT(2)。
       否则整段保留成一个值——「对产品、方法或者其改进所提出的新的技术方案」
       里的顿号是标点，不是候选值分隔符（它只有 2 个子段，天然不切）；
    3. 任何一段里还留着空白 → 再按空白切（补「乙 丙」这种漏网）；
    4. 一个分隔符都没有时整体按空白切（「国家重点研发计划 国家自然科学基金…」）。
    """
    parts = _split_outside(text, "/；;|")
    out: list[str] = []
    for seg in parts:
        subs = _split_outside(seg, "、，")
        if len(subs) <= 1:
            out.append(seg)
            continue
        short = sum(1 for x in subs if len(x) <= ITEMLIST_SUBPIECE_MAX)
        if (short == len(subs)
                or (len(subs) >= ITEMLIST_SUBPIECE_MIN_COUNT
                    and short >= ITEMLIST_SUBPIECE_MIN_SHORT)):
            out.extend(subs)
        else:
            out.append(seg)
    # 还带空白的段（乙 丙）→ 按空白补一刀
    flat: list[str] = []
    for seg in out:
        if " " in seg or "\t" in seg:
            flat.extend(_split_outside(seg, " \t"))
        else:
            flat.append(seg)
    if len(flat) <= 1:
        flat = _split_outside(text, " \t")
    return flat


def _clean_option_values(text: str) -> list[str]:
    """选项列原文 → 候选值。

    先在原文层截掉解释尾巴（F4），再切分，最后**只按长度丢单个超长段**，
    不再按样本专属短语整段过滤（F12）——解释句由原文层截断 + optRaw 兜底。
    """
    head = _strip_explain_tail(text)
    if not head:
        return []
    out: list[str] = []
    for raw in _split_option_values(head):
        v = ITEMLIST_EXAMPLE_PREFIX.sub("", raw).strip()
        v = v.strip("；;，,、|/ ").strip()
        if not v:
            continue
        if len(v) > ITEMLIST_VALUE_MAX:
            continue
        if v not in out:
            out.append(v)
    return out


def _is_choice_func(func: str) -> bool:
    """功能设置是不是下拉/单选/多选。

    「关联上一选项；若是，则手动输入文本」里也有「选项」，但它是联动说明，
    不是候选值来源，必须排除。
    """
    text = func or ""
    if any(w in text for w in ITEMLIST_CHOICE_WORDS):
        return True
    if "选项" in text and "上一选项" not in text and "关联" not in text:
        return True
    return False


def _is_required(raw: str) -> bool:
    """只认标记形态：带 *，或命中括号组（必填）/（必填项）/（必填，…）。

    裸「必填」两字不算——「是否必填」「必填说明」「必填项清单」是字段名本身。
    """
    text = raw or ""
    return "*" in text or bool(ITEMLIST_REQUIRED_BRACKET.search(text))


def _is_readonly(note: str) -> bool:
    """自动带出/识别/生成/计算 → 只读；但含 核验/确认/修改/补充/更正 时人要能改。"""
    text = note or ""
    if any(w in text for w in ITEMLIST_EDITABLE_WORDS):
        return False
    return any(w in text for w in ITEMLIST_READONLY_WORDS)


def _cut_label_at_colon(text: str) -> str:
    """「XX：包括但不限于…」→ XX。只在**括号深度为 0** 时生效，且前半段 ≤20 字。"""
    depth = 0
    for i, ch in enumerate(text):
        if ch in _BRACKET_OPEN:
            depth += 1
        elif ch in _BRACKET_CLOSE:
            depth = max(0, depth - 1)
        elif depth == 0 and ch in "：:":
            head, tail = text[:i].strip(), text[i + 1:].strip()
            if (head and len(head) <= ITEMLIST_LABEL_COLON_MAX and tail
                    and any(w in tail for w in ITEMLIST_COLON_TAIL_WORDS)):
                return head
            return text
    return text


# 条目清单的「待填写条目」是字段名列：从源表直接来的字段名，按平台统一口径清洗
# （括号连同内容全删，见 naming.clean_field_name）；分组名/标题不洗（「成交金额（万元）」
# 作为父条目名仍是原样）。
def _clean_label(raw: str) -> str:
    """字段名清洗：剥必填标记 + **括号连同内容全删**（用户 2026-12 定的口径）。

    「创新平台名称（参考附件2，如有请填具体名称，其余填否）」→「创新平台名称」；
    「项目经费总额（万元）*（必填）」→「项目经费总额」；
    「合作模式（合作各方出资类型、比例、方式)」→「合作模式」。

    括号里是单位（「（万元）」）也一样删——单位不进字段名，数字类型由
    ``ai_bo.has_numeric_semantic`` 按原写法（rawLabel）另行判定。
    删完为空才退回原样。括号深度 0 的「XX：包括但不限于…」仍只取 XX（截断前
    括号已被删掉，这里的深度判断只剩下兜底作用）。
    """
    from .naming import clean_field_name

    s = clean_field_name(raw, strip_marks=True)
    if not s:
        s = (raw or "").strip()
    return _cut_label_at_colon(s)


def _itemlist_from_grid(grid: list[list[str]], title: str = "") -> dict | None:
    """识别「条目序号 | 待填写条目 | 功能设置 | 选项」的条目清单型规格表。

    产物与 _extract_form / _fieldlist_from_grid 同构（kind="form"），
    让 analyze 的字段数核对、render_summary、cross_sheet_dupes 全部自然工作。

    防误判护栏（真数据表不能被劫持）：
    - 表头必须同时有字段名列与功能设置列；
    - 表头行之上有另一张数据表（混合表 A）→ 不认；
    - 表头只是泛泛的「类型/说明」且没有选项列 → 不认；
    - 功能设置列 ≥50% 的字段行命中**强**控件词汇（最强信号）；
    - 有效字段行 ≥5（硬表头 + 强命中率 ≥0.8 时放宽到 3）；
    - 第一块的字段名 distinct 比例 ≥0.8、且不是纯数字列。
    """
    head = _itemlist_header(grid)
    if head is None:
        return None
    hr, cols = head
    # 护栏：表头行之上还有一张数据表 → 不劫持（混合表 A）
    if _itemlist_above_guard(grid, hr):
        return None
    # 护栏：表头只是泛泛的「类型/说明」时必须有选项列
    func_head = _cell(grid, hr, cols["func"])
    strong_head = any(w in func_head for w in ITEMLIST_FUNC_STRONG)
    if cols["opt"] < 0 and not strong_head:
        return None

    # 护栏：数据区中途出现「像另一张表的表头」→ 在那一行截断（混合表 B）
    notices: list[str] = []
    all_rows = [ri for ri in range(hr + 1, len(grid)) if any(grid[ri])]
    blocks, block_notes = _itemlist_blocks(grid, hr, cols, all_rows)
    notices.extend(block_notes)
    cut = _itemlist_cut_row(grid, hr, cols, blocks)
    data_rows = list(range(hr + 1, len(grid)))
    if cut is not None:
        data_rows = [ri for ri in data_rows if ri < cut]
        notices.append(f"这张表下半部分是另一张数据表（从第 {cut + 1} 行起），已忽略")

    fields: list[dict] = []
    sections: list[str] = []
    seen: set[str] = set()
    first_block_names: list[tuple[str, str]] = []
    first_block_rows = 0
    first_block_hits = 0
    func_hits_all = 0        # 强 + 弱控件词
    func_hits_strong = 0     # 只有强控件词
    func_rows = 0
    all_ctrl = ITEMLIST_CTRL_STRONG + ITEMLIST_CTRL_WEAK

    def _add_section(text: str) -> None:
        if text and text not in sections:
            sections.append(text)

    for bi, b in enumerate(blocks):
        cur_title = ""
        cur_group = ""
        for ri in data_rows:
            row = grid[ri]
            if not any(row):
                continue
            # 整行只有一格 = 备注行，不是字段（也不是块标题）
            if _solid_count(row) <= 1:
                continue
            name = _cell(grid, ri, b["name"])
            sub = _cell(grid, ri, b["sub"]) if b["sub"] >= 0 else ""
            func = _cell(grid, ri, b["func"])
            opt = _cell(grid, ri, b["opt"]) if b["opt"] >= 0 else ""
            seq = _cell(grid, ri, b["seq"]) if b["seq"] >= 0 else ""

            if not func and not opt and not sub:
                # 块标题行：落在序号格（变体 C）或字段名格（变体 D）
                if name and (not seq or not _is_num(seq)):
                    cur_title = name
                    _add_section(name)
                    continue
                if seq and not _is_num(seq):
                    cur_title = seq
                    _add_section(seq)
                    continue
                if not name:
                    continue
            if not name and not sub:
                continue

            if sub:
                if name:
                    cur_group = name
                    _add_section(name)
                raw = sub
                section = cur_group or cur_title
            else:
                raw = name
                section = cur_title

            label = _clean_label(raw)
            if not label:
                label = raw.strip()
            if not label:
                continue
            # 「备注」这类行且功能设置/选项列都空 → 拿不到任何信息，不当字段
            if (label in ITEMLIST_NOTE_LABELS and not func and not opt):
                continue

            parts: list[str] = []
            if func:
                parts.append(func)
            for c in b.get("extras") or []:
                t = _cell(grid, ri, c)
                if t:
                    parts.append(t)
            note = "；".join(parts)

            f = {"label": label, "rawLabel": raw, "note": note,
                 "section": section, "alias": label}
            # 字段名里删掉的括号原文 → 字段说明（desc）：用户口径是「名字里的括号
            # 全删」，但「（万元）」「（签约时间）」「（高校、医院…）」这些原本是
            # 口径/单位，删了就丢了——留在字段说明里，出包后系统里仍看得见。
            # 纯必填标记（（必填）/（必填项））不是说明，不收；「（必填，需与合同…）」
            # 只收必填后面那段。
            _par = []
            for _t in naming.paren_texts(raw):
                if re.fullmatch(r"必填\s*(?:项)?", _t):
                    continue
                _t = re.sub(r"^必填\s*[，,、]\s*", "", _t).strip()
                if _t:
                    _par.append(_t)
            if _par:
                f["descNote"] = "；".join(_par)
            if opt:
                # 选项列原文**永远**单独给出去：解析层不替模型判断它是不是候选值
                f["optRaw"] = opt
                if _is_choice_func(func):
                    values = _clean_option_values(opt)
                    if values:
                        f["values"] = values
            if _is_required(raw):
                f["required"] = True
            if _is_readonly(note):
                f["readonly"] = True

            func_rows += 1
            if func and _ctrl_hit(func, all_ctrl):
                func_hits_all += 1
                if _ctrl_hit(func):
                    func_hits_strong += 1
            if bi == 0:
                first_block_rows += 1
                # distinct 按「分组+字段名」算：变体 B 里同一个子字段名
                # （输出技术/吸纳技术/合计）会在不同分组下各出现一次，
                # 它们是不同字段，不能因为重名就判成数据表
                first_block_names.append((section, label))
                if func and _ctrl_hit(func, all_ctrl):
                    first_block_hits += 1

            # 跨块重名（生产批件/临床批件两块的字段名一模一样）→ 全组统一带分组名
            # （见 _disambiguate_same_name：不是「先到先得、后到的才加前缀」）。
            # alias 保留不含分组前缀的原名，补齐链路比对时不误判成缺失。
            seen.add(label)
            fields.append(f)

    if not fields or not func_rows:
        return None
    # 基础门槛：强 + 弱控件词一起算（功能设置列只写「文本/数字/日期」的真表也要认）
    ratio_all = func_hits_all / func_rows
    if ratio_all < ITEMLIST_CTRL_HIT_MIN:
        return None
    ratio_strong = func_hits_strong / func_rows
    name_head = _cell(grid, hr, cols["name"])
    weak_name = any(w in name_head for w in ITEMLIST_NAME_WEAK)
    if weak_name and not strong_head and cols["seq"] < 0:
        # 弱表头 + 无硬词 + 无序号列：必须靠**强**词高命中率才认
        # （「名称｜类型｜选项」的字典定义表就是被这条挡住的）
        if ratio_strong < ITEMLIST_CTRL_HIT_STRONG:
            return None
    min_fields = (ITEMLIST_MIN_FIELDS_STRONG
                  if (strong_head and ratio_strong >= ITEMLIST_CTRL_HIT_STRONG)
                  else ITEMLIST_MIN_FIELDS)
    if len(fields) < min_fields:
        return None
    if first_block_rows:
        if _col_mostly_numeric(grid, data_rows, cols["name"]):
            return None
        if len(set(first_block_names)) / len(first_block_names) < ITEMLIST_DISTINCT_MIN:
            return None
        if first_block_hits / first_block_rows < ITEMLIST_CTRL_HIT_MIN:
            return None

    _cascade_hints(fields)
    # _cascade_hints 是给【表单规格】写的：说明里出现「如：第三、第五」这种
    # 示例时，它会当成「父：子」分组。条目清单的 note 是功能设置原文，
    # 只有真出现「随"XX"联动」才认，否则把抽出来的分组丢掉。
    for f in fields:
        note = f.get("note") or ""
        if "联动" not in note:
            f.pop("groups", None)
            f.pop("parentLabel", None)
    _disambiguate_same_name(fields)
    return {"title": title, "sections": sections, "fields": fields,
            "kind": "form", "dropped": 0, "notices": notices}


def _disambiguate_same_name(fields: list[dict]) -> None:
    """跨〔分组〕的同名字段（登记技术合同书·输出技术 / 成交金额·输出技术）
    全部带上父条目名，而不是「先到先得、后面才加前缀」。

    原逻辑：见到的第一个「输出技术」不带前缀，后到的才变「分组·输出技术」——
    结果就是第一组孤零零叫「输出技术」、第二组叫「登记技术合同成交金额（万元）·输出技术」，
    界面上看起来像两个不相干的东西，也叫不出各自属于哪个父条目。
    正确做法：先扫一遍数每个 label 出现了几次；出现 >1 次的，**所有**同名的
    都取「分组·字段名」（分组为空才退成（2）序号）。
    """
    # 先记原始名：上一段「后到的重名才加前缀」已经把第一组之外的改成了
    # 「分组·字段名」，直接按当前 label 统计会把它们当成两个不同名字，
    # 第一组永远落单。rawLabel 才是源文档里真正的字段名。
    from collections import Counter

    def _bare(f):
        return (f.get("label") or "").strip()

    # 同一原始名被多个分组各写了一遍 → 这些组都要带父条目名
    bare_count = Counter(_bare(f) for f in fields)
    for f in fields:
        name = _bare(f)
        if bare_count[name] <= 1:
            continue
        sec = (f.get("section") or "").strip()
        if not sec or sec == name:
            continue
        want = f"{sec}·{name}"
        # 同一分组内重名（同组两行一模一样，极少）才补序号
        if any(o is not f and o.get("label") == want for o in fields):
            n = 2
            while any(o is not f and o.get("label") == f"{want}（{n}）" for o in fields):
                n += 1
            want = f"{want}（{n}）"
        f["label"] = want


def _table_from_grid(grid: list[list[str]]) -> dict | None:
    """数据表：前几行里非空格子最多的那行当表头（跳过标题行/空行）。"""
    best, best_n = 0, -1
    for i, cells in enumerate(grid[:HEADER_SCAN]):
        n = sum(1 for c in cells if c)
        if n > best_n:
            best, best_n = i, n
    if best_n < 2:
        return None

    header = grid[best]
    body = [r for r in grid[best + 1:] if any(r)][:MAX_ROWS]
    cols = []
    for i, h in enumerate(header):
        if not h:
            continue
        vals = [r[i] for r in body if i < len(r) and r[i]]
        cols.append({
            "header": h,
            "samples": list(dict.fromkeys(vals))[:3],
            "distinct": len(set(vals)),
            "nonEmpty": len(vals),
        })
    if not cols:
        return None
    return {"columns": cols, "headerRow": best + 1, "kind": "table",
            "rowCount": max(0, len(grid) - best - 1)}


# 批量分析时同一个文件会被读 N 次（26 张表 → 26 次请求）。
# 解析是纯函数（data 字节 → parsed / inventory / notices），缓存不改变任何输出，
# 只是省掉 25 次整本重解析。上限 2 份：一份正在分析、一份刚换的新文件。
_PARSE_CACHE: dict[str, dict] = {}
_PARSE_CACHE_MAX = 2


def _parse_workbook(data: bytes) -> dict:
    """把整本工作簿解析一遍，结果按 ``sha1(data)`` 缓存（最多留 2 份）。

    缓存的是**解析结果**（inventory / parsed / 每张表的读表提示 / 跨表重复字段），
    不含任何与「选哪张表」有关的判断——那个判断留在 summarize() 里，
    所以同一份 data 连续调两次 summarize()（第二次命中缓存）输出必须完全相同，
    且 only=A 与 only=B 两次调用互不污染。
    """
    key = hashlib.sha1(data).hexdigest()
    hit = _PARSE_CACHE.get(key)
    if hit is not None:
        return hit

    wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    inventory: list[dict] = []
    parsed: list[dict] = []

    sheet_notices: dict[str, list[str]] = {}
    for ws in wb.worksheets:
        grid = _read_grid(ws)
        if not grid:
            # 表头在第 24 列之外时 24 列上限会读出空表 → 用条目清单的列上限重读一次
            grid = _read_grid(ws, ITEMLIST_READ_ROWS, ITEMLIST_READ_COLS)
        if not grid:
            inventory.append({"name": ws.title, "kind": "empty",
                              "fieldCount": 0, "title": ""})
            continue
        table = _table_from_grid(grid)
        if _form_score(grid) >= 3:
            got = _extract_form(grid)
            # 表单规格识别得太少、而这张表又有像样的表头（≥5 列）→ 它其实是数据表，
            # 「里程碑激励计算汇总表」就是：表头在第 4 行，下面几行的【】只是列说明
            if len(got["fields"]) < 5 and table and len(table["columns"]) >= 5:
                got = table
        else:
            # 没有【】标记：先试「字段 | 字段类型」的字段清单表（问题管理表单.xlsx），
            # 认不出再落回数据表。字段清单的护栏见 _fieldlist_from_grid。
            got = _fieldlist_from_grid(grid)
            if not got and _itemlist_suspect(grid):
                # 条目清单把每一行当字段：60 行 / 24 列的上限会**静默丢字段**，
                # 所以判成（或疑似）条目清单时必须重读整张表。
                big, info = _read_grid_info(ws, ITEMLIST_READ_ROWS, ITEMLIST_READ_COLS)
                got = _itemlist_from_grid(big, ws.title)
                if got:
                    if info["rowTruncated"]:
                        got["truncated"] = {"rows": info["totalRows"],
                                            "read": info["readRows"]}
                        sheet_notices.setdefault(ws.title, []).append(
                            f"「{ws.title}」有 {info['totalRows']} 行，"
                            f"只读到前 {info['readRows']} 行，"
                            f"后面的条目没进概要，请分批处理或精简这张表")
                    if info["colTruncated"]:
                        got["truncatedCols"] = {"cols": info["readCols"]}
                        sheet_notices.setdefault(ws.title, []).append(
                            f"「{ws.title}」超过 {info['readCols']} 列，"
                            f"更右侧的并列块没读进来，请确认这张表没有第二块内容")
            if not got:
                got = table
        if not got:
            inventory.append({"name": ws.title, "kind": "empty", "fieldCount": 0, "title": ""})
            continue
        n = len(got["fields"]) if got["kind"] == "form" else len(got["columns"])
        inventory.append({"name": ws.title, "kind": got["kind"], "fieldCount": n,
                          "title": got.get("title") or ""})
        for note in got.get("notices") or []:
            sheet_notices.setdefault(ws.title, []).append(f"「{ws.title}」{note}")
        if n:
            parsed.append({"name": ws.title, **got})
    wb.close()

    got_all = {
        "inventory": inventory,
        "parsed": parsed,
        "sheet_notices": sheet_notices,
        # 跨 sheet 的疑似重复字段：本来就对**全部 parsed** 算，不受 only 影响，
        # 放进缓存让清单接口与分析接口拿到同一份（纯函数，结果一致）。
        "crossDupes": cross_sheet_dupes(parsed),
    }
    if len(_PARSE_CACHE) >= _PARSE_CACHE_MAX:
        _PARSE_CACHE.pop(next(iter(_PARSE_CACHE)))
    _PARSE_CACHE[key] = got_all
    return got_all


def summarize(data: bytes, only: str | None = None) -> dict:
    """把 Excel 压成概要。

    两类表分开处理：
    - 数据表：表头 + 样例值（原来的路）
    - 表单规格：`标签 | 【控件类型】说明`，直接拆出字段（新增）

    还有第三种：「字段 | 字段类型」的字段清单表（无【】标记，每行一个字段、
    说明是自然语言），也按表单规格处理——见 _fieldlist_from_grid。

    第四种：「条目序号 | 待填写条目 | 功能设置 | 选项」的条目清单型规格表，
    同样每行一个字段——见 _itemlist_from_grid。

    传 only 只分析指定那张（26 张表单的表，一次只生成一个对象才合理）。

    解析走 _parse_workbook() 的进程内缓存；本函数只做「选哪张 + 提示过滤」，
    输出与改造前逐字一致。
    """
    pool = objects.catalog()
    got = _parse_workbook(data)
    inventory: list[dict] = got["inventory"]
    parsed: list[dict] = got["parsed"]
    sheet_notices: dict[str, list[str]] = got["sheet_notices"]

    if only:
        picked = [p for p in parsed if p["name"] == only] or parsed[:1]
    else:
        # 默认第一张表单（工作簿顺序），和人的直觉一致：先看第一页。
        # 以前按「字段最多」挑，26 张表的文件会默认落到 57 个字段的那张，又慢又不对。
        forms = [p for p in parsed if p["kind"] == "form"]
        picked = forms[:1] if forms else parsed[:MAX_SHEETS]

    # 只保留**被选中**的 sheet 的提示：分析小表却收到大表的截断警告会误导用户
    notices = [n for p in picked for n in sheet_notices.get(p["name"], [])]
    return {"sheets": picked, "inventory": inventory, "sheetCount": len(inventory),
            # 读表阶段的提示（截断 / 混合表下半部分被忽略），绝不允许静默丢数据
            "notices": notices,
            # 跨 sheet 的疑似重复字段：一次只分析一张表时，靠这个提醒
            "crossDupes": got["crossDupes"]}


def inventory(data: bytes) -> dict:
    """整本工作簿的表清单（**零模型调用**，只解析不出概要）。

    批量分析的表清单面板靠它一次拿全：26 张表只解析一遍，
    之后每张表的分析请求命中同一个解析缓存。

    与 summarize() 的两处刻意差别：
    - 不做 pick：没有「选哪张」的概念，inventory 就是全部表；
    - notices 返回**全部 sheet** 的读表提示（清单页要能标出哪张表被截断），
      单张分析仍只返回被选中那张的提示（不变）。
    """
    got = _parse_workbook(data)
    inv: list[dict] = got["inventory"]
    sheet_notices: dict[str, list[str]] = got["sheet_notices"]
    # 按工作簿顺序收集，保证同一份文件两次调用顺序一致
    all_notices = [n for it in inv for n in sheet_notices.get(it["name"], [])]
    return {
        "inventory": inv,
        "sheetCount": len(inv),
        # 空表不进清单（fieldCount = 0），但必须告诉用户「另有 k 张空表未列出」
        "emptyCount": sum(1 for it in inv if not it.get("fieldCount")),
        "crossDupes": got["crossDupes"],
        "notices": all_notices,
    }


# 候选值里「疑似粘连」的提示：解析层不猜切分，只提示模型/用户核对。
# 标记必须放在候选值**外面**——写进值里面会被模型原样抄进 values，污染业务数据。
_VALUE_SEPS = "、，；;|/"
_LEFTOVER_STRIP = re.compile(r"[、，；;|/\s]")


def _suspect_values(values: list[str]) -> list[str]:
    """长度 >ITEMLIST_SUSPECT_VALUE_LEN 且自身不含任何分隔符的值。

    多半是源文档漏了分隔符把两个值粘在一起——不在解析层猜切分。
    """
    return [v for v in values
            if len(v) > ITEMLIST_SUSPECT_VALUE_LEN
            and not any(ch in v for ch in _VALUE_SEPS)]


def _render_option_values(values: list[str]) -> str:
    """候选值 → 概要里的一行文本。

    疑似粘连的提示放在**整段候选值外面**：`候选值：a、b、c〔其中 c 疑似粘连，请核对〕`，
    绝不能写成 `c（疑似粘连，请核对）`——那样模型会原样抄进 values。
    """
    text = "、".join(values)
    suspects = _suspect_values(values)
    if suspects:
        text += "〔其中 " + "、".join(suspects) + " 疑似粘连，请核对〕"
    return text


def _opt_has_leftover(raw: str, values: list[str]) -> bool:
    """选项列原文去掉已切出的值之后，是否还有剩余内容。

    有剩余说明原文里还有解析层没当成候选值的东西（指令句/解释），
    这时必须把原文一并给模型，让它自己判断要不要剔掉。

    必须用**单趟正则、按长度从长到短**交替替换：逐个 `str.replace` 会把
    「标准化指导性技术文件」里的「标准」先吃掉，留下「化指导性技术文件」，
    于是每个含子串关系的字段都被误判成「有剩余」。
    """
    if not raw or not values:
        return bool((raw or "").strip())
    alts = sorted({v for v in values if v}, key=len, reverse=True)
    if not alts:
        return bool(raw.strip())
    rest = re.sub("|".join(re.escape(v) for v in alts), "", raw)
    return bool(_LEFTOVER_STRIP.sub("", rest))


def render_summary(summary: dict) -> str:
    """概要 → 给模型看的紧凑文本。"""
    lines = []
    for sh in summary["sheets"]:
        if sh.get("kind") == "form":
            lines.append(f"【表单 {sh['name']}】标题：{sh['title'] or sh['name']}，"
                         f"{len(sh['fields'])} 个字段")
            for f in sh["fields"]:
                sec = f"〔{f['section']}〕" if f.get("section") else ""
                if f.get("rawLabel"):
                    # 条目清单型规格表：把功能设置/候选值/选项列/必填/只读摊开给模型
                    segs = [f["label"]]
                    if f.get("note"):
                        segs.append(f"功能设置：{f['note']}")
                    if f.get("values"):
                        segs.append("候选值：" + _render_option_values(f["values"]))
                        if (f.get("optRaw")
                                and _opt_has_leftover(f["optRaw"], f["values"])):
                            # 原文里还有没切进候选值的内容 → 一并给出，让模型自己剔
                            segs.append(f"选项列原文：{f['optRaw']}")
                    elif f.get("optRaw"):
                        # 解析层不替模型判断「这是不是候选值」，原文必须给出去
                        segs.append(f"选项列：{f['optRaw']}")
                    if f.get("required"):
                        segs.append("必填")
                    if f.get("readonly"):
                        segs.append("只读（自动带出/自动识别）")
                    if f.get("descNote"):
                        # 字段名里删掉的括号原文 → 提示模型放进字段说明（desc），
                        # 不许再写回字段名
                        segs.append(f"说明：{f['descNote']}")
                    if f.get("rawLabel") and f["rawLabel"] != f["label"]:
                        segs.append(f"原写法：{f['rawLabel']}")
                    lines.append("  - " + "｜".join(segs) + sec)
                else:
                    # 非条目清单（【表单】/字段清单）：label 已在解析层去掉括号，
                    # 原写法与括号说明一并给模型看（原写法只用来判 required/只读）
                    rest = f"｜{f['note']}" if f.get("note") else ""
                    if f.get("rawLabel") and f["rawLabel"] != f["label"]:
                        rest += f"｜原写法：{f['rawLabel']}"
                    lines.append(f"  - {f['label']}{rest}{sec}")
                if f.get("parentLabel"):
                    lines.append(f"      · 级联父字段：{f['parentLabel']}"
                                 f"（cascadeParent 必须填它的编码，值不要混进子字段）")
                if f.get("groups"):
                    pairs = "；".join(f"{p}→{'、'.join(k)}"
                                     for p, k in f["groups"].items())
                    lines.append(f"      · 分组候选值（父：子）：{pairs}")
            lines.append("")
            continue

        lines.append(f"【表 {sh['name']}】约 {sh['rowCount']} 行，{len(sh['columns'])} 列")
        for c in sh["columns"]:
            sample = "、".join(c["samples"]) or "（空）"
            shape = f"{c['distinct']} 种取值" if c["distinct"] > 1 else "单一取值"
            lines.append(f"  - {c['header']}｜样例：{sample}｜{shape}")
        lines.append("")
    return "\n".join(lines).strip()


def _avoid_dict_key_clash(bo) -> list[str]:
    """选项字段的字典 key 不能和系统里已有的撞车。

    为什么**不复用**库里的字典（2026-10-29 用户纠正）：
      1. iform_cat_type.type_key_ 是**全局唯一**的（实测 194 个字典，零重复）。
         复用一个已有 key，等于新字段和原有对象**共用同一份字典**——
         以后改这份字典，两边一起变，互相牵连。
      2. 名字碰巧一样不代表含义一样。库里 `sf` 叫「是否签收」，
         新表单里的「是否签收」可能指别的东西，绑过去就是错的。
      3. 新表单是**新建**的业务对象，它需要的字典也应该是新的、独立的一份。

    所以这里只做一件事：如果按字段编码生成的 key 恰好和库里已有字典重名，
    给 key 加对象编码做前缀，保证是独立的新字典。
    """
    from . import objects as _objects

    existing = _objects.dics()
    if not existing:
        return []

    notices: list[str] = []
    used: set[str] = set()
    for f in bo.fields:
        if f.type_new != "dic" or not f.choices:
            continue
        key = f.dict_key()
        if key in existing or key in used:
            new_key = f"{bo.code}_{key}"
            n = 2
            while new_key in existing or new_key in used:
                new_key = f"{bo.code}_{key}{n}"
                n += 1
            f.object_type = new_key
            notices.append(
                f"字段「{f.name}」字典 key {key} 系统里已存在，改用 {new_key} 另建一份"
                f"（避免和已有字典共用）")
            key = new_key
        used.add(key)
    return notices


def avoid_dict_key_clash_batch(bos) -> list[str]:
    """合并 N 个对象时的字典 key 防撞：**跨对象共享**同一份 ``used``。

    与单张路径的 ``_avoid_dict_key_clash`` 判据完全一致（库内已有字典 + 本批
    已用过的 key 都算撞车），只是 ``used`` 不再每张表重置——对象 A 改名出来的
    key 会被对象 B 看见，批内两个对象不会建出同一份字典。

    单张路径**一行不动**：老行为逐字不变，合并阶段才对 ``proj.bos`` 调一次本函数。
    """
    from . import objects as _objects

    existing = _objects.dics()
    if not existing:
        return []

    notices: list[str] = []
    used: set[str] = set()
    for bo in bos:
        for f in bo.fields:
            if f.type_new != "dic" or not f.choices:
                continue
            key = f.dict_key()
            if key in existing or key in used:
                new_key = f"{bo.code}_{key}"
                n = 2
                while new_key in existing or new_key in used:
                    new_key = f"{bo.code}_{key}{n}"
                    n += 1
                f.object_type = new_key
                notices.append(
                    f"字段「{f.name}」字典 key {key} 系统里已存在，改用 {new_key} 另建一份"
                    f"（避免和已有字典共用）")
                key = new_key
            used.add(key)
    return notices



# 条目清单里功能设置写「手动输入文本」但实际是数量/金额的字段：靠名字/分组判定。
# 文档常见写法：数字项也写「手动输入文本」，模型时对时错（同一张表连跑 4 次
# 有一次全 varchar、一次全 number）→ 不能只靠提示词，解析层给一个确定口径。
# 两张词表的**唯一来源**在 ai_bo（BO96 起统一）：那边用同一份表做反方向的纠正
# （number → varchar，AI 把省份/地区判成数字）。这里只是别名，别在本文件再改词表——
# 改一处不改另一处，就会出现「A 处判数字、B 处判文本」的自相矛盾。
_NUM_FIELD_WORDS = ai_bo.NUM_FIELD_WORDS
_TEXT_FIELD_WORDS = ai_bo.TEXT_FIELD_WORDS


def _looks_numeric_field(label: str, section: str) -> bool:
    """功能设置写「手动输入文本」的字段，名字本身是否明显是数量或金额。

    只看字段名（不看父条目/分组名——「合作模式（合作各方出资类型、比例、
    方式）」里带「比例」，按分组判会误伤）。纯文本（名称/地址/备注/方式/
    类型…）一律不认，免得把「项目名称」翻成 number。
    例：「项目经费总额（万元）」「中试验证设备原值（万元）」「区域企业数量」。

    判定口径与 ai_bo._looks_text_field **对称**（同一个 ai_bo.has_numeric_semantic）：
    **数字词优先**——名字里有数量/金额词就直接算数字，不会被「区域/城市/省份」
    这类地区词否掉（否则「区域面积」「城市数量」「区域企业数量」会被判成文本，
    又退回 varchar）；数字词只看主干 + 括号里的纯计量单位（「（万元）」算，
    「（…出资类型、比例、方式)」里的「比例」不算）。
    """
    return ai_bo.has_numeric_semantic(label)


def _fix_manual_text_numbers(spec: dict, summary: dict) -> list[str]:
    """功能设置写「手动输入文本」、但字段名/分组带数量金额语义 → 校正为 number。

    模型对这类字段时对时错（2026-12-17 实测同表连跑 4 次有 2 次全是 varchar），
    不能只靠提示词。这里只动「模型给了 varchar/clob」且「概要里该字段功能设置
    确实是手动输入/文本类」的，其余（下拉/附件/日期…）一概不碰。
    """
    notes: list[str] = []
    raw_fields = spec.get("fields") or (spec.get("bo") or {}).get("fields") or []
    by_name = {str(r.get("name") or "").strip(): r for r in raw_fields
               if isinstance(r, dict)}
    for sh in summary.get("sheets") or []:
        for f in sh.get("fields") or []:
            label = str(f.get("label") or "").strip()
            target = by_name.get(label)
            if target is None:
                continue
            t = str(target.get("type") or "").strip().lower()
            if t not in ("varchar", "clob", ""):
                continue
            func = str(f.get("note") or "")
            # 只认「手动输入/文本」类功能设置；下拉/附件/日期/自动带出等不动
            if not (("手动" in func) or ("文本" in func) or ("文字" in func)):
                continue
            if any(w in func for w in ("下拉", "单选", "多选", "上传", "附件",
                                        "日历", "日期", "数字", "金额", "万元")):
                continue
            if _looks_numeric_field(label, str(f.get("section") or "")):
                target["type"] = "number"
                # 类型从文本翻成数字时，length 必须一起换口径：原来的 200 是**字符**
                # 长度，number 的 length 是 DECIMAL 的**位数**，沿用过去会长成
                # DECIMAL(200,0) 建不了表（BO96 的同一个坑）。所以这里统一给默认值 20。
                target["length"] = ai_bo.NUMBER_DEFAULT_LEN
                notes.append(
                    f"字段「{label}」功能设置写的是「{func}」，但名称/分组是数量或金额语义，"
                    f"已按数字处理")
    return notes


def _apply_cascade_hints(spec: dict, summary: dict, notices: list[str]) -> None:
    """把概要里抽出的级联信息盖到模型输出的 spec 上（不覆盖模型已给的）。"""
    raw_fields = spec.get("fields") or (spec.get("bo") or {}).get("fields") or []
    by_name: dict[str, dict] = {}
    for raw in raw_fields:
        if not isinstance(raw, dict):
            continue
        nm = str(raw.get("name") or "").strip()
        if nm:
            by_name.setdefault(nm, raw)
    for sh in summary.get("sheets") or []:
        for f in sh.get("fields") or []:
            label = str(f.get("label") or "").strip()
            target = by_name.get(label)
            if target is None:
                continue
            parent_label = str(f.get("parentLabel") or "").strip()
            if parent_label and not target.get("cascadeParent"):
                parent = by_name.get(parent_label)
                if parent and parent.get("code"):
                    target["cascadeParent"] = parent["code"]
            groups = f.get("groups")
            if groups and not target.get("choiceGroups"):
                target["choiceGroups"] = groups
                notices.append(
                    f"字段「{label}」的候选值按说明里的「父：子」分组还原"
                    f"（{'、'.join(list(groups)[:4])}→…），父值不会出现在子字段里")


# ------------------------------------------------- 模型「同源重复字段」剔除
# 「科技创新成果数据配置项.xlsx」实测（26 张条目清单表，deepseek-flash）：
# 模型把原表**同一条目**输出了两遍——前面给短名，后面又照抄原表全名：
#     partnerOrg｜合作方（高校、医院或科研机构等，需明确到具体学院、科室和部室）
#     platformName2｜创新平台名称（参考附件2 ，如有请填具体名称，其余填否）
# 短名与全名「对不上号」，analyze 里的多重集缺失核对认不出它们是一回事；
# 到 ai_bo.build_bo 里 _norm_field_code 又撞码自动加序号「2」→
# 原表 25 个条目变成了 29 个字段，用户预览/存档里凭空多出 4 个。
# 这里在 spec 进 build_bo 之前把同源重复的那几条剔掉，并出声提示。

# 前缀判定要求的最短短名长度：「合作方」是「合作方（高校…）」的前缀才认，
# 1 个字的（「费」「数」）绝不当前缀，免得把不相关的字段合掉。
DUP_NAME_SHORT_MIN = 2
# notice 里最多列几个被剔掉的字段（多了只报个数，避免提示刷屏）
DUP_NOTICE_LIST_MAX = 5
# notice 里单个字段名的截断长度
DUP_NOTICE_NAME_MAX = 24


def _norm_dup_name(name) -> str:
    """字段名归一化（判「是不是同一个原表条目」用）。

    - 括号（半角/全角一视同仁）**连同里面的内容**一起丢掉：
      「合作模式（合作各方出资类型、比例、方式)」→「合作模式」——
      原表写全角右括号、模型抄成半角，也认成同一个条目；
    - 去掉空白、星号（必填标记），统一小写。
    """
    out: list[str] = []
    depth = 0
    for ch in str(name or ""):
        if ch in "(（":
            depth += 1
            continue
        if ch in ")）":
            depth = max(0, depth - 1)
            continue
        if depth:
            continue
        out.append(ch)
    s = "".join(out).replace("*", "")
    s = re.sub(r"\s+", "", s)
    return s.lower()


def _spec_field_list(spec: dict) -> list:
    """模型 JSON 里的字段列表（两种结构都认）。

    `{"fields": [...]}`（常规）与 `{"bo": {"fields": [...]}}`（截断修复后偶发）。
    返回的是**列表本体**，调用方可以就地改。
    """
    got = spec.get("fields")
    if isinstance(got, list) and got:
        return got
    nested = (spec.get("bo") or {}).get("fields") if isinstance(spec.get("bo"), dict) else None
    if isinstance(nested, list):
        return nested
    return got if isinstance(got, list) else []


def _src_name_capacity(summary: dict) -> dict[str, int]:
    """概要里每个归一化名字**最多**能对应几个原表条目（容量上限）。

    这是「不误杀」的主护栏：原表本来就有两条同名字段时（生产批件/临床批件
    各一份「批件附件」），模型输出两个同名**不是重复**。
    名字在概要里找不到的（模型自己编的）不进这张表，也走不到剔除。
    """
    cap: dict[str, int] = {}
    for sh in summary.get("sheets") or []:
        for f in sh.get("fields") or []:
            # label 是清洗后的字段名；rawLabel 是原表写法（带括号）——
            # 模型若照抄原表全名，靠 rawLabel 的归一化键也能对回同一个条目
            keys = {_norm_dup_name(f.get("label")), _norm_dup_name(f.get("alias")),
                    _norm_dup_name(f.get("rawLabel"))}
            for k in keys:
                if k:
                    cap[k] = cap.get(k, 0) + 1
        for c in sh.get("columns") or []:
            k = _norm_dup_name(c.get("header"))
            if k:
                cap[k] = cap.get(k, 0) + 1
    return cap


def _dup_anchor_key(name, cap: dict[str, int]) -> str:
    """这个名字该按哪个归一化键去数容量。

    名字本身在概要里 → 就用它；不在（模型把括号里的内容原样抄成了一个更长的
    名字，如「创新平台名称参考附件2」）→ 取「最长的前缀键」归到对应条目上。
    """
    key = _norm_dup_name(name)
    if not key:
        return ""
    if key in cap:
        return key
    best = ""
    for k in cap:
        if len(k) >= DUP_NAME_SHORT_MIN and key.startswith(k) and len(k) > len(best):
            best = k
    return best


def _same_source_field(a: dict, b: dict) -> bool:
    """两个字段是不是「同一个原表条目被模型输出了两遍」。

    三条任一成立即算同源（优先级从高到低）：
    1. 名字归一化后相同；
    2. 名字归一化后一方是另一方的前缀（短名 ≥DUP_NAME_SHORT_MIN 字，
       且必须是**完整前缀**，不是任意子串）；
    3. `sourceColumn` 两者都给了且完全一致（辅助依据：模型经常不输出它）。

    护栏：两条的 `section`（〔分组〕）都给了且**不同** → 一律当成两个字段。
    「生产批件·批件附件」和「临床批件·批件附件」本来就各是一份，不能合并。
    """
    sec_a = str(a.get("section") or "").strip()
    sec_b = str(b.get("section") or "").strip()
    if sec_a and sec_b and sec_a != sec_b:
        return False
    sc_a = str(a.get("sourceColumn") or "").strip()
    sc_b = str(b.get("sourceColumn") or "").strip()
    if sc_a and sc_b and sc_a == sc_b:
        return True
    na, nb = _norm_dup_name(a.get("name")), _norm_dup_name(b.get("name"))
    if not na or not nb:
        return False
    if na == nb:
        return True
    short, long_ = (na, nb) if len(na) <= len(nb) else (nb, na)
    return len(short) >= DUP_NAME_SHORT_MIN and long_.startswith(short)


def _field_ref(raw: dict) -> str:
    """notice 里指代一个字段：`编码「名称」`（没给编码就只给「名称」）。"""
    code = str(raw.get("code") or "").strip()
    name = str(raw.get("name") or "").strip()
    if len(name) > DUP_NOTICE_NAME_MAX:
        name = name[:DUP_NOTICE_NAME_MAX] + "…"
    return f"{code}「{name}」" if code else f"「{name}」"


def _dupe_notice(dropped: list[tuple[dict, dict]]) -> str:
    """被剔掉的重复字段 → 一条给人看的说明（最多列 DUP_NOTICE_LIST_MAX 个）。"""
    parts = [f"{_field_ref(gone)}（与 {_field_ref(keep)}同源）"
             for gone, keep in dropped[:DUP_NOTICE_LIST_MAX]]
    tail = ""
    if len(dropped) > DUP_NOTICE_LIST_MAX:
        tail = f" 等 {len(dropped)} 个"
    return ("模型把原表同一条目输出了两遍，已去掉重复字段："
            + "、".join(parts) + tail)


def _drop_same_source_dupes(spec: dict, summary: dict) -> list[str]:
    """把模型重复输出的「同一个原表条目」剔掉（就地改 spec，返回提示）。

    保留**第一个**出现的（模型先给的那条，通常就是主字段），后面的丢掉。
    判定与护栏见 `_same_source_field`；另加两条「不误杀」的硬条件：

    - 只在「容量耗尽」时才丢：原表里这个名字本来只有 1 条（`_src_name_capacity`），
      模型却给了 ≥2 条 → 多出来的才是重复；原表本来就有 2 条同名的，
      模型给 2 条是照着原表来的，一条都不丢；
    - 只丢「真能和已保留的某个字段对上号」的：`_same_source_field` 不成立就留着。

    为什么必须放在**缺失补齐之后**：补齐是按名字多重集比对的。先去重，
    概要里的全名条目就没字段对得上了 → 再补一轮，模型把它原样补回来
    （25 → 29 的问题当场复发）。放在补齐之后、build_bo 之前只扫一遍，最省一次模型调用。
    """
    fields = _spec_field_list(spec)
    if len(fields) < 2:
        return []
    cap = _src_name_capacity(summary)
    kept: list = []
    used: dict[str, int] = {}
    dropped: list[tuple[dict, dict]] = []
    for raw in fields:
        if not isinstance(raw, dict):
            kept.append(raw)
            continue
        key = _dup_anchor_key(raw.get("name"), cap)
        limit = cap.get(key, 0) if key else 0
        dup_of = None
        if limit and used.get(key, 0) >= limit:
            # 容量已满：只有能和已保留的字段对上号才算重复（对不上就是另一个字段）
            for other in kept:
                if isinstance(other, dict) and _same_source_field(other, raw):
                    dup_of = other
                    break
        if dup_of is not None:
            dropped.append((raw, dup_of))
            continue
        kept.append(raw)
        if key:
            used[key] = used.get(key, 0) + 1
    if not dropped:
        return []
    fields[:] = kept
    return [_dupe_notice(dropped)]


def analyze(summary: dict, cfg: dict, known_objects: list | None = None,
            hint: str = "", timeout: int = 120) -> dict:
    """概要 + 可选补充说明 → 业务对象。

    返回 {ok, bo, notices, model, seconds}，与 ai_bo.generate 同构。
    """
    import time

    if not summary.get("sheets"):
        raise ValueError("这个 Excel 里没读到有效表格（前几行都是空的）")
    if not ai_bo._pick_provider(cfg):
        raise llm.LlmError("还没配置大模型 API Key，无法分析表格")

    pool = ai_bo._as_pool(known_objects) or objects.ensure()
    headers: list[str] = []
    for sh in summary["sheets"]:
        if sh.get("kind") == "form":
            headers += [f["label"] for f in sh["fields"]]
        else:
            headers += [c["header"] for c in sh.get("columns") or []]
    known = objects.prompt_block(headers, pool)
    known = ("\n\n" + known) if known else ""

    user = "===== 表格概要 =====\n" + render_summary(summary)
    if hint.strip():
        user += "\n\n===== 项目经理补充说明 =====\n" + hint.strip()[:600]

    # 期望字段数：表格概要里能数出来的所有字段/列
    def _expect() -> int:
        n = 0
        for sh in summary["sheets"]:
            n += len(sh.get("fields") or sh.get("columns") or [])
        return n
    n_expect = _expect()

    from .ai_bo import _fast_cfg
    t0 = time.time()
    # max_tokens 必须按字段数算，不能用固定值：表单规格 48 个字段时
    # 6000 token 在第 16 个字段中间就断了（2026-11-12 尹姣定表实测，
    # 结尾停在 "values": ["自研），_extract_json 只能从残骸里抢出十几个字段，
    # 用户看到的就是「一张表只生成了 18 个字段」。
    # 每个字段约 120~200 token（编码+名称+类型+候选值），按 240 留余量；
    # 另加 2000 的推理余量 —— deepseek-flash 一次推理就能烧 1800+ token。
    budget = max(8000, min(32000, 4000 + n_expect * 240))
    # system 统一拼一次：全局指令（个人口径）放在默认规则之后，冲突以它为准
    sys_prompt = ai_bo.with_instructions(ai_bo.SYSTEM + SHEET_EXTRA + known)
    msgs = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user},
    ]
    text, used = llm.chat_any(_fast_cfg(cfg), msgs, timeout=timeout,
                              max_tokens=budget)

    try:
        spec = ai_bo._extract_json(text)
    except json.JSONDecodeError:
        # 截断/残缺时重试一次：预算翻倍，并明确要求输出完整 JSON。
        # 只有这一轮还失败才把「不是合法 JSON」抛给用户。
        text2, used2 = llm.chat_any(_fast_cfg(cfg), [
            *msgs,
            {"role": "assistant", "content": text[-2000:]},
            {"role": "user", "content":
                f"你上一次的输出在第 {len(text)} 个字符处被截断了，不是合法 JSON。"
                f"请重新输出**完整**的 JSON（共 {n_expect} 个字段，一个都不能少）；"
                f"字段多就写得紧凑些（note 留空），不要省略任何字段。"},
        ], timeout=timeout, max_tokens=min(32000, budget * 2))
        text, used = text2, used2
        spec = ai_bo._extract_json(text)

    # 字段数核对 + 缺失补齐：截断修复后仍可能少字段（模型偷懒）。
    # 缺了就再发一轮，只要缺失字段的 JSON，合并进 spec。
    def _spec_names(sp: dict) -> set[str]:
        return {(f.get("name") or "").strip()
                for f in (sp.get("fields") or (sp.get("bo") or {}).get("fields") or [])}

    # 字段数核对 + 缺失补齐：截断修复后仍可能少字段（模型偷懒）。
    #
    # 用**多重集**比对而不是 set：模型输出两次 `批件附件`（两块各一个）在 set 里
    # 会塌成 1 个，既会误判「少了字段」，又会在 alias 命中时把 `_missing` 变成空、
    # 于是**根本不补**、第二块的字段静默丢失。
    # 做法：Counter 统计模型已输出的名字（label 与 alias 都算命中），
    # 按顺序遍历期望字段，每命中一次扣减一次，扣不上的才算缺失。
    from collections import Counter as _Counter

    _have = _Counter()
    for _f in (spec.get("fields") or (spec.get("bo") or {}).get("fields") or []):
        _have[str(_f.get("name") or "").strip()] += 1
    _expected: list[tuple[str, str, str]] = []   # (label, alias, rawLabel)
    for sh in summary["sheets"]:
        for f in sh.get("fields") or []:
            _expected.append((str(f.get("label") or ""),
                              str(f.get("alias") or ""),
                              str(f.get("rawLabel") or "")))
        for c in sh.get("columns") or []:
            _expected.append((str(c.get("header") or ""), "", ""))
    # 归一化计数：模型没听「括号全删」、把原写法抄回来时（「项目经费总额（万元）」）
    # 也要认作这个字段已输出，不能当缺失再补一遍（补回来就多出一个字段）。
    _have_norm: _Counter = _Counter()
    for _f in (spec.get("fields") or (spec.get("bo") or {}).get("fields") or []):
        _nk = _norm_dup_name(_f.get("name"))
        if _nk:
            _have_norm[_nk] += 1
    _missing: list[str] = []
    for _lb, _al, _rl in _expected:
        if not _lb:
            continue
        _hit = False
        for _cand in (_lb, _al):
            if _cand and _have[_cand] > 0:
                _have[_cand] -= 1
                _hit = True
                break
        if not _hit:
            # 精确名没命中：退回归一化名（去掉括号/空白/星号后比较）。
            # 模型没听「括号全删」把原写法抄回来时，这里认得出它已输出。
            _nk = _norm_dup_name(_lb)
            if _nk and _have_norm[_nk] > 0:
                _have_norm[_nk] -= 1
                _hit = True
        if not _hit:
            _missing.append(_lb)
    if n_expect and _missing:
        _got = _spec_names(spec)
        text3, _ = llm.chat_any(_fast_cfg(cfg), [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content":
                user + "\n\n===== 补充任务 =====\n"
                f"你之前只输出了 {len(_got)} 个字段，下面这些字段漏掉了：\n"
                + "、".join(_missing)
                + "\n\n请**只**输出这些缺失字段，格式为 {\"fields\": [...]}，"
                  "结构与之前一致（含 code/name/type/values/sourceColumn），"
                  "不要重复已输出的字段。"},
        ], timeout=timeout, max_tokens=min(16000, 2000 + len(_missing) * 240))
        try:
            extra = ai_bo._extract_json(text3)
            extra_fields = extra.get("fields") or (extra.get("bo") or {}).get("fields") or []
            have = _spec_names(spec)
            added = [f for f in extra_fields
                     if (f.get("name") or "").strip() not in have]
            if added:
                (spec.setdefault("fields", []) or spec["fields"]).extend(added)
        except json.JSONDecodeError:
            pass

    # 概要里已经抽出的「级联父字段 / 父→子分组」直接盖到 spec 上：
    # 模型拍平或漏写 cascadeParent 时，这一步仍然能把级联关系补回来。
    _cascade_notes: list[str] = []
    _apply_cascade_hints(spec, summary, _cascade_notes)
    _cascade_notes.extend(_fix_manual_text_numbers(spec, summary))

    # 模型把原表同一条目输出了两遍（短名 + 照抄原表的全名）→ 剔掉同源重复的那几条。
    # 必须放在**缺失补齐之后、build_bo 之前**：补齐是按名字多重集比对的，先去重
    # 会让概要里的全名条目「对不上号」→ 再补一轮又被原样补回来（25 → 29 复发）。
    _dupe_notes = _drop_same_source_dupes(spec, summary)

    # values（候选值）在 build_bo 里统一落到 choices，这里不再单独处理
    bo, notices = ai_bo.build_bo(spec, pool, strict_objects=True)
    # 读表阶段就发现的问题（截断 / 混合表下半部分被忽略）不能等到出包才说
    notices = (list(summary.get("notices") or []) + _cascade_notes
               + _dupe_notes + notices)
    notices.extend(_avoid_dict_key_clash(bo))
    # 级联字段的分组候选值若被模型拍平，单独补一轮归属映射
    notices.extend(ai_bo.fix_cascade_groups(bo, cfg))
    # 表格字段只判了类型、没给列：按需求再问一次，把列名补出来
    # （用户 2026-11-17：「表格里面的列名你不会帮我添加吗」）
    notices.extend(ai_bo.fill_table_columns(bo, cfg, hint=hint))

    # 把「来源列」还给前端，预览时能对照原表。
    # 基于**去重之后**的 spec.fields：被剔掉的同源重复字段不该再出现在来源列里
    # （否则预览里还挂着一个已经被删掉的字段名）。
    src = {}
    for raw in _spec_field_list(spec):
        if not isinstance(raw, dict):
            continue
        sc = str(raw.get("sourceColumn") or "").strip()
        if sc:
            src[str(raw.get("code") or "").strip()] = sc[:60]
            src[str(raw.get("name") or "").strip()] = sc[:60]

    dic_missing = [f.name for f in bo.fields if f.type_new == "dic" and not f.choices]
    if dic_missing:
        notices.append("这些字段判成了选项但没取到候选值，预览里可手动补：" + "、".join(dic_missing[:5]))

    return {
        "ok": True,
        "bo": bo,
        "notices": notices,
        "model": used.get("model", ""),
        "seconds": round(time.time() - t0, 2),
        "sourceColumns": src,
    }


def cross_sheet_dupes(parsed: list[dict]) -> list[dict]:
    """同一个 Excel 里，不同 sheet 之间的疑似重复字段。

    要解决的是：一份需求汇总表几十个 sheet，同一个东西在 A 表写「立项申请单位」、
    在 B 表写「立项申报单位」。app 一次只分析一张 sheet，这个重复永远看不出来，
    所以在读表阶段（还没调模型、零成本）先比一遍。

    标准模板那几个配置表（1_业务对象 / 2_字段 …）列名天然重复，直接跳过。
    """
    from . import spec
    from .fieldcheck import near_level

    skip = set(spec.SHEET_ORDER) | {"说明"}
    per_sheet: list[tuple[str, list[str]]] = []
    for item in parsed:
        name = item.get("name") or ""
        if name in skip:
            continue
        if item.get("kind") == "form":
            names = [str(f.get("label") or "").strip() for f in item.get("fields") or []]
        else:
            names = [str(c).strip() for c in item.get("columns") or []]
        names = [n for n in names if n]
        # 字段太少的表（两三个列）比对意义不大，反而容易撞词
        if len(names) >= 3:
            per_sheet.append((name, names))

    out: list[dict] = []
    for i, (na, fa) in enumerate(per_sheet):
        for nb, fb in per_sheet[i + 1:]:
            for a in fa:
                for b in fb:
                    # 长度差太多的一定不是同一个，先挡掉，省掉大部分相似度计算
                    if abs(len(a) - len(b)) > 3:
                        continue
                    hit = near_level(a, b)
                    if not hit:
                        continue
                    level, sim = hit
                    out.append({
                        "level": level,
                        "sim": round(sim, 3),
                        "a": a, "sheetA": na,
                        "b": b, "sheetB": nb,
                    })
    out.sort(key=lambda d: -d["sim"])
    return out[:20]
