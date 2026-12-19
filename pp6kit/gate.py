"""出包体检（preflight gate）：目标系统 8112 的硬约束，收成一份可被程序读的清单。

为什么要独立这一份（不塞进 ``validate.py``）：

* ``validate.py`` 校验的是「用户 Excel / 模型」这一层——它拿的是**生成中间量**；
* 这里只读**最终 zip 字节**（黑盒：和「目标系统导入时看到的东西」完全一致），
  专治「自己出包 → 自己解析 → 自己校验」的同上下文失真；
* ``CONSTRAINTS`` 是**单一来源**：``docs/目标系统约束清单.md`` 由
  ``python -m pp6kit.gate --list --md`` 生成。改约束先改这里，再重生成文档——
  不许在别处（validate / 生成器 / 测试）再抄一份规则。

本模块**只读**：``check_zip`` 不写任何字节、无问题时也不往 zip / comment 加东西；
它只把「哪里违反了什么」返回给调用方，由调用方决定拦不拦（见 webui.build_zip）。

命令行::

    python -m pp6kit.gate --list            # 打印约束清单（纯文本）
    python -m pp6kit.gate --list --md       # 打印 markdown（docs 里那份就是它生成的）
    python -m pp6kit.gate --zip 包.zip       # 体检一个 zip，退出码 0/1
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from . import ai_bo as _ai_bo
from . import blueprint as _blueprint
from . import ids as _ids
from . import model as _model

# ---------------------------------------------------------------- 常量（单一来源）
# zip 结构（webui._ZIP_LEGAL_DIRS / _zip_report 的 legal 正则 都从这里取，
# 以前是在 webui 里就地编译的，gate 要复用就得能 import——所以挪到这里）。
ZIP_LEGAL_DIRS: tuple[str, ...] = ("bo", "form", "data_template", "dataset")
# 条目名：`<目录>/<三位序号>-<slug>.xml`。slug 的字符集必须带大写——对象编码允许
# 驼峰（caiGou → bo/003-caiGou.xml、form/004-create_caiGou.xml，见 VAL24/VAL26），
# 旧正则 `[a-z0-9_]+` 会把这些**我们自己出包**的条目判成非法（已在回归里撞到）。
ZIP_LEGAL_ENTRY_RE = re.compile(
    r"^(bo|form|data_template|dataset)/\d{3}-[A-Za-z0-9_]+\.xml$")

# zip comment（webui._NOTE_PREFIX / _NOTE_LIMIT 同源）
NOTE_PREFIX = "CONFIG_SYNC_NOTE:"
# 原生「发布说明」输入框上限 500 字；2026-12-18：把 32KB 报告塞进 comment 让
# 导入端 zip4j 报「压缩文件不合法,可能被损坏」。
NOTE_LIMIT = 500

LEVEL_ERROR = "error"      # 硬约束：拦住，不许出包
LEVEL_WARN = "warn"        # 提示：照出，但必须让用户看见
LEVEL_INFO = "info"        # 只记录（合法的少数派用法）

SCOPE_ZIP = "zip"          # 产物层：只读 zip 字节
SCOPE_MODEL = "model"      # 模型层：读 Project（validate 那一层）

# 表单控件类型里「必须与字段类型对齐」的那 7 个（与 webui.py 的控件同步口径
# 一致：select / dictionary / linkdata / selectObject / tableField / dataTemplate
# 属于另一套语义，一律跳过）。
ALIGNED_WIDGETS: tuple[str, ...] = (
    "text", "number", "datePicker", "dropSelector", "dropSelectOrg",
    "attachment", "autoNumber",
)
# 不做「控件类型 ↔ 字段类型」对齐的 6 种控件：它们各自有另一套语义
# （子表 / 内嵌列表 / 选项字典 / 关联数据 / 对象选择器），不是「字段类型直译」。
# webui 的控件同步那段与 C03m 共用这两个常量——以前是两处各写一份字面量，会漂。
SKIPPED_WIDGETS: tuple[str, ...] = (
    "tableField", "dataTemplate", "select", "dictionary", "linkdata",
    "selectObject",
)


@dataclass(frozen=True)
class Constraint:
    """一条约束。字段顺序与规格一致：cid / title / spec / level / scope(+ 说明)。"""

    cid: str
    title: str
    spec: str
    level: str
    scope: str
    basis: str = ""        # 依据：文件:行号（单一来源里的出处）
    effect: str = ""       # 违规后果（目标系统会怎么报错）
    how: str = ""          # 检查方式（一句话）

    def as_dict(self) -> dict:
        return {
            "cid": self.cid, "title": self.title, "spec": self.spec,
            "level": self.level, "scope": self.scope,
            "basis": self.basis, "effect": self.effect, "how": self.how,
        }


CONSTRAINTS: tuple[Constraint, ...] = (
    Constraint(
        cid="C01",
        title="number 字段的 length 必须是 1..38（DECIMAL 位数上限）",
        spec=("bo/*.xml 里 dataTypeNew=\"number\" 的 attribute：length ∈ 1..38（含端点）。"
              "包里有 bo/ 条目但一条 number 属性都扫不到时，打一条 warn"
              "「扫描口径可能失效」（防空扫）；没有 bo/ 条目（只导表单/列表）直接跳过"),
        level=LEVEL_ERROR,
        scope=SCOPE_ZIP,
        basis=("pp6kit/model.py:520 NUMBER_MAX_LEN=38（MySQL 65 / Oracle 38 / SQL Server 38）；"
               "pp6kit/ai_bo.py:509 _settle_number_length；tests/test_webui.py WEB94"),
        effect=("目标系统「生成表」按 DECIMAL(length,0) 建列，超限报 bad SQL grammar "
                "[CREATE TABLE pp_… (province_ DECIMAL(200,0) …)]，对象建不出表"),
        how="扫 bo/*.xml：attribute@dataTypeNew==number → int(length) 必须 ∈ 1..38",
    ),
    Constraint(
        cid="C02m",
        title="地区 / 文本语义的字段不得是 number 类型",
        spec=("模型层：bo 字段 type_new == \"number\" 且 ai_bo._looks_text_field(name) 非空 "
              "→ error。词表单一来源在 ai_bo（BO96），不许在这里另写一份词表"),
        level=LEVEL_ERROR,
        scope=SCOPE_MODEL,
        basis=("pp6kit/ai_bo.py:484 _looks_text_field（词表 389-481，数字词优先）；"
               "pp6kit/ai_bo.py:531 settle_field（两处出包入口共用）"),
        effect=("同 C01 的 DECIMAL 建表失败（用户 2026-12 实测：「所在地区(省份)」判成 "
                "number length=200 → province_ DECIMAL(200,0)）"),
        how="bo.fields 里 f.type_new=='number' and ai_bo._looks_text_field(f.name)",
    ),
    Constraint(
        cid="C03m",
        title="表单控件类型必须与字段类型对齐",
        spec=("模型层：只查 ff.field_type ∈ ALIGNED_WIDGETS（7 个基础控件）；"
              "blueprint.control_for(bo.field_by_code(ff.name)) != ff.field_type → warn。"
              "SKIPPED_WIDGETS（tableField / dataTemplate / select / dictionary / "
              "linkdata / selectObject）跳过——两份清单都在本模块，webui 那段同步"
              "口径直接引用，不再各写一份字面量"),
        level=LEVEL_WARN,
        scope=SCOPE_MODEL,
        basis=("pp6kit/blueprint.py:48 _CONTROL_BY_TYPE、:90 control_for；"
               "pp6kit/webui.py:3250-3260 控件同步口径（BO96，与 C03m 共用 "
               "gate.ALIGNED_WIDGETS / SKIPPED_WIDGETS）"),
        effect=("文本字段绑了数字控件（界面弹「请输入数字」填不进去）/ 数字字段绑了文本框；"
                "目标系统不报错，但表单不可用"),
        how="control_for(bo.field_by_code(ff.name)) != ff.field_type → warn",
    ),
    Constraint(
        cid="C04",
        title="formBo 三键必须对得上 bo 与 formDef",
        spec=("每个 form xml 恰好 1 个 <formBo>；boCode 能在本包 bo/ 里找到；"
              "boId == 该 bo 的 bodefentity@id；formId == formDef@id。"
              "该 form 的 boCode 不在本包 bo/ 里（只导表单的合法场景）→ info，不拦"),
        level=LEVEL_ERROR,
        scope=SCOPE_ZIP,
        basis=("pp6kit/gen_form.py:1330-1335 写 formBo；pp6kit/builder.py:1391-1398 bo_ids、"
               ":1495 / :1514 同一份 id 给 bo 与 form"),
        effect=("导入后表单挂不上对象：字段全空 / 报对象不存在；boId 指向不存在的对象"),
        how=("解析 form xml 取 formDef@id 与 formBo@boCode/@boId/@formId，"
             "对 bo xml 的 bodefentity@code/@id"),
    ),
    Constraint(
        cid="C05",
        title="全包 @id 唯一，且是雪花 id（纯数字、≥15 位）",
        spec=("所有 XML 元素的 id 属性值全包唯一；id 必须满足 ids.is_snowflake（纯数字且 ≥15 位）。"
              "重复 → warn（form.exist_key 会故意复用已有表单 id）；非雪花 → 聚合一条 warn（信息类）。"
              "formRules 的 7 位短 id / rule_id 在 JSON 属性里，不会被扫到"),
        level=LEVEL_WARN,
        scope=SCOPE_ZIP,
        basis=("pp6kit/ids.py:38 is_snowflake（len>=15）；pp6kit/gen_form.py:1027 "
               "form_id = exist_key or new_id()"),
        effect="同 id 两条记录导入端按更新处理（互相覆盖）或报主键冲突；位数不对导入后主键异常",
        how="逐 xml 收 el.attrib['id'] → Counter 找重复 + ids.is_snowflake",
    ),
    Constraint(
        cid="C06",
        title="bo 必须最先（bo/ 不得出现在其它目录之后）",
        spec="namelist 里第一次出现非 bo/ 条目之后，不得再出现 bo/ 条目",
        level=LEVEL_ERROR,
        scope=SCOPE_ZIP,
        basis=("pp6kit/builder.py:709 _pack_all order（bo=10 最先）；"
               "docs/线上系统对照.md §24.2 导入顺序 bo → form → list"),
        effect="导入端按条目顺序处理：先建表才挂得上表单/列表；bo 排后面会出现「字段不存在」",
        how="遍历 namelist，记 seen_non_bo：之后再有 bo/ 条目即 error",
    ),
    Constraint(
        cid="C07",
        title="zip 结构合法：单层、顶层只允许 bo/ form/ data_template/ dataset/、命名与序号连续",
        spec=("无目录条目、无套层（entry 名里恰好一个 /）；顶层目录 ∈ ZIP_LEGAL_DIRS；"
              "entry 名匹配 ZIP_LEGAL_ENTRY_RE（slug 允许大小写字母/数字/下划线——"
              "驼峰对象编码要过）；序号 001..N 跨目录连续、不重号；"
              "条目是 UTF-8 且 XML 能解析"),
        level=LEVEL_ERROR,
        scope=SCOPE_ZIP,
        basis=("pp6kit/webui.py:4405 _ZIP_LEGAL_DIRS、:4539 legal 正则（= gate.ZIP_LEGAL_ENTRY_RE）、"
               ":4509 _nested（套层判据）；常量单一来源在本模块 ZIP_LEGAL_DIRS / "
               "ZIP_LEGAL_ENTRY_RE"),
        effect=("导入端报「缺少业务类型目录」「不支持的同步对象类型」或 zip4j「压缩文件不合法」；"
                "套层 / 多余条目直接整包导入失败"),
        how="zipfile.infolist + 正则匹配 + 序号集合 == range(1, N+1)",
    ),
    Constraint(
        cid="C08",
        title="zip comment 合规：CONFIG_SYNC_NOTE: 前缀、≤500 字符、单行",
        spec=("comment 非空时：以 NOTE_PREFIX 开头、len ≤ NOTE_LIMIT、不含换行、UTF-8 可解码。"
              "空 comment → warn（单模块包 builder 本就不挂 comment，导入端不校验发布说明的存在）"),
        level=LEVEL_ERROR,
        scope=SCOPE_ZIP,
        basis=("pp6kit/webui.py:969-1001 _NOTE_PREFIX / _NOTE_LIMIT（= gate.NOTE_PREFIX / "
               "NOTE_LIMIT）与 sync_note_bytes；2026-12-18 教训：32KB comment 让导入端 "
               "zip4j 报「压缩文件不合法」"),
        effect="导入端 zip4j 报「压缩文件不合法,可能被损坏」；或发布说明被截断 / 丢前缀",
        how="zf.comment.decode('utf-8') → startswith / len / 换行",
    ),
    Constraint(
        cid="C09",
        title="表单控件的值来源 / 子表模板 key 必须在包内找得到",
        spec=("formField.fieldOptions 的 value_source（select / linkdata）与 "
              "bind_template_key（dataTemplate）非空时，必须出现在包内 dataTemplateDef@key 集合里，"
              "否则 warn（只导表单是合法用法，不拦）。dictionary 是全局字典 typeKey——"
              "包内没有字典定义可比，不参与比对（否则全是假 warn）"),
        level=LEVEL_WARN,
        scope=SCOPE_ZIP,
        basis=("pp6kit/gen_form.py:660-662 写 value_source + datasource=valuesource、:698 "
               "bind_template_key；pp6kit/gen_tpl.py:414 / :1031 dataTemplateDef@key"),
        effect="导入后控件是个点不开的空下拉（值来源指向不存在的数据集）；子表整块空白",
        how="读 formField@fieldOptions JSON → value_source / bind_template_key → 查 tplkeys",
    ),
)

# 「未确认 / 口径冲突」——不是约束，是写文档时要如实交代的空白（单一来源也放这里，
# 免得文档和代码各说各话）。
OPEN_QUESTIONS: tuple[tuple[str, str], ...] = (
    ("form 与 data_template 的先后",
     "builder._pack_all 的 order 是 {bo:10, form:20, list:30, dataset:30, filter:30}，"
     "而 docs/线上系统对照.md §24.2 记的是 {bo:10, dataset:20, filter:20, form:30, list:40}，"
     "modules.py 的 docstring 又是第三种说法。三处冲突**未确认**哪个才是目标系统要求，"
     "所以 C06 只锁「bo 必须最先」，form / data_template 的先后一律不管。"),
    ("雪花 id 的位数",
     "**大多数**是 19 位（真实 26 对象包 1987 个 @id 全是 19 位），也见过 32 位 hex："
     "仓库 PP6/业务对象/多个对象整体导出.zip 里 bo/003-pp_equipment.xml 的 "
     "bodefentity@id = 8ce5b553959c46b4893f70961533be1c。ids.is_snowflake 的口径是"
     "「纯数字且 ≥15 位」（ids.py:38-39），那种 hex id 会被 C05 记一条 warn（信息类）。"
     "C05 按 ≥15 位判，不锁 18/19 位。"),
    ("空 value_source 的 linkdata 控件",
     "真实 26 对象包里有 18 个 linkdata 控件的 value_source 是空的（relProjectId / "
     "projectId，link_attr: null）。C09 只查「悬空」——写了 key 但在包内 data_template "
     "里找不到——**不查「根本没写」**：空 value_source 的 linkdata 在目标系统里会不会"
     "变成点不开的空下拉，**未确认**。要判它得先确认线上语义，别凭猜加 error。"),
    ("导出的 comment 能不能为空",
     "系统自己导出的包带 CONFIG_SYNC_NOTE: 说明；本工具的单模块包（builder 产物）不挂 "
     "comment。空 comment 是否会被导入端拒绝**未确认**，C08 因此只记 warn 不拦。"),
    ("C07 的序号连续性对「改包」产物",
     "patch 的 bo-only 模式直接沿用原包条目名（不重排序号），若原包的 bo 条目序号不连续"
     "（比如 001/003），产物同样不连续。C07 如实报 error——真遇到时这是一次核对"
     "「目标系统到底认不认序号」的机会，不许悄悄放过。"),
)

_BY_ID: dict[str, Constraint] = {c.cid: c for c in CONSTRAINTS}
ZIP_CIDS: tuple[str, ...] = tuple(c.cid for c in CONSTRAINTS if c.scope == SCOPE_ZIP)
MODEL_CIDS: tuple[str, ...] = tuple(c.cid for c in CONSTRAINTS if c.scope == SCOPE_MODEL)


@dataclass(frozen=True)
class GateIssue:
    """体检命中的一条问题。``cid`` 指向 CONSTRAINTS 里的那条约束。"""

    cid: str
    level: str
    where: str
    message: str

    def __str__(self) -> str:
        return f"[{self.level}] {self.cid} {self.where}：{self.message}"

    def as_dict(self) -> dict:
        return {"cid": self.cid, "level": self.level, "where": self.where,
                "message": self.message, "text": str(self)}


@dataclass
class GateReport:
    """一次体检的结果：``ok`` 只看 error；``checked`` 是实际跑过的 cid。"""

    issues: list[GateIssue] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(i.level == LEVEL_ERROR for i in self.issues)

    @property
    def errors(self) -> list[GateIssue]:
        return [i for i in self.issues if i.level == LEVEL_ERROR]

    @property
    def warns(self) -> list[GateIssue]:
        return [i for i in self.issues if i.level == LEVEL_WARN]

    @property
    def infos(self) -> list[GateIssue]:
        return [i for i in self.issues if i.level == LEVEL_INFO]

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "checked": list(self.checked),
            "errors": len(self.errors),
            "warns": len(self.warns),
            "issues": [i.as_dict() for i in self.issues],
        }


# ---------------------------------------------------------------- 小工具
def _local(tag: str) -> str:
    """{namespace}formBo → formBo。bo xml 带 tns 命名空间，比对标签一律用本地名。"""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _sample(items: Iterable[Any], n: int = 3) -> str:
    """把一串值压成「a、b、c…（共 N 个）」，给报错文本用。"""
    seq = [str(x) for x in items]
    head = "、".join(seq[:n])
    return head if len(seq) <= n else f"{head}…（共 {len(seq)} 个）"


@dataclass
class _ZipView:
    """一次读盘的结果（只读快照）：条目名、字节、解析出来的 XML 根。"""

    names: list[str] = field(default_factory=list)
    raw: dict[str, bytes] = field(default_factory=dict)
    roots: dict[str, Optional[ET.Element]] = field(default_factory=dict)
    comment: bytes = b""
    dir_entries: list[str] = field(default_factory=list)
    dup_names: list[str] = field(default_factory=list)
    read_errors: list[tuple[str, str]] = field(default_factory=list)
    decode_errors: list[tuple[str, str]] = field(default_factory=list)
    parse_errors: list[tuple[str, str]] = field(default_factory=list)

    def xml_names(self, top: str) -> list[str]:
        """顶层目录为 ``top`` 的条目名（按 namelist 顺序）。"""
        return [n for n in self.names if n.split("/", 1)[0] == top and n.count("/") == 1]

    def root_of(self, name: str) -> Optional[ET.Element]:
        return self.roots.get(name)


def _open_zip(data: bytes) -> tuple[Optional[_ZipView], list[GateIssue]]:
    """把 zip 字节读成 _ZipView；连 zip 都不是就直接返回一条 C07 error。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception as exc:                  # BadZipFile / ValueError / OSError …
        return None, [GateIssue(
            "C07", LEVEL_ERROR, "zip",
            f"不是合法的 zip（导入端连解压都过不了）：{exc}")]

    view = _ZipView()
    with zf:
        view.comment = zf.comment or b""
        for info in zf.infolist():
            name = info.filename
            if info.is_dir():
                view.dir_entries.append(name)
                continue
            if name in view.raw:
                view.dup_names.append(name)
            try:
                raw = zf.read(info)
            except Exception as exc:          # 加密 / 不支持的压缩方式
                view.read_errors.append((name, str(exc)))
                raw = b""
            view.names.append(name)
            view.raw[name] = raw
            view.roots[name] = None
            if not name.lower().endswith(".xml"):
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                view.decode_errors.append((name, str(exc)))
                continue
            try:
                # 一定用字节喂 ET：带编码声明的 XML 用 str 解会抛 ValueError
                view.roots[name] = ET.fromstring(raw)
            except ET.ParseError as exc:
                view.parse_errors.append((name, str(exc)))
    return view, []


