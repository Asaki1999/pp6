"""编排：Project -> 一组可直接导入的 zip。"""
from __future__ import annotations

import copy
import hashlib
import os
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import blueprint, gen_bo, gen_form, gen_tpl, gen_workflow, links, modules as mod_def, naming
from .gen_form import Snippets
from .ids import new_id
from .model import (
    FORM_CREATE,
    FORM_DETAIL,
    FORM_IMPORT,
    PROCESS_FIELDS,
    WF_STATE_OPTIONS,
    Bo,
    BoField,
    Form,
    FormField,
    Project,
    table_name_for,
)

# 系统必备字段（样例导出中始终存在；缺失会导致表结构不完整）
#
# 系统新建对象时自带 16 个默认字段（对象属性 › 默认字段页签，2026-11-13 用户截图）：
#   名称(name) + id/tenantId/ip/createBy/createTime/updateBy/updateTime/
#   deleted/version/baselineVersion/isDraft + 流程四件套(processNode/
#   processHandler/processDefId/processInstanceId，仅流程驱动对象落库)
# 这里补的是「对象名称」等基础 12 个；流程四件套在 ensure_process_fields
# （flow_driven 对象）里补。
#
# 顺序照「推送工作区」导出包里的 sn 排列（2026-11-12 用 4 个原生包核对）：
#   id → tenantId → ip → createBy → createTime → updateBy → updateTime
#     → deleted → version
# 注意 **updateBy 在 updateTime 前面**——之前写成 updateTime→updateBy，
# 字段顺序与系统产物不一致，界面上「更新人/更新时间」两列会反过来。
#
# ⚠ 规格以官方导出包为准，不照抄默认字段页签的显示值：
#   createBy/updateBy 页签显示 24，官方包实际 64；isDraft 页签显示
#   草稿/字符串10，官方包实际「是否草稿」varchar(1)；processNode 页签
#   显示 300，官方流程对象实际 1000。长度不一致会导致导入后列宽与
#   系统建的对象对不上。
SYSTEM_FIELDS: list[dict] = [
    # 名称：系统新建对象的第一个默认字段（截图实测 varchar(10)）。
    # ⚠ name 是系统内置字段（isDefault=true、varchar 10），**不是业务字段**：
    # 用户 2026-12-20 明确要求，AI 把「奖项名称」之类输出成 code=name 属于把
    # 内置字段当自定义字段用——出包时一律拉回系统口径（is_system=True、
    # 长度 10），业务上的「XX名称」由 ai_bo 换成具名编码（awardName 等）。
    {"code": "name", "name": "名称", "type_new": "varchar", "length": 10},
    {"code": "id", "name": "主键", "type_new": "varchar", "length": 64, "is_index": True},
    {"code": "tenantId", "name": "租户ID", "type_new": "varchar", "length": 64, "is_index": True},
    {"code": "ip", "name": "IP地址", "type_new": "varchar", "length": 15},
    {"code": "createBy", "name": "创建人", "type_new": "user", "length": 64, "is_index": True},
    {"code": "createTime", "name": "创建时间", "type_new": "datetime"},
    {"code": "updateBy", "name": "更新人", "type_new": "user", "length": 64, "is_index": True},
    {"code": "updateTime", "name": "更新时间", "type_new": "datetime"},
    # deleted 线上主流是 varchar(20)（2026-11-17 只读查库：148 张表 20、19 张表 1）。
    # 之前写 1 是只看了几个小对象；项目/项目立项都是 20，按主流口径统一。
    {"code": "deleted", "name": "数据删除状态", "type_new": "varchar", "length": 20, "is_index": True},
    {"code": "version", "name": "版本", "type_new": "number", "length": 20},
    # 下面两个是 2026-10 对照线上系统补的：实测 project/test_plan 等对象的
    # 字段里都有，缺了导入后基线/草稿功能不可用。
    # 名称沿用官方包（是否草稿 varchar(1)）；页签显示的「草稿/10」是模板展示值。
    {"code": "baselineVersion", "name": "基线版本", "type_new": "number", "length": 20},
    {"code": "isDraft", "name": "是否草稿", "type_new": "varchar", "length": 1},
]

# 普通对象在系统里也带这 4 个流程冗余列（2026-11-17 只读查库实测
# labor_budget_rate / test_case_base_category：**没勾流程驱动的对象照样有**，
# 全是 varchar，300/1000/36/36；位置在 baselineVersion 之后、isDraft 之前）。
# 缺了它们，导入后对象的「默认字段」只有 12 个，和系统新建对象的 16 个对不上
# （用户 19:16 反馈「你生成的 zip 包默认字段只有几个，系统里生成的有 16 个」）。
# 流程驱动的对象走 PROCESS_FIELDS（processNode 会升级成 dic + 字典项），不插这批。
PLAIN_PROCESS_FIELDS: list[dict] = [
    {"code": "processNode", "name": "流程节点", "type_new": "varchar", "length": 300},
    {"code": "processHandler", "name": "流程处理人", "type_new": "varchar", "length": 1000},
    {"code": "processDefId", "name": "流程定义", "type_new": "varchar", "length": 36},
    {"code": "processInstanceId", "name": "流程实例", "type_new": "varchar", "length": 36},
]


@dataclass
class Artifact:
    kind: str          # 业务对象 / 表单 / 列表 / 数据集 / 筛选器
    key: str
    zip_path: Path
    entry: str
    bytes: int
    module: str = ""   # modules.py 里的模块编码（bo/form/list/dataset/filter）
    xml: str | None = None   # 单条 XML 原文，打模块包时用（避免 zip 套 zip）


@dataclass
class Deliverable:
    """真正交到用户手上的一个文件（按模块打包 / 整包）。"""
    module: str
    label: str
    filename: str
    path: Path
    items: list[Artifact]
    menu: str = ""

    @property
    def bytes(self) -> int:
        return self.path.stat().st_size if self.path.exists() else 0


