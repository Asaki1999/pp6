"""打包：zip 目录结构、条目编号、包名、模块过滤。

包结构错了导入时直接报「缺少业务类型目录」，所以这一层断言最死：
顶层只能是 bo/ form/ data_template/ 这类英文目录，且每条都是裸 XML。
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime

from pp6kit import builder, spec as S, webui
from tests._harness import (case, field, pick, texts, unzip, xlsx, xml_ok)

ALLOWED_TOP = {"bo", "form", "data_template", "workflow", "filter"}


def build(sheets: dict, codes: list[str] | None = None):
    return webui.build_zip(xlsx(sheets), codes=codes)


def one_form_package() -> dict:
    return {
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [field("contract", "名称", "字符串")],
        S.S_FORM: [{"表单key": "create_contract", "表单名称": "新建合同",
                    "对象编码": "contract", "表单类型": "新建表单"}],
        S.S_FORMFIELD: [{"表单key": "create_contract", "字段编码": "mingCheng",
                         "显示标签": "名称", "控件类型": "text"}],
    }


@case("BLD01", "builder", "包顶层是英文业务类型目录", "P0",
      ["bo/ form/ data_template/", "中文目录会被服务端当成同步类型而失败"])
def _():
    body, _ = build(one_form_package())
    tops = {n.split("/")[0] for n in unzip(body)}
    assert tops <= ALLOWED_TOP, tops
    assert "bo" in tops


@case("BLD02", "builder", "条目名按 001/002 连续编号", "P0",
      ["服务端按序号排序导入", "跳号不影响但会让人以为漏了"])
def _():
    body, _ = build(one_form_package())
    names = sorted(unzip(body))
    # 序号是**生成顺序**（bo → form → list → data_template），
    # 不是按目录名字典序，所以这里只要求「1..N 各出现一次」，
    # 不再按 names 的字典序去比（bo/data_template/form 排序会把两边打乱）。
    nums = [int(m.group(1)) for n in names
            if (m := re.match(r"\w+/(\d+)-", n))]
    assert sorted(nums) == list(range(1, len(nums) + 1)), names


@case("BLD03", "builder", "包内每个 XML 都能解析", "P0",
      ["坏一个整包导入失败"])
def _():
    body, _ = build(one_form_package())
    for name, text in texts(body).items():
        xml_ok(text)


@case("BLD04", "builder", "包名带业务名与日期", "P1",
      ["合同-导入包-20261112.zip", "一天多个包也能分辨"])
def _():
    _, name = build(one_form_package())
    assert name.endswith(".zip")
    assert "合同" in name
    assert datetime.now().strftime("%Y%m%d") in name


@case("BLD05", "builder", "只选业务对象时不带表单", "P0",
      ["用户想分步导入", "codes 过滤必须生效"])
def _():
    body, _ = build(one_form_package(), codes=["bo"])
    names = list(unzip(body))
    assert names == ["bo/001-contract.xml"], names


@case("BLD06", "builder", "只选表单时不带业务对象，但新建+详情两张都要出", "P0",
      ["codes=form", "单新建表单的包自动补详情表单"])
def _():
    body, _ = build(one_form_package(), codes=["form"])
    names = list(unzip(body))
    assert all(n.startswith("form/") for n in names), names
    assert any("create" in n for n in names), names
    assert any("details" in n for n in names), names


@case("BLD07", "builder", "列表进 data_template 目录", "P0",
      ["目录名决定导入到哪个模块"])
def _():
    body, _ = build({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [field("contract", "名称", "字符串")],
        S.S_LIST: [{"列表key": "contract_list", "列表名称": "合同列表",
                    "对象编码": "contract", "显示字段": "mingCheng"}],
    })
    names = list(unzip(body))
    assert any(n.startswith("data_template/") and "contract_list" in n for n in names), names


@case("BLD08", "builder", "数据集进 data_template 目录", "P1",
      ["下拉取数来源"])
def _():
    body, _ = build({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [field("contract", "名称", "字符串")],
        S.S_DATASET: [{"数据集key": "ds_contract", "数据集名称": "取合同",
                       "主表名": "pp_contract", "类型": "valueSource"}],
    })
    names = list(unzip(body))
    assert any(n.startswith("data_template/") for n in names), names


@case("BLD09", "builder", "同一对象的多个表单不撞条目名", "P1",
      ["create/detail 两张表", "撞名会覆盖丢文件"])
def _():
    body, _ = build({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [field("contract", "名称", "字符串")],
        S.S_FORM: [
            {"表单key": "create_contract", "表单名称": "新建合同",
             "对象编码": "contract", "表单类型": "新建表单"},
            {"表单key": "detail_contract", "表单名称": "合同详情",
             "对象编码": "contract", "表单类型": "详情表单"},
        ],
        S.S_FORMFIELD: [
            {"表单key": "create_contract", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
            {"表单key": "detail_contract", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
        ],
    })
    names = [n for n in unzip(body) if n.startswith("form/")]
    assert len(names) == 2, names
    assert len(set(names)) == 2


@case("BLD10", "builder", "包名过滤掉路径分隔符等非法字符", "P2",
      ["对象名里有 / 时不能把目录撑开"])
def _():
    assert "/" not in builder.safe_filename("项目/合同")
    assert "\\" not in builder.safe_filename("项目\\合同")


@case("BLD11", "builder", "生成报告列出包内清单", "P1",
      ["告诉用户先导 bo 再导 form", "报告进 X-Build-Report"])
def _():
    from pp6kit.webui import _zip_report

    body, name = build(one_form_package())
    report = _zip_report(body)
    assert report["counts"]["bo"] == 1, report["counts"]
    assert any(e["name"].startswith("bo/") for e in report.get("entries", [])), report.get("entries")


@case("BLD12", "builder", "存在校验错误时不出包", "P0",
      ["宁可不给包，也别给一份导不进去的包"])
def _():
    try:
        webui.build_zip(xlsx({
            S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "PP_Contract"}],
            S.S_FIELD: [field("contract", "名称", "字符串")],
        }))
    except ValueError as exc:
        assert "校验错误" in str(exc), exc
    else:
        raise AssertionError("校验有错还出了包")


@case("BLD13", "builder", "完全没有内容时不出包", "P1",
      ["空包导入会报无业务类型"])
def _():
    try:
        webui.build_zip(xlsx({S.S_BO: []}))
    except ValueError as exc:
        assert "没有" in str(exc) or "校验" in str(exc), exc
    else:
        raise AssertionError("空内容还出了包")


@case("BLD14", "builder", "包内没有空目录", "P2",
      ["空目录会被当成「有这类但没内容」"])
def _():
    body, _ = build(one_form_package())
    names = list(unzip(body))
    tops = {n.split("/")[0] for n in names}
    for top in tops:
        assert any(n.startswith(top + "/") for n in names), f"{top}/ 是空的"


@case("BLD15", "builder", "条目名只用小写英文与下划线", "P2",
      ["中文条目名在部分解压工具里乱码"])
def _():
    body, _ = build(one_form_package())
    for name in unzip(body):
        base = name.split("/")[-1].rsplit(".", 1)[0]
        stem = re.sub(r"^\d+-", "", base)
        assert re.match(r"^[a-z0-9_]+$", stem), name


@case("BLD16", "builder", "同步包只出普通对象，流程对象单独一包", "P0",
      ['同步包不含 mode="workflow" 的对象',
       "流程对象包只含流程对象",
       "两包各自带自己的表单，包名能区分"])
def _():
    """用户 2026-11-14 的要求：流程对象从同步包挪到「流程定义」工作区。

    在此之前所有对象混在一个包里，流程对象要额外配流程 XML，
    导起来得分两步找东西；分两包后各自成套。
    """
    sheets = {
        S.S_BO: [
            {"对象名称": "合同", "对象编码": "contract",
             "物理表名": "pp_contract", "流程驱动": "是"},
            {"对象名称": "供应商", "对象编码": "supplier",
             "物理表名": "pp_supplier", "流程驱动": "否"},
        ],
        S.S_FIELD: [field("contract", "名称", "字符串"),
                    field("supplier", "名称", "字符串")],
        S.S_FORM: [
            {"表单key": "create_contract", "表单名称": "新建合同",
             "对象编码": "contract", "表单类型": "新建表单"},
            {"表单key": "create_supplier", "表单名称": "新建供应商",
             "对象编码": "supplier", "表单类型": "新建表单"},
        ],
        S.S_FORMFIELD: [
            {"表单key": "create_contract", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
            {"表单key": "create_supplier", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
        ],
    }
    data = xlsx(sheets)

    plain, plain_name = webui.build_zip(data, ["bo", "form"], object_scope="plain")
    wf, wf_name = webui.build_zip(data, ["bo", "form"], object_scope="workflow")

    plain_bos = {n: t for n, t in texts(plain).items() if n.startswith("bo/")}
    wf_bos = {n: t for n, t in texts(wf).items() if n.startswith("bo/")}
    assert len(plain_bos) == 1 and "code=\"supplier\"" in next(iter(plain_bos.values()))
    assert 'mode="normal"' in next(iter(plain_bos.values()))
    assert len(wf_bos) == 1 and "code=\"contract\"" in next(iter(wf_bos.values()))
    assert 'mode="workflow"' in next(iter(wf_bos.values()))

    # 表单跟着对象走：两包都不该出现对方的表单
    plain_forms = [n for n in unzip(plain) if n.startswith("form/")]
    wf_forms = [n for n in unzip(wf) if n.startswith("form/")]
    assert plain_forms and all("supplier" in n for n in plain_forms), plain_forms
    assert wf_forms and all("contract" in n for n in wf_forms), wf_forms

    assert "流程对象" in wf_name and "流程对象" not in plain_name, (plain_name, wf_name)


@case("BLD17", "builder", "只有流程对象时同步包给出明确指引而不是空包", "P1",
      ["400 说明去「流程定义」导出", "同一份表走 workflow 能出包"])
def _():
    sheets = {
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract",
                  "物理表名": "pp_contract", "流程驱动": "是"}],
        S.S_FIELD: [field("contract", "名称", "字符串")],
    }
    try:
        webui.build_zip(xlsx(sheets), ["bo"], object_scope="plain")
    except ValueError as exc:
        assert "流程模式" in str(exc), exc
    else:
        raise AssertionError("全是流程对象时同步包不该出包")

    body, _ = webui.build_zip(xlsx(sheets), ["bo"], object_scope="workflow")
    assert pick(body, "bo/").count("<tns:bodefentity") == 1


def _renamed_package() -> dict:
    """反解「项目立项信息」包后只改了对象名/编码，表单列表仍是旧 key。"""
    return {
        S.S_BO: [{"对象名称": "项目测试 1115", "对象编码": "project_test_1115",
                  "物理表名": "pp_project_test_1115"}],
        S.S_FIELD: [field("project_test_1115", "名称", "字符串")],
        S.S_FORM: [{"表单key": "create_project_create", "表单名称": "新建项目立项信息",
                    "对象编码": "project_test_1115", "表单类型": "新建表单"}],
        S.S_FORMFIELD: [{"表单key": "create_project_create", "字段编码": "mingCheng",
                         "显示标签": "名称", "控件类型": "text"}],
        S.S_LIST: [{"列表key": "project_create_list", "列表名称": "项目立项信息列表",
                    "对象编码": "project_test_1115", "显示字段": "mingCheng"}],
    }


@case("BLD18", "builder", "反解改编码后表单列表 key 归位到新对象", "P0",
      ["真实库实测：旧 key 会覆盖线上同名模板", "列表页按新对象取模板报未找到"])
def _():
    body, _ = build(_renamed_package())
    names = list(unzip(body))
    assert any(n.startswith("form/") and "create_project_test_1115" in n for n in names), names
    assert any(n.startswith("data_template/") and "project_test_1115_list" in n for n in names), names
    all_text = "\n".join(texts(body).values())
    assert 'key="create_project_test_1115"' in all_text
    assert 'key="project_test_1115_list"' in all_text
    assert 'name="新建项目测试 1115"' in all_text
    assert 'name="项目测试 1115列表"' in all_text
    assert "create_project_create" not in all_text, "表单旧 key 还留在 XML 里"
    assert "project_create_list" not in all_text, "列表旧 key 还留在 XML 里"
    assert "项目立项信息" not in all_text, "骨架对象的显示名还留在包里"


@case("BLD19", "builder", "key 归位不误伤同对象修订与自定义短 key", "P0",
      ["BO25 的原地更新语义不能被打破", "cs / fxcs 这类短 key 一律不动"])
def _():
    from pp6kit import model as M

    normal, _ = build(one_form_package())
    assert any("create_contract" in n for n in unzip(normal)), list(unzip(normal))

    bo = M.Bo(code="contract", name="合同", tbl_name="pp_contract")
    f = M.Form(key="create_contract", name="新建合同", bo_code="contract")
    short = M.ListDef(key="fxcs", name="测试", bo_code="contract")
    proj = M.Project(bos=[bo], forms=[f], lists=[short])
    assert builder.normalize_derived_keys(proj) == []
    assert (f.key, short.key) == ("create_contract", "fxcs")

    # 多对象包：key 指向的编码是本包另一个对象，不算骨架残留
    a = M.Bo(code="project_create", name="项目立项信息", tbl_name="pp_project_create")
    b = M.Bo(code="supplier", name="供应商", tbl_name="pp_supplier")
    lst = M.ListDef(key="project_create_list", name="项目立项信息列表", bo_code="project_create")
    proj2 = M.Project(bos=[a, b], lists=[lst])
    assert builder.normalize_derived_keys(proj2) == []
    assert lst.key == "project_create_list"


@case("BLD20", "builder", "key 归位时所有外键引用与 exist 标记同步", "P0",
      ["漏改 form_key 会让控件/规则找不到表单", "留着 exist_id 会覆盖线上旧对象"])
def _():
    from pp6kit import model as M

    bo = M.Bo(code="project_test_1115", name="项目测试 1115",
              tbl_name="pp_project_test_1115", exist_id="1444049045910720512",
              options={"formKey": "create_project_create",
                       "tree": '{"formKey":"create_project_create","idKey":"id"}'})
    f = M.Form(key="create_project_create", name="新建项目立项信息",
              bo_code=bo.code, kind=M.FORM_CREATE, exist_key="old-id",
              fields=[M.FormField(form_key="create_project_create", name="mingCheng",
                                 label="名称", field_type="text")],
              hide_rules=[M.HideRule(form_key="create_project_create",
                                     target="mingCheng", source="zhuangTai")])
    lst = M.ListDef(key="project_create_list", name="项目立项信息列表",
                    bo_code=bo.code, exist_key="old-id")
    proj = M.Project(
        bos=[bo], forms=[f], lists=[lst],
        form_scripts={"create_project_create": "return 1;"},
        workflows=[M.Workflow(name="立项流程", bo_code=bo.code,
                              nodes=[M.WfNode(wf="立项流程", name="开始",
                                              form_key="create_project_create")])],
    )
    notes = builder.normalize_derived_keys(proj)
    assert notes and any("project_create" in n for n in notes)
    new_key = "create_project_test_1115"
    assert f.key == new_key and f.name == "新建项目测试 1115"
    assert lst.key == "project_test_1115_list" and lst.name == "项目测试 1115列表"
    assert f.fields[0].form_key == new_key
    assert f.hide_rules[0].form_key == new_key
    assert proj.form_scripts == {new_key: "return 1;"}
    assert bo.options["formKey"] == new_key
    assert "create_project_create" not in bo.options["tree"]
    assert proj.workflows[0].nodes[0].form_key == new_key
    assert bo.exist_id == "" and f.exist_key == "" and lst.exist_key == ""


@case("BLD21", "builder", "列表的「新建」按钮默认不绑权限项", "P0",
      ["permission_key 留空（否则导入后系统里凭空多一个权限项）",
       "cascade_configuration.formKey 仍指向新表单",
       "permission_object_type 仍是对象编码"])
def _():
    import json

    from pp6kit import gen_tpl, model as M

    bo = M.Bo(code="project_test_1115", name="项目测试 1115",
              tbl_name="pp_project_test_1115")
    form_key = "create_project_test_1115"
    # 骨架里「新建」按钮的样子：custom + 绑了一个权限项 + 级联打开某个表单。
    # 两个都写死成旧模板的值，模拟「照抄样例」的场景。
    raw = json.dumps({
        "function_buttons": [
            {"button_type": "export", "label": "导出", "code": "export",
             "permission_object_type": "old_obj", "permission_key": "old_export"},
        ],
        "toolbar_buttons": [
            {"button_type": "custom", "label": "新建项目", "code": "custom",
             "permission_object_type": "old_obj", "permission_key": "project_create",
             "enabledCascade": True,
             "cascade_configuration": {"type": "form", "formKey": "create_project",
                                       "boKey": ""}},
            {"button_type": "batchModify", "label": "批量编辑", "code": "batchModify"},
        ],
    }, ensure_ascii=False)

    out = json.loads(gen_tpl._patch_buttons(raw, bo, form_key))

    create_btn = out["toolbar_buttons"][0]
    assert create_btn["permission_key"] == "", \
        "「新建」按钮还绑着权限项：导入后系统里会凭空多出一个权限项"
    assert create_btn["permission_object_type"] == bo.code, \
        "按钮挂哪个对象被改坏了（与权限项是两件事，必须继续写对象编码）"
    cfg = create_btn["cascade_configuration"]
    assert cfg["formKey"] == form_key, "「新建」按钮打开的表单没跟着换成新 key"
    assert cfg["boKey"] == "id", "级联打开表单的 boKey 不再固定为 id"

    # 系统内置按钮（非 custom）不该被塞权限项，也不该被清成空串
    assert "permission_key" not in out["toolbar_buttons"][1]
    # 功能按钮：同样只写归属、不带权限项（原有行为不能回退）
    fn_btn = out["function_buttons"][0]
    assert fn_btn["permission_object_type"] == bo.code
    assert "permission_key" not in fn_btn, "功能按钮又被塞回了 permission_key"


@case("BLD22", "builder", "列表「新建」按钮的文案跟着对象走，不沿用样例的「新建项目」", "P0",
      ["骨架来自项目列表，照抄会让合同/采购/会议的列表都挂着「新建项目」",
       "按钮文案 = 新建表单的名字（新建采购申请）",
       "grid / board / gantt / chart 四个视图都要改，缺一个就露馅"])
def _():
    import json
    import xml.etree.ElementTree as ET

    body, _ = build({
        S.S_BO: [{"对象名称": "采购申请", "对象编码": "purchase",
                  "物理表名": "pp_purchase"}],
        S.S_FIELD: [
            field("purchase", "名称", "字符串"),
            field("purchase", "状态", "选项", 选项值="待审批,已通过,已驳回"),
            field("purchase", "开始日期", "日期"),
            field("purchase", "截止日期", "日期"),
        ],
        S.S_FORM: [{"表单key": "create_purchase", "表单名称": "新建采购申请",
                    "对象编码": "purchase", "表单类型": "新建表单"}],
        S.S_FORMFIELD: [
            {"表单key": "create_purchase", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
        ],
        S.S_LIST: [{"列表key": "purchase_list", "列表名称": "采购申请列表",
                    "对象编码": "purchase", "视图类型": "grid,board,gantt,chart"}],
    })

    labels: list[str] = []
    for name, text in texts(body).items():
        if not name.startswith("data_template/"):
            continue
        for node in ET.fromstring(text).iter():
            raw = node.get("functionButtons")
            if not raw:
                continue
            for btn in json.loads(raw).get("toolbar_buttons", []):
                if btn.get("button_type") == "custom":
                    labels.append(btn.get("label") or "")

    assert labels, "列表里一个工具栏「新建」按钮都没生成"
    assert set(labels) == {"新建采购申请"}, \
        f"「新建」按钮文案没跟着对象走，实际：{sorted(set(labels))}"
    assert "新建项目" not in "".join(texts(body).values()), \
        "产物里还残留着样例的项目文案"


@case("BLD23", "builder", "列表「更多」菜单与扩展列不再照抄项目样例", "P0",
      ["扩展列（项目类型/阶段/经理/部门）指向 pp_project，必须去掉",
       "参数配置指向 project_config_dev1、导入指向 project_import_validation_form，包里没有就该消失",
       "导出列 = 当前显示列，不是样例的 12 个项目字段",
       "edit_buttons 的繁体「關閉」统一成「关闭」"])
def _():
    import json
    import xml.etree.ElementTree as ET

    body, _ = build({
        S.S_BO: [{"对象名称": "采购申请", "对象编码": "purchase",
                  "物理表名": "pp_purchase"}],
        S.S_FIELD: [
            field("purchase", "名称", "字符串"),
            field("purchase", "状态", "选项", 选项值="待审批,已通过"),
            field("purchase", "开始日期", "日期"),
            field("purchase", "截止日期", "日期"),
        ],
        S.S_FORM: [{"表单key": "create_purchase", "表单名称": "新建采购申请",
                    "对象编码": "purchase", "表单类型": "新建表单"}],
        S.S_FORMFIELD: [
            {"表单key": "create_purchase", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
        ],
        S.S_LIST: [{"列表key": "purchase_list", "列表名称": "采购申请列表",
                    "对象编码": "purchase", "视图类型": "grid,board,gantt,chart"}],
    })

    all_xml = "".join(texts(body).values())
    for junk in ("pp_project", "專案", "project_config_dev1",
                 "project_import_validation_form", "项目类型", "项目经理"):
        assert junk not in all_xml, f"产物里还残留样例的 {junk}"

    tpl_nodes = [n for name, text in texts(body).items()
                 if name.startswith("data_template/")
                 for n in ET.fromstring(text).iter("dataTemplateTpl")]
    assert tpl_nodes, "包里没有列表模板"

    saw_export = saw_more = False
    for node in tpl_nodes:
        assert not node.get("extColumns"), "扩展列还留着（指向别人的表）"
        attrs = json.loads(node.get("attrs") or "{}")
        assert "tooltip_field" not in attrs, "甘特悬浮提示还挂着项目字段"
        cfg = json.loads(node.get("functionButtons") or "{}")
        assert "關閉" not in [b.get("label") for b in cfg.get("edit_buttons", [])], \
            "编辑态按钮还是繁体「關閉」"
        for btn in cfg.get("toolbar_buttons", []):
            if btn.get("button_type") != "more":
                continue
            saw_more = True
            menus = btn.get("menus", [])
            assert menus, "「更多」一项菜单都不剩了，按钮本身也该收掉"
            kinds = {m.get("button_type") for m in menus}
            labels = {m.get("label") for m in menus}
            assert "参数配置" not in labels, "「参数配置」还指向样例的配置表单"
            assert "import" not in kinds, "包里没有导入专用表单，导入菜单不该留"
            for m in menus:
                if m.get("button_type") == "export":
                    saw_export = True
                    fields = (m.get("exportColumns") or {}).get("fields") or []
                    names = {f.get("objName") for f in fields}
                    assert names <= {"pp_purchase"}, f"导出列指向别的表：{names}"
                    assert fields, "导出列被清空了"

    assert saw_more and saw_export, "更多菜单/导出按钮没生成"


@case("BLD24", "builder", "有导入专用表单时，「导入」菜单接到本对象上", "P1",
      ["importFormKey 指向本包的导入专用表单",
       "导入模板文件名跟对象名走",
       "去重字段用系统必备的 name（样例是 code，新对象不一定有）"])
def _():
    import json
    import xml.etree.ElementTree as ET

    body, _ = build({
        S.S_BO: [{"对象名称": "采购申请", "对象编码": "purchase",
                  "物理表名": "pp_purchase"}],
        S.S_FIELD: [field("purchase", "名称", "字符串")],
        S.S_FORM: [
            {"表单key": "create_purchase", "表单名称": "新建采购申请",
             "对象编码": "purchase", "表单类型": "新建表单"},
            {"表单key": "import_purchase", "表单名称": "导入专用_采购申请",
             "对象编码": "purchase", "表单类型": "导入专用表单"},
        ],
        S.S_FORMFIELD: [
            {"表单key": "create_purchase", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
            {"表单key": "import_purchase", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
        ],
        S.S_LIST: [{"列表key": "purchase_list", "列表名称": "采购申请列表",
                    "对象编码": "purchase", "视图类型": "grid"}],
    })

    imp = None
    for name, text in texts(body).items():
        if not name.startswith("data_template/"):
            continue
        for node in ET.fromstring(text).iter("dataTemplateTpl"):
            for btn in json.loads(node.get("functionButtons") or "{}").get("toolbar_buttons", []):
                for menu in btn.get("menus", []) or []:
                    if menu.get("button_type") == "import":
                        imp = menu
    assert imp is not None, "包里明明有导入专用表单，导入菜单却没了"
    assert imp["importFormKey"] == "import_purchase", "导入校验表单没接到本对象"
    assert imp["importExcelFileName"] == "导入采购申请模板"
    assert imp["importUniqueFieldsName"] == "name", "去重字段还是样例的 code"
    assert imp["permission_object_type"] == "purchase"


@case("BLD25", "builder", "级联详情真的能点开：列级联补齐原生键，看板不再跳项目页", "P0",
      ["原生可点击列带 enabledCascade / triggerEvent，缺了有的前端不渲染成链接",
       "cascade_configuration 少了 inheritanceFormSetting / pkValue，导入后 casadeFields 会被清空",
       "看板模板级 cascade_configuration 原样照抄项目看板的 /project/projectLayout/，点卡片跳到别人的项目页",
       "表单的 moreBtn 是悬浮「更多」按钮，和底部按钮重复，原生新建表单没有它"])
def _():
    import json
    import xml.etree.ElementTree as ET

    body, _ = build({
        S.S_BO: [{"对象名称": "采购申请", "对象编码": "purchase",
                  "物理表名": "pp_purchase"}],
        S.S_FIELD: [
            field("purchase", "名称", "字符串"),
            field("purchase", "状态", "选项", 选项值="待审批,已通过"),
            field("purchase", "开始日期", "日期"),
            field("purchase", "截止日期", "日期"),
        ],
        S.S_FORM: [{"表单key": "create_purchase", "表单名称": "新建采购申请",
                    "对象编码": "purchase", "表单类型": "新建表单"}],
        S.S_FORMFIELD: [
            {"表单key": "create_purchase", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
        ],
        S.S_LIST: [{"列表key": "purchase_list", "列表名称": "采购申请列表",
                    "对象编码": "purchase", "视图类型": "grid,board",
                    "级联详情字段": "name"}],
    })

    all_xml = "".join(texts(body).values())
    assert "/project/projectLayout/" not in all_xml, \
        "看板还挂着样例项目的页面地址"
    assert '"moreBtn"' not in all_xml, "表单还留着悬浮「更多」按钮（和底部按钮重复）"

    saw_col = saw_board = False
    for name, text in texts(body).items():
        if name.startswith("data_template/"):
            for node in ET.fromstring(text).iter("dataTemplateTpl"):
                attrs = json.loads(node.get("attrs") or "{}")
                view = attrs.get("template_renderview_type")
                casc = attrs.get("cascade_configuration") or {}
                if view == "board":
                    assert casc.get("type") == "form", "看板卡片没有绑详情表单"
                    assert casc.get("formKey") == "purchase_details"
                    assert casc.get("casadeFields"), "看板级联没带行主键映射"
                    saw_board = True
                for col in json.loads(node.get("displayColumns") or "[]"):
                    cfg = col.get("cascade_configuration")
                    if not cfg:
                        continue
                    saw_col = True
                    assert col.get("enabledCascade") is True, \
                        "级联列缺 enabledCascade，可能渲染不出可点的链接"
                    assert col.get("triggerEvent") == "font"
                    assert cfg["formKey"] == "purchase_details"
                    assert cfg["inheritanceFormSetting"] is True, \
                        "缺 inheritanceFormSetting，导入后 casadeFields 会被清空"
                    assert cfg["pkValue"] == "id_"
                    assert cfg["casadeFields"] == [
                        {"key": "id", "value": "name_", "valueType": "bo"}]

    assert saw_col and saw_board, "级联详情/看板配置没生成"


@case("BLD26", "builder", "级联字段不在显示字段里时自动补一列，不让「选了却不生效」", "P1",
      ["用户只填了「级联详情字段」、没把它写进「显示字段」，以前只记 notice 就跳过",
       "级联必须有一列可点：自动补到第一列并带上 cascade_configuration",
       "补出来的列不能丢 label/objName，否则列表显示空白表头"])
def _():
    import json
    import xml.etree.ElementTree as ET

    body, _ = build({
        S.S_BO: [{"对象名称": "采购申请", "对象编码": "purchase",
                  "物理表名": "pp_purchase"}],
        S.S_FIELD: [
            field("purchase", "名称", "字符串"),
            field("purchase", "状态", "选项", 选项值="待审批,已通过"),
            field("purchase", "开始日期", "日期"),
            field("purchase", "截止日期", "日期"),
        ],
        S.S_FORM: [{"表单key": "create_purchase", "表单名称": "新建采购申请",
                    "对象编码": "purchase", "表单类型": "新建表单"}],
        S.S_FORMFIELD: [
            {"表单key": "create_purchase", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
        ],
        S.S_LIST: [{"列表key": "purchase_list", "列表名称": "采购申请列表",
                    "对象编码": "purchase", "视图类型": "grid",
                    "显示字段": "状态,开始日期", "级联详情字段": "name"}],
    })

    first = None
    for name, text in texts(body).items():
        # data_template/ 下现在有两类：列表模板 + 值来源（值来源没有
        # displayColumns）。这里只取列表那一份，按 key 认，别按「最后一个」。
        if not name.startswith("data_template/") or 'key="purchase_list"' not in text:
            continue
        node = next(ET.fromstring(text).iter("dataTemplateTpl"))
        cols = json.loads(node.get("displayColumns") or "[]")
        first = cols[0]
    assert first is not None, "没有列表模板"
    assert first["name"] == "name_", "级联列没补到第一列"
    assert first["label"] == "名称" and first["objName"] == "pp_purchase"
    assert (first.get("cascade_configuration") or {}).get("formKey") == "purchase_details"


@case("BLD27", "builder", "按对象勾选出包：连带条目跟着对象走，编码不存在直接报错", "P0",
      ["slice_by_objects 只留勾选对象及其表单/列表/数据集/流程/表单脚本",
       "编码不在本份 Excel 里 → 抛错，不静默丢",
       "slice_by_mode 行为未变：普通侧一律不带流程定义"])
def _():
    from pp6kit.builder import slice_by_mode, slice_by_objects
    from pp6kit.model import (Bo, BoField, DataSet, Form, FormField, ListDef,
                              Project, Workflow)

    proj = Project()
    a = Bo(code="alpha", name="甲对象", tbl_name="pp_alpha")
    a.fields.append(BoField(bo_code="alpha", code="name", name="名称",
                            type_new="varchar", sn=1))
    b = Bo(code="beta", name="乙对象", tbl_name="pp_beta", flow_driven=True)
    b.fields.append(BoField(bo_code="beta", code="name", name="名称",
                            type_new="varchar", sn=1))
    proj.bos = [a, b]
    fa = Form(key="create_alpha", name="新建甲", bo_code="alpha")
    fa.fields.append(FormField(form_key="create_alpha", name="name",
                                 label="名称", field_type="text"))
    fb = Form(key="create_beta", name="新建乙", bo_code="beta")
    proj.forms = [fa, fb]
    proj.lists = [ListDef(key="alpha_list", name="甲列表", bo_code="alpha"),
                  ListDef(key="beta_list", name="乙列表", bo_code="beta")]
    # 一个按物理表名写、一个按对象编码写：两种写法都要跟着对象走
    proj.datasets = [DataSet(key="alpha_value", name="甲值来源", from_table="pp_alpha"),
                     DataSet(key="beta_value", name="乙值来源", from_table="beta")]
    proj.workflows = [Workflow(name="乙流程", bo_code="beta")]
    proj.form_scripts = {"create_alpha": "alert(1)", "create_beta": "alert(2)"}

    got = slice_by_objects(proj, ["alpha"])
    assert [x.code for x in got.bos] == ["alpha"]
    assert [f.key for f in got.forms] == ["create_alpha"]
    assert [x.key for x in got.lists] == ["alpha_list"]
    assert [d.key for d in got.datasets] == ["alpha_value"], got.datasets
    assert got.workflows == [], "普通对象不该带流程定义"
    assert set(got.form_scripts) == {"create_alpha"}

    # 编码不存在 → 抛错，绝不静默丢
    try:
        slice_by_objects(proj, ["alpha", "gamma"])
        raise AssertionError("编码不存在时没有抛错")
    except ValueError as exc:
        assert "gamma" in str(exc), str(exc)

    # slice_by_mode 对外行为不变：普通侧不带流程，流程侧带
    plain = slice_by_mode(proj, False)
    assert [x.code for x in plain.bos] == ["alpha"]
    assert plain.workflows == [], "普通侧被公共函数带上了流程定义"
    flow = slice_by_mode(proj, True)
    assert [x.code for x in flow.bos] == ["beta"]
    assert [w.name for w in flow.workflows] == ["乙流程"]


@case("BLD28", "builder", "引用未勾选对象必须被扫出来（字段/父对象/控件/数据集/值来源）", "P0",
      ["切片前扫，切片后数据集已被静默过滤就什么都看不见",
       "五类引用各出一条，指名道姓",
       "被切掉的对象自己的引用不算"])
def _():
    from pp6kit.builder import dangling_object_refs
    from pp6kit.model import (Bo, BoField, DataSet, Form, FormField, Project)

    proj = Project()
    keep = Bo(code="alpha", name="甲对象", tbl_name="pp_alpha", parent_obj="beta")
    keep.fields.append(BoField(bo_code="alpha", code="refBeta", name="关联乙",
                               type_new="object", object_type="beta", sn=1))
    drop = Bo(code="beta", name="乙对象", tbl_name="pp_beta")
    drop.fields.append(BoField(bo_code="beta", code="refAlpha", name="关联甲",
                               type_new="object", object_type="alpha", sn=1))
    proj.bos = [keep, drop]
    form = Form(key="create_alpha", name="新建甲", bo_code="alpha")
    form.fields.append(FormField(form_key="create_alpha", name="refBeta",
                                 label="关联乙", field_type="linkdata",
                                 value_source="beta"))
    proj.forms = [form]
    proj.datasets = [DataSet(key="beta_value", name="乙值来源", from_table="pp_beta")]

    got = dangling_object_refs(proj, {"beta"})
    kinds = {e["kind"] for e in got}
    assert {"field", "parent", "dataset", "valueSource"} <= kinds, kinds
    assert all(e["target"] == "beta" for e in got), got
    # 被切掉的对象自己的引用不算
    assert not any(e["owner"] == "乙对象" for e in got), got
    # 数据集那一类必须在切片前就扫到（切片会把它静默过滤掉）
    assert any(e["kind"] == "dataset" and e["owner"] == "乙值来源" for e in got), got
    assert dangling_object_refs(proj, set()) == []


# ---------------------------------------------------------------- 级联类型（2026-12-24）
# 第二档「流程详情」：点列打开**系统自带**的流程详情弹窗（cascade type=flowDetail），
# 并在列表末尾追加一列隐藏的「流程实例」。默认仍是表单详情，老 Excel 出包逐字节不变。

def _flow_sheets(detail_type: str = "流程详情", columns: str = "",
                 views: str = "grid", detail_field: str = "name") -> dict:
    row = {"列表key": "purchase_list", "列表名称": "采购申请列表",
           "对象编码": "purchase", "视图类型": views,
           "级联详情字段": detail_field}
    if columns:
        row["显示字段"] = columns
    if detail_type:
        row["级联类型"] = detail_type
    return {
        S.S_BO: [{"对象名称": "采购申请", "对象编码": "purchase",
                  "物理表名": "pp_purchase"}],
        S.S_FIELD: [
            field("purchase", "名称", "字符串"),
            field("purchase", "状态", "选项", 选项值="待审批,已通过"),
        ],
        S.S_FORM: [{"表单key": "create_purchase", "表单名称": "新建采购申请",
                    "对象编码": "purchase", "表单类型": "新建表单"}],
        S.S_FORMFIELD: [
            {"表单key": "create_purchase", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
        ],
        S.S_LIST: [row],
    }


def _list_columns(body: bytes) -> list[dict]:
    """出包结果里那张列表模板的 displayColumns。"""
    import json
    import xml.etree.ElementTree as ET

    for name, text in texts(body).items():
        if name.startswith("data_template/") and 'key="purchase_list"' in text:
            node = next(ET.fromstring(text).iter("dataTemplateTpl"))
            return json.loads(node.get("displayColumns") or "[]")
    raise AssertionError("包里没有 purchase_list 的列表模板")


def _list_text(body: bytes) -> str:
    for name, text in texts(body).items():
        if name.startswith("data_template/") and 'key="purchase_list"' in text:
            return text
    raise AssertionError("包里没有 purchase_list 的列表模板")


@case("BLD29", "builder", "流程详情档：列级联 type=flowDetail + 末尾追加隐藏的「流程实例」列", "P0",
      ["键集逐键对齐用户样本 data_template/001-domestic_product_application_list.xml",
       "不引用详情表单（formKey=null），用系统流程详情弹窗",
       "隐藏列固定在最后一列，fieldType/field_type=hidden",
       "级联列必须带 enabledCascade / triggerEvent，否则前端不渲染成可点的链接"])
def _():
    import json
    import re

    body, _ = build(_flow_sheets())
    cols = _list_columns(body)

    # ① 隐藏列：逐键照抄样本（objName/objLabel 换成本对象的）
    expected_hidden = {
        "field_options": {}, "fieldOptions": {},
        "columnsBackGround": {"allBackgroundColor": "", "allFontColor": "",
                              "fliter_conditon_config": [], "formFieldSource": "template"},
        "noRightStyle": "", "dataType": "varchar", "sortable": False,
        "label": "流程实例", "objName": "pp_purchase", "align": "left",
        "same": "N", "origLabel": "流程实例", "rights": [{"type": "all"}], "customSlot": "",
        "name": "process_instance_id_", "combinationType": "field",
        "colorCard": {"colorFrom": "current", "datasetKey": "",
                      "defaultBackgroundColor": "#dddddd", "colorField": ""},
        "fieldColor": "default", "field_type": "hidden", "fieldType": "hidden",
        "objLabel": "采购申请", "display_visible": True,
    }
    assert cols[-1] == expected_hidden, json.dumps(cols[-1], ensure_ascii=False)
    assert [c.get("name") for c in cols].count("process_instance_id_") == 1, \
        "隐藏列只能有一列"

    # ② 级联列：键集与值逐键对齐样本（id 是每次新生成的 7 位短 id）
    hit = [c for c in cols if c.get("cascade_configuration")]
    assert len(hit) == 1, [c.get("name") for c in hit]
    col = hit[0]
    assert col["name"] == "name_", col["name"]
    assert col.get("enabledCascade") is True and col.get("triggerEvent") == "font"
    cfg = col["cascade_configuration"]
    expected_cfg = {
        "bind_template_key": None, "formKey": None, "requiredMsg": "",
        "dataType": "edit", "boKey": "id", "zoom": True, "bpmnType": None,
        "inheritanceFormSetting": True, "templateId": None, "type": "flowDetail",
        "params": [], "url": None, "required": False, "openType": "dialog",
        "bind_bpmn_key": None, "casadeFields": [], "close": "topRight",
        "processInstanceIdField": "process_instance_id_", "bpmnValue": None,
    }
    assert set(cfg) == set(expected_cfg) | {"id"}, sorted(cfg)
    assert {k: v for k, v in cfg.items() if k != "id"} == expected_cfg, cfg
    assert re.fullmatch(r"[a-z0-9]{7}", cfg["id"]), cfg["id"]

    # ③ 整份列表 XML 里不得引用任何详情表单（formKey 全为空 / 没有 type=form 级联）
    import xml.etree.ElementTree as ET

    text = _list_text(body)
    assert "flowDetail" in text
    assert "purchase_details" not in text, "流程详情档不该引用只读详情表单"
    for node in ET.fromstring(text).iter("dataTemplateTpl"):
        view_cfg = json.loads(node.get("attrs") or "{}").get("cascade_configuration") or {}
        assert view_cfg.get("type") != "form", "视图级 cascade 被改写成了 type=form"
        assert not view_cfg.get("formKey"), view_cfg
        for c in json.loads(node.get("displayColumns") or "[]"):
            cfg = c.get("cascade_configuration") or {}
            assert cfg.get("type") != "form", c.get("name")
            assert not cfg.get("formKey"), c.get("name")


@case("BLD30", "builder", "表单详情档（留空 / 老 Excel 没这一列 / 写「表单详情」）出包逐字节相同", "P0",
      ["默认仍是表单详情：老 Excel 出包必须逐字节不变",
       "老工作簿没有「级联类型」这一列也照常能读",
       "不产生 flowDetail、不产生隐藏列"])
def _():
    import io

    from openpyxl import Workbook

    from tests._harness import norm_zip

    # 老工作簿：5_列表 的表头里**没有**「级联类型」这一列（改造前的 Excel）
    sheets = _flow_sheets(detail_type="")
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        cols = S.COLUMNS[name]
        index = {c.header: i for i, c in enumerate(cols)}
        ws = wb.create_sheet(name)
        keep = cols[:-1] if name == S.S_LIST else cols
        ws.append([c.header for c in keep])
        for item in rows:
            line = ["" for _ in keep]
            for header, value in item.items():
                if header in index and index[header] < len(line):
                    line[index[header]] = value
            ws.append(line)
    buf = io.BytesIO()
    wb.save(buf)
    old_body, _ = webui.build_zip(buf.getvalue())

    blank_body, _ = build(_flow_sheets(detail_type=""))
    form_body, _ = build(_flow_sheets(detail_type="表单详情"))

    assert norm_zip(old_body) == norm_zip(blank_body), "老 Excel（缺列）产物变了"
    assert norm_zip(blank_body) == norm_zip(form_body), "写「表单详情」与留空产物不一致"

    # 表单详情档：不出现 flowDetail，也没有任何隐藏列
    for body in (old_body, blank_body, form_body):
        text = _list_text(body)
        assert "flowDetail" not in text
        cols = _list_columns(body)
        assert not [c for c in cols
                    if c.get("fieldType") == "hidden" or c.get("field_type") == "hidden"]
        hit = [c for c in cols if c.get("cascade_configuration")]
        assert hit and hit[0]["cascade_configuration"]["type"] == "form"
        assert hit[0]["cascade_configuration"]["formKey"] == "purchase_details"


@case("BLD31", "builder", "用户自己把「流程实例」勾进显示字段：仍只有一列、强制 hidden、在末尾", "P1",
      ["隐藏列固定追加在最后一列",
       "已存在的同名列不重复追加，整列替换成隐藏形态",
       "不因为勾了它就多出一列可见的流程实例"])
def _():
    import json

    sheets = _flow_sheets(columns="mingCheng,processInstanceId")
    # 字段必须在对象里（validate 会拦「显示字段不存在」），用户手工定义一个同编码的
    sheets[S.S_FIELD].append(field("purchase", "流程实例", "字符串",
                                   字段编码="processInstanceId"))
    body, _ = build(sheets)
    cols = _list_columns(body)
    names = [c.get("name") for c in cols]
    assert names.count("process_instance_id_") == 1, names
    assert names[-1] == "process_instance_id_", names
    last = cols[-1]
    assert last["fieldType"] == "hidden" and last["field_type"] == "hidden"
    assert "displayName" not in last, json.dumps(last, ensure_ascii=False)
    assert last["same"] == "N"


def _list_views(body: bytes) -> dict:
    """出包结果里那张列表模板的 {视图类型: (attrs, displayColumns)}。"""
    import json
    import xml.etree.ElementTree as ET

    for name, text in texts(body).items():
        if name.startswith("data_template/") and 'key="purchase_list"' in text:
            out = {}
            for node in ET.fromstring(text).iter("dataTemplateTpl"):
                attrs = json.loads(node.get("attrs") or "{}")
                out[attrs.get("template_renderview_type")] = (
                    attrs, json.loads(node.get("displayColumns") or "[]"))
            return out
    raise AssertionError("包里没有 purchase_list 的列表模板")


def _export_fields(body: bytes) -> list[str]:
    """列表模板「更多 → 导出」菜单里预置的导出列名。"""
    import json
    import xml.etree.ElementTree as ET

    for name, text in texts(body).items():
        if name.startswith("data_template/") and 'key="purchase_list"' in text:
            for node in ET.fromstring(text).iter("dataTemplateTpl"):
                for btn in json.loads(node.get("functionButtons") or "{}") \
                        .get("toolbar_buttons", []):
                    for menu in btn.get("menus", []) or []:
                        if menu.get("button_type") == "export":
                            return [c.get("name") for c in
                                    (menu.get("exportColumns") or {}).get("fields") or []]
    raise AssertionError("列表模板里没有导出菜单")


@case("BLD32", "builder", "流程详情 + 看板：视图级死链接必须去掉，开关也关掉并出声", "P0",
      ["骨架只有 board 视图带视图级 cascade（type=router → /project/projectLayout/，"
       "那是项目对象的页面）且 attrs.enabledCascade=true",
       "流程详情档不挂详情表单 → 留着就是看板卡片跳到别人的项目页",
       "删掉 cascade 的同时把 enabledCascade 置 False，别留一个开着却没有目标的开关",
       "grid/gantt/chart 的视图级 cascade 骨架里是 null，不受影响；表单详情档一个字节不变"])
def _():
    body, _ = build(_flow_sheets(views="grid,board"))
    views = _list_views(body)
    assert set(views) == {"grid", "board"}, sorted(views)

    board_attrs, _cols = views["board"]
    assert "cascade_configuration" not in board_attrs, \
        "流程详情档的看板还留着指向项目页的视图级 cascade"
    assert board_attrs.get("enabledCascade") is False, \
        "cascade 删了但 enabledCascade 还开着"
    assert "/project/projectLayout/" not in _list_text(body), "包里还留着项目页地址"

    # grid 骨架里本来就没有视图级 cascade：不能凭空多出键
    grid_attrs, _ = views["grid"]
    assert "cascade_configuration" not in grid_attrs
    assert "enabledCascade" not in grid_attrs

    # 必须出声（否则用户不知道看板卡片为什么不跳了）
    res: dict = {}
    webui.build_zip(xlsx(_flow_sheets(views="grid,board")), result=res)
    report = res.get("report") or ""
    assert "看板视图：流程详情档不挂详情表单，视图级跳转已去掉" in report, report

    # 表单详情档：看板仍然绑详情表单（这段逻辑一个字节都不许动）
    form_body, _ = build(_flow_sheets(detail_type="表单详情", views="grid,board"))
    form_board, _ = _list_views(form_body)["board"]
    cfg = form_board.get("cascade_configuration") or {}
    assert cfg.get("type") == "form" and cfg.get("formKey") == "purchase_details", cfg


@case("BLD33", "builder", "隐藏的「流程实例」列不进「更多 → 导出」的导出列", "P0",
      ["exportColumns.fields 与 displayColumns 同源，隐藏列会被一起带进导出弹窗",
       "勾上就是 Excel 里多一列 36 位流程实例 id",
       "只滤 hidden 列，其余列原样、顺序不变；表单详情档本来没有 hidden 列 → 不受影响"])
def _():
    body, _ = build(_flow_sheets())
    cols = [c.get("name") for c in _list_columns(body)]
    assert cols[-1] == "process_instance_id_", cols

    exported = _export_fields(body)
    assert "process_instance_id_" not in exported, exported
    # 其余列原样、顺序不变（只少了那一列隐藏列）
    assert exported == [c for c in cols if c != "process_instance_id_"], exported

    # 表单详情档：没有 hidden 列 → 导出列与显示列完全一致
    form_body, _ = build(_flow_sheets(detail_type=""))
    form_cols = [c.get("name") for c in _list_columns(form_body)]
    assert _export_fields(form_body) == form_cols


@case("BLD34", "builder", "读表阶段的级联提示（认不出的级联类型 / 流程详情没填级联字段）出包时也要看得见", "P1",
      ["这两条原本只进 proj.auto_notes（/api/parse 可见），出包报告里没有 → 用户静默拿到没有级联的包",
       "走 ListDef.options 内部标记（不进 XML）由 gen_tpl 补进 notices，"
       "并经 res.warnings 进 result['notices']（X-Scope-Notices 通道），不只是报告字符串",
       "老工作簿 / 表单详情档没有这两条 → 报告与 result['notices'] 都不多出级联提示，XML 无 flowDetail"])
def _():
    msg1 = "列表 purchase_list: 选了流程详情但没填级联详情字段，已按不开级联处理"
    msg2 = "列表 purchase_list: 级联类型「随便写」认不出，已按表单详情处理"

    res: dict = {}
    body1, _ = webui.build_zip(
        xlsx(_flow_sheets(detail_type="流程详情", detail_field="")), result=res)
    assert msg1 in (res.get("report") or ""), res.get("report")
    assert msg1 in (res.get("notices") or []), res.get("notices")
    assert "flowDetail" not in _list_text(body1)
    assert "_reader_notices" not in _list_text(body1)

    res2: dict = {}
    body2, _ = webui.build_zip(xlsx(_flow_sheets(detail_type="随便写")), result=res2)
    assert msg2 in (res2.get("report") or ""), res2.get("report")
    assert msg2 in (res2.get("notices") or []), res2.get("notices")
    assert "flowDetail" not in _list_text(body2)

    # 表单详情档（留空）不该凭空多出任何级联提示
    res3: dict = {}
    body3, _ = webui.build_zip(xlsx(_flow_sheets(detail_type="")), result=res3)
    report3 = res3.get("report") or ""
    assert "级联类型" not in report3 and "没填级联详情字段" not in report3, report3
    assert res3.get("notices") == [], res3.get("notices")
    assert "flowDetail" not in _list_text(body3)
    assert not any(c.get("fieldType") == "hidden" for c in _list_columns(body3))


@case("BLD35", "builder", "流程详情降级不出半吊子配置：字段不存在 / 选流程实例自身列时列、隐藏列、看板口径一致", "P0",
      ["级联详情字段不存在：reader 整档清空 detail_type+detail_field 并进 result['notices']",
       "选「流程实例」本身：不注入 flowDetail，也不单独塞隐藏列（applied=False）",
       "未真正注入 flowDetail 时不发「视图级跳转已去掉」生效回执；board 不留 router 死链"])
def _():
    import json
    import xml.etree.ElementTree as ET

    # ① 不存在编码：detail_type/detail_field 一起关，result['notices'] 可见
    s1 = _flow_sheets(detail_type="流程详情", detail_field="buCunZaiField",
                      views="grid,board")
    res1: dict = {}
    b1, _ = webui.build_zip(xlsx(s1), result=res1)
    n1 = [n for n in res1.get("notices", []) if "buCunZaiField" in n]
    assert len(n1) == 1 and "不存在" in n1[0] and "不开级联" in n1[0], res1.get("notices")
    assert "不存在" in (res1.get("report") or "")
    cols1 = _list_columns(b1)
    assert not any(c.get("cascade_configuration") for c in cols1), [
        c.get("name") for c in cols1 if c.get("cascade_configuration")]
    assert not any(c.get("fieldType") == "hidden" or c.get("field_type") == "hidden"
                   for c in cols1), "没生成级联就不该多塞隐藏列"
    assert "flowDetail" not in _list_text(b1)

    # ② 选「流程实例」本身：不注入级联、不追加隐藏列、看板清理口径一致
    s2 = _flow_sheets(detail_type="流程详情", detail_field="processInstanceId",
                      views="grid,board")
    s2[S.S_FIELD].append(
        field("purchase", "流程实例", "字符串", 字段编码="processInstanceId"))
    res2: dict = {}
    b2, _ = webui.build_zip(xlsx(s2), result=res2)
    assert "flowDetail" not in _list_text(b2)
    assert any("流程实例」本身" in n and "本次不生成级联" in n
               for n in res2.get("notices", [])), res2.get("notices")
    assert not any(c.get("fieldType") == "hidden" for c in _list_columns(b2))
    assert "流程详情档不挂详情表单，视图级跳转已去掉" not in (res2.get("report") or "")
    # board 视图不残留非 form 的 router 跳转、开关关闭
    saw_board = False
    for name, text in texts(b2).items():
        if name.startswith("data_template/") and 'key="purchase_list"' in text:
            for node in ET.fromstring(text).iter("dataTemplateTpl"):
                a = json.loads(node.get("attrs") or "{}")
                if a.get("template_renderview_type") == "board":
                    saw_board = True
                    cc = a.get("cascade_configuration")
                    assert not (isinstance(cc, dict) and cc.get("type") != "form"), cc
                    assert not a.get("enabledCascade"), a
    assert saw_board, "样例里没有渲染出 board 视图"