# ---------------------------------------------------------------- 产物层（zip 字节）
def _c01(view: _ZipView) -> list[GateIssue]:
    """C01 number 的 length ∈ 1..38。"""
    out: list[GateIssue] = []
    bos = view.xml_names("bo")
    if not bos:
        return out                             # 没有 bo/ 条目：本包不含建表 XML，没什么可扫
    num = 0
    for name in bos:
        root = view.root_of(name)
        if root is None:
            continue
        for el in root.iter():
            if _local(el.tag) != "attribute":
                continue
            if (el.get("dataTypeNew") or "") != "number":
                continue
            num += 1
            code = el.get("code") or el.get("name") or "?"
            raw = el.get("length")
            try:
                ln = int(str(raw).strip())
            except (TypeError, ValueError):
                ln = 0
            if not 0 < ln <= _model.NUMBER_MAX_LEN:
                out.append(GateIssue(
                    "C01", LEVEL_ERROR, name,
                    f"字段 {code}（{el.get('name') or code}）number length={raw!r} 不在 "
                    f"1..{_model.NUMBER_MAX_LEN}：目标系统按 DECIMAL({raw},0) 建列会直接报 "
                    f"bad SQL grammar"))
    if num < 1:
        # 防空扫：一条 number 都没扫到，多半是 dataTypeNew 的判断或包结构变了
        out.append(GateIssue(
            "C01", LEVEL_WARN, "bo/*.xml",
            "未扫到 number 属性，扫描口径可能失效（dataTypeNew 判断或包结构变了）"))
    return out