@dataclass
class BuildResult:
    artifacts: list[Artifact] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    # 降级 / 未生效 / 引用失效类警告（区别于 notices 里「已补系统字段」等常规回执）：
    # webui 把它合进 X-Scope-Notices 与界面提示区，干净老包这里恒为空。
    warnings: list[str] = field(default_factory=list)
    deliverables: list[Deliverable] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)
    # 包名用的业务标签（如「采购申请」「采购申请等 3 个对象」），
    # 由 build() 统一算一次，下载文件名也复用它
    biz_label: str = ""

    def by_kind(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for a in self.artifacts:
            out[a.kind] = out.get(a.kind, 0) + 1
        return out

    def of_module(self, code: str) -> list[Artifact]:
        return [a for a in self.artifacts if a.module == code]


def ensure_process_fields(bo: Bo, node_names: list[str] | None = None) -> list[str]:
    """手册：流程驱动的对象必须冗余 6 个流程字段，流程流转时反写。

    processNode 是 dic（字典项 = 本对象流程的节点名）。node_names 由调用方
    从 project.workflows 里取：builder.build 已经先补过默认流程，所以正常
    出包一定能拿到 开始/审核/通过 这几个节点。

    老包（反解/历史 Excel）里已经有的流程字段也**按新口径纠正**：
    processNode 从 varchar 改 dic、processHandler 200→1000、缺的补上。
    这些是系统冗余字段，不归用户自定义，改规格不会动业务语义。
    """
    if not bo.flow_driven:
        return []
    added = []
    have = {f.code for f in bo.fields}
    sn = max([f.sn for f in bo.fields], default=0)
    for spec_ in PROCESS_FIELDS:
        code = spec_["code"]
        existing = bo.field_by_code(code)
        if existing is not None:
            # 只纠规格，不动 code/fieldName/sn（存量包铁律）
            existing.type_new = spec_["type_new"]
            if spec_.get("length"):
                existing.length = spec_["length"]
            if spec_.get("options"):
                for k, v in spec_["options"].items():
                    existing.options.setdefault(k, copy.deepcopy(v))
            if code == "processNode":
                existing.choices = list(dict.fromkeys(node_names or existing.choices or []))
                existing.options["isMultiple"] = True
            continue
        sn += 1
        opts = copy.deepcopy(spec_.get("options") or {})
        choices = []
        if code == "processNode":
            choices = list(dict.fromkeys(node_names or []))
        elif code == "processCode":
            # 流程编号：WF-年月日-流水，3 位、全局去重。alias 要稳定，
            # 否则同一份 Excel 反复出包会被系统当成两个自动编号规则。
            opts.setdefault("identities", [{
                "name": "默认编号",
                "alias": hashlib.md5(f"{bo.code}:processCode".encode()).hexdigest()[:8],
                "regulation": "WF-{yyyy}{MM}{dd}{NO}",
                "noLength": 3,
                "initValue": 1,
                "step": 1,
                "duplicateType": "global",
                "duplicateScope": "",
                "queryCondition": {"condition": "AND", "rules": []},
            }])
        bo.fields.append(BoField(
            bo_code=bo.code, code=code, name=spec_["name"],
            type_new=spec_["type_new"], length=spec_.get("length"),
            options=opts, choices=choices, sn=sn,
        ))
        added.append(code)
    return added


# 平台自建的表（pp_ 开头、非本项目生成的对象）不带基线/草稿字段。
# 给它们硬补 baselineVersion / isDraft，导入时字段对不上原对象结构。
_PLATFORM_CODE_HINT = ("pp_equipment", "test_case", "pp_directory", "iform_")


# 流程状态的 4 个选项（顺序即字典 sn，短码由它算出，**不能改序**）。
# 唯一来源是 model.WF_STATE_OPTIONS：gen_workflow.state_codes() 也用同一份，
# 否则「对象里的字典 key」与「流程里的 BusinessState」会是两套短码。
PROCESS_STATE_OPTIONS = list(WF_STATE_OPTIONS)
PROCESS_FIELD_CODES = {f["code"] for f in PROCESS_FIELDS} | {"processState"}


def ensure_default_workflow(project) -> list[str]:
    """流程驱动对象没配流程时，自动补一条「开始 → 审批 → 通过」。

    为什么要有这个：这个 app 的主业是生成**业务对象和表单**。流程是必须的
    （对象要有 processState、待办要有个入口），但真实流程的分支、会签、
    条件处理人应该由项目经理在系统「流程设计」里拖，不该逼人在 Excel 里
    配三张表。所以默认给最小三步，够跑通、够生成合规的 XML，剩下的在线上改。

    只补「流程驱动但一条流程都没有」的对象；用户自己填了 9_流程 的对象
    一律不动（哪怕只填了一个节点）。

    审批人不填：``_handler_chain`` 会出成「提交时人工选择下一处理人」，
    validate 对 ``auto`` 流程只警告，不拦出包。
    """
    from .model import WF_ONGOING, WF_PASSED, WF_START, WfEdge, WfNode, Workflow

    have = {w.bo_code for w in project.workflows}
    made: list[str] = []
    for bo in project.bos:
        if not bo.flow_driven or bo.code in have:
            continue
        wf = Workflow(
            name=f"{bo.name or bo.code}审批",
            bo_code=bo.code,
            module_id=bo.module_id or project.module_id,
            category_id=project.wf_category_id,
            auto=True,
            nodes=[
                WfNode(wf="", name="开始", kind=WF_START, id=1),
                WfNode(wf="", name="审核", kind=WF_ONGOING, id=2),
                WfNode(wf="", name="通过", kind=WF_PASSED, id=3),
            ],
            # 不写流转：生成器会按节点行序自动串成直线（开始→部门审批→通过），
            # 少一处要维护的默认值
            edges=[],
        )
        for n in wf.nodes:
            n.wf = wf.name
        project.workflows.append(wf)
        made.append(f"{bo.code} → 流程「{wf.name}」（开始 → 审核 → 通过）")
    return made


def ensure_workflow_fields(bo: Bo) -> list[str]:
    """流程驱动且本包里有流程时，再补第 5 个流程字段 processState（流程状态，dic）。

    为什么另开一个函数、而不改 ``ensure_process_fields`` 的默认：
    ``tests/test_reader.py::RDR22`` 直接调后者并断言 ``len(added) == 4``，
    把默认改成 5 会连别人的用例一起改；而「这个对象有没有流程」是 Project 级信息，
    Bo 自己不知道，所以判据留在调用方（builder.build）。

    必须是 **dic + choices**：``gen_bo._dict_blocks`` 只认 dic 字段，
    少了 choices 会出一个空字典，流程的 BusinessState 就换不出短码。
    """
    if not bo.flow_driven:
        return []
    existing = bo.field_by_code("processState")
    if existing is not None:
        # 老包里的 processState 可能是 varchar / 没有选项：拉回 dic(64) + 4 个固定状态
        existing.type_new = "dic"
        existing.length = 64
        if not existing.choices:
            existing.choices = list(PROCESS_STATE_OPTIONS)
        existing.options.setdefault("isMultiple", False)
        return []
    sn = max([f.sn for f in bo.fields], default=0) + 1
    bo.fields.append(BoField(
        bo_code=bo.code, code="processState", name="流程状态", type_new="dic",
        length=64, sn=sn, choices=list(PROCESS_STATE_OPTIONS),
    ))
    return ["processState"]


def ensure_system_fields(bo: Bo, project: Project | None = None) -> list[str]:
    added = []
    have = {f.code for f in bo.fields}
    is_platform = any(bo.code.startswith(h) for h in _PLATFORM_CODE_HINT)
    sn = max([f.sn for f in bo.fields], default=0)
    specs = list(SYSTEM_FIELDS)
    if not bo.flow_driven:
        # 普通对象也要那 4 个流程冗余列，插在 baselineVersion 与 isDraft 之间，
        # 顺序照系统新建对象的字段表（sn 连续、不跳号）。
        cut = next((i for i, s in enumerate(specs) if s["code"] == "isDraft"), len(specs))
        specs[cut:cut] = PLAIN_PROCESS_FIELDS
    plain_proc = {s["code"] for s in PLAIN_PROCESS_FIELDS}
    for spec_ in specs:
        if spec_["code"] in have:
            continue
        if is_platform and spec_["code"] in ("baselineVersion", "isDraft", "ip", "name"):
            continue          # 平台自建对象没有这几个字段（实测 pp_equipment 就不带）
        if is_platform and spec_["code"] in plain_proc:
            continue          # 平台对象的默认字段只有 9 个，也不带流程冗余列
        sn += 1
        bo.fields.append(BoField(
            bo_code=bo.code,
            code=spec_["code"],
            name=spec_["name"],
            type_new=spec_["type_new"],
            length=spec_.get("length"),
            is_index=bool(spec_.get("is_index")),
            sn=sn,
            is_system=True,
        ))
        added.append(spec_["code"])
    # 老包 / 反解 Excel 里**已经有**的系统字段：规格也拉回统一口径。
    # 只改类型/长度/索引，不动 code / fieldName / sn（存量包铁律）。
    # name 也在这张表里：用户 2026-12-20 口径是「name 是系统内置字段，
    # 不许当自定义字段用」——哪怕是 AI 用 code=name 装出来的「奖项名称」
    # （varchar 200、isDefault=false），出包时一样拉回系统口径
    # （is_system=True → options.isDefault=true、length 10）；
    # 显示名保留原来的中文（如「奖项名称」），业务语义仍能看出是哪个名称。
    reserved = {s["code"]: s for s in SYSTEM_FIELDS}
    # 先把业务字段（排在 name 后面的那些）占用的编码算出来：name 拆出来的
    # 业务字段（proprietaryTechName…）不许撞它们，撞了就派生后缀。
    _used_before = {f.code for f in bo.fields}
    # name 被当业务字段用的旧包（如「专有技术名称」varchar 200）：反解把它原来
    # 的业务中文名/描述收在 options 扩展（inspect._NAME_MARK/_DESC_MARK）；也可能
    # 直接是一份手填 Excel（code=name、name=「奖项名称」）。无论哪条路，出包都要
    # 把它换回一个合规的业务字段——name 本身拉回系统口径（isDefault=true、
    # varchar 10），原来的业务内容挂到具名编码（proprietaryTechName/awardName…），
    # 字段不丢。业务名 ≤10 字落成 name 的显示名（系统本来就允许显示名是中文，
    # 如「项目名称」），>10 字塞 options 扩展，避免把 2_字段 显示名列撑宽。
    _n_orig = bo.field_by_code("name")
    _n_new = None
    if _n_orig is not None:
        from . import ai_bo
        _raw = _n_orig.options.get("_import_name") or ""
        _raw = str(_raw or "").strip() or (_n_orig.name if _n_orig.name and _n_orig.name != "名称" else "")
        _dsc = str(_n_orig.options.get("_import_desc") or "").strip() or (_n_orig.desc or "")
        _sn = _n_orig.sn
        _orig_type = _n_orig.type_new
        _orig_len = _n_orig.length
        _orig_dv = _n_orig.default_value
        _orig_opt = {k: v for k, v in _n_orig.options.items()
                     if k not in ("_import_name", "_import_desc")}
        _n_orig.options = _orig_opt
        if _raw:
            # 语义英文优先（专有技术名称→proprietaryTechName、奖项名称→awardName），
            # 词典查不到才退拼音；再走 norm_field_code 归一保证合口径、不撞系统字段
            # 语义英文（词典，专有技术名称→proprietaryTechName）→ 退拼音
            _seed = (naming.semantic_code(_raw, limit=40)
                     or naming.to_english(_raw, camel=True) or "bizName")
            # 独立命名空间：name 自己的编码不算撞（它马上会被复用为系统 name）；
            # 用 norm_field_code 归一，撞库/撞系统字段会派生/退拼音
            _code = ai_bo.norm_field_code(_seed, set(_used_before) - {"name"}, name=_raw)
            if _code and _code not in _used_before:
                _n_new = BoField(
                    bo_code=bo.code, code=_code, name=_raw, type_new=_orig_type,
                    length=_orig_len, default_value=_orig_dv, options=_orig_opt,
                    desc=_dsc or _raw, sn=_sn,
                )
                bo.fields.append(_n_new)
                added.append(f"name→{_code}")
        # name 自己的显示名：≤10 字可放到 name 上；>10 字用系统名「名称」+ 扩展
        if _raw and len(_raw) <= 10:
            _n_orig.name = _raw
        elif _raw:
            _n_orig.name = "名称"
            _n_orig.options["_import_name"] = _raw
        if _dsc and len(_dsc) <= 10:
            _n_orig.desc = _dsc
        elif _dsc:
            _n_orig.options["_import_desc"] = _dsc
    for f in bo.fields:
        spec_ = reserved.get(f.code)
        if spec_ is None:
            continue
        f.type_new = spec_["type_new"]
        if spec_.get("length"):
            f.length = spec_["length"]
        if spec_.get("is_index"):
            f.is_index = True
        # 自己加的扩展键（_import_*）不进 XML；原样 options 里的 isDefault 等保留
        for k in (k for k in list(f.options) if k.startswith("_import_")):
            f.options.pop(k, None)
        f.is_system = True
    # 表单控件 / 列表列里引用旧编码 name 的，跟着 name 拆出来的业务字段一起改名
    # （只在 project 传进来时做；不传就只动 bo 自身，老调用方式不受影响）
    if _n_new is not None and project is not None:
        for _f in getattr(project, "forms", []) or []:
            for _ff in _f.fields:
                if _ff.name == "name" and _f.bo_code == bo.code:
                    _ff.name = _n_new.code
                    if not _ff.label or _ff.label == "名称":
                        _ff.label = _n_new.name
        _new_col = _n_new.resolved_field_name()
        for _lst in getattr(project, "lists", []) or []:
            if _lst.bo_code == bo.code:
                _lst.columns = [_new_col if c in ("name", "name_") else c
                                for c in _lst.columns]
                if _lst.title_field == "name":
                    _lst.title_field = _n_new.code
                if _lst.options.pop("_import_name", False) and _new_col not in _lst.columns:
                    _lst.columns.append(_new_col)
    return added


def _ensure_link_control(project: Project, bo: Bo, field: BoField) -> int:
    """让该对象的每张表单都有「XX选择」下拉控件并在**第一行**，返回新增条数。

    两条路径共用这里（新增 projectId / 复用用户已有的 proj 字段）：
      - 只补字段不补控件 → 用户在新建/详情表单里根本选不到项目（实测抓到的坑：
        已有 proj 字段的对象出包后表单里既没有 proj 也没有 projectId 控件）；
      - 去重只看控件 name == 字段编码 → 幂等：同一 Project 连续 build 两次
        （预览 + 出包，或确认版 Excel）不会 append 第二个同名控件。

    位置：用户口径是「这个字段要在预览字段列表里置顶」，表单上也必须排第一
    （新建表单里先选项目、再由联动带出专业/金额，顺序反过来就不成立）。
    已经存在的控件只**挪位置**、不重建——否则用户手调的必填/只读/占宽会被
    我们覆盖掉。

    value_source 先填对象编码（project），随后 blueprint._ensure_value_sources
    会把它接到真正的值来源数据集（本包/系统已有则引用，没有才新建）。

    控件类型按**表单种类**取（``blueprint.control_for(field, form.kind)``）：
    新建/导入表单 → ``linkdata``（挂值来源 + 联动 + 过滤），
    详情/展开详情/条件专用 → ``selectObject``（系统原本的字段类型，只带
    boCode + store=id）。2026-11-19 对齐线上导出包 config-sync-20261119184322：
    同一个字段在这两种表单里就是两种控件，以前这里硬编码 ``select``，
    结果是新建表单的关联控件没有 linkdata/link_linkage/link_condition（下拉点开
    是空的）、详情表单又带着值来源（页面形态与线上不一致）。

    form.kind 用在这里是安全的：build() 里 ``blueprint.expand`` 排在
    ``ensure_project_links`` 之前，标准全套已经展开成 create/detail/condition，
    不会出现 kind=bundle 的表单。
    """
    added = 0
    for form in project.forms:
        if form.bo_code != bo.code:
            continue
        existing = next((x for x in form.fields if x.name == field.code), None)
        if existing is not None:
            # 幂等 + 置顶：不新增、只把它挪到首位（已经是首位就不动）
            if form.fields and form.fields[0] is not existing:
                form.fields.remove(existing)
                form.fields.insert(0, existing)
            continue
        form.fields.insert(0, FormField(
            form_key=form.key,
            name=field.code,
            label=field.name,
            field_type=blueprint.control_for(field, form.kind),
            value_source=field.object_type or "project",
        ))
        added += 1
    return added


def ensure_project_links(project: Project,
                          announce_value_sources: bool = True) -> list[str]:
    """给勾了「关联项目」的对象补「项目选择 / 合同选择」链接字段（+ 表单控件）。

    为什么补字段放在 builder 而不是 projlink.apply（架构 D3）
    --------------------------------------------------------
    ① `sn` 必须排在**系统字段与流程字段之后**（PRD A2：链接字段不覆盖、不重号），
       而系统字段是 builder 补的，apply 阶段还看不到它们；
    ② `apply` 的边界是「对齐 + 改名 + 重写引用」，补字段会破坏这条边界；
    ③ 出包入口有 4 个（web 整包 / 单模块 / CLI / 确认版 Excel），都走 builder，
       钩子挂在这里不会漏。

    幂等：已有指向 project 的 object 字段时只记一条 notice（复用，不新增）。
    """
    from . import projlink

    notices: list[str] = []
    if not any(getattr(bo, "project_link", False) for bo in project.bos):
        return notices
    target = getattr(project, "link_target", None) or projlink.project_target()
    snap = projlink.load_snapshot(target=target)
    pool = snap.pool()
    for bo in project.bos:
        if not getattr(bo, "project_link", False):
            continue
        if getattr(bo, "skip_link_field", False):
            # 决策里明确说「只对齐、不补」（XX选择）链接字段——尊重它，别硬塞字段
            continue
        plan = projlink.plan_link_field(bo, pool, target)
        if plan.action == "reject_self":
            raise ValueError(f"业务对象 {bo.code}: 对象 {target.code} 不能关联自己"
                             f"（自关联不允许）")
        if plan.action == "conflict":
            raise ValueError(
                f"业务对象 {bo.code}: 物理列 {target.link_field} 已被字段 "
                f"{plan.code}（{plan.name}）占用且未关联{target.name}，"
                f"请先改字段名或改用现有字段")
        if plan.action == "reuse":
            # 复用的字段也要有表单控件：已有 object 字段（如 proj）说明用户
            # 已经在用这个关联，但表单里可能压根没放控件——不补的话在建/详情
            # 表单里选不到目标对象（复验时抓到的坑）。
            existing = bo.field_by_code(plan.code)
            notices.append(f"业务对象 {bo.code}: {plan.note}")
            if existing is not None:
                # 复用也是「本对象的 XX选择 字段」：打上 is_link 才会置顶、
                # 值来源才按「全部业务字段 + 主键、不默认过滤」出。
                # 用户原来的字段名/编码**不动**（存量包铁律：改列名等于 ALTER）。
                existing.is_link = True
                if _ensure_link_control(project, bo, existing):
                    notices.append(
                        f"业务对象 {bo.code}: 已给复用的链接字段 {existing.code}"
                        f"（{existing.name}）补上表单下拉控件")
            continue
        if bo.field_by_code(target.link_code) is not None:
            # 幂等：parse 阶段已经补过一次（同一份 Excel 先预览再出包，
            # 或用户在「确认版 Excel」里把这一行写回来了），这次只补缺失的表单控件、
            # 并把已有控件挪到首位；is_link 要重新打——Excel 往返不保存这个标记
            # （它是我们内部的生成口径，不是系统字段），不打就会丢掉置顶与
            # 「返回全部业务字段」两条口径。
            existing = bo.field_by_code(target.link_code)
            existing.is_link = True
            _ensure_link_control(project, bo, existing)
            continue
        sn = max([f.sn for f in bo.fields], default=0) + 1
        field = projlink.link_field(name=plan.name, sn=sn, target=target)
        field.bo_code = bo.code
        bo.fields.append(field)
        notices.append(
            f"业务对象 {bo.code}: 关联{target.name}，已补链接字段 {field.code}"
            f"（{field.resolved_field_name()} varchar 64，sn={sn}）")
        # 已有表单也要看得见链接下拉，否则用户在新建/详情表单里选不到目标对象
        _ensure_link_control(project, bo, field)
    # 幂等：把 select 控件的取值来源接到 project_value（命中系统已有则复用）。
    # announce_value_sources=False 时只建模型、不报「已自动创建…」（没勾「选择器」
    # 模块时那些值来源不进包，报出来会与「本次包里不含任何值来源」自相矛盾）。
    notices.extend(blueprint._ensure_value_sources(
        project, announce=announce_value_sources))
    return notices


def ensure_added_controls(project: Project) -> list[str]:
    """给「手动引入的字段」补表单控件：已展开的 create / detail / condition 都要有。

    为什么必须单独一步（设计 §4.5 / F6）：``blueprint.expand`` 只展开
    ``kind=bundle`` 的表单；用户手写过 3_表单 / 4_表单控件 的对象，那些表单**不会**
    再按字段重生成控件。引入的字段是对齐之后才多出来的（``projlink._apply_adds``），
    不补的话：字段有了、表单里却选不到它（界面等于没生效）。

    三条口径：
      · 只补 ``added_from_target=True`` 且 ``is_link=False`` 的字段——链接字段走
        ``_ensure_link_control``（那个还要置顶，两者不能混）；
      · 幂等：按控件 ``name == 字段编码`` 去重，预览 + 出包连跑两次不会长出第二个；
      · 位置**追加到表单末尾**（只有链接字段置顶），用户原有的控件顺序一个不动。

    控件类型走 ``blueprint.control_for(field, form.kind)``：新建表单的关联字段是
    ``linkdata``、详情/条件表单是 ``selectObject``，不能一种类型铺到底（F7 的坑）。
    """
    notices: list[str] = []
    touched: list[str] = []
    for form in project.forms:
        bo = project.bo(form.bo_code)
        if bo is None:
            continue
        names = {x.name for x in form.fields}
        for f in sorted(bo.fields, key=lambda x: x.sn):
            if not getattr(f, "added_from_target", False) or f.is_link:
                continue
            if f.code in names:
                continue                      # 幂等：这张表单已经有它的控件了
            ctrl = blueprint.control_for(f, form.kind)
            form.fields.append(FormField(
                form_key=form.key,
                name=f.code,
                label=f.name,
                field_type=ctrl,
                # 子表 / 大文本横向铺满：与 blueprint.fields_from_bo 同口径
                full_row=f.type_new in ("clob", "table"),
                # 编辑态的关联控件要挂值来源（下面 _ensure_value_sources 会指到真正的
                # 数据集 key）；详情/条件态（selectObject）不能挂——线上详情表单就是
                # 「selectObject + boCode + 没有 value_source」的形态
                value_source=("" if ctrl == "selectObject" else f.value_source()),
                table_columns=list(f.table_columns or []),
            ))
            names.add(f.code)
            if f.code not in touched:
                touched.append(f.code)
    if not touched:
        return notices
    notices.append(
        "已给引入的字段补表单控件：" + "、".join(touched)
        + "（追加在表单末尾；「XX选择」链接字段仍置顶）")
    # 值来源接线：新控件的 value_source 现在是「对象编码」（blueprint 的默认填法），
    # 得由 _ensure_value_sources 指到真正的数据集 key。这里必须**再跑一次**——
    # 上面那批控件是它上一次跑完之后才加进来的（ensure_project_links 末尾那次）。
    # announce=False：值来源建没建好前面已经报过，不再重复一句。
    notices.extend(blueprint._ensure_value_sources(project, announce=False))
    return notices


def _write_zip(out_dir: Path, folder: str, entry_name: str, content: str) -> tuple[Path, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    entry = f"{folder}/{entry_name}"
    zp = out_dir / f"{entry_name.replace('.xml', '')}.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(entry, content.encode("utf-8"))
    return zp, entry


def _write_plain(out_dir: Path, filename: str, content: str) -> Path:
    """把**裸文件**（流程定义 XML）落盘，返回它的路径。

    流程是裸 XML，不能套 zip：系统的流程导入入口直接吃这份 XML。
    与 ``_write_zip`` 分开放，是因为两者的产物类型不同——合在一起以后
    一定会有人给流程包上 zip，那就白做了。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / filename
    path.write_text(content, encoding="utf-8")
    return path


_BAD_NAME = re.compile(r'[\\/:*?"<>|\s]+')


def biz_label(project: Project) -> str:
    """包名里的业务标签：一个对象用对象名，多个用「首个对象等 N 个对象」。

    名字只用来认文件，不影响导入，所以取最直白的那一个：
    用户下载下来一眼能看出是「采购申请」还是「项目立项」。
    """
    names = [b.name.strip() for b in project.bos if (b.name or "").strip()]
    if not names:
        return "导入包"
    if len(names) == 1:
        return names[0]
    return f"{names[0]}等{len(names)}个对象"


def safe_filename(text: str) -> str:
    """去掉文件名里不能用的字符（对象名里可能有斜杠、空格）。"""
    return _BAD_NAME.sub("_", text).strip("_") or "导入包"


_NAME_BYTES = 180


def _fit_name(text: str, limit: int = _NAME_BYTES) -> str:
    """按 **UTF-8 字节** 截断文件名，不切坏中文。

    macOS 的 APFS 对文件名宽松，Linux ext4 的单段上限是 255 字节；
    对象名一长（SEC06：60 个「项目」）按字符拼出来的包名在 CI 上就是
    ``[Errno 36] File name too long``——包还没生成就失败了。留 75 字节给
    「-模块名-日期.zip」。
    """
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", "ignore").rstrip("-_ .")


def package_name(label: str, part: str, stamp: str = "") -> str:
    """统一的包名规则：{业务标签}-{内容}-{日期}.zip。

    例：采购申请-导入包-20261110.zip / 采购申请-表单-20261110.zip
    """
    bits = [_fit_name(safe_filename(label)), part]
    if stamp:
        bits.append(stamp)
    return "-".join(bits) + ".zip"


_ENTRY_SN = re.compile(r"^\d{3,}-")


def entry_slug(entry: str, prefix: str = "") -> str:
    """包内条目名 → 去掉序号先后的文件名（`bo/001-project.xml` → `project.xml`）。

    系统导出包的命名规则是「前缀-编码.xml」，序号在**一个 zip 内唯一**：
    `多个对象整体导出.zip` 里是 bo/001、bo/002、bo/003、form/004、data_template/005
    ——同目录不重复，还跨目录接着往下数。
    所以重排序号时只能取编码部分，否则会拼出 `form/001-create.xml`、
    `form/001-detail.xml` 这种重号（zip 允许同名条目，导入端只会认其中一个，
    等于静默丢文件）。

    prefix：中间产物实际用的前缀（来自 `0_项目设置 › 文件前缀`）。用户可能填
    `pp6` 这种非数字前缀，此时必须按它整段剥掉，否则会拼出
    `bo/001-pp6-project.xml` 这种双前缀；剥完再用 `\\d{3,}-` 兜底（前缀改过、
    或条目来自不认前缀的老包时仍能去掉序号）。
    """
    name = Path(entry).name
    head = (prefix or "").strip().rstrip("-")
    # 前缀和序号谁在前都可能（正常是 `pp6-project.xml`、老包是 `001-project.xml`），
    # 两轮剥：先剥前缀再剥序号，谁先命中都能收敛到编码本身。
    for _ in range(2):
        if head and name.startswith(f"{head}-"):
            name = name[len(head) + 1:]
        name = _ENTRY_SN.sub("", name)
    return name


def unique_entry(used: set[str], entry: str) -> str:
    """保证包内条目名不重复；真撞名（两条产物同一个编码）时补 `__2`/`__3` 后缀。

    zip 格式本身允许同名条目，写进去不会报错，导入时按名字取文件就会丢内容，
    所以这里宁可加后缀也要让它唯一。

    后缀**不能带连字符**：反解侧（`inspect`、`tools/compare.py`、
    `tools/capture_snippets.py`）用 `stem.split("-", 1)[-1]` 取编码，
    补 `-2` 会被读成 `code-2` 这种不存在的编码，`code__2` 至少不会伪装成编码。
    """
    if entry not in used:
        used.add(entry)
        return entry
    path = Path(entry)
    sn = 2
    candidate = f"{path.parent.as_posix()}/{path.stem}__{sn}{path.suffix}"
    while candidate in used:
        sn += 1
        candidate = f"{path.parent.as_posix()}/{path.stem}__{sn}{path.suffix}"
    used.add(candidate)
    return candidate


def _pack_module(out: Path, code: str, items: list[Artifact], prefix: str,
                 name: str | None = None) -> Path:
    """把一个模块的所有 XML 合成**一个** zip——系统导入是按模块来的，
    一次导一个包，省得用户对着上百个文件逐个点上传、还容易传错菜单。

    注意要写 XML 原文：单条产物本身已经是 data_template/xxx.xml 这样的一层 zip，
    直接把那个 zip 塞进去会变成 zip 套 zip，系统解不出来。

    条目名重排连续序号（001/002/003…），与系统自己导出的包一致：
    真实包 `项目列表.zip` → data_template/001-project_list_table.xml，
    勾多个同类内容导出时同样是 001、002、003 往下数，没有重号。
    """
    mod = mod_def.of(code)
    out.mkdir(parents=True, exist_ok=True)
    target = out / (name or f"{prefix}-{mod.label}.zip")
    used: set[str] = set()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for sn, a in enumerate(items, 1):
            folder = Path(a.entry).parent.as_posix()
            entry = unique_entry(used, f"{folder}/{sn:03d}-{entry_slug(a.entry, prefix)}")
            if a.xml is None:
                with zipfile.ZipFile(a.zip_path) as src:
                    z.writestr(entry, src.read(a.entry))
            else:
                z.writestr(entry, a.xml.encode("utf-8"))
    return target


def a_module(a: Artifact) -> str:
    """一条产物属于哪个模块（bo/form/list/dataset/filter/workflow）。"""
    if a.module:
        return a.module
    return mod_def.code_of_kind(a.kind)


def _pack_all(out: Path, res: BuildResult, prefix: str, name: str | None = None) -> Path | None:
    """整包：把各模块的 XML 合进**同一个** zip。

    平台支持一次导入多个模块（开发 2026-10-28 确认）：
    包里按目录区分 bo/ form/ data_template/，序号跨目录连续编号，
    和系统自己导出的 `多个对象整体导出.zip` 结构完全一致：

        bo/001-test_case_base_category.xml
        bo/002-sjzcscd.xml
        bo/003-pp_equipment.xml
        form/004-project_create_start.xml
        data_template/005-customer_list.xml

    流程是裸 XML，不进这个包（系统的流程导入是另一个入口）。
    """
    # 先算「真能进包的产物」再决定要不要建目录：
    # 只看 res.artifacts 非空是不够的——只选「流程」时 artifacts 里有流程产物，
    # 但循环里全被 continue 掉，结果会留下一个空 zip（已由下面的 written 兜住），
    # 顺带还留下一个空的 out/整包/ 目录。目录也不该留：用户看到空目录会以为漏了文件。
    packable = [a for a in res.artifacts if a_module(a) != "workflow"]
    if not packable:
        return None
    out.mkdir(parents=True, exist_ok=True)
    target = out / (name or f"{_fit_name(prefix)}-整包（全部模块）.zip")
    sn = 0
    used: set[str] = set()
    # 实际写进去的条目数。**只看 res.artifacts 非空是不够的**：只选「流程」时
    # artifacts 里有流程产物，但下面的循环把它 continue 掉了，
    # 结果会产出一个 0 条目的空 zip（解压是空的，导入端只会说包有问题）。
    written = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        # 按真实导出包的顺序写：bo → form → data_template（业务对象必须最先，
        # 表单/列表按表名找它）。`多个对象整体导出.zip` 就是
        # bo/001-003、form/004、data_template/005 —— data_template 排在 form 之后，
        # 服务端是否依赖这个顺序未知，但既然真实包如此，跟着走更稳。
        order = {"bo": 10, "form": 20, "list": 30, "dataset": 30, "filter": 30}
        for a in sorted(res.artifacts, key=lambda x: order.get(a_module(x), 99)):
            mod = a_module(a)
            if mod == "workflow":
                continue
            folder = mod_def.of(mod).folder
            sn += 1
            written += 1
            entry = unique_entry(used, f"{folder}/{sn:03d}-{entry_slug(a.entry, prefix)}")
            if a.xml is not None:
                z.writestr(entry, a.xml.encode("utf-8"))
            else:
                with zipfile.ZipFile(a.zip_path) as src:
                    z.writestr(entry, src.read(a.entry))
    if not written:
        # 空 zip 比没有包更糟：用户会当成「生成成功了」拿去导入
        target.unlink(missing_ok=True)
        return None
    return target


def _deliver(res: BuildResult, out: Path, prefix: str, codes: list[str],
             label: str = "", stamp: str = "") -> None:
    """按模块出包；只选了一个模块时不再套一层文件夹说明，直接给单包。

    分流依据是 ``Module.zipped``（modules.py 已经把这个语义建模过了），
    **不要**写 ``if code == "workflow"``：以后再有裸 XML 模块，那一行就会漏。
    """
    for code in codes:
        items = res.of_module(code)
        if not items:
            continue
        mod = mod_def.of(code)
        if not mod.zipped:
            # 裸 XML：文件在生成阶段就已经写好了（out/workflow/{流程名}.xml），
            # 这里只包成 Deliverable，**不再写一遍**——
            # 两处各写一次文件名/编码规则迟早漂移（中文名、去字符、加后缀…）。
            for a in items:
                res.deliverables.append(Deliverable(
                    module=code, label=mod.label, filename=a.zip_path.name,
                    path=a.zip_path, items=[a], menu=mod.menu))
            continue
        name = package_name(label, mod.label, stamp) if label else None
        packed = _pack_module(out, code, items, prefix, name)
        res.deliverables.append(Deliverable(
            module=code, label=mod.label, filename=packed.name, path=packed,
            items=items, menu=mod.menu,
        ))


def _slice_project(project: Project, keep: list) -> Project:
    """``slice_by_mode`` 与 ``slice_by_objects`` 共用的连带规则（纯提取，行为不变）。

    连带规则（少带一样导入端就会报「找不到对象」）：
      - 表单、列表按 ``bo_code`` 跟着对象走；
      - 数据集没有 bo_code，按 ``from_table`` 对对象的编码或物理表名；
      - 流程定义按 ``bo_code`` 跟着对象走（**注意**：``slice_by_mode`` 的
        「普通侧不带流程」语义不在这里，见 slice_by_mode 里那一行覆盖）；
      - 表单脚本按表单 key 过滤。

    返回浅拷贝：Bo/Form 实例是共享的，build() 里对对象的修补（补 tbl_name、
    补 options）对原 Project 同样可见——同一份 Excel 连续出两个包时不用重读。
    """
    codes = {b.code for b in keep}
    tables = {(b.tbl_name or "").lower() for b in keep if b.tbl_name}

    out = copy.copy(project)
    out.bos = keep
    out.forms = [f for f in project.forms if f.bo_code in codes]
    form_keys = {f.key for f in out.forms}
    out.lists = [l for l in project.lists if l.bo_code in codes]
    out.datasets = [
        d for d in project.datasets
        # from_table 在 Excel 里可能填编码、在原生包里是物理表名，两种都认
        if (d.from_table or "").lower() in tables or (d.from_table or "") in codes
    ]
    out.workflows = [w for w in project.workflows if w.bo_code in codes]
    out.form_scripts = {k: v for k, v in project.form_scripts.items() if k in form_keys}
    return out


def slice_by_mode(project: Project, flow: bool) -> Project:
    """按对象「选择模式」切一刀：``flow=True`` 只留流程对象，``False`` 只留普通对象。

    为什么要切：流程对象在系统里是流程模式（bo XML 的 ``mode="workflow"``），
    要和流程定义配套导入，所以走独立的一包；同步包里只放普通对象。
    切完两边各自跑同一套 ``build()``，比在 build 内部到处加分支干净。

    连带规则与 ``slice_by_objects`` 共用（见 ``_slice_project``），**只有一处例外**：
    普通侧（``flow=False``）一律不带流程定义——这一行必须留在本函数里覆盖，
    不能被公共函数「按 codes 过滤」的口径吃掉（回归用例 BLD27 专门锁这一点）。
    """
    keep = [b for b in project.bos if bool(b.flow_driven) is bool(flow)]
    out = _slice_project(project, keep)
    codes = {b.code for b in keep}
    out.workflows = [w for w in project.workflows if w.bo_code in codes] if flow else []
    return out


def slice_by_objects(project: Project, codes: list[str]) -> Project:
    """按对象编码切一刀：只留这些对象及其表单/列表/数据集/流程/表单脚本。

    与 ``slice_by_mode`` 的差别只有「keep 怎么算」；连带规则完全共用
    （``_slice_project``），少带一样导入端就会报「找不到对象」。

    编码不在本份 Excel 里 → 抛 ValueError（**不静默丢**：用户勾了 3 个却只出
    2 个，界面和包里都看不出来是最难查的那种问题）。
    保持 Excel 原始顺序：包内条目编号跟着对象顺序走，用户对得上。
    """
    want = {str(c).strip() for c in codes if str(c).strip()}
    have = {b.code for b in project.bos}
    missing = sorted(want - have)
    if missing:
        raise ValueError("这份 Excel 里没有这些对象：" + "、".join(missing))
    keep = [b for b in project.bos if b.code in want]
    return _slice_project(project, keep)


def dangling_object_refs(project: Project, dropped_codes) -> list[dict]:
    """切片**前**扫一遍：哪些引用指向了「本批次内存在但未勾选」的对象。

    为什么必须在切片前扫：``_slice_project`` 会把 ``from_table`` 指向被切对象的
    数据集**静默过滤掉**，切完就什么都看不见了（那才是真正的静默丢）。

    返回的每一项是 ``{"kind","owner","label","target","targetName","field","before","text"}``。
    ``field`` / ``before`` 只对 object 字段有值：调用方在切片 + 归一之后比对
    ``field.object_type`` 与 ``before``——未变 = 导入后空下拉框；变了 = 被系统
    对象吸走，**必须说出来**（``objects.resolve`` 第 3 步是包含匹配，
    切片后 dropped 不在 pool，raw 可能被误吸到别的系统对象上）。

    覆盖五类引用：
      1. 字段 ``type_new == "object"`` 且 ``object_type`` ∈ dropped
      2. ``bo.parent_obj`` ∈ dropped
      3. 表单控件 ``value_source`` ∈ dropped
      4. 数据集 ``from_table`` ∈ dropped（对象编码与物理表名两种写法都认）
      5. 值来源 ``datasetKey`` 指向被切掉的数据集
    """
    dropped = {str(c).strip() for c in dropped_codes if str(c).strip()}
    if not dropped:
        return []
    by_code = {b.code: b for b in project.bos if b.code in dropped}
    by_table = {(b.tbl_name or "").lower(): b for b in project.bos
                if b.code in dropped and b.tbl_name}
    by_name = {(b.name or "").strip(): b for b in project.bos if b.code in dropped}

    def _hit(raw):
        raw = (raw or "").strip()
        if not raw:
            return None
        return by_code.get(raw) or by_table.get(raw.lower()) or by_name.get(raw)

    out: list[dict] = []

    def _add(kind, owner, label, target, text, field=None, before=""):
        out.append({
            "kind": kind, "owner": owner, "label": label,
            "target": (target.code if target is not None else ""),
            "targetName": (target.name if target is not None else ""),
            "field": field, "before": before, "text": text,
        })

    for bo in project.bos:
        if bo.code in dropped:
            continue                    # 被切掉的对象自己的引用不算
        for f in bo.fields:
            if f.type_new != "object":
                continue
            target = _hit(f.object_type)
            if target is None:
                continue
            _add("field", bo.name, f.name, target, "",
                 field=f, before=(f.object_type or "").strip())
        parent = _hit(getattr(bo, "parent_obj", ""))
        if parent is not None:
            _add("parent", bo.name, "父对象", parent,
                 f"对象「{bo.name}」的父对象指向未勾选的对象「{parent.name}」"
                 f"（{parent.code}），已不随包生成：把它一起勾上，或改父对象")

    dropped_ds: dict[str, object] = {}
    for ds in project.datasets:
        target = _hit(ds.from_table)
        if target is None:
            continue
        dropped_ds[ds.key] = ds
        _add("dataset", ds.name, "主表", target,
             f"数据集「{ds.name}」的主表指向未勾选的对象「{target.name}」"
             f"（{target.code}），已不随包生成：把它一起勾上，或改主表")

    for form in project.forms:
        if form.bo_code in dropped:
            continue
        for ff in form.fields:
            vs = (ff.value_source or "").strip()
            if not vs:
                continue
            label = ff.label or ff.name
            target = _hit(vs)
            if target is not None:
                _add("valueSource", form.name, label, target,
                     f"表单「{form.name}」的控件「{label}」取值来源指向未勾选的对象"
                     f"「{target.name}」（{target.code}），导入后是空下拉框："
                     f"把它一起勾上，或改取值来源")
            elif vs in dropped_ds:
                ds = dropped_ds[vs]
                _add("valueSourceKey", form.name, label, None,
                     f"表单「{form.name}」的控件「{label}」挂的值来源「{ds.name}」"
                     f"因主表对象未勾选已不随包生成，导入后是空下拉框："
                     f"把它一起勾上，或改值来源")
    return out


# 反解旧包后只改了「对象编码」，表单 / 列表的 key 还带着旧编码，是这次
# 「列表报错」的根因（2026-11-15 对着 8112 真实只读库核对）：
#   新对象 project_test_1115 的包里仍是 create_project_create / project_create_list，
#   导入时系统按 key 更新，把原对象「项目立项信息列表」的 dataset_key_/bo_code_
#   改成了新对象；库里没有 project_test_1115_list，列表页按新对象取模板就抛
#   「未找到相关数据模板信息」。
# 判据做成纯函数，避免误伤：只有 key 符合平台标准派生模式、且其中取出的编码
#   既不等于当前对象编码、也不在本包任何对象编码里，才判定为骨架残留。
# 同一个对象做修订（编码不变）、自定义短 key（cs / fxcs）、多对象包里
#   指向别的在包对象的 key，一律保持原样（BO25 的「原地更新」语义不动）。
_STALE_KEY_PATTERNS = (
    re.compile(r"^(?:create|detail|import)_(.+)$"),
    re.compile(r"^fetch_basic_(.+)_information$"),
    re.compile(r"^(.+)_(?:list|details)$"),
)


def stale_code_in_key(key: str) -> str:
    """标准派生 key 里带的旧对象编码；不是标准模式返回空串。"""
    for pat in _STALE_KEY_PATTERNS:
        m = pat.match(key or "")
        if m:
            return m.group(1)
    return ""


def normalize_derived_keys(project: Project) -> list[str]:
    """对象编码改了之后，把残留旧编码的表单 / 列表 key 重算到当前对象。

    同时把所有以表单 key 为外键的引用（控件、隐藏规则、脚本、对象 options、
    流程节点）一起改掉，并清掉「按更新导入」用的 exist_key / exist_id：
    派生新对象时若还带着旧 id / 旧模板 key，导入会去覆盖线上旧模板。
    返回的是给用户看的提示，出包时进 notices。
    """
    codes = {bo.code for bo in project.bos}
    notices: list[str] = []
    form_map: dict[str, str] = {}
    affected: set[str] = set()

    for bo in project.bos:
        for f in project.forms:
            if f.bo_code != bo.code:
                continue
            old = stale_code_in_key(f.key)
            if not old or old == bo.code or old in codes:
                continue
            new_key = f.key.replace(old, bo.code, 1)
            tpl = blueprint._NAME_TEMPLATE.get(f.kind)
            form_map[f.key] = new_key
            f.key = new_key
            f.name = tpl.format(obj=bo.name) if tpl else f.name.replace(old, bo.code)
            f.exist_key = ""
            affected.add(bo.code)
            notices.append(f"表单 key 还带着旧对象编码 {old}，已改为 {new_key}"
                           "（新对象不该复用旧模板 key，否则导入会覆盖线上同名模板）")
        for lst in project.lists:
            if lst.bo_code != bo.code:
                continue
            old = stale_code_in_key(lst.key)
            if not old or old == bo.code or old in codes:
                continue
            new_key = lst.key.replace(old, bo.code, 1)
            lst.key = new_key
            lst.name = f"{bo.name}列表"
            lst.exist_key = ""
            affected.add(bo.code)
            notices.append(f"列表 key 还带着旧对象编码 {old}，已改为 {new_key}"
                           "（新对象不该复用旧模板 key，否则导入会覆盖线上同名模板）")

    if not form_map and not affected:
        return notices

    def fix(value: str) -> str:
        return form_map.get(value, value)

    for f in project.forms:
        for ff in f.fields:
            ff.form_key = fix(ff.form_key)
        for rule in f.hide_rules:
            rule.form_key = fix(rule.form_key)
    project.form_scripts = {fix(k): v for k, v in project.form_scripts.items()}
    for bo in project.bos:
        if bo.code in affected:
            bo.exist_id = ""
        # bo.options 里可能是一整段 JSON（如 struType=list 的 formKey），
        # 不能只做精确相等替换，得按子串换。
        for k, v in list(bo.options.items()):
            if not isinstance(v, str):
                continue
            nv = v
            for old_key, new_key in form_map.items():
                nv = nv.replace(old_key, new_key)
            if nv != v:
                bo.options[k] = nv
    for wf in project.workflows:
        for node in wf.nodes:
            node.form_key = fix(node.form_key)
    return notices


def _same_family(a: str, b: str) -> bool:
    """两个 dataTypeNew 是否落在同一个物理列族（互换不会触发 ALTER）。"""
    from . import projlink
    return projlink.family(a) == projlink.family(b)


def align_existing_object_fields(project: Project, adopt: bool = False) -> list[str]:
    """更新导入前，把「目标库已有字段」的类型/长度锁回去。

    平台不支持 `ALTER COLUMN`：只要包里有一个字段类型和库里不一致，整个对象导入
    就会失败（"不支持修改字段类型: xxx: clob->varchar"）。所以更新模式下：
      - 目标库能查到对象 → 同名字段一律沿用库里的类型/长度（只改类型，不改 code/
        fieldName/sn）；
      - 缓存里没有但库里有同编码对象 → 顺手把 exist_id 补上，按更新导入，
        避免「以为新建、实际撞已有对象」。
    """
    from . import objects as _objects

    notices: list[str] = []
    targets = [bo for bo in project.bos if bo.exist_id or adopt]
    infos = _objects.db_object_infos([bo.code for bo in targets])
    db_ready = bool(_objects._db_ready())
    for bo in targets:
        # adopt=True（GUI/CLI 出包）时，同编码对象也自动认成更新——系统导入
        # 本来就按 code 匹配，不认反而会拿着错的类型去撞「不支持修改字段类型」。
        # 测试默认 adopt=False，避免本机连库与否影响产物。
        if not db_ready:
            notices.append(
                f"业务对象 {bo.code}: 没连目标库，无法校验已有字段类型；"
                f"更新导入时类型不一致会被系统整包拒绝")
            continue
        info = infos.get(bo.code) or {}
        if not info:
            if bo.exist_id:
                notices.append(
                    f"业务对象 {bo.code}: 标了「已有对象ID」，但目标库里查不到它的字段；"
                    f"更新导入时字段类型必须与目标一致，否则系统会拒绝整包")
            continue
        if not bo.exist_id:
            bo.exist_id = info.get("id", "") or ""
            notices.append(
                f"业务对象 {bo.code}: 目标库已有同编码对象，已按更新导入"
                f"（id {bo.exist_id}）；字段类型按目标库保持")
        changed: list[str] = []
        resized: list[str] = []
        kept: list[str] = []
        for f in bo.fields:
            spec = (info.get("fields") or {}).get(f.code)
            if not spec:
                continue
            tgt_type = spec.get("type_new") or ""
            if tgt_type and f.type_new != tgt_type:
                # 按**物理族**比，不按 dataTypeNew 逐字比：平台只在物理列类型变化时
                # 才报「不支持修改字段类型」。同族互换（varchar/dic/object、
                # clob/table）系统允许，不该被库里的旧值锁住。
                # 尤其 table ↔ clob：表格子表本来就按 clob 落库，物理族相同；
                # 若照库里的 clob 锁回去，重出的包又把「表格」变回「大文本」
                # （2026-11-17 用户反馈的复发路径）。
                if _same_family(f.type_new, tgt_type):
                    kept.append(f"{f.code} {f.type_new}→库 {tgt_type}")
                else:
                    changed.append(f"{f.code} {f.type_new}→{tgt_type}")
                    f.type_new = tgt_type
            if spec.get("length") and f.length != spec["length"]:
                resized.append(f"{f.code} {f.length}→{spec['length']}")
                f.length = spec["length"]
        if changed:
            notices.append(
                f"业务对象 {bo.code}: 目标已有这些字段，类型按目标库保持"
                f"（系统不支持改类型）：{'、'.join(changed[:6])}")
        if any(" table→" in k for k in kept):
            # 表格字段最容易被这里坑：库里上次导成了 clob，若不提示，
            # 用户会以为「我明明在需求里写了表格」
            notices.append(
                f"业务对象 {bo.code}: 目标库这些字段是 clob、包里是「表格」"
                f"（同属 clob 族，不冲突），已按表格出包："
                f"{'、'.join(k for k in kept if ' table→' in k)[:200]}")
        if resized:
            notices.append(
                f"业务对象 {bo.code}: 目标已有这些字段，长度按目标库保持："
                f"{'、'.join(resized[:6])}")
    return notices


def avoid_unupdatable_forms(project: Project) -> list[str]:
    """目标里同名表单没有「主历史版本」→ 平台无法更新，给它换个新 key。

    8112 实测：`project_create_details` 这条 form_def 是老版本留下的，
    iform_form_def_his 里一条主历史都没有，导入时直接报
    「目标表单没有主历史版本」。改 key 新建是唯一不改库的解法；对象/流程/脚本里
    对旧 key 的引用一起改掉。
    """
    from . import objects as _objects

    notices: list[str] = []
    renames: dict[str, str] = {}
    keys = {f.key for f in project.forms}
    states = _objects.form_main_versions([f.key for f in project.forms])
    for form in project.forms:
        state = states.get(form.key)
        if state is None:
            continue
        if state == -1:
            # 目标里没有这个 key：当新建，别带缓存的旧 id
            form.exist_key = ""
            continue
        if state > 0:
            continue
        base = f"{form.key}_v2"
        n = 2
        while base in keys:
            n += 1
            base = f"{form.key}_v{n}"
        keys.add(base)
        renames[form.key] = base
        form.key = base
        form.exist_key = ""
        notices.append(
            f"表单 {form.key}: 目标里同名表单没有主历史版本（系统拒绝更新），"
            f"本包改用新 key {base}；导入后请在对象/列表里重新选这张表单")
    if not renames:
        return notices

    for form in project.forms:
        for ff in form.fields:
            ff.form_key = renames.get(ff.form_key, ff.form_key)
        for rule in form.hide_rules:
            rule.form_key = renames.get(rule.form_key, rule.form_key)
    project.form_scripts = {renames.get(k, k): v
                            for k, v in project.form_scripts.items()}
    for bo in project.bos:
        for k, v in list(bo.options.items()):
            if not isinstance(v, str):
                continue
            nv = v
            for old, new in renames.items():
                nv = nv.replace(old, new)
            if nv != v:
                bo.options[k] = nv
    for wf in project.workflows:
        for node in wf.nodes:
            node.form_key = renames.get(node.form_key, node.form_key)
    return notices


def _guard_template_key_clash(project: Project, plan) -> None:
    """包里会出现两条同 key 的 ``data_template/*.xml`` → 直接报错。

    为什么非拦不可：列表、数据集、值来源三者都落成 ``data_template/{key}.xml``
    （只是 type 不同），导入端按 key 建模板，撞了就是**后写的那条静默盖掉前一条**
    —— 包里两条、导入后一条，界面不报错，表现成「少了几个下拉」。

    为什么在 build 里还要查一遍（``validate`` 已经查过）：validate 跑在补值来源
    之前，而 ``ensure_self_value_sources`` 是 build 里才把 ``<对象>_value`` 加进来
    的；用户列表 key 习惯写成 ``<对象>_value``，正好与自动生成的那份撞车。

    只查**本次真会写进包**的模块：没勾列表时，不该被列表的 key 挡住。
    """
    taken: dict[str, tuple[str, str]] = {}
    entries: list[tuple[str, str, str]] = []      # (key, 表名, 叫什么)
    if plan.has("list"):
        entries += [(x.key, "5_列表", f"列表「{x.name or x.key}」") for x in project.lists]
    for ds in project.datasets:
        # 不生成的那份不占 key：否则用户关掉一份值来源后，列表/其它数据集的
        # 同名 key 会被一个根本不进包的东西挡住，报「key 重复」而无法出包。
        if not getattr(ds, "enabled", True):
            continue
        code = mod_def.module_of_dataset(ds.ds_type)
        if not plan.has(code):
            continue
        sheet = "6.1_值来源" if code == "value" else "6_数据集"
        kind = "选择器" if code == "value" else "数据集"
        entries.append((ds.key, sheet, f"{kind}「{ds.name or ds.key}」"))
    for key, sheet, label in entries:
        if not str(key or "").strip():
            continue
        prev = taken.get(key)
        if prev is not None:
            raise ValueError(
                f"key「{key}」在 {prev[0]} 和 {sheet} 里都用了（{prev[1]} / {label}）："
                f"两者都会写成 data_template/{key}.xml，导入时后一条会静默覆盖前一条，"
                f"请改掉其中一个（例如列表 key 改叫 {key}_list）")
        taken[key] = (sheet, label)


def build(project: Project, snippets: dict, out_dir: Path | None = None,
          codes: list[str] | None = None, db_align: bool = False,
          demote_unavailable_links: bool = True) -> BuildResult:
    """codes：要出包的模块（bo/form/list/dataset/value/filter/workflow）；None = 全部。

    db_align：GUI/CLI 出包时按目标库已有对象对齐字段类型（更新导入不能改类型）。
    回归测试用 PP6_OFFLINE=1 强制关掉，保证产物与连库与否无关。

    demote_unavailable_links：没勾「选择器」模块时，要不要把编辑态里的 linkdata
    控件降级成 selectObject（避免指向包里不存在的值来源）。默认要降级——
    出包页的勾选树就是「这一次包里到底有什么」，缺了就得说清楚。
    **按模块逐个上传的老路要传 False**（见 webui.import_module）：那条路上用户
    是分几次导的，值来源在另一个包里，提前降级会把联动整条链砍掉。
    """
    if os.environ.get("PP6_OFFLINE", "").strip() in ("1", "true", "yes"):
        db_align = False
    res = BuildResult()
    snip = Snippets(snippets)
    out = Path(out_dir or project.out_dir or "out")
    prefix = project.file_prefix or "001"
    # 包名统一成「业务名-内容-日期」，一眼能看出是给哪个业务用的；
    # 日期取本地今天，方便区分同一业务反复导入的版本
    res.biz_label = biz_label(project)
    stamp = datetime.now().strftime("%Y%m%d")
    tenant = project.tenant_id or "-999"
    plan = mod_def.Plan(list(codes or [m.code for m in mod_def.MODULES]))
    res.codes = [m.code for m in plan.modules]
    # 流程：按 9_流程 / 10_流程节点 / 11_流程流转 生成 workflowDefinition（裸 XML）。
    # 「选了流程但表是空的」要说清为什么没产物——以前那句「流程定义请在流程设计里
    # 导出 XML 后原样上传」已经过时了（现在能真生成）。
    if plan.has("workflow") and not project.workflows:
        res.notices.append("选了「流程」但 9_流程 是空的，跳过流程生成")
    # 没勾「选择器」时先说清楚。位置在最前面：后面的 ensure_project_links 仍会
    # 在模型里建值来源（表单接线要用），只是不再对外报「已自动创建」——
    # 由 announce_value_sources=False 关掉（见 blueprint._ensure_value_sources）。
    # 这里必须是一条「不含」的明确结论，否则用户会去包里翻那几份他以为存在的东西。
    if not plan.has("value") and demote_unavailable_links:
        res.notices.append(
            "没勾选「选择器」模块：本次包里不含任何值来源"
            "（data_template 下只有列表 / 数据集 / 筛选器），"
            "编辑态里挂值来源的控件会降级为对象选择器")

    # 手册：物理表名 = PP_ + 编码，由系统生成，无需手填
    for bo in project.bos:
        if not bo.tbl_name:
            bo.tbl_name = table_name_for(bo.code)
            res.notices.append(f"业务对象 {bo.code}: 物理表名按规范取 {bo.tbl_name}")

    # 反解旧包改编码后，先把残留旧编码的表单 / 列表 key 归位，
    # 再展开「标准全套」——否则 standard bundle 会按新编码建一套，
    # 而反解来的旧 key 又留着，一个对象出两套互相覆盖的模板。
    res.notices.extend(normalize_derived_keys(project))

    # 先按规范展开「标准全套」表单。
    # 值来源那两句「已自动创建…」只在真会进包时才报（见下面的 plan 注释）。
    res.notices.extend(blueprint.expand(
        project, announce_value_sources=plan.has("value")))

    # 业务对象 options.formKey 必须指向它的「条件专用表单」，
    # 自动化/条件选择时才能动态取到已配好显示类型的字段
    cond_form = {f.bo_code: f.key for f in project.forms if f.kind == "condition"}
    first_form: dict[str, str] = {}
    for f in project.forms:
        first_form.setdefault(f.bo_code, f.key)
    for bo in project.bos:
        # 反解已有包时保留原值，只补空缺，避免改动线上行为
        if not bo.options.get("formKey"):
            bo.options["formKey"] = cond_form.get(bo.code) or first_form.get(bo.code, "")
        if bo.parent_obj:
            parent_bo = project.bo(bo.parent_obj)
            if parent_bo:
                bo.options["parentName"] = parent_bo.name
            else:
                # 父对象是系统已有对象（不在本包内）时，用对象清单里的中文名，
                # 否则 XML 的 dstObjName 会写编码（project），和线上真实包的「项目」不一致
                try:
                    from . import objects as _objects
                    _lbl = _objects.label(bo.parent_obj)
                    if _lbl:
                        bo.options["parentName"] = _lbl
                except Exception:
                    pass

    # 只生成选中的模块：单独导表单时不必把上百个对象 XML 也跑一遍。
    # 表单靠对象拿物理列名、列表靠对象转字段编码，所以有这两种就顺带生成对象；
    # 对象本身不出包时，不补系统字段（那是给对象 XML 用的）。
    need_bo_rows = plan.has("bo") or plan.has("form") or plan.has("list")

    # 流程驱动但没配流程 → 补一条最小三步。必须放在 need_bo_rows 之外：
    # 只勾「流程」出包时不出对象 XML，但默认流程照样要生成。
    for line in ensure_default_workflow(project):
        res.notices.append(f"自动生成默认流程：{line}（审批人留空，导入后到 管理 › 流程设计 里指定）")

    if need_bo_rows:
        if not project.module_id:
            res.notices.append("未配置默认模块ID，导入前建议在 0_项目设置 里补上，否则对象可能挂不到模块下")
        # 本包里有流程的对象要补 processState（流程状态字典），流程的 BusinessState
        # 靠它换短码；必须在 gen_bo.render() 之前进 bo.fields，否则字典不进 bo XML。
        wf_bos = {w.bo_code for w in project.workflows}
        for bo in project.bos:
            bo.module_id = bo.module_id or project.module_id
            bo.type_id = bo.type_id or project.type_id
            if not bo.type_id:
                res.notices.append(f"业务对象 {bo.code}: 未指定分类ID")
            # processNode 的字典项 = 本对象流程图里的节点名（开始/审核/通过…）
            node_names = [n.name for w in project.workflows
                          if w.bo_code == bo.code for n in w.nodes]
            proc = ensure_process_fields(bo, node_names)
            if proc:
                res.notices.append(f"业务对象 {bo.code}: 流程驱动，已补齐冗余字段 {', '.join(proc)}")
            if bo.code in wf_bos:
                extra = ensure_workflow_fields(bo)
                if extra:
                    res.notices.append(
                        f"业务对象 {bo.code}: 有流程，已补流程状态字段 {', '.join(extra)}"
                        f"（选项 待发起/进行中/已完成/已失败，与流程里的 BusinessState 同源）")
            added = ensure_system_fields(bo, project)
            if added:
                res.notices.append(f"业务对象 {bo.code}: 已自动补齐系统字段 {', '.join(added)}")

        # 关联项目：补「项目选择」链接字段 + 表单控件 + 接 project_value。
        # 位置很关键：进程字段/系统字段都已补完 → 链接字段 sn 必然最大（PRD A2）；
        # 在 objects.resolve_object_fields 之前 → object_type 参与归一；
        # 在详情表单与 gen_bo 之前 → 字段与控件都会被生成。
        for line in ensure_project_links(project,
                                         announce_value_sources=plan.has("value")):
            res.notices.append(line)

        # 手动引入的字段：补表单控件（**必须在 ensure_project_links 之后**，理由同
        # 架构 D3——四个入口共用、控件要跟着已展开的表单走；也必须在
        # ensure_system_fields 之后，那时 sn 才排定）。幂等，没有引入字段时零动作。
        for line in ensure_added_controls(project):
            res.notices.append(line)

        # 更新导入：目标库已有字段的类型/长度锁回去（平台不支持 ALTER COLUMN）
        res.notices.extend(align_existing_object_fields(project, adopt=db_align))

    # ---- 选择器 / 值来源（用户 2026-11-19、11-20 口径）
    #
    # 位置必须在 ensure_project_links 之后：那时系统字段、流程字段、链接字段
    # 都已定稿，自身值来源「返回主键 + N 个自建字段」里的 N 才是最终数
    # （返回列本身在渲染时才展开，这里只是把开关打开，见
    # blueprint.ensure_self_value_sources 的说明）。
    # 也必须在 _ensure_value_sources 之后：那个函数会给「指向别的对象」的值来源
    # 按同名推导加过滤，先建自身那份的话它会被当成 <目标对象>_value 复用上过滤。
    if plan.has("value"):
        res.notices.extend(blueprint.ensure_self_value_sources(project))
    elif demote_unavailable_links:
        # 没勾「值来源」→ 包里不会写任何 data_template 值来源，
        # 编辑态里挂值来源的 linkdata 必须先降级，否则控件指向空气
        # （上面 plan 那一步已经先说明过了）。
        res.notices.extend(blueprint.demote_links_without_value_package(project))

    # 护栏：包里真的会出现两条同名 data_template/*.xml 就拦住（P2-3）。
    # 位置必须在 ensure_self_value_sources 之后 —— validate 跑在 build_zip 的
    # 「读表 → 对齐 → validate → build」第三步，那时自动生成的自身值来源还没进
    # 模型，只在 validate 里查会漏掉「列表 key 撞 <对象>_value」这条最可能撞的。
    _guard_template_key_clash(project, plan)

    # 库里已有同名对象 → 用它的 id，导入才是「更新」；否则新 id = 「新增」。
    # 判断依据就是目标库 iform_bo_def.id，填错就会多出一份同名字段的对象。
    #
    # 先把 object 字段的「关联对象/字典」对成真实对象编码，再对表。
    # 这一步不能并到 bind() 里：bind() 开头 `if not catalog(): return`，
    # 没连库/没快照时直接退出，而「留空字段按字段名推断」用的是本包对象，
    # 那种环境下同样要生效。出错也不影响出包，只是字段可能是个空下拉。
    try:
        from . import objects as _objects
        # 读表时已经提示过的（reader 塞进 proj.auto_notes，CLI 会在「自动补齐」段打印），
        # 这里不再重复一遍同样的文案
        told = set(getattr(project, "auto_notes", None) or [])
        for msg in _objects.resolve_object_fields(project):
            if msg in told:
                continue
            res.notices.append(msg)
    except Exception:
        pass

    # 出包前再对表：名字对上了就沿用库里已有的 id / 模板 key
    try:
        from . import objects as _objects
        for msg in _objects.bind(project):
            res.notices.append(msg)
    except Exception:
        pass          # 没接库/查不到就按新建走，不影响出包

    bo_ids: dict[str, str] = {}
    for bo in project.bos:
        if bo.exist_id:
            bo_ids[bo.code] = bo.exist_id
            res.notices.append(
                f"业务对象 {bo.code}: 库里已存在同名对象，沿用原 id {bo.exist_id}（按更新处理）")
        else:
            bo_ids[bo.code] = new_id()

    # 每个对象取第一个表单作为「新建」入口与待办入口
    form_of_bo: dict[str, str] = {}
    for form in project.forms:
        form_of_bo.setdefault(form.bo_code, form.key)

    # 列表工具栏的「新建」按钮：打开新建类表单（详情表单只读，挂上去点开填不了），
    # 文案直接用那张表单的名字。不能沿用骨架里的「新建项目」——样例是项目列表，
    # 照抄会让所有列表的按钮都叫「新建项目」。
    list_create_form: dict[str, Form] = {}
    list_import_form: dict[str, Form] = {}
    for form in project.forms:
        if form.kind == FORM_CREATE:
            list_create_form.setdefault(form.bo_code, form)
        elif form.kind == FORM_IMPORT:
            list_import_form.setdefault(form.bo_code, form)
    # 只影响列表按钮的去向；form_of_bo 仍是「第一个表单」，别动待办入口的行为
    list_form_of_bo: dict[str, str] = dict(form_of_bo)
    for code, form in list_create_form.items():
        list_form_of_bo[code] = form.key

    def _new_button_label(bo: Bo) -> str:
        f = list_create_form.get(bo.code)
        name = (f.name or "").strip() if f else ""
        if not name:
            return f"新建{bo.name}"
        return name if name.startswith("新建") else f"新建{name}"

    # ---- 详情表单：每个有表单的对象都补一张「所有字段只读」的详情表单。
    # 用户 2026-11-15 明确要求：普通模式 / 流程模式都生成「新建 + 详情」，
    # 不同场景用不同表单。之前只在列表开了「级联详情字段」时补，AI 生成的对象
    # 只有新建表单，详情场景没表单可用。
    # 已有详情表单（标准全套展开的、或用户手填的）不重复生成。
    detail_of_bo: dict[str, str] = {}
    for f in project.forms:
        if f.kind == FORM_DETAIL:
            detail_of_bo.setdefault(f.bo_code, f.key)
    for bo in project.bos:
        if bo.code in detail_of_bo:
            continue
        if not any(f.bo_code == bo.code for f in project.forms):
            continue
        dkey = f"{bo.code}_details"
        if any(x.key == dkey for x in project.forms):
            detail_of_bo[bo.code] = dkey
            continue
        dform = Form(
            key=dkey,
            name=f"{bo.name}详情",
            bo_code=bo.code,
            kind=FORM_DETAIL,
            form_type="form",
            # 详情表单跟随该对象第一张表单的布局样式（新建是拖拽，详情也拖拽）
            layout_style=(next((x.layout_style for x in project.forms
                                if x.bo_code == bo.code), "flat")),
        )
        for x in sorted(bo.fields, key=lambda x: x.sn):
            if x.is_system or x.code in PROCESS_FIELD_CODES:
                continue
            dform.fields.append(FormField(
                form_key=dkey,
                name=x.code,
                label=x.name,
                # 必须显式传 FORM_DETAIL：关联对象在详情表单是 selectObject
                # （系统原本的字段类型，不带值来源），不传就是普通下拉 select，
                # 与线上详情表单的形态不一致（样本 project_summary）。
                field_type=blueprint.control_for(x, FORM_DETAIL),
                # 同一处真相：dic 的取值来源要分全局/自定义两支
                value_source=x.value_source(),
                placeholder="",
                # 详情表单：全部只读
                readonly=True,
                group="详情",
            ))
        project.forms.append(dform)
        detail_of_bo[bo.code] = dkey

    # 目标里同名表单没有主历史版本 → 平台无法更新，给本包表单换新 key。
    # 必须在对象 XML / 表单 / 列表渲染之前：bo.options.formKey、待办入口、
    # 列表详情指向的 key 都要跟着改。
    renamed = avoid_unupdatable_forms(project)
    if renamed:
        res.notices.extend(renamed)
        form_of_bo = {}
        for form in project.forms:
            form_of_bo.setdefault(form.bo_code, form.key)
        list_form_of_bo = dict(form_of_bo)
        for code, form in list_create_form.items():
            list_form_of_bo[code] = form.key
        detail_of_bo = {}
        for form in project.forms:
            if form.kind == FORM_DETAIL:
                detail_of_bo.setdefault(form.bo_code, form.key)

    # ---- 业务对象
    for bo in project.bos if plan.has("bo") else []:
        xml = gen_bo.render(bo, bo_ids[bo.code], log_enable=bo.with_log,
                            todo_form_key=form_of_bo.get(bo.code, ""))
        zp, entry = _write_zip(out / "bo", "bo", f"{prefix}-{bo.code}.xml", xml)
        res.artifacts.append(Artifact("业务对象", bo.code, zp, entry,
                                      len(xml.encode("utf-8")), "bo", xml))

    # ---- 表单
    # 一份 LinkPlan 贯穿整个出包：目标对象字段清单只解析一次，且**值来源与
    # 表单控件用的过滤列/返回列/rule_id 出自同一份计划**——两边各算一遍
    # 时，rule_id 或过滤列一旦分叉，导入后筛选条件静默失效。
    # 表单先渲染，所以计划必须在表单循环之前建好。
    link_plan = links.LinkPlan(project)
    for form in project.forms if plan.has("form") else []:
        form.type_id = form.type_id or project.type_id
        bo = project.bo(form.bo_code)
        if bo is None:
            res.notices.append(f"表单 {form.key}: 对象 {form.bo_code} 不存在，已跳过")
            continue
        xml, notices = gen_form.render(
            form, bo, bo_ids.get(form.bo_code, ""), snip, tenant,
            # 宽度/样式统一由 model.form_style(kind) 按手册决定
            # （新建 45%、详情紧凑 45%、展开详情/流程详情 90%），这里不再覆盖。
            # form.width 只作为用户显式指定时的逃生口。
            extend_patch=({"width": form.width} if form.width_explicit else {}),
            script=project.form_scripts.get(form.key, ""),
            link=link_plan,
        )
        res.notices.extend(notices)
        zp, entry = _write_zip(out / "form", "form", f"{prefix}-{form.key}.xml", xml)
        res.artifacts.append(Artifact("表单", form.key, zp, entry,
                                      len(xml.encode("utf-8")), "form", xml))

    # ---- 列表
    all_form_keys = {f.key for f in project.forms}
    for lst in project.lists if plan.has("list") else []:
        bo = project.bo(lst.bo_code)
        if bo is None:
            res.notices.append(f"列表 {lst.key}: 对象 {lst.bo_code} 不存在，已跳过")
            continue
        imp = list_import_form.get(bo.code)
        # 列表列要跟「新建表单」里同一个字段的控件一个形态（linkdata / selectObject），
        # 关联字段还得知道目标对象的 id/名称列才能写 link_config。
        ctl_form = list_create_form.get(bo.code)
        targets = {}
        for bf in bo.fields:
            if bf.type_new == "object" and bf.object_type:
                got = link_plan.target(bf.object_type)
                if got is not None:
                    targets[bf.object_type] = got
        list_warns: list[str] = []
        xml, notices = gen_tpl.render_list(
            lst, bo, list_form_of_bo.get(bo.code, ""), snippets, tenant,
            detail_form_key=detail_of_bo.get(bo.code, ""),
            new_button_label=_new_button_label(bo),
            form_keys=all_form_keys,
            import_form_key=imp.key if imp else "",
            control_form=ctl_form, targets=targets,
            value_keys={ds.key for ds in project.datasets
                        if getattr(ds, "enabled", True)},
            warn_sink=list_warns)
        res.notices.extend(notices)
        res.warnings.extend(list_warns)
        zp, entry = _write_zip(out / "data_template", "data_template", f"{prefix}-{lst.key}.xml", xml)
        res.artifacts.append(Artifact("列表", lst.key, zp, entry,
                                      len(xml.encode("utf-8")), "list", xml))

    # ---- 数据集 / 值来源 / 筛选器
    for ds in project.datasets:
        # 用户关掉的值来源（「值来源」页签 / 6.1_值来源 的「是否生成」=否）：
        # 不出 XML。引用它的控件已在 _ensure_value_sources 里降级成对象选择器。
        if not getattr(ds, "enabled", True):
            res.notices.append(
                f"值来源 {ds.key} 已按你的选择跳过（不出选择器 XML）")
            continue
        code = mod_def.module_of_dataset(ds.ds_type)
        if not plan.has(code):
            continue
        bo = project.bo(ds.from_table) or next(
            (b for b in project.bos if b.tbl_name == ds.from_table), None
        )
        xml, notices = gen_tpl.render_dataset(ds, bo, snippets, tenant, link=link_plan)
        res.notices.extend(notices)
        zp, entry = _write_zip(out / "data_template", "data_template", f"{prefix}-{ds.key}.xml", xml)
        res.artifacts.append(Artifact(mod_def.of(code).label, ds.key, zp, entry,
                                      len(xml.encode("utf-8")), code, xml))

    # ---- 流程（裸 XML，不进 zip：系统的流程导入是另一个入口）
    #
    # 放在这里而不是业务对象循环里：流程要按对象名/表单 key 推导 FormKey 与
    # 节点字段权限，这时 blueprint 已展开、form_of_bo / detail_of_bo 都已就绪。
    if plan.has("workflow"):
        wf_folder = out / mod_def.of("workflow").folder
        for wf in project.workflows:
            bo = project.bo(wf.bo_code)
            if bo is None:
                res.notices.append(f"流程 {wf.name}: 对象 {wf.bo_code} 不存在，已跳过")
                continue
            xml, notices = gen_workflow.render(
                wf, bo, project, snip, gen_workflow.wf_id(wf, bo))
            res.notices.extend(notices)
            if not xml:
                res.notices.append(f"流程 {wf.name}: 没有可生成的节点，已跳过")
                continue
            path = _write_plain(wf_folder, f"{safe_filename(wf.name)}.xml", xml)
            # 裸 XML 没有「包内条目」的概念：zip_path 填文件本身、entry 留空，
            # 这样 Deliverable.bytes（path.stat）、by_kind()、报告里的
            # 「· 流程 xxx」全部照旧可用，不必给 Artifact 加新字段。
            res.artifacts.append(Artifact("流程", wf.name, path, "",
                                          len(xml.encode("utf-8")), "workflow", xml))
            res.notices.append(
                f"流程 {wf.name}: 已生成 {len(wf.nodes)} 个节点，"
                f"文件 {path.name}（导入位置 {mod_def.of('workflow').menu}）")

    _deliver(res, out / "按模块", prefix, res.codes, res.biz_label, stamp)

    # 整包：开发确认平台支持一个 zip 里放多个模块，给一个「一把导入」的文件
    packed_all = _pack_all(out / "整包", res, prefix,
                           package_name(res.biz_label, "导入包", stamp))
    if packed_all:
        res.deliverables.append(Deliverable(
            module="all", label="整包（全部模块）", filename=packed_all.name,
            path=packed_all, items=list(res.artifacts),
            menu="管理 › 业务对象 › 导入（一次全部导入）",
        ))
    return res
