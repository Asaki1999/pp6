"""列表 / 数据集 -> data_template/001-{key}.xml"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone

from .ids import new_id, short_id
from .model import (Bo, DataSet, LIST_READER_NOTICES, ListDef, camel_to_snake, slug)
from .xmlw import DECL_STANDALONE, el, json_attr, wrap

# 值来源的过滤/返回列推导只信 links 一处（rule_id 必须与表单 link_condition 同源）
from . import links as _links
from . import naming as _naming

_VIEW_LABEL = {"grid": "表格视图", "board": "看板视图", "gantt": "甘特视图", "chart": "图表视图"}

# 系统里的时间戳格式：2025-05-22T14:52:26+08:00（带时区偏移）
_CST = timezone(timedelta(hours=8))


def _now_iso() -> str:
    return datetime.now(_CST).strftime("%Y-%m-%dT%H:%M:%S+08:00")

_FIELD_TYPE = {"number": "number", "datetime": "date", "dic": "select"}

# 列表列里要打开「跟字段控件一致」的控件类型（见 _mk_col）。
# 只有下拉/选择器这类「取值要靠控件渲染器」的列才需要；文本、数字、
# 日期在列表里本来就是原样显示，开了反而多一次没必要的合并查询。
# select 是级联字典字段在表单里的形态（gen_form._effective_type：级联链上的
# dictionary 控件出成 select + datasource=dictionary），列表列与它同类型才能
# 打开这个开关、靠控件的字典渲染器取到名称；漏了它级联列在设计器里就是关的。
_SAME_CONTROL_TYPES = {"linkdata", "selectObject", "dropSelector",
                       "dropSelectOrg", "dictionary", "select"}

# 骨架里的按钮文案来自繁体界面的样例（關閉），生成包统一成简体——
# 不然同一张列表上「下一步」和「關閉」两种字形并存。
_LABEL_SIMPLE = {"關閉": "关闭"}

# 「流程实例」在列表里的物理列名（BO 侧 processInstanceId 字段的落库列）。
# 隐藏列的 name 与 flowDetail 级联的 processInstanceIdField 都固定用这一个值，
# 与用户 2026-12-24 给的样本逐字一致。
_PROCESS_INSTANCE_COLUMN = "process_instance_id_"


def _col_type(field) -> str:
    return _FIELD_TYPE.get(field.type_new, "text")


def _display_name(col_name: str) -> str:
    """下拉列在列表里的**显示字段名**（``displayName``）。

    线上「项目列表」（template_list 里 project_list_table 的 23 列）里，凡是
    关联数据 / 人员这类下拉列，都带一个 ``displayName``；文本、数字、日期列
    一律没有。它配合模板属性 ``display_field: true``（接口合并）用：合并接口
    按这个名字回填显示值，所以它必须是**列别名**而不是物理列名，也不能是中文。

    取值形态对照线上（classification_id_ → classification_name、
    manager_ids_ → manager_name、create_by_ → create_by_name）：
    去掉尾下划线与 ``_id``/``_ids``，接 ``_name``；与物理列名撞了就再加一层。
    """
    base = col_name[:-1] if col_name.endswith("_") else col_name
    for tail in ("_ids", "_id"):
        if base.endswith(tail):
            base = base[: -len(tail)]
            break
    if not base.isascii():
        # 字段编码是中文时（手填对象）物理列名也会是中文：先翻英文再落 slug，
        # 保证 displayName 是纯英文小写，导入后不会因为中文别名取不到数。
        base = camel_to_snake(_naming.to_english(base))
    base = slug(base) or "field"
    got = f"{base}_name"
    return got if got != col_name else f"{base}_display_name"


def _control_of(control_form, f):
    """本对象「新建表单」里这个字段的控件（列表列要跟它一个形态）。"""
    if control_form is None:
        return None
    for ff in getattr(control_form, "fields", ()):
        name = getattr(ff, "name", "")
        if name and (name == f.code or name == f.name):
            return ff
    return None


def _link_config(target) -> dict:
    """linkdata 列的 link_config：目标对象的 id/名称列（线上项目列表逐键一致）。"""
    return {
        "id": target.id_column,
        "text": target.name_column,
        "databaseNameById": target.id_column,
        "typeById": "varchar",
        "type": "first",
        "structure": "list",
        "color": "color_",
    }


def _cascade_options(f, ctl) -> dict:
    """级联字典字段在列表里的 field_options：与表单控件（select）同一套键。

    键集逐键对齐 ``gen_form._dict_cascade_shape`` 的产出口径：列类型必须与
    表单控件类型一致（都是 select），设计器里「跟字段控件一致」（same）这个
    开关才打得开，列表才会按字典渲染器取到选项名称而不是存储值。
    字典 key 仍走 ``f.value_source()``（全局字典 → dict_ref，自定义 → 对象编码_字段编码）。
    """
    parent = getattr(ctl, "cascade_parent", "") or ""
    return {
        "datasource": "dictionary",
        "dictionary": f.value_source(),
        "options_source": "bo_attr",
        "cascadeEnabled": bool(parent),
        "cascadeParentCode": parent,
        "init_linkage": True,
        "selection": True,
        "filterable": True,
        "placeholder": "请选择",
        "link_config": None,
        "options": [],
    }


def _cascade_control(ctl, control_form) -> bool:
    """这个 dic 字段的控件在表单里是「级联下拉」形态吗（→ 列表列也要出 select）。

    只有**级联链上**的字典控件才会被 gen_form 改成 select（子级有 cascade_parent，
    父级是别人的 cascade_parent）。非级联的字典控件仍是树形「数据字典」控件，
    列表列继续出 dictionary——两者不能混。

    判定直接复用 ``gen_form._is_cascade_control``：「级联链」的口径只有一处实现，
    两处各写一遍迟早不一致，而「列表列类型 ≠ 表单控件类型 → same 开关自动关掉」
    正是本节要修的病根。
    """
    if ctl is None:
        return False
    from . import gen_form as _gen_form

    return _gen_form._is_cascade_control(
        ctl, _gen_form._cascade_parent_names(control_form))


def _list_type(f, control_form, targets, value_keys=None) -> tuple[str, dict, str]:
    """这一列在列表里用什么控件 + field_options + 显示字段名。

    「打开跟字段控件一致」：关联字段在表单里是 linkdata（挂了值来源）就出
    linkdata 列，是 selectObject（系统原生对象下拉）就出 selectObject 列。
    以前列表一律按 text 出，导入后下拉字段在列表上显示的是主键 ID（或空白），
    跟表单里看到的名称对不上。
    """
    if f.type_new == "object":
        ctl = _control_of(control_form, f)
        vs = (getattr(ctl, "value_source", "") or "") if ctl else ""
        # 值来源必须**在本包里**才用 linkdata：用户把那份关掉了（enabled=False）、
        # 或它压根不在包里时，写成 linkdata 就是一个指向空 key 的下拉。
        if value_keys is not None and vs not in value_keys:
            vs = ""
        if ctl is not None and getattr(ctl, "field_type", "") == "linkdata" \
                and vs and vs != f.object_type:
            target = (targets or {}).get(f.object_type)
            if target is None:
                target = _links.offline_target(f.object_type, f.name)
            multi = bool((f.options or {}).get("multiple"))
            return ("linkdata",
                    {"linkdata": vs,
                     "link_config": _link_config(target),
                     "multiple": "Y" if multi else "N"},
                    _display_name(f.resolved_field_name()))
        return ("selectObject",
                {"boCode": f.object_type or "", "multiple": False},
                _display_name(f.resolved_field_name()))
    if f.type_new == "dic":
        # 字典/选项列：不带 dictionary 就只能显示存储值（如 1/2/3）。
        #
        # 但级联字段在表单里不是「数据字典」控件，而是 select + datasource=dictionary
        # （见 gen_form._dict_cascade_shape）。以前这里对 dic 一律出 dictionary，
        # 于是「列表列类型 = dictionary、表单控件类型 = select」——设计器里
        # 「跟字段控件一致」（same）这个开关一比对就发现不一致，自动关掉，
        # 列表上显示的是存储值而不是字典名称（2026 用户反馈）。
        # 控件拿不到时（列表没配控件表单 / 字段不在表单里）退回 dictionary，
        # 不抛错：列表能在没有表单的包里单独生成。
        ctl = _control_of(control_form, f)
        if _cascade_control(ctl, control_form):
            return "select", _cascade_options(f, ctl), ""
        return "dictionary", {"dictionary": f.value_source()}, ""
    if f.type_new == "user":
        return ("dropSelector",
                {"selector_type": "user", "store": "id", "multiple": False},
                _display_name(f.resolved_field_name()))
    return _FIELD_TYPE.get(f.type_new, "text"), {}, ""


def _form_cascade(detail_form_key: str, source_field: str) -> dict:
    """「点这一列 / 这张卡片 → 全屏打开详情表单」的级联配置。

    逐键对照原生会议列表（config-sync-20261113002727）里那条能点开的配置：
    除了 type/formKey/casadeFields，还必须有 **inheritanceFormSetting** 和
    **pkValue**。少了这两个，导入时服务端会把 casadeFields 清空（实测导入后的
    test_tongbu_list 就是 `casadeFields: []`），点击虽然能弹表单，但拿不到
    行主键，详情页等于空壳。这是 2026-11-16 用户反馈「点了跳不到详情」的根因之一。

    id 交给服务端生成，这里不写（写了反而可能被当成另一颗控件）。
    """
    return {
        "type": "form",
        "openType": "fullscreen",
        "formKey": detail_form_key,
        "dataType": "edit",
        "boKey": "id",
        "pkValueType": "bo",
        "zoom": True,
        "close": "topRight",
        "bind_template_key": None,
        "templateId": None,
        "url": None,
        "bind_bpmn_key": None,
        "bpmnType": None,
        "bpmnValue": None,
        "required": False,
        "params": [],
        "casadeFields": [
            {"key": "id", "value": source_field, "valueType": "bo"}
        ],
        "inheritanceFormSetting": True,
        "pkValue": "id_",
    }


def _flow_cascade() -> dict:
    """「点这一列 → 打开系统自带的流程详情弹窗」的级联配置（type=flowDetail）。

    键集**逐键照抄**用户 2026-12-24 给的样本
    ``data_template/001-domestic_product_application_list.xml``（唯一权威形态）：

      · ``formKey`` / ``templateId`` / ``url`` / ``bind_template_key`` 全为 null
        —— 流程详情用的是**系统弹窗**，本档**不引用**详情表单。
        注意口径边界：详情表单仍由 builder 的全局规则（2026-11-15：每个有表单的
        对象都补一张 `{bo}_details`）照常生成、包里照样有这一条 XML，只是流程
        详情档的级联**不去引用它**——不是「不生成那张表单」；
      · ``openType`` 是 ``dialog``（表单详情档是 fullscreen，别混）；
      · ``processInstanceIdField`` 固定指向列表末尾那列隐藏的「流程实例」；
      · ``id`` 用 7 位小写短 id（样本里就是 ``"0f9gx8d"`` 这种），不是雪花 id；
      · ``casadeFields`` 是空数组（流程详情弹窗自己按行取流程实例，不靠主键传参）。

    与 ``_form_cascade`` 是两条互斥的路：form 档的产物一个字节都不动。
    """
    return {
        "bind_template_key": None,
        "formKey": None,
        "requiredMsg": "",
        "dataType": "edit",
        "boKey": "id",
        "zoom": True,
        "bpmnType": None,
        "inheritanceFormSetting": True,
        "templateId": None,
        "type": "flowDetail",
        "params": [],
        "url": None,
        "required": False,
        "openType": "dialog",
        "bind_bpmn_key": None,
        "id": short_id(),
        "casadeFields": [],
        "close": "topRight",
        "processInstanceIdField": _PROCESS_INSTANCE_COLUMN,
        "bpmnValue": None,
    }


def _hidden_process_column(bo: Bo) -> dict:
    """列表末尾那列隐藏的「流程实例」（前端拿它取流程实例 id，界面上不显示）。

    键集逐键照抄样本（``fieldType`` / ``field_type`` 都是 ``hidden``）：
    **不加 displayName**、**same 保持 "N"**——这列不是下拉列，不走接口合并。
    ``objName`` / ``objLabel`` 用本对象的物理表名 / 对象名。
    """
    return {
        "field_options": {},
        "fieldOptions": {},
        "columnsBackGround": {
            "allBackgroundColor": "",
            "allFontColor": "",
            "fliter_conditon_config": [],
            "formFieldSource": "template",
        },
        "noRightStyle": "",
        "dataType": "varchar",
        "sortable": False,
        "label": "流程实例",
        "objName": bo.tbl_name,
        "align": "left",
        "same": "N",
        "origLabel": "流程实例",
        "rights": [{"type": "all"}],
        "customSlot": "",
        "name": _PROCESS_INSTANCE_COLUMN,
        "combinationType": "field",
        "colorCard": {
            "colorFrom": "current",
            "datasetKey": "",
            "defaultBackgroundColor": "#dddddd",
            "colorField": "",
        },
        "fieldColor": "default",
        "field_type": "hidden",
        "fieldType": "hidden",
        "objLabel": bo.name,
        "display_visible": True,
    }


def _process_instance_field(bo: Bo):
    """对象上的「流程实例」字段（BO 侧流程冗余字段，物理列 process_instance_id_）。

    两种认法：字段编码 ``processInstanceId``（builder.PLAIN_PROCESS_FIELDS /
    ensure_process_fields 补的那一个），或物理列名对得上——反解来的包两者都可能。
    """
    for f in bo.fields:
        if f.code == "processInstanceId" or f.resolved_field_name() == _PROCESS_INSTANCE_COLUMN:
            return f
    return None


def _apply_flow_detail(bo: Bo, listdef: ListDef, columns: list[dict], col_snip: dict,
                       control_form=None, targets=None, value_keys=None
                       ) -> tuple[list[dict], list[str], bool]:
    """流程详情档的列改造：给级联列注入 flowDetail + 末尾追加隐藏的「流程实例」。

    与表单详情档（``render_list`` 里那段 ``detail_form_key`` 分支）**完全互斥**：
    这里不依赖 ``detail_form_key``，也不引用任何详情表单。

    返回 ``(新的 columns, notices, 是否真正注入了列级 flowDetail)``。
    三种情况不产生级联（隐藏列也一并**不生成**，返回 ``False``）：
      · 没填「级联详情字段」——reader 已经记过 notice，这里再兜一层；
      · 填的字段在对象里不存在；
      · 级联列选成了「流程实例」本身（隐藏列点不开弹窗，不能出半吊子配置）。
    调用方只能在这个 bool 为 True 时才按「流程详情档已生效」清理视图级配置。
    """
    notices: list[str] = []
    if not listdef.detail_field:
        notices.append(
            f"列表 {listdef.key}: 选了流程详情但没填级联详情字段，已按不开级联处理")
        return columns, notices, False
    f = bo.field_by_code(listdef.detail_field)
    if f is None:
        notices.append(
            f"列表 {listdef.key}: 级联详情字段 {listdef.detail_field} 不存在，已忽略")
        return columns, notices, False

    col_name = f.resolved_field_name()
    if col_name == _PROCESS_INSTANCE_COLUMN:
        # 级联列选成了「流程实例」本身：这一列会被强制隐藏，点不开流程详情。
        # 不猜另一个字段来顶替，也不单独塞隐藏列——整档不生效，只把话说出来。
        notices.append(
            f"列表 {listdef.key}: 级联详情字段选的是「流程实例」本身，"
            f"这一列会被强制隐藏（点不开流程详情），请换一个字段做级联列；本次不生成级联")
        return columns, notices, False
    hit = next((c for c in columns if c.get("name") == col_name), None)
    if hit is None:
        # 与表单详情档同口径：级联必须有一列可点，选了但不在显示字段里就补到最前面。
        hit = _mk_col(f, bo, col_snip, control_form, targets, value_keys=value_keys)
        columns.insert(0, hit)
        notices.append(
            f"列表 {listdef.key}: 级联详情字段 {listdef.detail_field} "
            f"不在显示字段里，已自动加到第一列")
    hit["cascade_configuration"] = _flow_cascade()
    # 样本里那条能点的列同样带这两个键（只写 cascade_configuration 的话，
    # 部分前端版本不会把单元格渲染成可点击的链接）。
    hit["enabledCascade"] = True
    hit["triggerEvent"] = "font"
    notices.append(f"列表 {listdef.key}: 点击「{f.name}」列将打开系统流程详情弹窗")

    # 隐藏的「流程实例」列：**固定在最后一列**。用户自己把「流程实例」勾进显示
    # 字段时，那一列被这里整体替换掉（只保留一列、且强制 hidden），不会出两列。
    if _process_instance_field(bo) is None:
        notices.append(
            f"列表 {listdef.key}: 对象 {bo.code} 没有「流程实例」字段（processInstanceId），"
            f"隐藏列未生成；级联里的 processInstanceIdField 仍指向 process_instance_id_，"
            f"配置可能悬空——请确认目标表里存在 process_instance_id_ 列，否则点击无反应")
        return columns, notices, True
    hidden = _hidden_process_column(bo)
    rest = [c for c in columns if c.get("name") != hidden["name"]]
    return rest + [hidden], notices, True


def _mk_col(f, bo: Bo, snip_col: dict, control_form=None, targets=None,
            used_display: set | None = None, value_keys=None) -> dict:
    """一个字段 → 一列 displayColumns（下拉类带 field_options + displayName）。"""
    col = copy.deepcopy(snip_col)
    col["origLabel"] = f.name
    col["label"] = f.name
    col["name"] = f.resolved_field_name()
    col["dataType"] = f.resolved()["datatype"]
    col["objName"] = bo.tbl_name
    col["objLabel"] = bo.name
    field_type, options, display = _list_type(f, control_form, targets, value_keys)
    col["field_type"] = field_type
    col["fieldType"] = field_type
    col["field_options"] = options
    col["fieldOptions"] = copy.deepcopy(options)
    # 「跟字段控件一致」（设计器里的 same 开关，active-value Y）：
    # 下拉类列要打开它，列表才会按表单控件的渲染器取数——关着的时候
    # 只有我们自己拼的 displayName，选择器/关联列点开是空的、显示的是主键。
    # 依据：原生导出包 006-xmhbfxxb.xml 的「创建人」列
    #       {"same":"Y","field_type":"dropSelector",...,"displayName":"create_by_"}
    # 文本/数字/日期保持骨架里的 "N"（那些列本来就是原样显示，不需要控件渲染）。
    if field_type in _SAME_CONTROL_TYPES:
        col["same"] = "Y"
    col["align"] = "right" if f.type_new == "number" else "left"
    col["sortable"] = True
    if display:
        if used_display is not None:
            # 同一对象里两个字段撞到同一个别名（projectId / project）：
            # 加序号才不同名，否则合并接口返回的列互相覆盖。
            base, n = display, 2
            while display in used_display:
                display = f"{base}{n}"
                n += 1
            used_display.add(display)
        col["displayName"] = display
    return col


def _build_columns(bo: Bo, listdef: ListDef, snip_col: dict,
                   control_form=None, targets=None,
                   value_keys=None) -> tuple[list[dict], list[str]]:
    notices: list[str] = []
    wanted = listdef.columns or [f.code for f in sorted(bo.fields, key=lambda x: x.sn)]
    out: list[dict] = []
    used_display: set = set()
    for code in wanted:
        f = bo.field_by_code(code)
        if f is None:
            notices.append(f"列表 {listdef.key}: 显示字段 {code} 在对象 {bo.code} 中不存在，已跳过")
            continue
        out.append(_mk_col(f, bo, snip_col, control_form, targets, used_display,
                           value_keys))
    return out, notices


def _is_hidden_col(col) -> bool:
    """这一列在列表里是不是隐藏列（``fieldType`` / ``field_type`` == hidden）。"""
    if not isinstance(col, dict):
        return False
    return any(str(col.get(k) or "") == "hidden" for k in ("fieldType", "field_type"))


def _patch_menus(menus: list, bo: Bo, display_columns: list, form_keys: set[str],
                 import_form_key: str) -> list:
    """把「更多」下拉里的项目专属配置按本对象重写。

    样例来自项目列表，菜单里带着一堆本对象没有的东西：
      · 参数配置 → 打开 project_config_dev1 表单
      · 导入     → 校验表单 project_import_validation_form + 去重字段 code
      · 导出     → 预置 12 个 pp_project 的字段
    这些表/字段在生成包里都不存在，照抄导进去点开就是空表单或空导出。
    """
    kept: list = []
    for menu in menus or []:
        cfg = menu.get("cascade_configuration") or {}

        # 级联打开的表单必须在这个包里，否则这菜单点了没反应（或打开别人的表单）
        if cfg.get("type") == "form":
            if (cfg.get("formKey") or "") not in form_keys:
                continue
            menu["permission_object_type"] = bo.code
            menu["permission_key"] = ""

        kind = menu.get("button_type")

        if kind == "import":
            # 导入要靠「导入专用表单」做校验，包里没有就别留这个入口
            if not import_form_key:
                continue
            menu["importFormKey"] = import_form_key
            menu["importExcelFileName"] = f"导入{bo.name}模板"
            # 样例按 code 去重，新对象不一定有 code 字段；name 是系统必备字段
            menu["importUniqueFieldName"] = "name"
            menu["importUniqueFieldsName"] = "name"
            menu["permission_object_type"] = bo.code
            menu["permission_key"] = ""

        if kind == "export":
            ec = dict(menu.get("exportColumns") or {})
            ec["select_field"] = ec.get("select_field") or "N"
            ec["export_type"] = ec.get("export_type") or "page"
            # 导出列 = 当前列表的显示列，样例的 12 个项目字段全部作废。
            # 隐藏列（流程详情档末尾那列「流程实例」）不进导出列：勾上就是
            # Excel 里多一列 36 位 id。表单详情档本来没有 hidden 列，
            # 这条过滤对它不产生任何字节变化。
            ec["fields"] = [c for c in copy.deepcopy(display_columns)
                            if not _is_hidden_col(c)]
            menu["exportColumns"] = ec

        if isinstance(menu.get("label"), str):
            menu["label"] = _LABEL_SIMPLE.get(menu["label"], menu["label"])
        kept.append(menu)
    return kept


def _patch_buttons(raw: str, bo: Bo, form_key: str, new_label: str = "",
                   display_columns: list | None = None,
                   form_keys: set[str] | None = None,
                   import_form_key: str = "") -> str:
    """把样例里的按钮改成本对象的。

    骨架是从「项目」列表导出的，工具栏那个 custom 按钮写着「新建项目」、
    打开 create_project、挂着 project_create 权限项。以前只换了 formKey 和
    归属对象，**文案原样留着**——于是采购申请 / 合同 / 会议的列表上都挂着
    一个「新建项目」按钮（2026-11-16 用户指出）。按钮文案必须跟着
    「新建表单」的实际名字走，和点开后抽屉的标题对得上。

    「更多」下拉里的导入/导出/参数配置同理，见 _patch_menus。
    """
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw
    columns = display_columns or []
    keys = form_keys or set()
    kept_buttons: list = []
    for btn in data.get("toolbar_buttons", []) or []:
        cfg = btn.get("cascade_configuration") or {}
        if cfg.get("type") == "form":
            cfg["formKey"] = form_key
            cfg["boKey"] = "id"
        btn["permission_object_type"] = bo.code
        if btn.get("button_type") == "custom":
            # 只改「新建」那一颗：绑了表单级联的，或文案本来就是「新建…」的。
            # 将来骨架里多出「导入」「导出」之类自定义按钮，文案不能被覆盖。
            if new_label and (cfg.get("type") == "form"
                              or str(btn.get("label") or "").startswith("新建")):
                btn["label"] = new_label
            # 「新建」等自定义按钮默认**不绑权限项**（2026-11 反馈：新导入的列表
            # 一打开就多出一个权限项，用户得手动去删）。权限项留空后系统按
            # 「无权限控制」处理——按钮照样能点，只是不进权限树。
            # permission_object_type 仍写对象编码，那是按钮挂在哪个对象上的归属，
            # 与权限项不是一回事。要精确绑定时由用户在系统里自己选。
            btn["permission_key"] = ""
        if btn.get("button_type") == "more":
            btn["menus"] = _patch_menus(btn.get("menus") or [], bo, columns, keys,
                                        import_form_key)
            # 下拉里一项都不剩（甘特视图只有「参数配置」）→ 连「更多」一起收掉，
            # 留着就是个点了什么都不发生的空按钮
            if not btn["menus"]:
                continue
        kept_buttons.append(btn)
    if "toolbar_buttons" in data:
        data["toolbar_buttons"] = kept_buttons
    for btn in data.get("function_buttons", []) or []:
        btn["permission_object_type"] = bo.code
        btn.pop("permission_key", None)
    for btn in data.get("edit_buttons", []) or []:
        if isinstance(btn.get("label"), str):
            btn["label"] = _LABEL_SIMPLE.get(btn["label"], btn["label"])
    return json_attr(data)


def render_list(listdef: ListDef, bo: Bo, form_key: str, snip: dict, tenant: str = "-999",
                detail_form_key: str = "", new_button_label: str = "",
                form_keys: set[str] | None = None,
                import_form_key: str = "",
                control_form=None, targets=None,
                value_keys=None, warn_sink: list[str] | None = None) -> tuple[str, list[str]]:
    notices: list[str] = []
    # 库里有同 key 的列表模板 → 沿用原 id（导入按更新处理）
    tpl_id = listdef.exist_key or new_id()
    if listdef.exist_key:
        notices.append(f"列表 {listdef.key}: 库里已有同 key，沿用模板 id {listdef.exist_key}")
    def_src = dict(snip["def"].get("default") or {})
    col_snip = snip.get("column") or {}

    attrs = json.loads(def_src.get("attrs") or "{}")
    attrs["boCode"] = bo.code
    attrs["form_key"] = form_key
    attrs["title"] = listdef.name
    attrs["script"] = ""
    attrs["query_columns"] = []
    attrs["filter_conditions"] = []
    attrs["views"] = [{"type": v, "label": _VIEW_LABEL.get(v, v)} for v in listdef.views]

    def_attrs = dict(def_src)
    def_attrs.update({
        "id": tpl_id,
        "datasetKey": bo.code,
        "name": listdef.name,
        "key": listdef.key,
        "type": "default",
        "showType": def_src.get("showType") or "dimension",
        "composeType": def_src.get("composeType") or "treeList",
        "unique": "id_",
        "uniqueField": "id_",
        "attrs": json_attr(attrs),
    })
    # typeId = 列表挂在哪个分类节点下（iform_cat_type 里
    # category_key_='DATA_TEMPLATE_TYPE' 的那棵树）。**不能留骨架里的旧值**——
    # def_src 是从某个具体样例抄来的，它的 typeId 指向那个样例的模块分类，
    # 带过来会让新列表挂到别人模块下。宁可留空（库里 419 个列表有 15 个是空的），
    # 也不能指向错的地方。要精确指定就用 listdef.type_id。
    def_attrs["typeId"] = listdef.type_id or ""
    # 这 4 个属性官方包里都有，缺了就成结构差异；但骨架里的是 2025 年的旧时间戳，
    # 原样搬过来会让新列表显示成一年前创建。所以保留键、换成当下的时间，
    # createBy/updateBy 交给系统按当前登录人填，这里置空。
    now = _now_iso()
    def_attrs["createTime"] = now
    def_attrs["updateTime"] = now
    def_attrs["createBy"] = ""
    def_attrs["updateBy"] = ""
    body = [wrap("dataTemplateDef", [el("tenantId", "", tenant, indent=3)], def_attrs, indent=2)]
    body.append(el("dataTemplateField", {
        "id": new_id(),
        "templateId": tpl_id,
        "name": bo.tbl_name,
        "label": listdef.name,
        "objName": bo.tbl_name,
    }, indent=2))

    columns, col_notices = _build_columns(bo, listdef, col_snip, control_form,
                                          targets, value_keys)
    notices.extend(col_notices)
    toolbar_form_key = form_key

    # 读表阶段攒在这张列表上的提示（级联类型认不出 / 流程详情没填级联字段）：
    # 它们原本只进 proj.auto_notes（/api/parse 可见），出包报告里看不到——用户会
    # 静默拿到一个没有级联的包。这里补进 notices，builder 收进 res.notices → 报告
    # 「提示」段；同时经 warn_sink 收进 res.warnings → X-Scope-Notices / 预检。
    # options 是内部标记（不进 XML），老工作簿没有这一项 → 产物不变。
    for line in (getattr(listdef, "options", None) or {}).get(LIST_READER_NOTICES) or []:
        if line not in notices:
            notices.append(line)
        if warn_sink is not None and line not in warn_sink:
            warn_sink.append(line)

    # ---- 流程详情档（2026-12-24）：点列打开系统自带的流程详情弹窗 -------------
    # 与表单详情档完全互斥：不依赖 detail_form_key、不引用详情表单、视图级
    # cascade_configuration 也不改写成 type=form（下面循环里两处都跳过）。
    flow_detail = str(getattr(listdef, "detail_type", "") or "").strip() == "flow"
    flow_applied = False
    if flow_detail:
        columns, flow_notices, flow_applied = _apply_flow_detail(
            bo, listdef, columns, col_snip, control_form, targets, value_keys)
        notices.extend(flow_notices)
        # 只把「降级 / 没生成 / 自动补列」这类用户必须知道的异常提示交 warn_sink；
        # 「点击某列将打开…」是正常生效回执，留在完整报告即可，不刷出包提示区。
        if warn_sink is not None:
            for n in flow_notices:
                if "列将打开系统流程详情弹窗" not in n and n not in warn_sink:
                    warn_sink.append(n)
    # 只有列级 flowDetail 真的注入成功，才算「流程详情档已生效」；否则按未生效清理
    # 非 form 的视图级死链（骨架 board 指向 /project/projectLayout/），不半清半留。
    flow_cascade_on = flow_detail and flow_applied

    for view in listdef.views:
        src = snip["tpl"].get(view)
        if not src:
            notices.append(f"列表 {listdef.key}: 样例中没有 {view} 视图，已跳过")
            continue
        tpl_attrs = dict(src)
        tpl_attrs["id"] = new_id()
        tpl_attrs["templateId"] = tpl_id

        if view == "chart":
            tpl_attrs["attrs"] = json_attr({"form_info": {}, "form_rights": {}, "template_renderview_type": "chart"})
        else:
            a = json.loads(tpl_attrs.get("attrs") or "{}")
            a["template_renderview_type"] = view
            if isinstance(a.get("tree_config"), dict):
                a["tree_config"].update({
                    "pid_key": bo.field_by_code(listdef.parent_field).resolved_field_name()
                    if listdef.tree and listdef.parent_field and bo.field_by_code(listdef.parent_field) else "",
                    "expand_row_key": _title_field_name(bo, listdef),
                    "root_pid": "",
                    "root_script": "",
                })
            # display_field 是「接口合并」的**布尔开关**（线上 4 个原生包 +
            # 项目列表 23 列的 attrs 全是 true）。以前这里把它改写成标题字段名，
            # 开关变成了字符串 —— 合并接口读不到 displayName，关联列在列表里
            # 就退化成显示主键。标题字段走 titleField（看板）那条路，别混。
            if "display_field" in a:
                a["display_field"] = True
            if view == "board":
                a["titleField"] = _title_field_name(bo, listdef)
                # 看板必须有分组维度，否则卡片全堆一列没法用。
                # 优先用对象上的「选项/关联」字段（状态、类型这类天然适合分列），
                # 没有再退到 listdef.parent_field，最后才留空。
                groups = _board_group_fields(bo, listdef, col_snip)
                if not groups:
                    # 没有 dic 字段就不出看板——比碎成上百列强
                    notices.append(
                        f"列表 {listdef.key}: 没有「选项」类型的字段可做分列，看板视图已跳过")
                    continue
                a["groupField"] = [g["name"] for g in groups]
                a["groupFields"] = groups
            if view == "gantt":
                start, end = _gantt_range(bo, listdef)
                if start is None:
                    notices.append(f"列表 {listdef.key}: 没有 datetime 字段，甘特视图缺少开始/结束时间")
                    continue
                a["startDateField"] = start.resolved_field_name()
                a["endDateField"] = end.resolved_field_name()
                a["progressField"] = _first_of_type(bo, "number").resolved_field_name() \
                    if _first_of_type(bo, "number") else ""
                if start is end:
                    notices.append(
                        f"列表 {listdef.key}: 只有一个日期字段，甘特图开始/结束用了同一列，"
                        f"建议再加一个截止日期字段")
            # 甘特视图的 tooltip_field 是样例项目的 6 个字段（objName=pp_project），
            # 悬浮提示会去查别人的表 → 只留属于本对象的，滤空就整个去掉
            tf = a.get("tooltip_field")
            if isinstance(tf, list):
                tf = [x for x in tf if (x or {}).get("objName") in ("", bo.tbl_name)]
                if tf:
                    a["tooltip_field"] = tf
                else:
                    a.pop("tooltip_field", None)
            # 视图级「点行/卡片打开什么」：骨架是项目看板的 router
            # （/project/projectLayout/），只有「项目」对象才有这个页面。
            # 照抄会让新对象的看板卡片跳到别人的项目页（2026-11-16 用户反馈
            # 「在列表选了级联字段，导入后还是点不进详情」）。有详情表单就
            # 改成打开它；没有就去掉，别留一个指向别人页面的死链接。
            #
            # 流程详情档（flow_detail）**不允许**把视图级 cascade 改写成 type=form
            # （用户 2026-12-24 口径），但也不能原样留着：骨架只有 board 视图带
            # 视图级 cascade（type=router → /project/projectLayout/，那是**项目
            # 对象**的页面）且 attrs.enabledCascade=true。流程详情档下这一段必须
            # 整个去掉、开关也关掉，否则看板卡片点下去跳到别人的项目页（QA 实测）。
            # grid/gantt/chart 的视图级 cascade 骨架里是 null，不受影响。
            cc = a.get("cascade_configuration")
            if flow_cascade_on:
                if isinstance(cc, dict) and cc.get("type") != "form":
                    a.pop("cascade_configuration", None)
                    if "enabledCascade" in a:
                        a["enabledCascade"] = False
                    notices.append(
                        f"列表 {listdef.key}: {_VIEW_LABEL.get(view, view)}："
                        f"流程详情档不挂详情表单，视图级跳转已去掉")
            elif flow_detail:
                # 请求了流程详情但未能注入：不留指向项目页的 router 死链，也不改写
                # 成详情表单跳转（本次就是不开级联）。
                if isinstance(cc, dict) and cc.get("type") != "form":
                    a.pop("cascade_configuration", None)
                    if "enabledCascade" in a:
                        a["enabledCascade"] = False
            elif isinstance(cc, dict) and cc.get("type") != "form":
                if detail_form_key:
                    a["cascade_configuration"] = _form_cascade(
                        detail_form_key, _title_field_name(bo, listdef))
                else:
                    a.pop("cascade_configuration", None)
            # 接口合并（显示字段名）总开关：有下拉列带 displayName 才开。
            # 线上「项目列表」的 attrs.display_field 就是 true —— 开了它，
            # 平台才按 displayName 把关联数据/人员/字典的名称合并回列表；
            # 没有下拉列就别开，白多一次合并查询。
            if any(c.get("displayName") for c in columns):
                a["display_field"] = True
            tpl_attrs["attrs"] = json_attr(a)
            # 级联详情：给选中字段的列注入 cascade_configuration，
            # 点击该列 → 全屏打开详情表单（主键 bo 传过去）。
            # 格式照用户给的会议列表导出包逐键核对（config-sync-20261113002727）：
            # displayColumns[].cascade_configuration = {type:form, openType:fullscreen,
            #   formKey:详情表单, dataType:edit, boKey:id, pkValueType:bo, zoom:true,
            #   casadeFields:[{key:id, value:列name_, valueType:bo}], ...}
            # 流程详情档不走这里（列级 cascade 已在循环外由 _apply_flow_detail 注入）。
            if detail_form_key and listdef.detail_field and not flow_detail:
                # 列的 name 是物理列名；detail_field 是字段编码，要换算
                f = bo.field_by_code(listdef.detail_field)
                if f is None:
                    line = f"列表 {listdef.key}: 级联详情字段 {listdef.detail_field} 不存在，已忽略"
                    notices.append(line)
                    if warn_sink is not None and line not in warn_sink:
                        warn_sink.append(line)
                else:
                    col_name = f.resolved_field_name()
                    hit = next((c for c in columns if c.get("name") == col_name), None)
                    if hit is None:
                        # 选了「级联详情字段」但「显示字段」里没它：以前只记一条
                        # notice 就跳过，用户看到的是「明明选了级联，导入后点不动」。
                        # 级联必须有一列可点，这里直接把该列补到最前面。
                        hit = _mk_col(f, bo, col_snip, control_form, targets,
                                      value_keys=value_keys)
                        columns.insert(0, hit)
                        notices.append(
                            f"列表 {listdef.key}: 级联详情字段 {listdef.detail_field} "
                            f"不在显示字段里，已自动加到第一列")
                    hit["cascade_configuration"] = _form_cascade(detail_form_key, col_name)
                    # 原生那条能点的列还带这三个键（会议列表 name_ 列，
                    # 线上 23 列里只有这一列有）。只写 cascade_configuration
                    # 不带 enabledCascade/triggerEvent，部分前端版本不会把
                    # 单元格渲染成可点击的链接。
                    hit["enabledCascade"] = True
                    hit["triggerEvent"] = "font"
                    hit.setdefault("allowEdit", False)
                    notices.append(
                        f"列表 {listdef.key}: 点击「{f.name}」列将打开详情表单 {detail_form_key}")
            tpl_attrs["displayColumns"] = json_attr(columns)
            if listdef.sort_field and "sortColumns" in tpl_attrs:
                f = bo.field_by_code(listdef.sort_field)
                if f:
                    col = _mk_col(f, bo, col_snip, control_form, targets,
                                  value_keys=value_keys)
                    col["direction"] = listdef.sort_dir or "desc"
                    # 排序列只是排序依据，不带控件配置（原来就这样，别让
                    # 排序也去合并一次下游数据）
                    col.pop("field_options", None)
                    col.pop("fieldOptions", None)
                    col.pop("displayName", None)
                    tpl_attrs["sortColumns"] = json_attr([col])

        # 按钮改写在 if/else **外面**：chart 视图也带 functionButtons，
        # 原来只在 else 分支里改，图表视图的「新建」按钮就一直是样例的
        # create_project + 「新建项目」，点开是别人的表单。
        if "functionButtons" in tpl_attrs:
            tpl_attrs["functionButtons"] = _patch_buttons(
                tpl_attrs["functionButtons"], bo, toolbar_form_key, new_button_label,
                display_columns=columns, form_keys=form_keys,
                import_form_key=import_form_key)

        # 样例的「扩展列」是项目列表的 4 个组合列（项目类型/阶段/经理/部门），
        # 字段全在 pp_project 上；生成包只重建显示列，留着就是指向别人表的死列。
        # 按字段名过滤，一个都留不下就把整段去掉（board/gantt/chart 本来就没这个键）。
        if "extColumns" in tpl_attrs:
            try:
                ext_cols = json.loads(tpl_attrs["extColumns"] or "[]")
            except (TypeError, json.JSONDecodeError):
                ext_cols = []
            col_names = {c.get("name") for c in columns}
            ext_cols = [c for c in ext_cols if c.get("name") in col_names]
            if ext_cols:
                tpl_attrs["extColumns"] = json_attr(ext_cols)
            else:
                tpl_attrs.pop("extColumns", None)

        # 没指定排序字段时骨架会留着样例的排序列（objName=pp_project）。
        # 归属不改，别的列表就是按一个不属于自己的表在排序。
        if not listdef.sort_field and "sortColumns" in tpl_attrs:
            try:
                sort_cols = json.loads(tpl_attrs["sortColumns"] or "[]")
            except (TypeError, json.JSONDecodeError):
                sort_cols = []
            for c in sort_cols:
                c["objName"] = bo.tbl_name
                c["objLabel"] = bo.name
            if sort_cols:
                tpl_attrs["sortColumns"] = json_attr(sort_cols)

        body.append(wrap("dataTemplateTpl", [el("tenantId", "", tenant, indent=3)], tpl_attrs, indent=2))

    if not columns:
        notices.append(f"列表 {listdef.key}: 没有任何可用显示字段")

    # 列表底层的 dataSet（系统导出中始终存在，缺失会导致列表取不到数）
    body.append(_dataset_element(snip, key=bo.code, name=bo.name, table=bo.tbl_name, tenant=tenant))

    xml = "\n".join([
        DECL_STANDALONE,
        "<dataTemplate>",
        "  <dataTemplateDefs>",
        *body,
        "  </dataTemplateDefs>",
        "</dataTemplate>",
    ]) + "\n"
    return xml, notices


def _object_code_of(target) -> tuple[str, str]:
    """值来源的 ``datasetKey`` / ``boCode``：**目标对象编码**（两处必须同值）。

    返回 ``(对象编码, 推导说明)``；推导说明非空时由调用方出 notice。

    为什么要单独抽出来：``datasetKey`` 以前写成了 ``ds.key``（这份值来源自己的
    标识），与线上样本对不上——``out/ref-20261119/data_template/005-zlyglxmlx.xml``
    是 ``datasetKey="project" key="zlyglxmlx" boCode="project"``，
    ``docs/线上抓取-20261112/selector_list.json`` 那 203 条选择器**没有一条**
    ``datasetKey == key``（如 ``key=pp_classification_value`` /
    ``datasetKey=classification``）。写成 key 等于让「数据集外键」指向自己。

    优先级与 ``links.LinkPlan.target`` 的解析链一致：
      ① 本包对象 / 系统清单 / 字段快照 → ``target.code`` 就是对象编码，直接用；
      ② 都没有（反解包、手写 Excel 只给了物理表名）→ ``target.code`` 是表名，
         按平台命名规则去掉 ``pp_`` 前缀当编码，**并在 notice 里说明是推导的**
         —— 宁可说出来，也不能静默把表名或 key 塞进 datasetKey。
    """
    code = str(getattr(target, "code", "") or "").strip()
    if str(getattr(target, "source", "") or "") != "offline":
        return code, ""
    if not code.startswith("pp_") or len(code) <= 3:
        return code, ""
    derived = code[3:]
    return derived, (f"datasetKey / boCode 由物理表名 {code} 推导为 {derived}"
                     f"（对象编码既不在本包，也没在系统清单 / 字段快照里找到）")


def _dataset_element(snip: dict, key: str, name: str, table: str, tenant: str) -> str:
    """列表/值来源底层的 dataSet 节点（系统导出中始终存在）。"""
    ds_attrs = dict(snip.get("dataSet") or {})
    ds_attrs.update({
        "id": new_id(),
        "name": name,
        "key": key,
        "type": "table",
        "external": ds_attrs.get("external") or "N",
        "dsAlias": ds_attrs.get("dsAlias") or "dataSource_default",
        "from": table,
        "parentFrom": "",
        "sql": "",
        "isTree": "N",
        "isDefaultSort": "Y",
        "dataFrom": "singleTable",
        "dataTables": "",
        "selectFields": "",
        "joinFields": "",
    })
    return wrap("dataSet", [el("tenantId", "", tenant, indent=3)], ds_attrs, indent=2)


def _title_field_name(bo: Bo, listdef: ListDef) -> str:
    if listdef.title_field:
        f = bo.field_by_code(listdef.title_field)
        if f:
            return f.resolved_field_name()
    for f in bo.fields:
        if f.code in ("name", "title"):
            return f.resolved_field_name()
    return bo.fields[0].resolved_field_name() if bo.fields else ""


def _first_of_type(bo: Bo, type_new: str):
    for f in sorted(bo.fields, key=lambda x: x.sn):
        if f.type_new == type_new:
            return f
    return None


# 看板分列只认「选项」类型（状态/级别/紧急程度）。
# 人员、部门、关联对象一概不行——「按项目分列」会把看板碎成几十上百列。
# 和 ai_list._BOARDABLE 保持一致，两处规则不同会互相打脸。
_BOARD_GROUP_TYPES = ("dic",)


def _board_group_fields(bo: Bo, listdef: ListDef, snip_col: dict) -> list[dict]:
    """给看板挑分组维度。

    系统里 groupField 是物理列名数组，groupFields 是完整列定义，
    两个必须对上，否则看板拉不出分列。

    优先级（实测系统里的看板都按「状态 + 类型」分列）：
      1. 选项字段（dic）—— 状态、级别这类，天然适合做列
      2. 名字里带 state/status/type/level 的关联字段
      3. listdef.parent_field（树形列表的父字段，通常就是分类）
      4. 其余关联/人员字段
    最多两列，再多界面挤成一团。
    """
    def score(f):
        """按「做看板分列时的自然程度」打分，数字越小越优先。

        光看类型不够：实测样例里 `汇报类型`(dic) 会排在 `项目状态`(object) 前面，
        但项目列表的看板显然是按状态分的。所以先看名字语义，再看类型。
        """
        n = f.code.lower()
        if any(k in n for k in ("state", "status")):
            return 0            # 状态永远是最合适的分列
        if any(k in n for k in ("stage", "phase")):
            return 1            # 阶段
        if any(k in n for k in ("type", "category", "kind", "level", "grade")):
            return 2            # 类型/级别
        return 3                # 其它选项字段

    # AI 明确指定了分列字段就用它（ai_list 会给），否则按语义打分自动挑
    chosen = bo.field_by_code(listdef.board_group) if listdef.board_group else None
    if chosen is not None:
        rest = [f for f in bo.fields
                if f is not chosen and f.type_new in _BOARD_GROUP_TYPES]
        picks = [chosen] + sorted(rest, key=lambda f: (score(f), f.sn))[:1]
    else:
        pool = [f for f in bo.fields
                if f.type_new in _BOARD_GROUP_TYPES
                and f.code != (listdef.title_field or "")]
        picks = sorted(pool, key=lambda f: (score(f), f.sn))[:2]

    out = []
    for f in picks:
        col = copy.deepcopy(snip_col) if snip_col else {}
        col.update({
            "origLabel": f.name,
            "label": f.name,
            "name": f.resolved_field_name(),
            "dataType": f.resolved()["datatype"],
            "objName": bo.tbl_name,
            "objLabel": bo.name,
        })
        col.pop("field_options", None)
        out.append(col)
    return out


def _gantt_range(bo: Bo, listdef: ListDef):
    """甘特图取开始/结束两个日期。

    以前两个都填第一个 datetime，等于所有条都变成零长度，
    甘特图看着就是一条竖线。这里按「开始/结束」语义挑两个不同的列。
    """
    # AI 指定了起止就用它
    if listdef.gantt_start and listdef.gantt_end:
        s_ = bo.field_by_code(listdef.gantt_start)
        e_ = bo.field_by_code(listdef.gantt_end)
        if s_ is not None and e_ is not None and s_.type_new == "datetime" \
                and e_.type_new == "datetime":
            return s_, e_

    dates = [f for f in sorted(bo.fields, key=lambda x: x.sn) if f.type_new == "datetime"]
    if not dates:
        return None, None
    start_kw = ("start", "begin", "kickoff")
    end_kw = ("end", "due", "finish", "deadline", "close", "expire")

    def has(f, kws):
        return any(k in f.code.lower() for k in kws)

    start = next((f for f in dates if has(f, start_kw)), dates[0])
    end = next((f for f in dates if f is not start and has(f, end_kw)), None)
    if end is None:
        rest = [f for f in dates if f is not start]
        end = rest[0] if rest else start
    return start, end


def _result_column(target, f) -> dict:
    """值来源的返回列（resultColumns 的一项）。

    逐键对照样本 005-zlyglxmlx.xml：rights/same/field_type/field_options 是
    「原始列、所有角色可见」的固定写法，objName 是**目标对象的表名**（不是本对象）。
    """
    label = f.label or f.code
    return {
        "rights": [{"type": "all"}],
        "same": "Y",
        "field_type": "orig",
        "field_options": {},
        "origLabel": label,
        "label": label,
        "name": f.column,
        "dataType": f.datatype or "varchar",
        "objName": target.table,
        "objLabel": target.label,
        "align": "center",
    }


def _filter_conditions(ds: DataSet, filt) -> list[dict]:
    """filterConditions：值来源按表单控件过滤。

    与表单 link_condition 共用同一个 rule_id（links.stable_code 派生），
    两侧一旦不同，系统就认不出「这个条件听表单哪个控件」——下拉里永远是全量，
    而表单上看着是配好的。
    """
    rule = {
        "id": filt.column,
        "field": filt.column,
        "label": filt.label,
        "type": filt.type,
        "input": filt.input,
        "operator": "equal",
        "source": "dynamic",
        "value": "text",
        "field_source": "formField",
        "field_date_type": "",
        "field_custom_format": "",
        "field_type": filt.type,
        "field_input": "text",
        "rule_id": filt.rule_id,
        "desc": filt.rule_id,
        "date_type": "",
        "custom_format": "",
        "origLabel": filt.label,
    }
    return [{
        "label": "默认条件",
        "key": _links.filter_key(f"{ds.key}:{filt.column}"),
        "type": "condition",
        "rights": [{"type": "all"}],
        "filter": {"condition": "AND", "rules": [rule]},
        "addType": {"isTrusted": True},
        "combinationName": "",
        "formFieldSource": "template",
    }]


def _rule_dict(rule) -> dict:
    """一条过滤规则 -> 线上 ``filterConditions[].filter.rules[]``（键序与老路径一致）。

    与 legacy ``_filter_conditions`` 的差别只有两处，且都有线上 333 条规则的统计
    依据（见 docs/架构-值来源过滤条件-20261120.md §5）：

      · ``field_type`` / ``field_input`` 恒 ``string`` / ``text``
        ——线上 333/333（含 type=number、input=number 的列）都是这两个值；
      · ``type`` / ``input`` 仍随列类型变（number 列 → number/number），
        它们才是决定算子集合的那一对。
    """
    label = rule.label or rule.field
    return {
        "id": rule.field,
        "field": rule.field,
        "label": label,
        "type": rule.type or "string",
        "input": rule.input or "text",
        "operator": rule.operator,
        "source": rule.source,
        "value": rule.resolved_value(),
        "field_source": rule.field_source,
        "field_date_type": "",
        "field_custom_format": "",
        "field_type": "string",
        "field_input": "text",
        "rule_id": rule.rule_id,
        "desc": rule.rule_id,
        "date_type": "",
        "custom_format": "",
        "origLabel": label,
    }


def _filter_conditions_rules(ds: DataSet, rules: list) -> list[dict]:
    """多条规则 -> 一个条件组（线上 263/266 份模板只有 1 个组）。

    组内 ``condition`` 取数据集上的 AND/OR（线上 AND=269 / OR=1，默认 AND）。
    组的 key 由 rule_id 一起派生：规则集不同就是另一个组，反复出包不变。
    """
    seed = f"{ds.key}:" + ",".join(str(r.rule_id) for r in rules)
    return [{
        "label": "默认条件",
        "key": _links.filter_key(seed),
        "type": "condition",
        "rights": [{"type": "all"}],
        "filter": {
            "condition": ds.filter_logic if ds.filter_logic in ("AND", "OR") else "AND",
            "rules": [_rule_dict(r) for r in rules],
        },
        "addType": {"isTrusted": True},
        "combinationName": "",
        "formFieldSource": "template",
    }]


def render_dataset(ds: DataSet, bo: Bo | None, snip: dict, tenant: str = "-999",
                   link=None) -> tuple[str, list[str]]:
    """值来源 / 数据集：下拉框数据来源。

    形状逐键对照 docs/参考-关联对象值来源-20261119.md §2：

      · dataTemplateDef   type=valueSource，unique/uniqueField **默认主键 id_**
      · dataTemplateField 首条是**表名**（无 fieldType），其后每个需要选择控件/
        候选值的列一条（带 fieldType/fieldOptions/sn）
      · dataTemplateTpl   filterConditions + resultColumns（JSON），
        resultColumns **强制包含主键**（没有主键值来源取不到值）

    ``link`` 是 links.LinkPlan：目标对象可能不在本包里（project/customer 之类
    的系统对象），要靠它去系统元数据/离线兜底里取字段清单。
    """
    notices: list[str] = []
    if link is not None and getattr(link, "project", None) is not None:
        target = link.target(ds.from_table) or (
            _links.target_from_bo(bo) if bo is not None else None)
    else:
        # 直接调（回归夹具/单测）没有 project 上下文：本包对象从 bo 拿，
        # 其余走离线兜底，保证不因为没有项目上下文就把值来源出成空列。
        target = (_links.target_from_bo(bo) if bo is not None else None) \
            or _links.offline_target(ds.from_table, ds.name)
    if target is None or not target.code:
        target = _links.offline_target(ds.from_table or ds.key, ds.name)
    # datasetKey / boCode 用同一个值：**目标对象编码**。解析链（本包 → 系统清单 →
    # 字段快照 → 离线兜底）在 links.LinkPlan 里，这里只处理「只剩物理表名」那一档。
    object_code, code_note = _object_code_of(target)
    if code_note:
        notices.append(f"值来源 {ds.key}: {code_note}")

    results, explicit = target.result_list(ds.result_fields,
                                           all_fields=ds.result_all)
    # 过滤条件要从「谁在用这份值来源」那一侧推导：ds 只记目标对象，
    # 源对象必须回查表单（见 links.LinkPlan.source_of）。显式配了
    # `过滤字段=目标列` 的，目标列直接定；只写源字段的按同名推导。
    src_bo, src_bf = link.source_of(ds.key) if link is not None else (None, None)
    # 返回列与表单侧 link_linkage 必须同一份（见 links.with_linked_columns）：
    # 自动联动到的列（专业/合同金额这种）也要真的出现在 resultColumns 里，
    # 否则联动的是一条值来源不返回的列，选了值带不过来。
    results = _links.with_linked_columns(target, src_bo, src_bf, results, explicit)
    # 过滤规则（2026-11-20）：归一化只在 links 一处做，值来源侧与表单侧读同一份。
    # rules is None → 老口径（继续走 filter_of，产物逐字不变）；
    # rules == []   → 明确「一条过滤都不要」（Excel 写 `无`）；
    # 非空          → 完全按规则，legacy 的过滤字段/过滤目标不再参与。
    if link is not None:
        rules, rule_notes = link.rules_of(ds, target, src_bo, src_bf)
    else:
        rules, rule_notes = _links.filter_rules_of(ds, target, src_bo, src_bf)
    notices.extend(rule_notes)
    filt = None if rules is not None else _links.filter_of(ds, target, src_bo, src_bf)
    if filt is not None and not ds.filter_target:
        # 回写目标列：gen_form 的 link_condition 与 dataTemplateField 的
        # 候选列都读这一个值，不回写就会两边各算一遍、有分叉风险。
        ds.filter_target = filt.column
    if filt is not None and filt.rebound_from:
        # 配置里写的过滤字段在出包时已经不存在（对齐改名 / 反解包换了编码），
        # 已按推导出的同名字段绑定。必须说出来：否则用户对着 Excel 里的
        # 「过滤字段=xiangMuLeiXing」看，会以为过滤条件是他当初配的那一列。
        notices.append(
            f"值来源 {ds.key}: 过滤字段 {filt.rebound_from} 已不存在"
            f"（可能被对齐改名），已按「{filt.source_label}」绑定")
    if rules is None and ds.filter_field and filt is None:
        notices.append(
            f"值来源 {ds.key}: 过滤字段 {ds.filter_field} 在目标对象 {target.code} 里"
            f"找不到对应的列，已按不过滤生成（请到 6.1_值来源 补「过滤目标」，或写「过滤字段=目标列」）")
    if explicit and not any(f.column == target.name_column for f in results):
        notices.append(f"值来源 {ds.key}: 名称列 {target.name_column} 已强制加入返回列"
                       f"（控件上显示的就是它）")

    # 值来源底层的物理表：dataSet.from 与首条 dataTemplateField 的 name/objName
    # 必须是同一个值（样本 005-zlyglxmlx.xml：<dataSet … from="pp_project"> 配
    # <dataTemplateField name="pp_project" objName="pp_project"/>）。ds.from_table
    # 里我们自己的行写的是**对象编码**（6_数据集 的「主表名」），反解来的包可能
    # 已经带 pp_ 前缀，两种都认；值来源最终是拿这张表取数的，写编码等于 FROM
    # 一张不存在的表。
    ds_table = str(ds.from_table or "")
    if not ds_table.startswith("pp_"):
        ds_table = target.table

    tpl_id = new_id()
    def_src = dict(snip["def"].get(ds.ds_type) or {})
    attrs = json.loads(def_src.get("attrs") or "{}")
    attrs.setdefault("uniqueType", "varchar")
    attrs.setdefault("uniqueFieldType", "varchar")
    # 样本 dataTemplateDef 的 attrs 里还有 title（= 值来源名称）：
    # {"title":"值来源_过滤项目类型","uniqueType":"varchar","uniqueFieldType":"varchar"}。
    # 缺了它，设计器里这份值来源的标题是空的，用户对着「值来源_xxx」的列表
    # 分不出哪份是自己刚建的。
    attrs.setdefault("title", ds.name)

    def_attrs = dict(def_src)
    def_attrs.update({
        "id": tpl_id,
        # boCode / dataAuthMode：值来源归属哪个对象、数据权限模式（0=按数据权限）。
        # 样本 005-zlyglxmlx.xml 两个键都在；缺 boCode 时设计器里看不出这份
        # 值来源是给哪个对象的，数据权限也会退回默认值。
        # ⚠ boCode 与 datasetKey **必须是同一个值**（目标对象编码）；只有 key 是
        # 这份值来源自己的标识。线上 203 条没有一条 datasetKey == key。
        "boCode": object_code,
        "dataAuthMode": def_src.get("dataAuthMode") or "0",
        # datasetKey = **目标对象的编码**，不是这份值来源自己的 key！
        # 依据（别再来回改）：
        #   · 线上 203 条选择器（docs/线上抓取-20261112/selector_list.json）全是
        #     datasetKey=对象编码、key=这份选择器自己的 slug；
        #   · 样本 out/ref-20261119/data_template/005-zlyglxmlx.xml：
        #     dataTemplateDef datasetKey="project" key="zlyglxmlx" boCode="project"，
        #     底下 <dataSet key="project" name="项目" from="pp_project">。
        # 以前写成 ds.key，等于让「数据集外键」指向自己、而底下那份 dataSet 的
        # key 又是另一个值——设计器里这份选择器挂不到真正的数据集上。
        # 列表那条（render_list）不动：样本 004-lllkk 的 datasetKey 是列表自己
        # 的 key（glxmd1111），与选择器是两套口径。
        "datasetKey": object_code,
        "name": ds.name,
        "key": ds.key,
        "type": ds.ds_type,
        "showType": def_src.get("showType") or "list",
        "composeType": def_src.get("composeType") or "treeList",
        "unique": ds.unique_field or target.id_column,
        "uniqueField": ds.unique_field or target.id_column,
        "attrs": json_attr(attrs),
    })
    # 同 render_list：typeId / 时间戳不能继承骨架里的旧值（骨架来自某个具体样例，
    # 带过来会把新数据集挂到别人的模块分类下、显示成一年前创建）
    def_attrs["typeId"] = getattr(ds, "type_id", "") or ""
    now = _now_iso()
    def_attrs["createTime"] = now
    def_attrs["updateTime"] = now
    def_attrs["createBy"] = ""
    def_attrs["updateBy"] = ""
    body = [wrap("dataTemplateDef", [el("tenantId", "", tenant, indent=3)], def_attrs, indent=2)]

    # 首条 = 表名（系统导出里每份 dataTemplate 都有一条 objName/name 同值的表行）。
    # name / objName 是**物理表名**（与 dataSet.from 同一个值），label 是**目标
    # 对象显示名**（样本是「项目」），不是值来源名——写成对象编码 + 值来源名的话，
    # 同一份 XML 里 dataSet 说 pp_project、这一行说 project，设计器按表名对数时
    # 对不上，界面上这份值来源就挂不到表上。
    body.append(el("dataTemplateField", {
        "id": new_id(),
        "templateId": tpl_id,
        "name": ds_table,
        "label": target.label or target.code,
        "objName": ds_table,
    }, indent=2))

    # 其后：需要「选择控件 + 候选值」的列各一条。过滤列也写一条——
    # 设计器的过滤条件面板就是按这些列选字段的，缺了它过滤条件选不出来。
    picker_cols: list = []
    if rules is not None:
        # 有规则时按**规则里的列**出 dataTemplateField：设计器的过滤条件面板
        # 就是按这些列选字段的，只看 ds.filter_target 的话规则里的列选不出来。
        for rule in rules:
            if rule.field_source != "formField":
                continue      # SQL 片段没有「目标列」，出不了候选值
            col = target.field(rule.field)
            if col is None or not col.needs_picker():
                continue
            if all(col.column != c.column for c in picker_cols):
                picker_cols.append(col)
    else:
        filter_field = target.field(ds.filter_target) if ds.filter_target else None
        if filter_field is not None and filter_field.needs_picker():
            picker_cols.append(filter_field)
    for col in results:
        if col.needs_picker() and all(col.column != c.column for c in picker_cols):
            picker_cols.append(col)
    for col in picker_cols:
        attr = {
            "id": new_id(),
            "templateId": tpl_id,
            "name": col.column,
            "label": col.label or col.code,
            "objName": ds_table,
            "fieldType": "select",
            "fieldOptions": json_attr(col.picker_options(target.code)),
        }
        if col.sn:
            attr["sn"] = col.sn
        body.append(el("dataTemplateField", attr, indent=2))

    tpl_attrs = {
        "id": new_id(),
        "templateId": tpl_id,
        "resultColumns": json_attr([_result_column(target, f) for f in results]),
        "attrs": json_attr({"sqlOptimize": True, "toRepeat": True}),
    }
    if rules:
        # 有规则（哪怕只有一条）：单条件组 + AND/OR。
        # 样本里 filterConditions 在 resultColumns 之前。
        tpl_attrs = {
            "id": tpl_attrs["id"],
            "templateId": tpl_id,
            "filterConditions": json_attr(_filter_conditions_rules(ds, rules)),
            "resultColumns": tpl_attrs["resultColumns"],
            "attrs": tpl_attrs["attrs"],
        }
    elif filt is not None:
        # 样本里 filterConditions 在 resultColumns 之前
        tpl_attrs = {
            "id": tpl_attrs["id"],
            "templateId": tpl_id,
            "filterConditions": json_attr(_filter_conditions(ds, filt)),
            "resultColumns": tpl_attrs["resultColumns"],
            "attrs": tpl_attrs["attrs"],
        }
    body.append(wrap("dataTemplateTpl", [el("tenantId", "", tenant, indent=3)],
                     tpl_attrs, indent=2))

    # 同一份 XML 里表名只有一个真相：dataSet.from、首条表名行、各列的 objName
    # 都用 ds_table（物理表），否则设计器按表名对数时会认为自己挂错表。
    # dataSet 的 key/name 跟着 datasetKey 走（= 目标对象编码 / 对象名），与
    # dataTemplateDef.datasetKey 是同一个值——样本 005：
    # <dataTemplateDef datasetKey="project"> + <dataSet key="project" name="项目" from="pp_project">。
    # 写成 ds.key/ds.name 的话，两条选择器会各自声明一份不同 key 的 dataSet，
    # 而外键指向的 project 谁也不认，导入后这份选择器取不到数。
    body.append(_dataset_element(snip, key=object_code,
                                 name=target.label or object_code,
                                 table=ds_table, tenant=tenant))

    xml = "\n".join([
        DECL_STANDALONE,
        "<dataTemplate>",
        "  <dataTemplateDefs>",
        *body,
        "  </dataTemplateDefs>",
        "</dataTemplate>",
    ]) + "\n"
    return xml, notices