def _c04(view: _ZipView) -> list[GateIssue]:
    """C04 formBo 三键（boCode / boId / formId）对得上。"""
    out: list[GateIssue] = []
    bo_ids: dict[str, tuple[str, str]] = {}        # boCode → (bodefentity@id, 条目名)
    for name in view.xml_names("bo"):
        root = view.root_of(name)
        if root is None:
            continue
        for el in root.iter():
            if _local(el.tag) == "bodefentity":
                bo_ids[el.get("code") or ""] = (el.get("id") or "", name)

    for name in view.xml_names("form"):
        root = view.root_of(name)
        if root is None:
            continue
        fdefs = [el for el in root.iter() if _local(el.tag) == "formDef"]
        fbos = [el for el in root.iter() if _local(el.tag) == "formBo"]
        if len(fbos) != 1:
            out.append(GateIssue(
                "C04", LEVEL_ERROR, name,
                f"<formBo> 应恰好 1 个，实际 {len(fbos)} 个（没有 formBo 表单挂不上对象）"))
            continue
        fb = fbos[0]
        code = (fb.get("boCode") or "").strip()
        if code not in bo_ids:
            # 只导表单是合法用法：bo 不在本包 → 只记 info，不拦
            out.append(GateIssue(
                "C04", LEVEL_INFO, name,
                f"formBo@boCode={code or '(空)'} 不在本包 bo/ 里（只导表单的合法用法，不拦）"))
            continue
        bo_id, bo_entry = bo_ids[code]
        if (fb.get("boId") or "") != bo_id:
            out.append(GateIssue(
                "C04", LEVEL_ERROR, name,
                f"formBo@boId={fb.get('boId') or '(空)'} 对不上 {bo_entry} 的 "
                f"bodefentity@id={bo_id or '(空)'}（表单会挂到不存在的对象上）"))
        if len(fdefs) != 1:
            out.append(GateIssue(
                "C04", LEVEL_ERROR, name,
                f"<formDef> 应恰好 1 个，实际 {len(fdefs)} 个（formId 无从比对）"))
        elif (fb.get("formId") or "") != (fdefs[0].get("id") or ""):
            out.append(GateIssue(
                "C04", LEVEL_ERROR, name,
                f"formBo@formId={fb.get('formId') or '(空)'} 对不上 "
                f"formDef@id={fdefs[0].get('id') or '(空)'}（表单 id 不一致）"))
    return out


def _c05(view: _ZipView) -> list[GateIssue]:
    """C05 全包 @id 唯一 + 雪花位数。

    只扫 XML 元素的 ``id`` 属性：formRules 的 7 位短 id / ``rule_id``、控件里
    ``_widget_json`` 的短 id 都在 **JSON 属性值**里（fieldOptions / extendAttr），
    不是 XML 属性，天然不会被卷进来——不必再写一份「排除名单」。
    """
    out: list[GateIssue] = []
    seen: dict[str, list[str]] = {}
    for name in view.names:
        root = view.root_of(name)
        if root is None:
            continue
        for el in root.iter():
            uid = el.get("id")
            if not uid:
                continue
            seen.setdefault(uid, []).append(f"{name}:{_local(el.tag)}")

    dups = {k: v for k, v in seen.items() if len(v) > 1}
    for uid, where in list(dups.items())[:20]:
        out.append(GateIssue(
            "C05", LEVEL_WARN, where[0].split(":", 1)[0],
            f"id {uid} 在包内出现 {len(where)} 次（{_sample(where)}）："
            f"导入端按更新处理，会互相覆盖"))
    if len(dups) > 20:
        out.append(GateIssue(
            "C05", LEVEL_WARN, "zip",
            f"另有 {len(dups) - 20} 组重复 id 未逐条列出"))
    odd = [v for v in seen if not _ids.is_snowflake(v)]
    if odd:
        out.append(GateIssue(
            "C05", LEVEL_WARN, "zip",
            f"{len(odd)} 个 @id 不是雪花 id（纯数字且 ≥15 位）：{_sample(odd)}"))
    return out


def _c06(view: _ZipView) -> list[GateIssue]:
    """C06 bo 必须最先。"""
    out: list[GateIssue] = []
    seen_non_bo = False
    late: list[str] = []
    for name in view.names:
        if name.split("/", 1)[0] == "bo":
            if seen_non_bo:
                late.append(name)
        else:
            seen_non_bo = True
    if late:
        out.append(GateIssue(
            "C06", LEVEL_ERROR, late[0],
            f"bo/ 条目出现在其它目录之后（{_sample(late)}）："
            f"导入端按条目顺序建对象，表单/列表会挂不上字段"))
    return out


def _c07(view: _ZipView) -> list[GateIssue]:
    """C07 zip 结构与命名合法（单层 / 目录 / 命名 / 序号 / 可解析）。"""
    out: list[GateIssue] = []

    def add(where: str, message: str) -> None:
        out.append(GateIssue("C07", LEVEL_ERROR, where, message))

    if view.dir_entries:
        add(view.dir_entries[0],
            f"包内有 {len(view.dir_entries)} 个目录条目（应当全是裸 XML）："
            f"{_sample(view.dir_entries)}")
    if view.dup_names:
        add(view.dup_names[0],
            f"条目重名 {len(view.dup_names)} 个：{_sample(view.dup_names)}")
    if not view.names:
        add("zip", "zip 里一个文件都没有")
        return out

    nested: list[str] = []
    root_entries: list[str] = []
    extra_dirs: list[str] = []
    bad_names: list[str] = []
    for name in view.names:
        if "/" not in name:
            root_entries.append(name)
            continue
        if name.count("/") != 1:
            nested.append(name)
            continue
        if name.split("/", 1)[0] not in ZIP_LEGAL_DIRS:
            extra_dirs.append(name)
            continue
        if not ZIP_LEGAL_ENTRY_RE.match(name):
            bad_names.append(name)
    if nested:
        add(nested[0], f"{len(nested)} 个条目套了多层目录（外层不许再套文件夹）：{_sample(nested)}")
    if root_entries:
        add(root_entries[0],
            f"{len(root_entries)} 个条目直接躺在 zip 根目录（必须先有业务类型目录 "
            f"{' / '.join(ZIP_LEGAL_DIRS)}）：{_sample(root_entries)}")
    if extra_dirs:
        add(extra_dirs[0],
            f"{len(extra_dirs)} 个条目的顶层目录不在白名单 {' / '.join(ZIP_LEGAL_DIRS)}："
            f"{_sample(extra_dirs)}")
    if bad_names:
        add(bad_names[0],
            f"{len(bad_names)} 个条目名不匹配 {ZIP_LEGAL_ENTRY_RE.pattern}：{_sample(bad_names)}")

    # 序号：001..N 跨目录连续、不重号
    seqs: dict[int, list[str]] = {}
    for name in view.names:
        m = re.match(r"^(\d{3})-", name.rsplit("/", 1)[-1])
        if m:
            seqs.setdefault(int(m.group(1)), []).append(name)
    total = len(view.names)
    dup_seq = {k: v for k, v in seqs.items() if len(v) > 1}
    if dup_seq:
        first = sorted(dup_seq)[0]
        add(dup_seq[first][0],
            f"序号重号 {len(dup_seq)} 组：{_sample(['/'.join(v) for v in dup_seq.values()])}")
    want = set(range(1, total + 1))
    got = set(seqs)
    if got != want:
        missing = sorted(want - got)
        beyond = sorted(got - want)
        parts = []
        if missing:
            parts.append("缺 " + _sample([f"{n:03d}" for n in missing], 5))
        if beyond:
            parts.append("多出 " + _sample([f"{n:03d}" for n in beyond], 5))
        add("zip",
            f"序号应为 001..{total:03d} 跨目录连续不重号，实际：{'；'.join(parts)}")

    for name, err in view.read_errors:
        add(name, f"条目读不出来（加密 / 压缩方式不支持）：{err}")
    for name, err in view.decode_errors:
        add(name, f"不是 UTF-8 文本：{err}")
    for name, err in view.parse_errors:
        add(name, f"XML 解不开：{err}")
    return out


def _c08(view: _ZipView) -> list[GateIssue]:
    """C08 zip comment：前缀 / 长度 / 单行。"""
    out: list[GateIssue] = []
    raw = view.comment or b""
    if not raw:
        return [GateIssue(
            "C08", LEVEL_WARN, "zip comment",
            "本包没有 comment（缺 CONFIG_SYNC_NOTE: 发布说明）")]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [GateIssue("C08", LEVEL_ERROR, "zip comment",
                          f"comment 不是 UTF-8：{exc}")]
    if not text.startswith(NOTE_PREFIX):
        out.append(GateIssue(
            "C08", LEVEL_ERROR, "zip comment",
            f"comment 必须以 {NOTE_PREFIX} 开头，实际：{text[:40]!r}"))
    if len(text) > NOTE_LIMIT:
        out.append(GateIssue(
            "C08", LEVEL_ERROR, "zip comment",
            f"comment {len(text)} 字符，超过上限 {NOTE_LIMIT}："
            f"导入端 zip4j 会报「压缩文件不合法,可能被损坏」"))
    if "\n" in text or "\r" in text:
        out.append(GateIssue(
            "C08", LEVEL_ERROR, "zip comment",
            "comment 必须是单行（含换行会被导入端判成非法说明）"))
    return out


def _c09(view: _ZipView) -> list[GateIssue]:
    """C09 值来源 / 子表模板 key 悬空（warn）。"""
    out: list[GateIssue] = []
    tpl_keys: set[str] = set()
    for name in view.xml_names("data_template"):
        root = view.root_of(name)
        if root is None:
            continue
        for el in root.iter():
            if _local(el.tag) == "dataTemplateDef":
                key = el.get("key")
                if key:
                    tpl_keys.add(key)

    for name in view.xml_names("form"):
        root = view.root_of(name)
        if root is None:
            continue
        for el in root.iter():
            if _local(el.tag) != "formField":
                continue
            opts_raw = el.get("fieldOptions")
            if not opts_raw:
                continue
            try:
                opts = json.loads(opts_raw)
            except ValueError:
                continue                     # fieldOptions 不是 JSON → 别的问题，不是本约束
            if not isinstance(opts, dict):
                continue
            for key in ("value_source", "bind_template_key"):
                val = opts.get(key)
                if not isinstance(val, str) or not val.strip():
                    continue
                if val in tpl_keys:
                    continue
                out.append(GateIssue(
                    "C09", LEVEL_WARN, name,
                    f"控件 {el.get('name')}（fieldType={el.get('fieldType')}）的 "
                    f"{key}={val} 在包内 data_template 的 key 里找不到"
                    f"（只导表单是合法用法，不拦）：导入后是点不开的空下拉 / 空白子表"))
    return out


def check_zip(data: bytes) -> list[GateIssue]:
    """体检一个**最终 zip 字节**（黑盒，只读）。返回命中的问题（含 info）。"""
    view, pre = _open_zip(data)
    issues: list[GateIssue] = list(pre)
    if view is None:
        return issues
    issues += _c07(view)
    issues += _c01(view)
    issues += _c04(view)
    issues += _c05(view)
    issues += _c06(view)
    issues += _c08(view)
    issues += _c09(view)
    return issues


# ---------------------------------------------------------------- 模型层（Project）
def _c02m(proj: Any) -> list[GateIssue]:
    """C02m 地区 / 文本语义的字段不得是 number。"""
    out: list[GateIssue] = []
    for bo in getattr(proj, "bos", []) or []:
        for f in bo.fields:
            if (getattr(f, "type_new", "") or "") != "number":
                continue
            word = _ai_bo._looks_text_field(f.name or "")
            if not word:
                continue
            out.append(GateIssue(
                "C02m", LEVEL_ERROR, f"字段 {bo.code}.{f.code}",
                f"「{f.name}」是地区/文本语义（命中「{word}」），类型却是 number："
                f"目标系统按 DECIMAL(n,0) 建列会报 bad SQL grammar，应改回 varchar(200)"))
    return out


def _c03m(proj: Any) -> list[GateIssue]:
    """C03m 表单控件类型必须与字段类型对齐。"""
    out: list[GateIssue] = []
    for form in getattr(proj, "forms", []) or []:
        bo = proj.bo(form.bo_code) if hasattr(proj, "bo") else None
        if bo is None:
            continue
        for ff in form.fields:
            if ff.field_type not in ALIGNED_WIDGETS:
                continue
            f = bo.field_by_code(ff.name)
            if f is None:
                continue                     # 控件名在 bo 里找不到 → 别的约束/另一个问题
            want = _blueprint.control_for(f)
            if want != ff.field_type:
                out.append(GateIssue(
                    "C03m", LEVEL_WARN, f"表单 {form.key} 控件 {ff.name}",
                    f"控件类型 {ff.field_type} 与字段类型 {f.type_new} 不符"
                    f"（应为 {want}）：界面会出现「文本字段绑数字控件」这类不可用的控件"))
    return out


def check_project(proj: Any) -> list[GateIssue]:
    """体检一个 Project（模型层，只读）。"""
    if proj is None:
        return []
    return _c02m(proj) + _c03m(proj)


# ---------------------------------------------------------------- 统一入口
def run(proj: Any = None, zip_bytes: Optional[bytes] = None,
        scope: Optional[str] = None) -> GateReport:
    """跑一遍体检。``scope`` 限定只跑哪一层（None = 给了什么跑什么）。"""
    if scope not in (None, SCOPE_ZIP, SCOPE_MODEL):
        raise ValueError(f"scope 只能是 {SCOPE_ZIP} / {SCOPE_MODEL} / None，收到 {scope!r}")
    issues: list[GateIssue] = []
    checked: list[str] = []
    if zip_bytes is not None and scope in (None, SCOPE_ZIP):
        issues += check_zip(zip_bytes)
        checked += list(ZIP_CIDS)
    if proj is not None and scope in (None, SCOPE_MODEL):
        issues += check_project(proj)
        checked += list(MODEL_CIDS)
    return GateReport(issues=issues, checked=checked)


def text_report(rep: GateReport) -> str:
    """把一次体检结果压成几行文本（界面提示 / 日志 / CLI 都用它）。"""
    head = (f"出包体检（目标系统 8112 约束）：{'通过' if rep.ok else '未通过'}"
            f"  error {len(rep.errors)} / warn {len(rep.warns)}"
            f" / info {len(rep.infos)}，已查 {len(rep.checked)} 条约束")
    lines = [head]
    for i in rep.issues:
        lines.append("  " + str(i))
    return "\n".join(lines)


# ---------------------------------------------------------------- 清单渲染
def list_text() -> str:
    """``--list``：约束清单纯文本。"""
    n_err = sum(1 for c in CONSTRAINTS if c.level == LEVEL_ERROR)
    n_warn = len(CONSTRAINTS) - n_err
    out = [f"目标系统(8112)约束清单 —— 共 {len(CONSTRAINTS)} 条（error {n_err} / warn {n_warn}）",
           "（单一来源：pp6kit/gate.py 的 CONSTRAINTS）", ""]
    for c in CONSTRAINTS:
        out.append(f"{c.cid} [{c.level}][{c.scope}] {c.title}")
        out.append(f"    约束: {c.spec}")
        out.append(f"    依据: {c.basis}")
        out.append(f"    后果: {c.effect}")
        out.append(f"    检查: {c.how}")
        out.append("")
    if OPEN_QUESTIONS:
        out.append("未确认 / 口径冲突：")
        for title, body in OPEN_QUESTIONS:
            out.append(f"  · {title}：{body}")
    return "\n".join(out)


def list_markdown() -> str:
    """``--list --md``：docs/目标系统约束清单.md 的全文（文档由它生成，别手改）。"""
    out: list[str] = [
        "# 目标系统（8112）约束清单",
        "",
        "> **本文档由 `pp6kit/gate.py` 单一来源生成**，不要手改。",
        "> 改约束请改 `pp6kit/gate.py` 里的 `CONSTRAINTS`（含依据 / 后果 / 检查方式），",
        "> 再重生成：`python -m pp6kit.gate --list --md > docs/目标系统约束清单.md`。",
        "",
        "级别人话：**error** = 出包体检拦住不许出包；**warn** = 照出但必须让用户看见；",
        "**info** = 只记录（合法的少数派用法）。",
        "层次：`zip` = 只读最终 zip 字节（黑盒）；`model` = 读 Project 模型（validate 那一层）。",
        "",
        "## 约束一览",
        "",
        "| 编号 | 级别 | 层 | 约束 | 依据 | 违规后果 | 检查方式 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for c in CONSTRAINTS:
        cells = [c.cid, c.level, c.scope, c.title, c.basis, c.effect, c.how]
        out.append("| " + " | ".join(x.replace("|", "\\|").replace("\n", " ") for x in cells) + " |")
    out.append("")
    out.append("## 逐条明细")
    out.append("")
    for c in CONSTRAINTS:
        out.append(f"### {c.cid} {c.title}")
        out.append("")
        out.append(f"- 级别：`{c.level}`　层：`{c.scope}`")
        out.append(f"- 约束：{c.spec}")
        out.append(f"- 依据：{c.basis}")
        out.append(f"- 违规后果：{c.effect}")
        out.append(f"- 检查方式：`{c.how}`")
        out.append("")
    out.append("## 未确认 / 口径冲突")
    out.append("")
    for title, body in OPEN_QUESTIONS:
        out.append(f"- **{title}**：{body}")
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------- CLI
def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m pp6kit.gate",
        description="目标系统(8112)约束清单 + 出包产物（zip）体检")
    ap.add_argument("--list", action="store_true", help="打印约束清单")
    ap.add_argument("--md", action="store_true", help="配合 --list：输出 markdown（docs 用）")
    ap.add_argument("--zip", default="", help="体检一个 zip 文件")
    args = ap.parse_args(argv)

    if args.list:
        sys.stdout.write((list_markdown() if args.md else list_text()) + "\n")
        return 0
    if args.zip:
        from pathlib import Path

        p = Path(args.zip)
        try:
            data = p.read_bytes()
        except OSError as exc:
            sys.stderr.write(f"读不到 {p}：{exc}\n")
            return 2
        rep = run(zip_bytes=data, scope=SCOPE_ZIP)
        sys.stdout.write(text_report(rep) + "\n")
        return 0 if rep.ok else 1
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
