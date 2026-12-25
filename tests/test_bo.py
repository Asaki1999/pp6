"""业务对象 XML：字段属性、字典、关系、系统字段。

这一层是「导入后能不能建表、字段能不能用」的最终决定者，
所以断言都直接读 zip 里的 XML，不看中间变量。
"""
from __future__ import annotations

import contextlib
import re

from pp6kit import spec as S
from pp6kit import webui
from tests._harness import (all_tags, attrs, attr_of, case, field, pick,
                            project_of, sample_zip, texts, unzip, xlsx, xml_ok)
from tests._projfields import project_fields


def build(sheets: dict) -> bytes:
    return webui.build_zip(xlsx(sheets))[0]


@contextlib.contextmanager
def _target_db(infos: dict):
    """模拟「已连目标库 + 查到了这些字段」。

    只 mock db_object_infos 不够：builder 还看 _db_ready()，本机有 ~/.pp6kit 配置时
    为真、CI 上为假，锁类型那一步会被整段跳过（BO41/BO43 只在 CI 红）。
    """
    from pp6kit import objects

    old_infos, old_ready = objects.db_object_infos, objects._db_ready
    objects.db_object_infos = lambda codes: infos
    objects._db_ready = lambda: {"database": "unit-test"}
    try:
        yield
    finally:
        objects.db_object_infos, objects._db_ready = old_infos, old_ready


@contextlib.contextmanager
def _system_datasets(keys: list[str]):
    """压住系统清单里的 dataSet key，避免结论跟着本机 ~/.pp6kit/templates.json 跑。

    值来源是复用系统那份、还是新建随包一份，直接决定控件是 selectObject 还是
    linkdata（见 tests/test_links.py LNK17 的长注释）。BO48 要的是前者只留
    classification，这样项目类型降级、所属项目建随包值来源。
    """
    from pp6kit import objects

    old = objects.extra

    def fake(force: bool = False) -> dict:
        data = dict(old(force))
        data["datasets"] = list(keys)
        return data

    objects.extra = fake
    try:
        yield
    finally:
        objects.extra = old


def bo_xml(rows: list[dict], bo: dict | None = None) -> str:
    obj = bo or {"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}
    return pick(build({
        S.S_BO: [obj],
        S.S_FIELD: rows,
    }), "bo/")


@case("BO01", "bo", "生成的业务对象 XML 结构合法", "P0",
      ["XML 可被解析", "只有一个对象定义"])
def _():
    x = bo_xml([field("contract", "名称", "字符串")])
    xml_ok(x)
    assert x.count("<tns:bodefentity") == 1
    assert "http://www.ankepower.com/iform-bo-def" in x


@case("BO02", "bo", "表名/编码/名称按填写进 XML", "P0",
      ["tblName=pp_contract", "isCreateTable=Y"])
def _():
    x = bo_xml([field("contract", "名称", "字符串")])
    head = attrs(all_tags(x, "bodefentity")[0])
    assert head["tblName"] == "pp_contract"
    assert head["code"] == "contract"
    assert head["name"] == "合同"
    assert head["isCreateTable"] == "Y"
    assert head["pk"] == "id"


@case("BO03", "bo", "业务字段序号从 1 连续递增", "P0",
      ["sn 连续", "系统字段接在后面"])
def _():
    x = bo_xml([field("contract", "甲", "字符串"), field("contract", "乙", "字符串"),
                field("contract", "丙", "字符串")])
    sns = [int(attrs(t)["sn"]) for t in all_tags(x, "attribute")]
    assert sns == list(range(1, len(sns) + 1)), sns


@case("BO04", "bo", "系统字段自动补齐", "P0",
      ["id/tenantId/version/deleted", "缺了导进去没有主键"])
def _():
    x = bo_xml([field("contract", "名称", "字符串")])
    codes = {attrs(t)["code"] for t in all_tags(x, "attribute")}
    for need in ("id", "tenantId", "version", "deleted", "createTime", "updateTime"):
        assert need in codes, f"缺少系统字段 {need}"


@case("BO05", "bo", "字段物理列名以下划线结尾", "P0",
      ["手册要求", "列名错位会导致数据写不进去"])
def _():
    x = bo_xml([field("contract", "合同金额", "数字")])
    col = attr_of(x, "attribute", "heTongJinE", "fieldName")
    assert col.endswith("_"), col
    assert re.match(r"^[a-z][a-z0-9_]*$", col), col


@case("BO06", "bo", "自定义日期字段不被平台隐藏", "P0",
      ["isDefault=false", "format 到分钟",
       "isDefault=true 时整条字段在属性页消失"])
def _():
    x = bo_xml([field("contract", "签订日期", "日期时间（datetime）")])
    frag = all_tags(x, "attribute")
    item = next(t for t in frag if attrs(t)["code"] == "qianDingRiQi")
    a = attrs(item)
    assert a["dataTypeNew"] == "datetime", a
    assert a.get("format") == "yyyy-MM-dd HH:mm", a.get("format")
    assert "&quot;isDefault&quot;:false" in a["options"], a["options"]


@case("BO07", "bo", "日期字段填了默认值才标 isDefault", "P1",
      ["新建记录自动填时间"])
def _():
    x = bo_xml([field("contract", "归档日期", "日期时间（datetime）", 默认值="2026-01-01")])
    item = next(t for t in all_tags(x, "attribute")
                if attrs(t)["code"] == "guiDangRiQi")
    assert "&quot;isDefault&quot;:true" in attrs(item)["options"]


@case("BO08", "bo", "选项字段同时生成字典类型与候选值", "P0",
      ["dictionaryType + dictionaryList", "只有一处会变成空下拉"])
def _():
    x = bo_xml([field("contract", "状态", "选项", 选项值="草稿,生效,作废")])
    type_key = f"contract_zhuangTai"
    assert f'typeKey="{type_key}"' in x, "没有字典类型"
    names = re.findall(r'<tns:dictionary typeKey="%s"[^>]*name="([^"]+)"' % type_key, x)
    assert names == ["草稿", "生效", "作废"], names


@case("BO09", "bo", "选项候选值顺序与 Excel 一致", "P1",
      ["第一项是默认值", "顺序即界面顺序"])
def _():
    x = bo_xml([field("contract", "级别", "选项", 选项值="高,中,低")])
    sns = re.findall(r'<tns:dictionary typeKey="contract_jiBie"[^>]*sn="(\d+)"', x)
    assert sns == ["1", "2", "3"], sns


@case("BO10", "bo", "选项短码在多次出包间保持稳定", "P0",
      ["库里已存的是 key", "每次变会让旧记录对不上"])
def _():
    rows = [field("contract", "状态", "选项", 选项值="草稿,生效")]
    k1 = re.findall(r'key="(\w+)" name="草稿"', bo_xml(rows))
    k2 = re.findall(r'key="(\w+)" name="草稿"', bo_xml(rows))
    assert k1 and k1 == k2, (k1, k2)


@case("BO11", "bo", "关联对象字段带出 objectType", "P0",
      ["空 objectType 导入后是空下拉"])
def _():
    x = build({
        S.S_BO: [{"对象名称": "项目", "对象编码": "project", "物理表名": "pp_project"},
                 {"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [field("project", "名称", "字符串"),
                    field("contract", "关联项目", "对象", **{"关联对象/字典": "project"})],
    })
    text = texts(x)["bo/002-contract.xml"]
    item = next(t for t in all_tags(text, "attribute")
                if attrs(t)["code"] == "guanLianXiangMu")
    a = attrs(item)
    assert a["dataTypeNew"] == "object"
    assert a["objectType"] == "project", a.get("objectType")


@case("BO12", "bo", "识别不出的类型按字符串落库", "P1",
      ["dataTypeNew 不能写中文", "本轮修复：脏类型会让字段改不了"])
def _():
    # 用真正认不出的写法（「日期」从 2026-11-13 起已是受支持类型，见 BO30）
    x = bo_xml([field("contract", "手写类型", "九宫格")])
    item = next(t for t in all_tags(x, "attribute")
                if attrs(t)["code"] == "shouXieLeiXing")
    a = attrs(item)
    assert a["dataTypeNew"] == "varchar", a
    assert a["datatype"] == "varchar", a


@case("BO13", "bo", "字段名里的特殊字符正确转义", "P1",
      ["尖括号/引号/&", "不转义会直接坏 XML"])
def _():
    x = bo_xml([field("contract", "合同<金额>&税率", "字符串")])
    xml_ok(x)
    assert "合同&lt;金额&gt;" in x or "合同<金额>" not in x.split("desc=")[1][:80]


@case("BO14", "bo", "大文本字段不带长度与格式", "P2",
      ["clob 没有 length", "带了会建表失败"])
def _():
    x = bo_xml([field("contract", "备注", "大文本")])
    item = next(t for t in all_tags(x, "attribute")
                if attrs(t)["code"] == "beiZhu")
    a = attrs(item)
    assert a["dataTypeNew"] == "clob"
    assert "length" not in a, a


@case("BO15", "bo", "开启日志的对象生成变更日志模板", "P1",
      ["保存/删除内容带对象名"])
def _():
    x = bo_xml([field("contract", "名称", "字符串")])
    assert "boLogTemplate" in x
    assert 'boCode="contract"' in x
    assert "创建了合同" in x


@case("BO16", "bo", "关闭日志的对象不生成日志模板", "P2",
      ["多一个模板会在系统里多一条菜单"])
def _():
    x = bo_xml([field("contract", "名称", "字符串")],
               {"对象名称": "合同", "对象编码": "contract",
                "物理表名": "pp_contract", "记录变更日志": "否"})
    assert "<tns:boLogTemplate " not in x


@case("BO17", "bo", "流程驱动对象带 4 个流程冗余字段", "P1",
      ["流程节点/处理人/定义/实例", "流程流转时反写"])
def _():
    x = build({
        S.S_BO: [{"对象名称": "项目立项", "对象编码": "project_create",
                  "物理表名": "pp_project_create", "流程驱动": "是"}],
        S.S_FIELD: [field("project_create", "名称", "字符串")],
    })
    text = texts(x)["bo/001-project_create.xml"]
    codes = {attrs(t)["code"] for t in all_tags(text, "attribute")}
    for need in ("processNode", "processHandler", "processDefId", "processInstanceId"):
        assert need in codes, need


@case("BO18", "bo", "父子关系写进 objRelationship", "P1",
      ["relField 用物理列名", "relType=PARENT"])
def _():
    x = build({
        S.S_BO: [{"对象名称": "项目", "对象编码": "project", "物理表名": "pp_project"},
                 {"对象名称": "项目立项", "对象编码": "project_create",
                  "物理表名": "pp_project_create", "父对象编码": "project"}],
        S.S_FIELD: [field("project", "名称", "字符串"),
                    field("project_create", "名称", "字符串"),
                    field("project_create", "关联项目", "对象", **{"关联对象/字典": "project"})],
    })
    text = texts(x)["bo/002-project_create.xml"]
    rel = all_tags(text, "objRelationship")
    assert rel, "没有生成关系"
    a = attrs(rel[0])
    assert a["srcObjCode"] == "project_create"
    assert a["dstObjCode"] == "project"
    assert a["relType"] == "PARENT"
    assert a["relField"].endswith("_"), a["relField"]


@case("BO19", "bo", "同样输入两次出包只差对象 id", "P1",
      ["除 id 外必须逐字节一致", "隐式随机会让出包不可复现"])
def _():
    rows = [field("contract", "名称", "字符串"),
            field("contract", "金额", "数字", 精度=2)]
    a = bo_xml(rows)
    b = bo_xml(rows)
    assert a != b, "两次 id 完全一样，说明 id 不是新生成的（导入会冲突）"
    strip = lambda s: re.sub(r'bodefentity id="\d+"', 'bodefentity id="X"', s)
    assert strip(a) == strip(b)


@case("BO20", "bo", "关联字段留空时自动指向父对象", "P2",
      ["不用手填 projectId", "按父对象编码推断"])
def _():
    x = build({
        S.S_BO: [{"对象名称": "项目", "对象编码": "project", "物理表名": "pp_project"},
                 {"对象名称": "项目立项", "对象编码": "project_create",
                  "物理表名": "pp_project_create", "父对象编码": "project"}],
        S.S_FIELD: [field("project", "名称", "字符串"),
                    field("project_create", "名称", "字符串")],
    })
    text = texts(x)["bo/002-project_create.xml"]
    rel = all_tags(text, "objRelationship")
    assert rel, "父子关系没生成"
    assert attrs(rel[0])["relField"].endswith("_")


@case("BO21", "bo", "多对象出包时每个对象各自独立成文件", "P0",
      ["bo/001-*.xml", "一个文件一个对象"])
def _():
    x = build({
        S.S_BO: [{"对象名称": "项目", "对象编码": "project", "物理表名": "pp_project"},
                 {"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [field("project", "名称", "字符串"),
                    field("contract", "名称", "字符串")],
    })
    names = [n for n in unzip(x) if n.startswith("bo/")]
    assert len(names) == 2, names
    for n in names:
        xml_ok(unzip(x)[n].decode("utf-8"))


@case("BO22", "bo", "级联字段的 options 键与系统导出包完全一致", "P0",
      ["精简形态 5 键，键序 isMultiple/optionSource/cascade*/isDefault",
       "带配套空键的走完整 10 键形态，键序对齐导出包",
       "无级联的 dic 字段仍是 3 键，不许多写"])
def _():
    import json as _json

    def opts_of(xml: str, code: str) -> dict:
        m = re.search(r'<tns:attribute code="%s"[^>]*>' % code, xml)
        raw = re.search(r'options="([^"]*)"', m.group(0)).group(1)
        return _json.loads(raw.replace("&quot;", '"'))

    rows = [
        field("contract", "品种类别", "选项", 字段编码="productCategory",
              选项值="中药,化药"),
        field("contract", "品种分类", "选项", 字段编码="productClass",
              选项值="OTC,RX", 级联父字段="productCategory"),
        field("contract", "战略类别", "选项", 字段编码="strategyCategory",
              选项值="新品,其他", 级联父字段="productCategory"),
    ]
    xml = bo_xml(rows, {"对象名称": "合同", "对象编码": "contract",
                        "物理表名": "pp_contract"})

    plain = opts_of(xml, "productCategory")
    assert list(plain) == ["isMultiple", "optionSource", "isDefault"], list(plain)
    assert "cascadeEnabled" not in plain, "根节点不该带级联开关"

    child = opts_of(xml, "strategyCategory")
    assert list(child) == ["isMultiple", "optionSource", "cascadeEnabled",
                           "cascadeParentCode", "isDefault"], list(child)
    assert child["cascadeEnabled"] is True
    assert child["cascadeParentCode"] == "productCategory"

    # 显式给了配套键 → 完整 10 键，且键序照导出包
    full_rows = [rows[0], dict(rows[1], 扩展参数='{"uniqueCheck":false}'), rows[2]]
    full = opts_of(bo_xml(full_rows), "productClass")
    assert list(full) == ["isMultiple", "isDefault", "uniqueCheck", "optionSource",
                          "columns", "identities", "format", "formula",
                          "cascadeEnabled", "cascadeParentCode"], list(full)
    assert full["cascadeEnabled"] is True
    assert full["cascadeParentCode"] == "productCategory"


@case("BO23", "bo", "级联值写在 selectOptions[].dependValues，不是 attrs", "P0",
      ["选项值支持「父：子1、子2」分组写法",
       "selectOptions[].dependValues = 父选项字典短码",
       "selectOptions[].value 与 dictionaryList 的 key 一致",
       "普通 dic 字段不写 selectOptions"])
def _():
    import json as _json

    rows = [
        field("contract", "品种类别", "选项", 字段编码="varietyCategory",
              选项值="中药,化药"),
        field("contract", "品种分类", "选项", 字段编码="varietyType",
              选项值="中药：OTC、RX\n化药：转增加",
              级联父字段="varietyCategory"),
    ]
    xml = bo_xml(rows, {"对象名称": "合同", "对象编码": "contract",
                        "物理表名": "pp_contract"})

    def opts(code):
        m = re.search(r'<tns:attribute code="%s"[^>]*>' % code, xml)
        raw = re.search(r'options="([^"]*)"', m.group(0)).group(1)
        return _json.loads(raw.replace("&quot;", '"'))

    # 普通字段不带 selectOptions
    assert "selectOptions" not in opts("varietyCategory"), "无分组不该写 selectOptions"

    sel = {o["label"]: o for o in opts("varietyType")["selectOptions"]}
    assert set(sel) == {"OTC", "RX", "转增加"}, set(sel)
    # OTC/RX 属于中药（同组），转增加属于化药
    assert sel["OTC"]["dependValues"] == sel["RX"]["dependValues"], "同组父值应相同"
    assert sel["转增加"]["dependValues"] != sel["OTC"]["dependValues"]

    # 父选项字典的 key，必须正好等于子项的 dependValues
    parent_codes = {}
    for m in re.finditer(r'<tns:dictionary typeKey="contract_varietyCategory"[^>]*>',
                         xml):
        parent_codes[re.search(r'name="([^"]*)"', m.group(0)).group(1)] = \
            re.search(r'key="([^"]*)"', m.group(0)).group(1)
    assert parent_codes.get("中药") in sel["OTC"]["dependValues"], parent_codes
    assert parent_codes.get("化药") in sel["转增加"]["dependValues"], parent_codes

    # selectOptions 的 value 与 dictionaryList 的 key 必须一致，否则下拉显示空白
    child_codes = {}
    for m in re.finditer(r'<tns:dictionary typeKey="contract_varietyType"[^>]*>', xml):
        child_codes[re.search(r'name="([^"]*)"', m.group(0)).group(1)] = \
            re.search(r'key="([^"]*)"', m.group(0)).group(1)
    for label, o in sel.items():
        assert o["value"] == child_codes[label], (label, o["value"], child_codes)

    # 级联值不能落在 attrs 里（系统不读那里）
    assert '"dependValues"' not in xml.split("selectOptions")[0], "不该写进 attrs"


@case("BO24", "bo", "AI 显式指定的对象编码不会被名字覆盖", "P0",
      ["用户 2026-12-17：「你这字典没有 ai 生成的好」——AI 的编码优先，词典只当兜底",
       "微调 / 克隆时 prefer_code=True 照用显式编码",
       "拼音长串仍按名字推导",
       "AI 给了合法英文时，连词典认得的名字也采信 AI"])
def _():
    from pp6kit import ai_bo

    def code_of(name, code, prefer):
        bo, _ = ai_bo.build_bo({"name": name, "code": code, "fields": []},
                               prefer_code=prefer)
        return bo.code

    # 微调：用户让 AI 把编码改成别的，必须照用（否则「说改好了其实没改」）
    assert code_of("项目立项信息", "project_apply_new", True) == "project_apply_new"
    assert code_of("合同", "contract_v2", True) == "contract_v2"
    # 驼峰 → 下划线
    assert code_of("合同", "ContractV2", True) == "contract_v2"
    # 没给编码时仍按名字推导
    assert code_of("项目立项信息", "", True) == "project_create"
    # 拼音长串（AI 把整段标题当名字的产物）不采信，退回名字推导
    assert code_of("项目立项信息表单", "liuxianglingshixinxibiaodan", True) == "project_create"
    # 首次生成：AI 给了合法英文就用 AI 的——连词典认得的名字也不覆盖（2026-12-17 用户口径）
    assert code_of("项目立项信息", "project_apply", False) == "project_apply"
    # AI 没给 / 给了拼音长串 → 词典按名字兜底（project_create 对齐线上真实对象）
    assert code_of("项目立项信息", "liuxianglingshixinxibiaodan", False) == "project_create"


@case("BO91", "bo", "AI 编码优先，词典只当兜底：AI 没给才按名字推导", "P0",
      ["用户 2026-12-17：「业务对象又给我整成拼音的」+「你这字典没有 ai 生成的好」",
       "AI 给了合法英文 → 用 AI 的（哪怕词典认得这个名字）",
       "AI 没给 / 给了拼音长串 → 词典按名字兜底，缺词才退拼音并出声提示"])
def _():
    """口径（2026-12-17 用户两条合并后的最终版）：

      · AI 给了合法英文编码 → **用 AI 的**，词典认得也不覆盖
        （`tech_award` 比词典硬拼的 `tech_award_item` 好，用户原话「字典没有 ai 生成的好」）；
      · AI 没给 / 给了拼音长串等不合规串 → `naming.object_code(name)` 兜底；
      · 词典也翻不出来 → 最后退拼音，并在 notices 里点名说清楚，不静默。
    """
    from pp6kit import ai_bo, naming

    # AI 给了合法英文 → 用 AI 的，词典认得也不覆盖
    bo, _ = ai_bo.build_bo({"name": "科技奖项", "code": "tech_award", "fields": []})
    assert bo.code == "tech_award", bo.code
    bo, _ = ai_bo.build_bo({"name": "项目立项信息", "code": "project_apply", "fields": []})
    assert bo.code == "project_apply", bo.code
    bo, _ = ai_bo.build_bo({"name": "采购申请", "code": "purchase_application", "fields": []})
    assert bo.code == "purchase_application", bo.code

    # AI 给的是拼音长串 / 非法串 → 不采信，词典按名字兜底
    bo, _ = ai_bo.build_bo(
        {"name": "项目立项信息", "code": "liuxianglingshixinxibiaodan", "fields": []})
    assert bo.code == "project_create", bo.code
    bo, _ = ai_bo.build_bo(
        {"name": "产学研合作", "code": "liuxianglingshixinxibiaodan", "fields": []})
    assert bo.code == "industry_academia_cooperation", bo.code

    # AI 没给编码 → 词典兜底出英文语义名
    bo, _ = ai_bo.build_bo({"name": "科技奖项", "code": "", "fields": []})
    assert bo.code == "tech_award_item" and not naming.has_pinyin(bo.code), bo.code
    assert naming.has_pinyin("高科技"), naming.pinyin_parts("高科技")
    bo, _ = ai_bo.build_bo(
        {"name": "高科技", "code": "high_tech_industry", "fields": []})
    assert bo.code == "high_tech_industry", bo.code

    # 词典也缺词 + AI 没给 → 退回拼音（保底），但必须出声，不静默
    bo, notes = ai_bo.build_bo({"name": "项目预算科目", "code": "", "fields": []})
    assert bo.code == "project_budget_kemu", bo.code
    said = [n for n in notes if "未收录英文词典" in n]
    assert said and "科目" in said[0] and "kemu" in said[0], notes


@case("BO25", "bo", "微调改编码时列表/表单 key 不被改写", "P1",
      ["列表 key 沿用传入值（原地更新，不新建一套）",
       "表单 key 同理"])
def _():
    import json as _json
    from pp6kit import ai_refine

    fake = {"bo": {"code": "project_apply_new", "name": "项目立项信息",
                   "fields": [{"code": "name", "name": "项目名称",
                               "type": "varchar", "values": []}]},
            "form": {"key": "create_project_create", "name": "新建项目立项信息",
                     "fields": [{"name": "name", "label": "项目名称", "type": "text"}]},
            "list": {"key": "project_create_list", "name": "项目立项信息列表",
                     "columns": [{"code": "name", "label": "项目名称"}], "views": ["grid"]},
            "changes": []}
    old = ai_refine.llm.chat_any
    ai_refine.llm.chat_any = lambda *a, **k: (_json.dumps(fake, ensure_ascii=False),
                                              {"model": "fake"})
    try:
        payload = {
            "instruction": "把对象编码改成 project_apply_new",
            "bo": {"code": "project_create", "name": "项目立项信息",
                   "fields": [{"code": "name", "name": "项目名称",
                               "type": "varchar", "choices": []}]},
            "form": {"key": "create_project_create", "name": "新建项目立项信息",
                     "fields": [{"name": "name", "label": "项目名称", "type": "text"}]},
            "list": {"key": "project_create_list", "name": "项目立项信息列表",
                     "columns": [{"code": "name", "label": "项目名称"}], "views": ["grid"]},
        }
        res = ai_refine.refine(payload, {})
    finally:
        ai_refine.llm.chat_any = old

    assert res["bo"]["code"] == "project_apply_new", res["bo"]["code"]
    assert res["list"]["key"] == "project_create_list", res["list"]["key"]
    assert res["form"]["key"] == "create_project_create", res["form"]["key"]
    # 编码变更必须出现在 changes 里，用户才知道真的改了
    assert any("project_apply_new" in c for c in res["changes"]), res["changes"]


@case("BO26", "bo", "AI 路径的分组候选值解析成 choice_groups", "P0",
      ["values 里「父：子1、子2」→ choice_groups + 扁平 choices",
       "出包后 selectOptions[].dependValues 与父字典 key 对上",
       "非分组的 values 不受影响"])
def _():
    import json as _json
    from pp6kit import ai_bo, gen_bo as gb

    spec = {"name": "合同", "fields": [
        {"code": "varietyCategory", "name": "品种类别", "type": "dic",
         "values": ["中药", "化药", "大健康"]},
        {"code": "varietyType", "name": "品种分类", "type": "dic",
         "cascadeParent": "varietyCategory",
         "values": ["中药：OTC、RX、双跨、其他", "化药：OTC、RX、双跨、其他",
                    "大健康：大健康"]},
        {"code": "status", "name": "状态", "type": "dic",
         "values": ["草稿", "进行中", "已完成"]},
    ]}
    bo, _ = ai_bo.build_bo(spec)
    vt = bo.field_by_code("varietyType")
    assert vt.choice_groups == {"中药": ["OTC", "RX", "双跨", "其他"],
                                "化药": ["OTC", "RX", "双跨", "其他"],
                                "大健康": ["大健康"]}, vt.choice_groups
    # 扁平 choices **只含子值**：父值属于父字段，混进来会让子下拉
    # 多出「中药」「化药」（2026-11-17 尹姣定表实测的问题）
    assert vt.choices == ["OTC", "RX", "双跨", "其他", "大健康"], vt.choices

    # 非分组字段不受影响
    # 合同状态按项目管理标准编码为 contractStatus
    st = bo.field_by_code("contractStatus")
    assert st.choice_groups == {}
    assert st.choices == ["草稿", "进行中", "已完成"]

    xml = gb.render(bo)
    m = re.search(r'<tns:attribute code="varietyType"[^>]*>', xml)
    opts = _json.loads(re.search(r'options="([^"]*)"', m.group(0))
                       .group(1).replace("&quot;", '"'))
    sel = {o["label"]: o for o in opts["selectOptions"]}
    parent_codes = {}
    for x in re.finditer(r'<tns:dictionary typeKey="contract_varietyCategory"[^>]*>', xml):
        parent_codes[re.search(r'name="([^"]*)"', x.group(0)).group(1)] = \
            re.search(r'key="([^"]*)"', x.group(0)).group(1)
    assert parent_codes["中药"] in sel["OTC"]["dependValues"]
    assert parent_codes["化药"] in sel["OTC"]["dependValues"]
    assert sel["大健康"]["dependValues"] == [parent_codes["大健康"]]
    # 非分组字段不写 selectOptions
    ms = re.search(r'<tns:attribute code="contractStatus"[^>]*>', xml)
    assert "selectOptions" not in ms.group(0)


@case("BO27", "bo", "改对象编码后，表单里陈旧的字典 key 出包时被纠正", "P0",
      ["dic/object 控件的取值来源永远按当前对象重算",
       "不沿用预览带来的旧编码时代的字典 key"])
def _():
    from pp6kit import webui as W
    payload = {
        "bo": {"code": "project_apply_2026", "name": "项目立项信息", "fields": [
            {"code": "applyUnit", "name": "立项申请单位", "type": "dic",
             "choices": ["研发中心", "事业部"]},
            {"code": "innovationPipeline", "name": "创新管线", "type": "dic",
             "choices": ["创新药", "改良药"]},
        ]},
        "form": {"key": "create_project_initiation", "name": "新建项目立项信息",
                 "fields": [
            {"name": "applyUnit", "label": "立项申请单位", "type": "select",
             "valueSource": "project_initiation_applyUnit"},
            {"name": "innovationPipeline", "label": "创新管线", "type": "select",
             "valueSource": "project_initiation_innovationPipeline"},
        ]},
        "list": {"key": "project_apply_2026_list", "name": "列表",
                 "columns": [{"code": "applyUnit", "label": "立项申请单位"}],
                 "views": ["grid"]},
    }
    xlsx_body, _ = W.ai_apply_bo(payload, None)
    zip_body, _ = W.build_zip(xlsx_body, [], {})
    z = _z if (_z := None) else None
    import zipfile as _zf, io as _io
    z = _zf.ZipFile(_io.BytesIO(zip_body))
    form = z.read([n for n in z.namelist() if n.startswith("form/")][0]).decode()
    assert "project_initiation_" not in form, "旧编码时代的字典 key 没清掉"
    assert "project_apply_2026_innovationPipeline" in form.replace("&quot;", '"')


@case("BO28", "bo", "AI 路径的裸 objectType 不再污染取值来源", "P0",
      ["build_bo 给 dic 的 objectType 是完整字典 key（对象编码_字段编码）",
       "预览带裸字段编码的 objectType/valueSource 出包时全部纠正",
       "表单 value_source 与 BO objectType 一致且无裸编码"])
def _():
    from pp6kit import ai_bo, webui as W

    # build_bo：AI 没给 objectType 时必须落完整 key
    bo, _ = ai_bo.build_bo({"name": "合同", "fields": [
        {"code": "source", "name": "来源", "type": "dic", "values": ["a", "b"]}]})
    assert bo.field_by_code("source").object_type == "contract_source", \
        bo.field_by_code("source").object_type

    # 预览 payload 带裸编码（旧版 AI 产物）→ 出包时纠正
    payload = {
        "bo": {"code": "project_apply", "name": "项目立项信息", "fields": [
            {"code": "projectSource", "name": "项目来源", "type": "dic",
             "objectType": "projectSource", "choices": ["外部引进", "自主立项"]},
        ]},
        "form": {"key": "create_x", "name": "新建", "fields": [
            {"name": "projectSource", "label": "项目来源", "type": "select",
             "valueSource": "projectSource"}]},
        "list": {"key": "project_apply_list", "name": "列表",
                 "columns": [{"code": "projectSource", "label": "项目来源"}],
                 "views": ["grid"]},
    }
    xlsx_body, _ = W.ai_apply_bo(payload, None)
    zip_body, _ = W.build_zip(xlsx_body, [], {})
    import zipfile as _zf, io as _io
    z = _zf.ZipFile(_io.BytesIO(zip_body))
    form = z.read([n for n in z.namelist() if n.startswith("form/")][0]) \
            .decode().replace("&quot;", '"')
    srcs = set(re.findall(r'"value_source":"([^"]+)"', form))
    assert srcs == {"project_apply_projectSource"}, srcs


@case("BO29", "bo", "dic 字段没有候选值也照样声明字典类型", "P0",
      ["空候选值的 dic 字段产出 dictionaryType（空字典）",
       "表单引用它的字典 key 不再被判「对象里不存在」",
       "导出不因模型漏给候选值而中止"])
def _():
    from pp6kit import webui as W
    payload = {
        "bo": {"code": "project_apply", "name": "项目立项信息", "fields": [
            {"code": "applyUnit", "name": "立项申请单位", "type": "dic",
             "choices": ["研发中心", "事业部"]},
            {"code": "techPlatform", "name": "技术平台", "type": "dic",
             "choices": []},                     # 模型漏给候选值
        ]},
        "form": {"key": "create_project_create", "name": "新建", "fields": [
            {"name": "applyUnit", "label": "立项申请单位", "type": "select",
             "valueSource": "project_apply_applyUnit"},
            {"name": "techPlatform", "label": "技术平台", "type": "select",
             "valueSource": "project_apply_techPlatform"},
        ]},
        "list": {"key": "project_apply_list", "name": "列表",
                 "columns": [{"code": "applyUnit", "label": "立项申请单位"}],
                 "views": ["grid"]},
    }
    xlsx_body, _ = W.ai_apply_bo(payload, None)
    zip_body, _ = W.build_zip(xlsx_body, [], {})
    import zipfile as _zf, io as _io
    z = _zf.ZipFile(_io.BytesIO(zip_body))
    bo = z.read([n for n in z.namelist() if n.startswith("bo/")][0]).decode()
    assert 'typeKey="project_apply_techPlatform"' in bo, "空候选值字段的字典没声明"


@case("BO30", "bo", "日期/文件/附件 的类型与长度按真实库生成", "P0",
      ["日期→datatype=date", "附件 BO 类型→file（表单控件仍是 attachment）", "文件→varchar"])
def _():
    """2026-11-13 在 8112 真实库（powerproject6_release）核对出来的事实：

        date        → SQL 列类型 date（pp_qjlc.jie_shu_）
        attachment  → BO dataTypeNew=file、varchar(1000)（iform_bo_attr 实测 6 个 file 字段）
        file        → varchar(64~640)（pp_tr1 的评审材料 / 会议纪要）

    改之前 `attachment` 是按「附件 JSON 存在大文本」**推断**成 clob 的
    （assets/fieldtypes.json 里 verified=false），与线上不一致；
    `date` 和 `file` 干脆没有这一档。
    """
    from pp6kit import fieldtypes

    assert fieldtypes.resolve("日期") == "date"
    assert fieldtypes.resolve("文件") == "file"
    assert fieldtypes.resolve("附件列表") == "attachment"

    types = fieldtypes.all_types()
    assert types["date"]["datatype"] == "date"
    assert types["attachment"]["datatype"] == "varchar", "附件不是 clob"
    assert types["attachment"]["length"] == 1000
    assert types["file"]["datatype"] == "varchar"

    xml = bo_xml([field("contract", "立项日期", "日期"),
                  field("contract", "评审材料", "文件"),
                  field("contract", "附件", "附件列表")])
    assert 'dataTypeNew="date"' in xml and 'datatype="date"' in xml
    # 附件在 BO 侧必须写 file；attachment 是表单控件类型，不是 BO 类型
    assert 'dataTypeNew="file"' in xml and 'datatype="varchar"' in xml
    assert 'dataTypeNew="attachment"' not in xml
    assert 'dataTypeNew="file" datatype="clob"' not in xml


@case("BO31", "bo", "流程对象的选择模式是 workflow，普通对象是 normal", "P0",
      ['流程驱动=是 → mode="workflow"', '普通对象 → mode="normal"',
       "与线上原生包 project_create 逐字一致"])
def _():
    """线上「业务对象 → 选择模式」在 XML 里就是 bodefentity/@mode。

    实证（2026-11-14 解包复核）：
        PP6/业务对象/项目流程.zip   → project_create  mode="workflow"
        PP6/业务对象/项目立项业务对象.zip → 同上
        PP6/业务对象/项目.zip / 需求.zip / 选项.zip → mode="normal"

    生成器以前把这个属性写死成 normal，流程对象导进去就成了普通对象：
    流程 XML 挂不上对象，对象上也没有流程状态/审批入口。
    """
    wf = bo_xml([field("contract", "名称", "字符串")],
                {"对象名称": "合同", "对象编码": "contract",
                 "物理表名": "pp_contract", "流程驱动": "是"})
    assert attrs(all_tags(wf, "bodefentity")[0])["mode"] == "workflow"

    plain = bo_xml([field("contract", "名称", "字符串")])
    assert attrs(all_tags(plain, "bodefentity")[0])["mode"] == "normal"


@case("BO32", "bo", "反解原生包时流程对象保留流程模式", "P0",
      ["mode=workflow → flow_driven=True", "普通对象仍为 False",
       "否则反解→重出包会把流程对象降级"])
def _():
    import pathlib
    import tempfile

    from pp6kit.inspect import inspect_path
    from tests._harness import native_zip

    def flow_of(name: str) -> bool:
        p = pathlib.Path(tempfile.mkdtemp()) / "pkg.zip"
        p.write_bytes(native_zip(name))
        proj, _ = inspect_path(p)
        assert len(proj.bos) == 1
        return proj.bos[0].flow_driven

    assert flow_of("项目流程.zip") is True
    assert flow_of("项目.zip") is False


@case("BO33", "bo", "全局字典（项目对齐/反解带入）写成 GLOBAL + 固定候选码，不合成 optionSource",
      "P0", ["typeScope=GLOBAL", "不出现 对象_字段 新 key", "候选 key 原样照抄"])
def _():
    import json

    from pp6kit.model import Bo, BoField
    from pp6kit.gen_bo import render
    from tests._harness import attrs, all_tags

    items = [
        {"key": "MonthlyReportModules", "name": "月报", "sn": 146},
        {"key": "QuarterlyReportModules", "name": "季报", "sn": 178},
    ]
    bo = Bo(code="contract", name="合同", tbl_name="pp_contract")
    bo.fields.append(BoField(
        bo_code="contract", code="huiBaoLeiXing", name="汇报类型", type_new="dic",
        length=32, sn=1,
        # 线上真实形态：options 只有这两个键，没有 optionSource
        options={"isMultiple": False, "isDefault": False},
        dict_ref="report_type", dict_name="项目汇报类型", dict_stru="1",
        dict_items=items,
    ))
    bo.fields.append(BoField(
        bo_code="contract", code="second", name="第二个汇报", type_new="dic",
        length=32, sn=2, options={"isMultiple": False, "isDefault": False},
        dict_ref="report_type", dict_name="项目汇报类型", dict_stru="1",
        dict_items=items,
    ))
    text = render(bo, "bo-id")
    assert 'typeScope="GLOBAL"' in text
    assert 'typeKey="report_type"' in text
    assert 'struType="1"' in text
    # 同一个 typeKey 只声明一次字典类型、每个候选值只出现一次
    assert text.count('typeKey="report_type"') == 1 + 2, text.count('typeKey="report_type"')
    assert text.count('key="MonthlyReportModules"') == 1
    assert "contract_huiBaoLeiXing" not in text
    row = attrs(next(t for t in all_tags(text, "attribute")
                     if attrs(t).get("code") == "huiBaoLeiXing"))
    assert row["objectType"] == "report_type"
    opts = json.loads(row["options"].replace("&quot;", '"'))
    assert "optionSource" not in opts, opts
    assert opts == {"isMultiple": False, "isDefault": False}, opts


@case("BO34", "bo", "AI 只生成用户明确提到的字段，不自动补常见字段", "P0",
      ["只保留 6 个", "9 个额外字段被丢弃", "提示里说明"])
def _():
    # 用户实测：描述只提了 6 个字段，AI 回了 15 个（合同类型/承办部门/关联项目/
    # 生效日期/到期日期/合同状态/收付款状态/备注/合同附件全是自己加的）。
    # 两道闸：提示词不许凑 8-16 个；build_bo 再按描述做一次确定性过滤。
    from pp6kit import ai_bo
    desc = "做一个合同台账，记录合同名称、合同编号、合同金额、签订日期、对方单位、经办人。"
    names = ["合同编号", "合同名称", "合同类型", "合同金额", "签订日期", "对方单位",
             "经办人", "承办部门", "关联项目", "生效日期", "到期日期", "合同状态",
             "收付款状态", "备注", "合同附件"]
    bo, notices = ai_bo.build_bo(
        {"name": "合同台账", "code": "contract_ledger",
         "fields": [{"name": n, "type": "varchar"} for n in names]},
        description=desc)
    got = [f.name for f in bo.fields]
    # 名称保持用户原词；编码按 PM 标准（不改变字段名）
    assert got == ["合同编号", "合同名称", "合同金额", "签订日期", "对方单位", "经办人"], got
    for extra in ["合同类型", "承办部门", "关联项目", "生效日期", "到期日期",
                  "合同状态", "收付款状态", "备注", "合同附件"]:
        assert extra not in got, f"{extra} 是 AI 自己加的，应该被过滤掉"
    assert any("只保留明确提到的字段" in n and "9 个" in n for n in notices), notices
    assert "8-16" not in ai_bo.SYSTEM, "提示词还在让 AI 凑 8-16 个字段"
    assert "只生成用户描述里明确提到的业务字段" in ai_bo.SYSTEM, "提示词没有严格要求只生成提到的字段"


@case("BO35", "bo", "描述只说「预算」时，不许扩写成预算名称/预算金额", "P0",
      ["只保留预算", "预算名称/预算金额被丢弃"])
def _():
    # 真实 AI 实测：一句「做一个预算表，记录预算。」被拆成「预算名称/预算金额」，
    # 用户要的是「预算」本身。提示词加「用原词，不扩写」；这里再锁一道过滤。
    from pp6kit import ai_bo
    bo, notices = ai_bo.build_bo(
        {"name": "预算", "code": "budget",
         "fields": [{"name": "预算", "type": "number"},
                    {"name": "预算名称", "type": "varchar"},
                    {"name": "预算金额", "type": "number"}]},
        description="做一个预算表，记录预算。")
    assert [f.name for f in bo.fields] == ["预算"], [f.name for f in bo.fields]
    assert any("2 个" in n for n in notices), notices
    assert "不要生成「预算名称/预算金额」" in ai_bo.SYSTEM


@case("BO36", "bo", "AI 预览里自选的显示列原样落进 Excel 与出包列表", "P0",
      ["预览页「列表视图」可勾选要展示的字段",
       "导出 Excel 的 5_列表「显示字段」只写勾中的，不再全量",
       "出包 data_template 的 displayColumns 与勾选一致"])
def _():
    import io as _io
    import json as _json
    import zipfile as _zf

    import openpyxl

    from pp6kit import webui as W

    payload = {
        "bo": {"code": "purchase", "name": "采购申请", "fields": [
            {"code": "title", "name": "标题", "type": "varchar", "length": 100},
            {"code": "classificationId", "name": "项目类型", "type": "object",
             "objectType": "project"},
            {"code": "amount", "name": "金额", "type": "number"},
            {"code": "state", "name": "状态", "type": "dic", "choices": ["待审批", "已通过"]},
        ]},
        "form": None,
        # 用户在预览里只勾了这两列
        "list": {"key": "purchase_list", "name": "采购申请列表", "boCode": "purchase",
                 "views": ["grid"],
                 "columns": [{"code": "title", "label": "标题"},
                             {"code": "classificationId", "label": "项目类型"}],
                 "sort": "", "titleField": "title", "boardGroup": "",
                 "detailField": "title", "gantt": None},
    }
    xlsx_body, _ = W.ai_apply_bo(payload, None)
    wb = openpyxl.load_workbook(_io.BytesIO(xlsx_body), data_only=True)
    ws = wb["5_列表"]
    header = [c.value for c in ws[1]]
    col = header.index("显示字段") + 1
    got = ws.cell(row=3, column=col).value
    assert got == "title,classificationId", got
    # 级联详情必须写回 Excel：只留在内存里，用户「下载 → 拖回出包」就丢了，
    # 表现是「列表上选了级联显示，导入后点不动」（2026-11-20 反馈）
    dcol = header.index("级联详情字段") + 1
    assert ws.cell(row=3, column=dcol).value == "title", \
        ws.cell(row=3, column=dcol).value

    zip_body, _ = W.build_zip(xlsx_body, [], {})
    z = _zf.ZipFile(_io.BytesIO(zip_body))
    tpl = next(n for n in z.namelist() if n.startswith("data_template/"))
    import xml.etree.ElementTree as ET
    node = next(ET.fromstring(z.read(tpl)).iter("dataTemplateTpl"))
    cols_json = _json.loads(node.get("displayColumns") or "[]")
    cols = [c["name"] for c in cols_json]
    assert cols == ["title_", "classification_id_"], cols
    clickable = [c for c in cols_json if (c.get("cascade_configuration") or {}).get("formKey")]
    assert clickable, "级联详情没生成 cascade_configuration：点列打不开详情表单"
    assert clickable[0]["cascade_configuration"]["type"] == "form"
    assert clickable[0]["enabledCascade"] is True and clickable[0]["triggerEvent"] == "font"


@case("BO37", "bo", "两种模式的内置字段口径：普通 16 个，流程再加 7 个", "P0",
      ["普通：业务字段 + 名称 + id/tenantId/ip/createBy/createTime/updateBy/"
       "updateTime/deleted/version/baselineVersion + 流程四件套(300/1000/36/36) + isDraft",
       "普通对象也要流程四件套——系统新建对象照样落这 4 列（只读查库 "
       "labor_budget_rate / test_case_base_category），缺了「默认字段」就是 12 个",
       "流程：普通 12 个 + processDefId/processInstanceId/processNode/"
       "processHandler/processName/processCode/processState",
       "系统字段的 options.isDefault 一律 true（原生包 16 个默认字段全是 true）",
       "规格对齐线上 pp_project_create：deleted=20、handler=1000、name=255、"
       "node=dic(1000)、code=autoNumber(WF-)"])
def _():
    import html as _html
    import json as _json

    SYS12 = ["name", "id", "tenantId", "ip", "createBy", "createTime",
             "updateBy", "updateTime", "deleted", "version",
             "baselineVersion", "isDraft"]
    # 普通对象的流程四件套：varchar，不是 dic/autoNumber
    PLAIN_PROC = ["processNode", "processHandler", "processDefId",
                  "processInstanceId"]
    PLAIN16 = SYS12[:-1] + PLAIN_PROC + ["isDraft"]
    FLOW6 = ["processDefId", "processInstanceId", "processNode",
             "processHandler", "processName", "processCode"]

    def built(flow: str):
        x = pick(build({
            S.S_BO: [{"对象名称": "测试对象", "对象编码": "test_obj",
                      "物理表名": "pp_test_obj", "流程驱动": flow}],
            S.S_FIELD: [field("test_obj", "标题", "字符串")],
        }), "bo/")
        items = [attrs(t) for t in all_tags(x, "attribute")]
        return x, [a["code"] for a in items], {a["code"]: a for a in items}

    x, codes, by = built("否")
    assert codes == ["biaoTi"] + PLAIN16, codes
    assert len(SYS12) + len(PLAIN_PROC) == 16, "系统默认字段是 16 个"
    assert by["deleted"]["length"] == "20", by["deleted"]
    assert by["isDraft"]["length"] == "1"
    assert by["id"]["isindex"] == "Y" and by["tenantId"]["isindex"] == "Y"
    # 四件套规格照系统新建对象：300 / 1000 / 36 / 36，全是 varchar
    assert (by["processNode"]["length"], by["processNode"]["dataTypeNew"]) == ("300", "varchar")
    assert (by["processHandler"]["length"], by["processHandler"]["dataTypeNew"]) == ("1000", "varchar")
    assert (by["processDefId"]["length"], by["processDefId"]["dataTypeNew"]) == ("36", "varchar")
    assert (by["processInstanceId"]["length"], by["processInstanceId"]["dataTypeNew"]) == ("36", "varchar")
    # 默认字段标记：16 个系统字段全是 isDefault=true（原来只有 datetime 两个）
    for code in PLAIN16:
        o = _json.loads(_html.unescape(by[code]["options"]))
        assert o.get("isDefault") is True, f"{code} 缺默认字段标记：{o}"
    # 业务字段不能沾上这个标记（否则会在对象属性页里被当成系统自动填充字段）
    assert _json.loads(_html.unescape(by["biaoTi"]["options"])).get("isDefault") is not True

    x, codes, by = built("是")
    assert codes == ["biaoTi"] + FLOW6 + ["processState"] + SYS12, codes
    assert by["deleted"]["length"] == "20"
    assert by["processDefId"]["length"] == "200"
    assert by["processInstanceId"]["length"] == "200"
    assert by["processHandler"]["length"] == "1000", "处理人线上是 1000，不是 200"
    assert by["processName"]["length"] == "255"
    assert by["processNode"]["dataTypeNew"] == "dic"
    assert by["processNode"]["length"] == "1000"
    node_opts = _json.loads(_html.unescape(by["processNode"]["options"]))
    assert node_opts.get("isMultiple") is True
    assert by["processCode"]["dataTypeNew"] == "autoNumber"
    ident = _json.loads(_html.unescape(by["processCode"]["options"]))["identities"][0]
    assert ident["regulation"] == "WF-{yyyy}{MM}{dd}{NO}"
    assert ident["noLength"] == 3 and ident["duplicateType"] == "global"
    # processNode 的字典项 = 默认流程的三个节点
    assert "test_obj_processNode" in x
    for node in ("开始", "审核", "通过"):
        assert node in x


@case("BO38", "bo", "老包/反解 Excel 里的系统字段规格会被拉回统一口径", "P0",
      ["存量包里 deleted 常是 1、processHandler 是 200、processNode 是 varchar",
       "重建时只改类型/长度/索引，不动 code/fieldName/sn",
       "缺的 processName/processCode/processState 照补"])
def _():
    rows = [
        {"对象编码": "test_obj", "序号": 1, "字段编码": "biaoTi",
         "字段名称": "标题", "数据类型": "字符串", "长度": 200},
        {"对象编码": "test_obj", "序号": 2, "字段编码": "deleted",
         "字段名称": "数据删除状态", "数据类型": "字符串", "长度": 1, "建索引": "是"},
        {"对象编码": "test_obj", "序号": 3, "字段编码": "processNode",
         "字段名称": "流程节点", "数据类型": "字符串", "长度": 1000},
        {"对象编码": "test_obj", "序号": 4, "字段编码": "processHandler",
         "字段名称": "流程处理人", "数据类型": "字符串", "长度": 200},
        {"对象编码": "test_obj", "序号": 5, "字段编码": "processState",
         "字段名称": "流程状态", "数据类型": "字符串", "长度": 64},
    ]
    x = pick(build({
        S.S_BO: [{"对象名称": "测试对象", "对象编码": "test_obj",
                  "物理表名": "pp_test_obj", "流程驱动": "是"}],
        S.S_FIELD: rows,
    }), "bo/")
    by = {attrs(t)["code"]: attrs(t) for t in all_tags(x, "attribute")}
    assert by["deleted"]["length"] == "20", by["deleted"]
    assert by["processHandler"]["length"] == "1000", by["processHandler"]
    assert by["processNode"]["dataTypeNew"] == "dic", by["processNode"]
    assert by["processState"]["dataTypeNew"] == "dic", by["processState"]
    assert "processName" in by and "processCode" in by
    assert by["biaoTi"]["length"] == "200", "业务字段不许被改"


@case("BO39", "bo", "级联候选值：父值不能混进子字段（读表 + AI 两条路）", "P0",
      ["读表：『中药：OTC、RX』只把子项写进子字段字典",
       "AI 拍平（子字段里同时有中药/化药/OTC）也能按父字段去污",
       "AI 漏写 cascadeParent 时，按分组父值自动认父字段",
       "真实样本：尹姣定立项表的分组能被确定性抽出来"])
def _():
    import html as _html
    import json as _json
    from pathlib import Path

    from pp6kit import ai_bo, ai_sheet

    # ① 读表：级联列按「父：子」分组，父值不进子字段
    x = pick(build({
        S.S_BO: [{"对象名称": "测试对象", "对象编码": "test_obj",
                  "物理表名": "pp_test_obj"}],
        S.S_FIELD: [
            {"对象编码": "test_obj", "序号": 1, "字段编码": "pinZhongLeiBie",
             "字段名称": "品种类别", "数据类型": "选项", "选项值": "中药、化药、大健康"},
            {"对象编码": "test_obj", "序号": 2, "字段编码": "pinZhongFenLei",
             "字段名称": "品种分类", "数据类型": "选项",
             "选项值": "中药：OTC、RX、双跨、其他\n化化：OTC、RX\n大健康：大健康",
             "级联父字段": "pinZhongLeiBie"},
        ],
    }), "bo/")
    child = attrs(next(t for t in all_tags(x, "attribute")
                       if attrs(t)["code"] == "pinZhongFenLei"))
    opts = _json.loads(_html.unescape(child["options"]))
    labels = [o["label"] for o in opts.get("selectOptions") or []]
    assert labels == ["OTC", "RX", "双跨", "其他", "大健康"], labels
    assert "中药" not in labels and "化化" not in labels

    # ② AI 拍平 + 显式父字段：父值从子字段候选值里去掉
    bo, notes = ai_bo.build_bo({"name": "立项", "fields": [
        {"code": "productCategory", "name": "品种类别", "type": "dic",
         "values": ["中药", "化药", "大健康"]},
        {"code": "productClass", "name": "品种分类", "type": "dic",
         "cascadeParent": "productCategory",
         "values": ["中药", "化药", "OTC", "RX", "双跨", "其他"]},
    ]})
    child = bo.field_by_code("productClass")
    assert child.choices == ["OTC", "RX", "双跨", "其他"], child.choices
    assert any("混进了父字段" in n for n in notes), notes

    # ③ AI 只给分组、没写 cascadeParent：按父值集合自动认父
    bo, notes = ai_bo.build_bo({"name": "立项", "fields": [
        {"code": "productCategory", "name": "品种类别", "type": "dic",
         "values": ["中药", "化药", "大健康"]},
        {"code": "productClass", "name": "品种分类", "type": "dic",
         "values": ["中药：OTC、RX、双跨、其他", "化药：OTC、RX", "大健康：大健康"]},
    ]})
    child = bo.field_by_code("productClass")
    assert child.cascade_parent == "productCategory", child.cascade_parent
    assert child.choices == ["OTC", "RX", "双跨", "其他", "大健康"], child.choices
    assert child.choice_groups["中药"] == ["OTC", "RX", "双跨", "其他"]

    # ④ 真实样本：说明里的「随…联动」和「父：子」分组要能抽出来
    root = Path(__file__).resolve().parents[1]
    from tests._harness import skip

    real = root / "PP6" / "项目基本信息表单-尹姣定.xlsx"
    if not real.is_file():
        skip("缺少原生样本 PP6/项目基本信息表单-尹姣定.xlsx（①②③ 已跑完，只跳过真实样本段）")
    summary = ai_sheet.summarize(real.read_bytes())
    fields = {f["label"]: f for f in summary["sheets"][0]["fields"]}
    pc = fields["品种分类"]
    assert pc["parentLabel"] == "品种类别", pc.get("parentLabel")
    assert pc["groups"]["中药"] == ["OTC", "RX", "双跨", "其他"], pc["groups"]
    assert "N/A" in pc["groups"], "N/A 被斜杠拆开了"
    assert fields["项目注册类别"]["parentLabel"] == "战略类别"

    # ⑤ 概要抽出的分组真的能盖到「模型拍平」的 spec 上
    flat = {"fields": [
        {"code": "productCategory", "name": "品种类别", "type": "dic",
         "values": ["中药", "化药", "大健康"]},
        {"code": "productClass", "name": "品种分类", "type": "dic",
         "values": ["中药", "化药", "大健康", "OTC", "RX", "双跨", "其他"]},
    ]}
    notes: list[str] = []
    ai_sheet._apply_cascade_hints(flat, summary, notes)
    assert flat["fields"][1]["cascadeParent"] == "productCategory"
    bo, _ = ai_bo.build_bo(flat)
    assert bo.field_by_code("productClass").choices == ["OTC", "RX", "双跨", "其他", "大健康"]

    # ⑥ 「L1：创新药」是带代码前缀的单个取值，不按父子分组拆开
    flat_vals, _g, _t = ai_bo._clean_values(
        ["L1：创新药、改良型新药项目", "L2：仿制药、进口注册药品"], cascade=True)
    assert flat_vals == ["L1：创新药、改良型新药项目", "L2：仿制药、进口注册药品"], flat_vals


@case("BO40", "bo", "文档/PDF 里的「当 A 为 X 时 B 为 Y」能抽成级联", "P0",
      ["不限 Excel：Word/PDF 抽出的文字也走同一套",
       "父值 X 不能出现在 B 的候选值里",
       "句子里的字段名可能带「」/引号，要剥掉"])
def _():
    from pp6kit import ai_bo

    text = ("当「品种类别」为中药时，品种分类的下拉值为 OTC、RX、双跨、其他；"
            "当 a 下拉候选值为 xxx 时，b 字段的下拉值为 yyy、zzz。")
    hints = ai_bo.parse_conditional_cascades(text)
    assert [(h["parent"], h["parentValue"], h["child"]) for h in hints] == [
        ("品种类别", "中药", "品种分类"), ("a", "xxx", "b")], hints

    spec = {"fields": [
        {"code": "pinZhongLeiBie", "name": "品种类别", "type": "dic",
         "values": ["中药", "化药"]},
        {"code": "pinZhongFenLei", "name": "品种分类", "type": "dic",
         "values": ["中药", "化药", "OTC", "RX"]},
    ]}
    ai_bo._apply_text_cascades(spec, hints[:1])
    assert spec["fields"][1]["cascadeParent"] == "pinZhongLeiBie"
    bo, _ = ai_bo.build_bo(spec)
    assert bo.field_by_code("pinZhongFenLei").choices == ["OTC", "RX", "双跨", "其他"]


@case("BO41", "bo", "更新导入：目标已有字段的类型/长度被锁回去", "P0",
      ["平台不支持 ALTER COLUMN，一个字段类型不同整包失败",
       "目标库已有 clob，本包写 varchar → 改回 clob",
       "没标已有对象ID时，GUI 出包会自动认成更新（adopt）"])
def _():
    from pp6kit import builder, objects

    proj, _, _ = project_of(xlsx({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract",
                  "物理表名": "pp_contract", "已有对象ID": "644"}],
        S.S_FIELD: [{"对象编码": "contract", "序号": 1, "字段编码": "note",
                     "字段名称": "说明", "数据类型": "字符串", "长度": 200}],
    }))
    bo = proj.bos[0]
    with _target_db({"contract": {"id": "644", "fields": {"note": {"type_new": "clob", "length": None}}}}):
        notes = builder.align_existing_object_fields(proj)
    assert bo.field_by_code("note").type_new == "clob"
    assert any("不支持改类型" in n for n in notes), notes

    # adopt：没标 id，但目标同编码对象存在 → 自动按更新处理并锁类型
    proj2, _, _ = project_of(xlsx({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract",
                  "物理表名": "pp_contract"}],
        S.S_FIELD: [{"对象编码": "contract", "序号": 1, "字段编码": "note",
                     "字段名称": "说明", "数据类型": "字符串", "长度": 200}],
    }))
    bo2 = proj2.bos[0]
    with _target_db({"contract": {"id": "777", "fields": {"note": {"type_new": "clob", "length": None}}}}):
        builder.align_existing_object_fields(proj2, adopt=True)
    assert bo2.exist_id == "777"
    assert bo2.field_by_code("note").type_new == "clob"


@case("BO42", "bo", "目标表单没有主历史版本 → 换新 key 并改引用", "P0",
      ["8112 的 project_create_details 是遗留表单，没有主历史版本",
       "平台无法更新它，只能新建；不改库的前提下换 key",
       "对象 options.formKey / 控件 form_key 一起改"])
def _():
    from pp6kit import builder, objects

    proj, _, _ = project_of(xlsx({
        S.S_BO: [{"对象名称": "项目立项", "对象编码": "project_create",
                  "物理表名": "pp_project_create"}],
        S.S_FIELD: [field("project_create", "摘要", "字符串")],
        S.S_FORM: [{"表单key": "project_create_details", "表单名称": "立项详情",
                    "对象编码": "project_create", "表单类型": "详情表单"}],
        S.S_FORMFIELD: [{"表单key": "project_create_details", "字段编码": "zhaiYao",
                         "显示标签": "摘要", "控件类型": "text"}],
    }))
    bo = proj.bos[0]
    bo.options["formKey"] = "project_create_details"
    form = proj.forms[0]
    orig = objects.form_main_versions
    objects.form_main_versions = lambda keys: {
        k: (0 if k == "project_create_details" else -1) for k in keys}
    try:
        notes = builder.avoid_unupdatable_forms(proj)
    finally:
        objects.form_main_versions = orig
    assert form.key == "project_create_details_v2", form.key
    assert form.fields[0].form_key == "project_create_details_v2"
    assert bo.options["formKey"] == "project_create_details_v2"
    assert any("没有主历史版本" in n for n in notes), notes


@case("BO43", "bo", "更新导入：表格字段不被库里的 clob 锁成「大文本」", "P0",
      ["table 与 clob 同属 clob 物理族，互换不 ALTER，没必要锁",
       "2026-11-17 用户反馈：需求里是表格，导入后变成大文本",
       "库里上次已导成 clob 时，重出的包仍要保留 dataTypeNew=table"])
def _():
    from pp6kit import builder, objects

    proj, _, _ = project_of(xlsx({
        S.S_BO: [{"对象名称": "项目立项", "对象编码": "project_create",
                  "物理表名": "pp_project_create", "已有对象ID": "644"}],
        S.S_FIELD: [{"对象编码": "project_create", "序号": 1, "字段编码": "planExcel",
                     "字段名称": "里程碑计划表", "数据类型": "表格（table）"}],
        S.S_TABLE_COL: [{"对象编码": "project_create", "字段编码": "planExcel",
                         "序号": 1, "列名": "阶段", "列类型": "字符串（varchar）"}],
    }))
    bo = proj.bos[0]
    # 库里那条字段是上次误导成的大文本（clob）
    with _target_db({"project_create": {"id": "644",
                                       "fields": {"planExcel": {"type_new": "clob", "length": None}}}}):
        notes = builder.align_existing_object_fields(proj)

    f = bo.field_by_code("planExcel")
    assert f.type_new == "table", f"表格被库里的 clob 锁回去了：{f.type_new}"
    r = f.resolved()
    assert r["dataTypeNew"] == "table" and r["datatype"] == "clob" and r["type"] == "", r
    assert any("按表格出包" in n for n in notes), notes

    # 反过来：跨族（varchar → clob）仍然必须锁，否则整包被系统拒绝
    proj2, _, _ = project_of(xlsx({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract",
                  "物理表名": "pp_contract", "已有对象ID": "645"}],
        S.S_FIELD: [{"对象编码": "contract", "序号": 1, "字段编码": "note",
                     "字段名称": "说明", "数据类型": "字符串"}],
    }))
    with _target_db({"contract": {"id": "645", "fields": {"note": {"type_new": "clob", "length": None}}}}):
        builder.align_existing_object_fields(proj2)
    assert proj2.bos[0].field_by_code("note").type_new == "clob"


@case("BO44", "bo", "级联值写到 dictionary.dependValues（平台修复后的导入格式）", "P0",
      ["参考 config-sync-20261117204647.zip：dependValues 在字典项上，不在 selectOptions",
       "父值 key 必须与父字段字典项 key 完全一致（否则导入后级联是空的）",
       "根字段/无父项写 []，三层链逐级对上"])
def _():
    import html as _html
    import json as _json

    x = pick(build({
        S.S_BO: [{"对象名称": "测试级联", "对象编码": "csjl",
                  "物理表名": "pp_csjl"}],
        S.S_FIELD: [
            {"对象编码": "csjl", "序号": 1, "字段编码": "xuanXiangA",
             "字段名称": "选项A", "数据类型": "选项", "选项值": "A、B、C"},
            {"对象编码": "csjl", "序号": 2, "字段编码": "xuanXiangB",
             "字段名称": "选项B", "数据类型": "选项",
             "选项值": "A：1\nB：2\nC：2", "级联父字段": "xuanXiangA"},
            {"对象编码": "csjl", "序号": 3, "字段编码": "xuanXiangC",
             "字段名称": "选项C", "数据类型": "选项",
             "选项值": "1：J\n2：Q", "级联父字段": "xuanXiangB"},
        ],
    }), "bo/")

    items = {}
    for d in all_tags(x, "dictionary"):
        a = attrs(d)
        items.setdefault(a["typeKey"], {})[a["name"]] = {
            "key": a["key"],
            "deps": _json.loads(_html.unescape(a.get("dependValues") or "[]")),
        }
    A = items["csjl_xuanXiangA"]
    B = items["csjl_xuanXiangB"]
    C = items["csjl_xuanXiangC"]
    # 「A、B、C」必须拆成 3 个选项（顿号分隔）
    assert set(A) == {"A", "B", "C"}, A
    assert B["1"]["deps"] == [A["A"]["key"]], (B["1"], A)
    assert B["2"]["deps"] == [A["B"]["key"], A["C"]["key"]], B["2"]
    assert C["J"]["deps"] == [B["1"]["key"]], (C["J"], B)
    assert C["Q"]["deps"] == [B["2"]["key"]], (C["Q"], B)
    # 根字段也带 dependValues=[]（与系统导出格式一致）
    assert all(v["deps"] == [] for v in A.values())
    # 属性侧仍需声明父子关系，平台靠它决定控件是否级联
    b = attrs(next(t for t in all_tags(x, "attribute")
                   if attrs(t)["code"] == "xuanXiangB"))
    opts = _json.loads(_html.unescape(b["options"]))
    assert opts["cascadeEnabled"] is True
    assert opts["cascadeParentCode"] == "xuanXiangA"


@case("BO45", "bo", "AI 预览的级联分组经 Excel 往返后仍写进 dependValues", "P0",
      ["AI → ai_apply_bo → 2_字段「选项值」必须写成「父：子1、子2」",
       "出包 dictionary.dependValues 指向父字段真实 key",
       "分组父值不存在时不写悬空依赖码"])
def _():
    import io as _io
    import json as _json
    import zipfile as _zip

    payload = {"bo": {"code": "casc_ai", "name": "级联AI", "fields": [
        {"name": "品种类别", "code": "productCategory", "type": "dic",
         "choices": ["中药", "化药", "大健康"]},
        {"name": "品种分类", "code": "productClass", "type": "dic",
         "cascadeParent": "productCategory",
         "choices": ["OTC", "RX", "大健康"],
         "choiceGroups": {"中药": ["OTC", "RX"], "化药": ["OTC", "RX"],
                          "大健康": ["大健康"]}},
    ]}}
    xlsx_bytes, _ = webui.ai_apply_bo(payload)
    body, _ = webui.build_zip(xlsx_bytes)
    z = _zip.ZipFile(_io.BytesIO(body))
    bo = next(n for n in z.namelist() if n.startswith("bo/"))
    root = __import__("xml.etree.ElementTree", fromlist=["ET"]).fromstring(z.read(bo).decode())

    parent = {d.get("name"): d.get("key") for d in root.iter()
              if d.tag.endswith("dictionary")
              and d.get("typeKey") == "casc_ai_productCategory"}
    kids = {d.get("name"): d for d in root.iter()
            if d.tag.endswith("dictionary")
            and d.get("typeKey") == "casc_ai_productClass"}
    assert parent, "父字段字典缺失"
    assert set(kids) == {"OTC", "RX", "大健康"}, kids
    assert _json.loads(kids["大健康"].get("dependValues")) == [parent["大健康"]]
    assert set(_json.loads(kids["OTC"].get("dependValues"))) == {
        parent["中药"], parent["化药"]}

    # Excel 的选项值列要保留分组写法，否则下一次读表又变平
    import openpyxl
    wb = openpyxl.load_workbook(_io.BytesIO(xlsx_bytes))
    texts = {}
    for row in wb["2_字段"].iter_rows(min_row=2, values_only=True):
        if row[2]:
            texts[row[2]] = str(row[7] or "")
    assert "中药：OTC、RX" in texts["productClass"], texts["productClass"]


def _vs_payload(value_sources=None) -> dict:
    """值来源用例的固定夹具：本对象有「项目类型」→ 能推导出 filtered 那份。"""
    payload = {
        "bo": {"code": "purchase", "name": "采购申请", "fields": [
            {"code": "name", "name": "名称", "type": "varchar", "length": 100},
            {"code": "classificationId", "name": "项目类型", "type": "object",
             "objectType": "classification"},
            {"code": "projectId", "name": "所属项目", "type": "object",
             "objectType": "project"},
        ]},
        "form": {"key": "create_purchase", "name": "新建采购申请", "fields": [
            {"name": "name", "label": "名称", "type": "text"},
            {"name": "classificationId", "label": "项目类型", "type": "linkdata"},
            {"name": "projectId", "label": "所属项目", "type": "linkdata"},
        ]},
        "list": None,
    }
    if value_sources is not None:
        payload["valueSources"] = value_sources
    return payload


@case("BO46", "bo", "值来源清单：自动锁死、过滤那份可关；关掉后字段降级对象选择器", "P0",
      ["/api/ai/values 的 key 与出包一致（同一套 ensure）",
       "自动/全量 toggleable=False，过滤那份 toggleable=True",
       "关闭后不出 data_template XML，控件 fieldType 变 selectObject",
       "经 Excel 往返（build_zip 直接读这份 Excel）关闭状态仍生效"])
def _():
    with project_fields():
        import io as _io
        import zipfile as _zf

        from pp6kit import webui as W

        got = W.ai_value_sources(_vs_payload())
        items = got["valueSources"]
        filtered = [it for it in items if it["origin"] == "filtered"]
        assert filtered, [(it["key"], it["origin"]) for it in items]
        target = filtered[0]
        assert target["toggleable"] is True and target["enabled"] is True
        auto = [it for it in items if it["origin"] == "auto"]
        assert auto and not any(it["toggleable"] for it in auto), \
            [(it["key"], it["origin"], it["toggleable"]) for it in items]

        body, _ = W.ai_apply_bo(_vs_payload([{"key": target["key"], "enabled": False}]))
        zb, _ = W.build_zip(body, [], {})
        z = _zf.ZipFile(_io.BytesIO(zb))
        names = z.namelist()
        assert not any(n.endswith(f"{target['key']}.xml") for n in names), names
        form_xml = z.read(next(n for n in names if n.startswith("form/"))).decode()
        seg = form_xml.split('name="projectId"', 1)[1][:240]
        assert 'fieldType="selectObject"' in seg, seg


@case("BO47", "bo", "值来源只有三类用途：自定义新增已移除，传进来也不出包", "P1",
      ["清单里的 origin 只在 auto / link / filtered 之中",
       "带 custom 标记的项被忽略（包里找不到那个 key）",
       "/api/ai/values 不再返回 targets（新增浮层的产物）"])
def _():
    import io as _io
    import zipfile as _zf

    from pp6kit import webui as W

    got = W.ai_value_sources(_vs_payload())
    origins = {it["origin"] for it in got["valueSources"]}
    assert origins <= {"auto", "link", "filtered"}, origins
    assert "targets" not in got, got.keys()

    body, _ = W.ai_apply_bo(_vs_payload([{
        "custom": True, "name": "有效项目值来源", "target": "project",
        "key": "active_project_value",
        "filterRules": [{"field": "name_", "operator": "not_equal",
                         "source": "fixed", "value": "X"}],
    }]))
    zb, _ = W.build_zip(body, [], {})
    z = _zf.ZipFile(_io.BytesIO(zb))
    assert not [n for n in z.namelist() if "active_project_value" in n], z.namelist()


def _list_cols(value_sources=None) -> tuple[list[dict], str]:
    """列表列的固定夹具：出包后把 data_template 的 displayColumns 解出来。"""
    import io as _io
    import json as _json
    import re as _re
    import zipfile as _zf

    from pp6kit import webui as W

    payload = {
        "bo": {"code": "purchase", "name": "采购申请", "fields": [
            {"code": "name", "name": "名称", "type": "varchar", "length": 100},
            {"code": "classificationId", "name": "项目类型", "type": "object",
             "objectType": "classification"},
            {"code": "projectId", "name": "所属项目", "type": "object",
             "objectType": "project"},
            {"code": "managerId", "name": "责任人", "type": "user"},
            {"code": "category", "name": "类别", "type": "dic"},
            {"code": "amount", "name": "金额", "type": "number"},
        ]},
        "form": {"key": "create_purchase", "name": "新建采购申请", "fields": [
            {"name": "name", "label": "名称", "type": "text"},
            {"name": "classificationId", "label": "项目类型", "type": "linkdata",
             "valueSource": "classification_value"},
            {"name": "projectId", "label": "所属项目", "type": "linkdata"},
            {"name": "managerId", "label": "责任人", "type": "user"},
            {"name": "category", "label": "类别", "type": "select"},
            {"name": "amount", "label": "金额", "type": "number"},
        ]},
        "list": {"key": "purchase_list", "name": "采购申请列表",
                 "columns": ["name", "classificationId", "projectId",
                             "managerId", "category", "amount"]},
    }
    if value_sources is not None:
        payload["valueSources"] = value_sources
    body, _ = W.ai_apply_bo(payload)
    zb, _ = W.build_zip(body, [], {})
    z = _zf.ZipFile(_io.BytesIO(zb))
    xml = z.read(next(n for n in z.namelist()
                      if n.startswith("data_template/"))).decode()
    raw = _re.search(r'displayColumns="([^"]*)"', xml).group(1)
    return _json.loads(raw.replace("&quot;", '"')), xml


@case("BO48", "bo", "列表下拉列：控件形态跟表单一致，并带纯英文的显示字段名", "P0",
      ["关联列 field_type 与表单控件一致（linkdata / selectObject）",
       "linkdata 列带 linkdata key + link_config",
       "下拉列的 displayName 有值、与物理列名不同、纯 ASCII",
       "模板 attrs.display_field 开启（接口合并）",
       "字典列带 dictionary key，数字列不带 displayName"])
def _():
    with _system_datasets(["classification"]):
        cols, xml = _list_cols()
    by = {c["name"]: c for c in cols}

    cls = by["classification_id_"]
    assert cls["field_type"] == "selectObject", cls["field_type"]
    assert cls["field_options"]["boCode"] == "classification"
    proj = by["project_id_"]
    assert proj["field_type"] == "linkdata", proj["field_type"]
    assert proj["field_options"]["linkdata"] == "project_value"
    assert proj["field_options"]["link_config"]["text"] == "name_"
    assert proj["field_options"]["link_config"]["id"] == "id_"
    assert by["manager_id_"]["field_type"] == "dropSelector"
    assert by["manager_id_"]["field_options"]["selector_type"] == "user"
    assert by["category_"]["field_type"] == "dictionary"
    assert by["category_"]["field_options"]["dictionary"]
    assert by["amount_"]["field_type"] == "number"

    for name in ("classification_id_", "project_id_", "manager_id_"):
        dn = by[name].get("displayName")
        assert dn, f"{name} 缺显示字段名"
        assert dn != name, f"{name} 的显示字段名不能等于原字段名"
        assert dn.isascii() and dn.replace("_", "").isalnum(), f"{name} 显示字段名不是纯英文：{dn}"
        assert not any("\u4e00" <= ch <= "\u9fff" for ch in dn), dn
    assert by["amount_"].get("displayName") is None, "数字列不该有显示字段名"

    # 「跟字段控件一致」开关（显示列上的 same）：下拉类列必须打开，
    # 文本/数字列保持关闭。依据原生导出包 006-xmhbfxxb.xml 的「创建人」列
    # （{"same":"Y","field_type":"dropSelector"}）；2026-11-20 用户反馈
    # 列表上的下拉列这个开关没打开，点开取不到名称。
    for name in ("classification_id_", "project_id_", "manager_id_", "category_"):
        assert by[name].get("same") == "Y", f"{name} 没打开「跟字段控件一致」：{by[name].get('same')}"
    assert by["amount_"].get("same") == "N", by["amount_"].get("same")

    import json as _json
    tpl_attrs = _json.loads(
        __import__("re").search(r'dataTemplateTpl[^>]*attrs="([^"]*)"', xml)
        .group(1).replace("&quot;", '"'))
    assert tpl_attrs.get("display_field") is True, "接口合并没开，displayName 不会生效"


@case("BO49", "bo", "值来源被关掉后，列表列不能指向空 key（退回原生对象下拉）", "P0",
      ["关闭 project_value", "列表那列从 linkdata 变成 selectObject",
       "field_options 里不再有 linkdata key"])
def _():
    with project_fields():
        cols, _ = _list_cols([{"key": "project_value", "enabled": False}])
        by = {c["name"]: c for c in cols}
        proj = by["project_id_"]
        assert proj["field_type"] == "selectObject", proj["field_type"]
        assert "linkdata" not in proj["field_options"], proj["field_options"]
        assert proj["field_options"]["boCode"] == "project"
        assert proj.get("displayName") == "project_name", proj.get("displayName")


@case("BO50", "bo", "详情表单的关联对象一律 selectObject，不再挂着值来源（AI 路径）", "P0",
      ["「项目类型」与「项目选择」在详情页都是 selectObject",
       "fieldOptions 里没有 value_source / datasource",
       "boCode 仍写着目标对象编码"])
def _():
    # 2026-11-20 用户反馈：生成的详情页里「项目类型」成了下拉框、还挂着值来源，
    # 与线上详情表单（关联对象 = selectObject，只带 boCode + store=id）不一致。
    # 根因在字段对齐链路（projlink._rewrite_refs）不传 form.kind，见 PL29。
    payload = {
        "bo": {"code": "purchase_apply", "name": "采购申请", "fields": [
            {"code": "projectName", "name": "项目名称", "type": "varchar"},
            {"code": "code", "name": "项目编号", "type": "varchar"},
            {"code": "classificationId", "name": "项目类型", "type": "object",
             "objectType": "classification"},
            {"code": "purchaseOrder", "name": "采购订单", "type": "varchar"},
            {"code": "projectId", "name": "项目选择", "type": "object",
             "objectType": "project", "isLink": True},
        ]},
        "form": {"key": "create_purchase_apply", "name": "新建采购申请",
                 "fields": [
            {"name": "projectId", "label": "项目选择", "type": "selectObject"},
            {"name": "projectName", "label": "项目名称", "type": "text"},
            {"name": "code", "label": "项目编号", "type": "text"},
            {"name": "classificationId", "label": "项目类型", "type": "selectObject"},
            {"name": "purchaseOrder", "label": "采购订单", "type": "text"},
        ]},
        "list": {"key": "purchase_apply_list", "name": "采购申请列表", "views": ["grid"],
                 "columns": ["projectId", "projectName", "code", "classificationId"]},
    }
    xlsx_body, _ = webui.ai_apply_bo(payload)
    zip_body, _ = webui.build_zip(xlsx_body, [])

    import io as _io
    import zipfile as _zf
    z = _zf.ZipFile(_io.BytesIO(zip_body))
    hits = [n for n in z.namelist() if n.startswith("form/") and "detail" in n]
    assert hits, z.namelist()
    detail = z.read(hits[0]).decode().replace("&quot;", '"')

    for code, target in (("classificationId", "classification"), ("projectId", "project")):
        m = re.search(r'name="%s"[^>]*fieldType="selectObject"' % code, detail)
        assert m, f"详情表单的 {code} 不是 selectObject：{detail[:400]}"
        assert f'"boCode":"{target}"' in detail, f"{code} 丢了 boCode={target}"

    # 详情页是查看态：不许带值来源（带了就是一个能点开的下拉）
    assert '"value_source"' not in detail, "详情表单还挂着值来源"
    assert '"datasource":"valuesource"' not in detail, "详情表单还写着 datasource=valuesource"
    # 网格里的单元格也要是同一个口径（formField 与 grid cell 两处都写）
    assert '"field_type":"select"' not in detail, "详情表单里仍有普通 select 控件"


@case("BO51", "bo", "级联字典字段的列表列出成 select，并打开「跟字段控件一致」", "P0",
      ["控件是级联形态（select + 数据字典）时，列表列也出 select",
       "列 field_options 与表单控件同口径：datasource=dictionary + cascadeParentCode",
       "same=\"Y\"：类型不一致时设计器会把这个开关自动关掉",
       "级联链的父级列同样出 select，但不带 cascadeParentCode",
       "非级联的 dic 字段仍是 dictionary 列，same 也是 Y"])
def _():
    import json as _json

    data = build({
        S.S_BO: [{"对象名称": "测试级联", "对象编码": "csjl", "物理表名": "pp_csjl"}],
        S.S_FIELD: [
            {"对象编码": "csjl", "序号": 1, "字段编码": "mingCheng",
             "字段名称": "名称", "数据类型": "字符串"},
            {"对象编码": "csjl", "序号": 2, "字段编码": "pinZhongLeiBie",
             "字段名称": "品种类别", "数据类型": "选项", "选项值": "中药,化药"},
            {"对象编码": "csjl", "序号": 3, "字段编码": "pinZhongFenLei",
             "字段名称": "品种分类", "数据类型": "选项",
             "选项值": "中药：OTC、RX\n化药：转增加", "级联父字段": "pinZhongLeiBie"},
            {"对象编码": "csjl", "序号": 4, "字段编码": "zhanLueLeiBie",
             "字段名称": "战略类别", "数据类型": "选项", "选项值": "新品,其他"},
        ],
        S.S_FORM: [{"表单key": "create_csjl", "表单名称": "新建测试级联",
                    "对象编码": "csjl", "表单类型": "新建表单"}],
        S.S_FORMFIELD: [
            {"表单key": "create_csjl", "字段编码": "mingCheng",
             "显示标签": "名称", "控件类型": "text"},
            {"表单key": "create_csjl", "字段编码": "pinZhongLeiBie",
             "显示标签": "品种类别", "控件类型": "dictionary"},
            {"表单key": "create_csjl", "字段编码": "pinZhongFenLei",
             "显示标签": "品种分类", "控件类型": "dictionary",
             "级联父字段": "pinZhongLeiBie"},
            {"表单key": "create_csjl", "字段编码": "zhanLueLeiBie",
             "显示标签": "战略类别", "控件类型": "dictionary"},
        ],
        S.S_LIST: [{"列表key": "csjl_list", "列表名称": "测试级联列表",
                    "对象编码": "csjl", "视图类型": "grid",
                    "显示字段": "mingCheng,pinZhongLeiBie,pinZhongFenLei,zhanLueLeiBie"}],
    })
    xml = pick(data, "data_template/")
    raw = re.search(r'displayColumns="([^"]*)"', xml).group(1)
    cols = _json.loads(raw.replace("&quot;", '"'))
    by = {c["label"]: c for c in cols}
    assert set(by) >= {"品种类别", "品种分类", "战略类别"}, sorted(by)

    # ① 级联子级：列类型跟表单控件一致（都是 select），否则 same 打不开
    child = by["品种分类"]
    assert child["field_type"] == "select", child["field_type"]
    assert child["same"] == "Y", f"「跟字段控件一致」没打开：{child.get('same')}"
    o = child["field_options"]
    assert o["datasource"] == "dictionary", o
    assert o["options_source"] == "bo_attr", o
    assert o["dictionary"] == "csjl_pinZhongFenLei", o
    assert o["cascadeEnabled"] is True, o
    assert o["cascadeParentCode"] == "pinZhongLeiBie", o
    assert o["init_linkage"] is True and o["selection"] is True and o["filterable"] is True, o
    assert o["placeholder"] == "请选择", o
    assert o["link_config"] is None and o["options"] == [], o
    # 显示字段名照旧只给关联/人员列，字典列不带（字段选项里已有 dictionary）
    assert child.get("displayName") is None, child.get("displayName")

    # ② 级联链的父级：表单里也被改成 select 了，列必须跟着改，但不带父编码
    parent = by["品种类别"]
    assert parent["field_type"] == "select", parent["field_type"]
    assert parent["same"] == "Y", parent.get("same")
    assert parent["field_options"]["cascadeEnabled"] is False, parent["field_options"]
    assert parent["field_options"]["cascadeParentCode"] == "", parent["field_options"]

    # ③ 非级联的 dic：仍是树形「数据字典」控件，列也还是 dictionary
    plain = by["战略类别"]
    assert plain["field_type"] == "dictionary", plain["field_type"]
    assert plain["same"] == "Y", plain.get("same")
    assert plain["field_options"] == {"dictionary": "csjl_zhanLueLeiBie"}, plain["field_options"]

    # ④ 表单侧确实是 select（两处必须对上，这正是 bug 的根因）
    fx = pick(data, "form/")
    frag = next(t for t in all_tags(fx, "formField")
                if attrs(t).get("name") == "pinZhongFenLei")
    assert attrs(frag).get("fieldType") == "select", attrs(frag).get("fieldType")


@case("BO52", "bo", "连库时新对象编码不许和库里已有对象一样（存量包修订除外）",
      "P0", ["配库实时查 iform_bo_def，命中就拦", "查询成功但库里没有 → 即使本地缓存有同名也放行",
             "连不上降级本地清单并说明来源", "编码归一（PP_Project=project）",
             "AI 生成 / 微调 / 套用导出都拦", "存量包修订不经过这道闸"])
def _():
    """2026-11-26 用户要求：AI 生成的新对象 code 撞库 = 导入后跟线上对象搅在一起，
    必须在生成时报错，不能等出包（bind 只给 ⚠ 提示）。豁免：存量包修订本来
    就在改已有对象（ai_patch 只动字段草稿，不经过这条链路）；Excel 手填要
    保留「显式更新已有对象」的场景，维持 bind() 的提示口径。"""
    import contextlib
    import json as _json

    from pp6kit import ai_refine, objects, webui
    from pp6kit.model import Bo

    @contextlib.contextmanager
    def _db(rows_by_code, connect_fail=False, catalog=None):
        """模拟连库状态：rows_by_code[code] = (id, name)；connect_fail 模拟连不上。"""
        class _Cur:
            def execute(self, sql, args=()):
                # code_taken 是全量拉回来归一比对，fake 就按 (id, code, name) 给
                self._rows = [(v[0], k, v[1]) for k, v in rows_by_code.items()]
            def fetchall(self):
                return self._rows
            def close(self):
                pass
        class _Conn:
            def cursor(self):
                if connect_fail:
                    raise RuntimeError("connection refused")
                return _Cur()
            def close(self):
                pass

        old = (objects._db_ready, objects._connect_ro, objects.catalog,
               objects._cache_source)
        objects._db_ready = lambda: {"database": "unit-test"}
        objects._connect_ro = lambda db, timeout=4: _Conn()
        objects.catalog = lambda force=False: catalog or []
        objects._cache_source = "目标库"
        try:
            yield
        finally:
            (objects._db_ready, objects._connect_ro, objects.catalog,
             objects._cache_source) = old

    # ---- ① 实时查库：命中 / 不命中 / 归一 / 连不上降级
    with _db({"project": ("1001", "项目")}):
        hit = objects.code_taken("project")
        assert hit and hit["source"] == "目标库" and hit["id"] == "1001", hit
        assert "项目" in objects.code_conflict_message(hit)
        # 查询成功且库里没有 → 即使本地清单/快照里有同名也放行（实时库说了算）
        assert objects.code_taken("contract") is None
        with _db({"project": ("1001", "项目")},
                 catalog=[{"code": "contract", "name": "合同"}]):
            pass
        # 归一：AI 写 PP_Project / pp-project 也要拦
        assert objects.code_taken("PP_Project") is not None
        assert objects.code_taken("pp-project") is not None
    # 连不上 → 降级本地清单，且来源标注不是「目标库」
    with _db({}, connect_fail=True,
             catalog=[{"code": "contract", "name": "合同", "id": "7"}]):
        hit = objects.code_taken("contract")
        assert hit and hit["source"] == "本地对象清单" and hit["id"] == "7", hit
        assert "本地对象清单" in objects.code_conflict_message(hit)
        assert objects.code_taken("nothing_here") is None

    # ---- ② 没配库（用户口径：连接了数据库才校验）→ 只看本地清单
    old_ready = objects._db_ready
    objects._db_ready = lambda: None
    try:
        old_cat = objects.catalog
        objects.catalog = lambda force=False: [{"code": "contract", "name": "合同"}]
        try:
            assert objects.code_taken("contract") is not None
            assert objects.code_taken("other") is None
        finally:
            objects.catalog = old_cat
    finally:
        objects._db_ready = old_ready

    # ---- ③ AI 一句话生成：撞了在表单/列表设计之前报错
    orig_generate = webui.ai_bo.generate
    def _fake_generate(desc, cfg, known_objects=None):
        return {"bo": Bo(code="project", name="项目", tbl_name="pp_project"),
                "notices": [], "model": "fake", "seconds": 0}
    webui.ai_bo.generate = _fake_generate
    try:
        with _db({"project": ("1001", "项目")}):
            try:
                webui.ai_generate_bo({"description": "生成一个项目"}, None)
                raise AssertionError("撞库没有拦下生成")
            except ValueError as exc:
                assert "project" in str(exc) and "编码改成" in str(exc), exc
    finally:
        webui.ai_bo.generate = orig_generate

    # ---- ④ 微调：改撞库编码 / 带着撞库编码加字段，都拦；不撞时照常返回
    fake = {"bo": {"code": "project", "name": "项目",
                   "fields": [{"code": "name", "name": "项目名称",
                               "type": "varchar", "values": []}]},
            "form": {"key": "create_project", "name": "新建项目",
                     "fields": [{"name": "name", "label": "项目名称", "type": "text"}]},
            "list": {"key": "project_list", "name": "项目列表",
                     "columns": [{"code": "name", "label": "项目名称"}],
                     "views": ["grid"]},
            "changes": []}
    old_chat = ai_refine.llm.chat_any
    ai_refine.llm.chat_any = lambda *a, **k: (_json.dumps(fake, ensure_ascii=False),
                                              {"model": "fake"})
    try:
        payload = {
            "instruction": "把对象编码改成 project",
            "bo": {"code": "contract", "name": "合同",
                   "fields": [{"code": "name", "name": "合同名称",
                               "type": "varchar", "choices": []}]},
            "form": {"key": "create_contract", "name": "新建合同",
                     "fields": [{"name": "name", "label": "合同名称", "type": "text"}]},
            "list": {"key": "contract_list", "name": "合同列表",
                     "columns": [{"code": "name", "label": "合同名称"}],
                     "views": ["grid"]},
        }
        with _db({"project": ("1001", "项目")}):
            try:
                ai_refine.refine(payload, {})
                raise AssertionError("微调撞库没有拦下")
            except ValueError as exc:
                assert "project" in str(exc) and "编码改成" in str(exc), exc
        # 不撞（实时库没有 contract）→ 正常返回（BO25 的老路径不受影响）
        with _db({"project": ("1001", "项目")}):
            payload2 = dict(payload)
            payload2["instruction"] = "改一下"
            fake2 = dict(fake)
            fake2["bo"] = dict(fake["bo"], code="contract")
            ai_refine.llm.chat_any = lambda *a, **k: (
                _json.dumps(fake2, ensure_ascii=False), {"model": "fake"})
            res = ai_refine.refine(payload2, {})
            assert res["bo"]["code"] == "contract", res["bo"]["code"]
    finally:
        ai_refine.llm.chat_any = old_chat

    # ---- ⑤ 套用导出：最后一道闸，撞了拒绝导出 Excel
    with _db({"project": ("1001", "项目")}):
        try:
            webui.ai_apply_bo({"bo": {"code": "project", "name": "项目",
                                      "fields": []}})
            raise AssertionError("导出撞库没有拦下")
        except ValueError as exc:
            assert "project" in str(exc), exc

    # ---- ⑥ 豁免：存量包修订链路不接这道闸（它本来就在改已有对象）
    import pathlib
    patch_src = (pathlib.Path(objects.__file__).parent / "ai_patch.py").read_text(
        encoding="utf-8")
    assert "code_taken" not in patch_src, \
        "存量包修订不该做新建编码撞库校验（它修订的就是已有对象）"


@case("BO53", "bo", "对话克隆：照上传的对象包快照生成一模一样的新对象",
      "P0", ["描述点名关联目标 + 克隆词才触发（只点名不算）",
             "字段编码/名称/类型/长度/候选值/级联/子表列原样复制",
             "AI 只起新名字，起名失败回退「原名副本」",
             "dic 字段不带旧字典 key（新对象的 key 由编码重新生成）",
             "快照不在时提示先上传对象包，退化成从零设计"])
def _():
    """2026-11-26 用户要求：导入对象 zip 后，AI 对话说「生成与它完全一样的」，
    要能克隆。AI 抄几十个字段必丢细节，实现是程序化复制 + AI 起名。"""
    import json as _json

    from pp6kit import projlink, webui
    from pp6kit.model import BoField

    # ---- ① 意图识别：点名 + 克隆词
    target = projlink.target_for("projchange", "项目变更", "pp_projchange", "", "snapshot")
    assert webui._clone_intent("生成与项目变更完全一样的字段 所有字段都要", target) is True
    assert webui._clone_intent("帮我设计一个项目变更对象", target) is False, \
        "只点名不算克隆"
    assert webui._clone_intent("生成与项目变更完全一样的字段", projlink.target_for(
        "contract", "合同", "pp_contract", "", "snapshot")) is False, \
        "克隆词有了但没点名目标"
    assert webui._clone_intent("生成一个采购申请", target) is False

    # ---- ② 快照字段 → build_bo spec：全要素复制
    snap = projlink.Snapshot(
        source="package_upload", generated_at="2026-11-26T16:00:00+08:00",
        project={"code": "projchange", "name": "项目变更", "tbl": "pp_projchange"},
        fields=[
            projlink.ProjectField(
                code="name", name="变更名称", type_new="varchar", length=200, sn=1),
            projlink.ProjectField(
                code="changeType", name="变更类型", type_new="dic", sn=2,
                choices=["范围变更", "进度变更", "成本变更"]),
            projlink.ProjectField(
                code="status", name="状态", type_new="dic", sn=3,
                dict=projlink.DictMeta(ref="change_status", name="变更状态",
                                       stru_type="1", scope="GLOBAL",
                                       items=(projlink.DictItem(key="open", name="待处理", sn=1),
                                              projlink.DictItem(key="done", name="已完成", sn=2)))),
            projlink.ProjectField(
                code="level", name="影响级别", type_new="dic", sn=4,
                choices=["高", "中", "低"], cascade_parent="changeType",
                choice_groups={"范围变更": ["高", "中"], "进度变更": ["低"]}),
            projlink.ProjectField(
                code="projectId", name="项目选择", type_new="object",
                object_type="project", sn=5),
            projlink.ProjectField(
                code="items", name="变更明细", type_new="table", sn=6,
                table_columns=[{"name": "内容", "type": "varchar", "precision": 0,
                                "widthPercent": 60, "required": True, "values": []}]),
        ])
    spec = webui._clone_fields_spec(snap)
    by_code = {f["code"]: f for f in spec}
    assert by_code["name"]["type"] == "varchar" and by_code["name"]["length"] == 200
    assert by_code["changeType"]["values"] == ["范围变更", "进度变更", "成本变更"]
    # dic 不带 objectType（旧字典 key 对新对象是失效引用，新 key 由编码重新生成）
    assert "objectType" not in by_code["changeType"], by_code["changeType"]
    # 全局字典字段的候选值从 dict.items 取显示名
    assert by_code["status"]["values"] == ["待处理", "已完成"]
    # 级联与分组
    assert by_code["level"]["cascadeParent"] == "changeType"
    assert by_code["level"]["choiceGroups"] == {"范围变更": ["高", "中"], "进度变更": ["低"]}
    # object 保留指向；子表列原样
    assert by_code["projectId"]["objectType"] == "project"
    assert by_code["items"]["columns"][0]["name"] == "内容"

    # ---- ③ 克隆结果：AI 起名 mock 成功路径 / 失败回退
    from pp6kit.nlq import llm as _llm
    old_chat = _llm.chat_any
    _llm.chat_any = lambda *a, **k: (
        _json.dumps({"name": "项目变更二期", "code": "projchange2"},
                    ensure_ascii=False), {"model": "fake"})
    try:
        res = webui._clone_bo_result(snap, target, "生成与项目变更完全一样的字段", {})
        bo = res["bo"]
        assert bo.code == "projchange2" and bo.name == "项目变更二期", res
        # 字段数与快照一致（系统字段除外——那部分 build_bo 自动补）
        # name 是系统内置字段：克隆时同样不当业务字段，出包时由 builder 自动补
        codes = [f.code for f in bo.fields]
        assert "name" not in codes, codes
        for need in ("changeType", "status", "level", "projectId", "items"):
            assert need in codes, codes
        level = bo.field_by_code("level")
        assert level.choices == ["高", "中", "低"], level.choices
        assert level.cascade_parent == "changeType", level.cascade_parent
        assert level.choice_groups == {"范围变更": ["高", "中"], "进度变更": ["低"]}
        assert "已照「项目变更」克隆" in res["notices"][0], res["notices"]
    finally:
        _llm.chat_any = old_chat

    # 起名失败 → 回退「原名副本」
    def _no_key(*a, **k):
        raise RuntimeError("no key")
    _llm.chat_any = _no_key
    try:
        res = webui._clone_bo_result(snap, target, "照项目变更复制一份", {})
        assert res["bo"].code == "projchange_copy", res["bo"].code
        assert res["bo"].name == "项目变更副本", res["bo"].name
        assert any("没起成新名字" in n for n in res["notices"]), res["notices"]
    finally:
        _llm.chat_any = old_chat

    # ---- ④ 旧快照（没存候选值）给出重新上传提示
    old_snap = projlink.Snapshot(
        source="package_upload", project={"code": "projchange", "name": "项目变更"},
        fields=[projlink.ProjectField(code="changeType", name="变更类型",
                                      type_new="dic", sn=1)])
    hint = webui._clone_missing_values_hint(old_snap)
    assert "重新上传" in hint, hint

    # ---- ⑤ 生成链路分流：带头 + 点名 + 克隆词 → 走克隆而不是从零设计
    class _FakeDecisions(dict):
        pass
    decisions = {"version": 1, "objects": {}, "snapshot": "0123456789abcdef0123"}
    old_ready = webui.objects._db_ready
    webui.objects._db_ready = lambda: None
    old_load = projlink.load_snapshot
    old_load_file = projlink.load_snapshot_file
    projlink.load_snapshot = lambda token=None, target=None, **kw: snap
    # resolve_target 也会按 token 读快照文件（_ai_link_target 阶段），一并 mock
    projlink.load_snapshot_file = lambda token=None, force=False, **kw: snap
    from pp6kit.nlq import llm as _llm2
    _llm2.chat_any = lambda *a, **k: (
        _json.dumps({"name": "项目变更二期", "code": "projchange2"},
                    ensure_ascii=False), {"model": "fake"})
    try:
        header = _json.dumps(decisions, ensure_ascii=False)
        out = webui.ai_generate_bo(
            {"description": "生成与项目变更完全一样的字段 所有字段都要"},
            header)
        codes = [f["code"] for f in out["bo"]["fields"]]
        assert "changeType" in codes and "level" in codes, codes
        assert any("已照「项目变更」克隆" in n for n in out["notices"]), out["notices"]
    finally:
        webui.objects._db_ready = old_ready
        projlink.load_snapshot = old_load
        projlink.load_snapshot_file = old_load_file
        _llm2.chat_any = old_chat


@case("BO54", "bo", "手填物理列名缺尾下划线时自动补", "P0",
      ["contract_amount → contract_amount_",
       "已带 _ 的保持原样（不重复补）"])
def _():
    x = bo_xml([field("contract", "合同金额", "数字", **{"物理列名": "contract_amount"})])
    assert attr_of(x, "attribute", "heTongJinE", "fieldName") == "contract_amount_"
    y = bo_xml([field("contract", "合同金额", "数字", **{"物理列名": "contract_amount_"})])
    assert attr_of(y, "attribute", "heTongJinE", "fieldName") == "contract_amount_"


def _raw_xlsx(rows: list[list], sheet: str = "Sheet1") -> bytes:
    """按行直接造一个 xlsx（不走 spec 模板——字段清单表不是标准填写表）。

    None 写成空单元格，靠 openpyxl 原生序列化，和真实文件一致。
    """
    import io as _io

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for row in rows:
        ws.append(list(row))
    buf = _io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@case("BO55", "bo", "字段清单表（字段|字段类型）识别成表单规格", "P0",
      ["两列表头命中「字段名+类型说明」关键词、数据行≥5 → kind=form，每行一个字段",
       "空行跳过（样本第 16 行是整行空），字段数与有效行数一致",
       "样例字段 label/note 正确（note 是第二列整句说明）",
       "label 里的括号连同内容全删（「上报人（自动识别）」→「上报人」），原写法留在 rawLabel",
       "render_summary 的 form 输出包含全部字段名（原来只有 2 行概要）",
       "真实样本：问题管理表单.xlsx 的 24 个字段全量进概要"])
def _():
    from pp6kit import ai_sheet

    # ① 内存构造：仿「问题管理表单.xlsx」的两列字段清单，中间插一行空行
    rows = [["字段", "字段类型"]]
    data = [
        ["问题ID号", "字符串，PMS 侧按此去重"],
        ["报警等级", "R1 / R2 / R3"],
        ["上报人（自动识别）", "同上（userId）"],
        ["上报部门（自动识别）", "部门 ID 数组（推送前建议转部门名）"],
        ["报警标题（必填）", "文本"],
        ["异常发生时间（必填）", "毫秒时间戳"],
        ["现场照片 / 附件（非必填）", "平台文件对象数组"],
        ["当前状态（问题阶段）", "下拉选项：定义问题，评估分派中，原因分析"],
        ["异常项目整改责任人", "userId（读回姓名数组）"],
        ["异常项目责任部门", "文本，根据整改责任人匹配责任部门"],
    ]
    rows += data[:5] + [[None, None]] + data[5:]
    summary = ai_sheet.summarize(_raw_xlsx(rows))
    sh = summary["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    assert len(sh["fields"]) == len(data), len(sh["fields"])  # 空行被跳过
    # 2026-12-18 口径：字段名里括号连同内容全删，只留主干
    assert [f["label"] for f in sh["fields"]] == [
        "问题ID号", "报警等级", "上报人", "上报部门", "报警标题",
        "异常发生时间", "现场照片 / 附件", "当前状态",
        "异常项目整改责任人", "异常项目责任部门"]
    by = {f["label"]: f for f in sh["fields"]}
    assert by["报警标题"]["note"] == "文本"
    # 原写法留在 rawLabel（概要里「原写法：…」给模型看 required/readonly）
    assert by["上报人"]["rawLabel"] == "上报人（自动识别）"
    assert by["报警标题"]["rawLabel"] == "报警标题（必填）"
    assert by["问题ID号"]["note"] == "字符串，PMS 侧按此去重"
    assert by["异常项目责任部门"]["note"] == "文本，根据整改责任人匹配责任部门"
    assert "dropped" in sh and sh["dropped"] == 0
    # inventory 计数也按 form 走
    assert summary["inventory"][0]["kind"] == "form"
    assert summary["inventory"][0]["fieldCount"] == len(data)

    # ② render_summary：全部字段名都要出现（bug 现场是只有 2 行概要）
    text = ai_sheet.render_summary(summary)
    for r in data:
        assert r[0] in text, f"render_summary 缺字段 {r[0]}"
    assert "上报人（自动识别）" in text      # 原写法仍给模型看
    assert "【表单 Sheet1】" in text

    # ③ 第三列起拼接进说明：字段|类型|备注 三列的清单不丢备注
    tri = [["字段", "字段类型", "备注"]]
    tri += [[f"字段{i}", "文本", f"备注{i}"] for i in range(1, 7)]
    s3 = ai_sheet.summarize(_raw_xlsx(tri))
    f3 = s3["sheets"][0]["fields"][0]
    assert f3["note"] == "文本；备注1", f3["note"]

    # ④ 真实样本（在才跑；微信临时目录可能已被清理）
    from pathlib import Path

    from tests._harness import skip

    real = Path("/Users/asaki/Library/Containers/com.tencent.xinWeChat/Data/Documents"
                "/xwechat_files/wxid_jyj5m9o6nfya22_021b/temp/RWTemp/2026-12/"
                "2112fc4feeac6ce83c4e54024bd1184c/问题管理表单.xlsx")
    if not real.is_file():
        skip("缺少真实样本 问题管理表单.xlsx（①②③ 已跑完，只跳过真实样本段）")
    rs = ai_sheet.summarize(real.read_bytes())
    rsh = rs["sheets"][0]
    assert rsh["kind"] == "form", rsh.get("kind")
    assert len(rsh["fields"]) == 24, len(rsh["fields"])
    assert rsh["fields"][0]["label"] == "问题ID号"
    assert ai_sheet.render_summary(rs).count("  - ") == 24


@case("BO56", "bo", "字段清单识别的防误判护栏：真数据表不被劫持", "P0",
      ["表头 ≥5 列的数据表仍走 table 分支（即使前两列命中关键词）",
       "第二列不命中类型/说明关键词（名称|编码 对照表）不算字段清单",
       "数据行 <5 不算；第一列取值重复率高（distinct 比例 <0.8）不算",
       "普通数据表的 kind=table、样例值概要不回退"])
def _():
    from pp6kit import ai_sheet

    # ① 普通 5 列数据表：即使表头第一列含「字段」也不能被劫持
    five = [["字段名称", "编码", "数量", "金额", "日期"]]
    five += [[f"物料{i}", f"WL{i:03d}", i * 10, i * 100.5, "2026-01-0%d" % (i + 1)]
             for i in range(1, 7)]
    s = ai_sheet.summarize(_raw_xlsx(five))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")
    assert [c["header"] for c in s["sheets"][0]["columns"]][:2] == ["字段名称", "编码"]

    # ② 两列对照表（名称|编码）：第二列不命中类型/说明关键词，天然排除
    duo = [["名称", "编码"]] + [[f"项目{i}", f"PJ{i:03d}"] for i in range(1, 9)]
    s = ai_sheet.summarize(_raw_xlsx(duo))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")

    # ③ 表头命中但数据行只有 4 行：不够字段清单的规模，走数据表
    short = [["字段", "字段类型"]] + [[f"字段{i}", "文本"] for i in range(1, 5)]
    s = ai_sheet.summarize(_raw_xlsx(short))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")

    # ④ 第一列重复率高（分组数据）：不是「每行一个字段」，不劫持
    dup = [["字段", "字段类型"]]
    dup += [[["月度", "季度"][i % 2], f"说明{i}"] for i in range(8)]
    s = ai_sheet.summarize(_raw_xlsx(dup))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")

    # ⑤ 第一列取值超长：更像普通文本数据，不劫持
    long = [["字段", "字段类型"]]
    long += [[f"这是一个特别长的取值用来撑过四十个字符上限的边界测试{i:02d}"
              f"再补几个字确保超过四十字的长度限制约束生效", "文本"] for i in range(6)]
    s = ai_sheet.summarize(_raw_xlsx(long))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")


@case("BO57", "bo", "字段清单的 SHEET_EXTRA 映射口径进提示词", "P1",
      ["无【】标记的字段清单有一段专门说明，模型能看到第三种输入形态",
       "枚举取值（R1 / R2 / R3）→ dic+values、毫秒时间戳 → datetime、"      "userId → user、部门 ID → department、附件 → attachment、下拉选项：… → dic",
       "括号后缀口径：必填→required、非必填不设 required、自动识别→readonly、"
       "其余括号连同内容一律删掉（不再保留在字段名里），删掉的原文进 desc"])
def _():
    from pp6kit import ai_sheet

    extra = ai_sheet.SHEET_EXTRA
    for kw in ("无【】标记的字段清单", "R1 / R2 / R3", "values", "毫秒时间戳",
               "datetime", "userId", "department", "attachment", "下拉选项",
               "必填", "非必填", "readonly"):
        assert kw in extra, f"SHEET_EXTRA 缺少口径关键词：{kw}"


@case("BO58", "bo", "AI 字段级必填与数组多选落进 BoField（不再被悄悄丢掉）", "P0",
      ["build_bo 读字段 required（布尔与字符串 \"true\" 都认）→ BoField.required",
       "没给 required 的字段保持 False，不误标",
       "to_dict 把 required 带出去（预览/再改一版往返不丢）",
       "options.isMultiple 与顶层 isMultiple 两种写法都落 options（仅 dic/user/department）"])
def _():
    from pp6kit import ai_bo

    spec = {"name": "问题管理", "fields": [
        {"code": "title", "name": "报警标题", "type": "varchar", "required": True},
        {"code": "occurPlace", "name": "异常发生地点", "type": "varchar",
         "required": "true"},                     # 模型偶发给字符串
        {"code": "issueId", "name": "问题ID号", "type": "varchar"},  # 源表没标必填
        {"code": "stakeholders", "name": "干系人（报警）", "type": "user",
         "options": {"isMultiple": True}},        # 干系人 userId 数组
        {"code": "reportDept", "name": "上报部门", "type": "department",
         "isMultiple": True},                     # 克隆 spec 的顶层写法
        {"code": "spreadDesc", "name": "横展效果说明", "type": "clob",
         "isMultiple": True},                     # clob 不认 isMultiple（噪声）
    ]}
    bo, _ = ai_bo.build_bo(spec)
    by = {f.code: f for f in bo.fields}
    assert by["title"].required is True
    assert by["occurPlace"].required is True
    assert by["issueId"].required is False
    assert (by["stakeholders"].options or {}).get("isMultiple") is True
    assert (by["reportDept"].options or {}).get("isMultiple") is True
    assert "isMultiple" not in (by["spreadDesc"].options or {})

    # to_dict 往返：required / isMultiple 都要能带出去，预览改一版才不丢
    payload = ai_bo.to_dict(bo)
    pf = {f["code"]: f for f in payload["fields"]}
    assert pf["title"]["required"] is True
    assert pf["occurPlace"]["required"] is True
    assert pf["issueId"]["required"] is False
    assert pf["stakeholders"]["isMultiple"] is True
    assert pf["reportDept"]["isMultiple"] is True
    assert pf["spreadDesc"]["isMultiple"] is False


@case("BO59", "bo", "表单必填合并字段级 required，只读字段强制不必填", "P0",
      ["AI 的 required 清单 ∪ 字段级 required（源表「（必填）」标注）都落控件必填",
       "readonly 字段即使被 AI 点名必填也不必填（自动带出字段用户填不了）",
       "两头都没依据的字段不因合并而误必填",
       "字段清单把必填/只读状态传给模型（_compact_fields 标出来）"])
def _():
    from pp6kit import ai_bo, ai_form
    from pp6kit.model import FORM_CREATE

    spec = {"name": "问题管理", "fields": [
        {"code": "title", "name": "报警标题", "type": "varchar", "required": True},
        {"code": "reporter", "name": "上报人", "type": "user",
         "readonly": True, "required": True},     # 源表标了必填却又是自动识别
        {"code": "occurTime", "name": "异常发生时间", "type": "datetime",
         "required": True},
        {"code": "spreadDesc", "name": "横展效果说明", "type": "clob"},
    ]}
    bo, _ = ai_bo.build_bo(spec)
    # AI 的表单设计把只读的上报人也猜进必填（真实审计里出现过）
    layout = {"groups": [{"title": "基本信息",
                          "fields": ["title", "reporter", "occurTime", "spreadDesc"]}],
              "required": ["reporter"]}
    form, _notes = ai_form.build_form(layout, bo, "create_issue", FORM_CREATE, "新建")
    req = {f.name: f.required for f in form.fields}
    assert req["title"] is True          # 字段级 required（AI 没点名）
    assert req["occurTime"] is True      # 字段级 required
    assert req["reporter"] is False      # readonly 压过 AI 猜测与字段级标注
    assert req["spreadDesc"] is False    # 两头都没有依据
    ro = {f.name: f.readonly for f in form.fields}
    assert ro["reporter"] is True

    # generate 给模型的字段清单要带上必填/只读状态，否则只能瞎猜
    items = {x["code"]: x for x in ai_form._compact_fields(bo)}
    assert items["title"].get("必填") is True
    assert items["occurTime"].get("必填") is True
    assert items["reporter"].get("只读") is True
    assert "必填" not in items["spreadDesc"]


@case("BO60", "bo", "必填与多选口径写进 SYSTEM / SHEET_EXTRA / 表单设计提示词", "P1",
      ["ai_bo.SYSTEM：数组/多个/清单 → user/department 输出 options.isMultiple=true，"
       "readonly 字段不得必填、没依据不猜必填",
       "SHEET_EXTRA：（必填）→ required=true、（非必填）→ required=false、"
       "数组语义 → isMultiple、只读字段不得必填",
       "ai_form.SYSTEM：字段清单标必填的必须进 required、readonly 一律不必填"])
def _():
    from pp6kit import ai_bo, ai_form, ai_sheet

    s = ai_bo.SYSTEM
    for kw in ("isMultiple", "数组", "多个", "清单", "user / department",
               "required", "readonly", "明确标注必填"):
        assert kw in s, f"ai_bo.SYSTEM 缺少口径关键词：{kw}"
    e = ai_sheet.SHEET_EXTRA
    for kw in ("required", "true", "false", "（必填）", "（非必填）",
               "isMultiple", "数组", "user / department", "一律不得"):
        assert kw in e, f"SHEET_EXTRA 缺少口径关键词：{kw}"
    f = ai_form.SYSTEM
    for kw in ("必填", "只读", "readonly", "不要猜"):
        assert kw in f, f"ai_form.SYSTEM 缺少口径关键词：{kw}"


@case("BO61", "bo", "「再改一版」沿用字段级 required / readonly（模型不回带也不丢）", "P0",
      ["模型 spec 不回带 required/readonly 时按旧 payload 沿用（同 length 的口径）",
       "_compact 把 required 传给模型（看得见才抄得回，抄不回还有兜底）",
       "沿用后的 required 经 build_form 落进表单控件必填",
       "readonly 字段保持不必填（改一句话不退回必填全丢）"])
def _():
    import json as _json
    from pp6kit import ai_refine

    # 模型只回带 code/name/type——required/readonly 都不回（丢字段的真实形态）
    fake = {"bo": {"code": "bo61_demo", "name": "问题跟踪",
                   "fields": [
                       {"code": "title", "name": "报警标题", "type": "varchar"},
                       {"code": "reporter", "name": "上报人", "type": "user"},
                       {"code": "occurTime", "name": "异常发生时间", "type": "datetime"},
                   ]},
            "form": {"key": "create_bo61_demo", "name": "新建问题跟踪",
                     "fields": [{"name": "title", "label": "报警标题", "type": "text"},
                                {"name": "reporter", "label": "上报人", "type": "user"},
                                {"name": "occurTime", "label": "异常发生时间", "type": "date"}]},
            "changes": ["改了类型"]}
    captured = {}

    def _chat(cfg, msgs, timeout=90, max_tokens=0):
        captured["user"] = msgs[-1]["content"]
        return _json.dumps(fake, ensure_ascii=False), {"model": "fake"}

    old = ai_refine.llm.chat_any
    ai_refine.llm.chat_any = _chat
    try:
        payload = {
            "instruction": "把异常发生时间改成日期类型",
            "bo": {"code": "bo61_demo", "name": "问题跟踪", "fields": [
                {"code": "title", "name": "报警标题", "type": "varchar",
                 "required": True},
                {"code": "reporter", "name": "上报人", "type": "user",
                 "readonly": True},
                {"code": "occurTime", "name": "异常发生时间", "type": "varchar",
                 "required": True},
            ]},
            "form": {"key": "create_bo61_demo", "name": "新建问题跟踪", "fields": [
                {"name": "title", "label": "报警标题", "type": "text",
                 "required": True},
                {"name": "reporter", "label": "上报人", "type": "user"},
                {"name": "occurTime", "label": "异常发生时间", "type": "text"},
            ]},
        }
        res = ai_refine.refine(payload, {})
    finally:
        ai_refine.llm.chat_any = old

    # ① _compact 把 required 带给了模型（json indent=1 的写法）
    assert '"required": true' in captured["user"], "当前结果里看不到 required"

    # ② 兜底沿用：模型没回带，按旧 payload 补回
    by = {f["code"]: f for f in res["bo"]["fields"]}
    assert by["title"]["required"] is True, "必填被「再改一版」丢掉了"
    assert by["occurTime"]["required"] is True
    assert by["reporter"]["required"] is False
    assert by["reporter"]["readonly"] is True, "只读标记被「再改一版」丢掉了"
    assert by["title"]["readonly"] is False

    # ③ 表单控件：沿用后的 required 落必填；readonly 强制不必填
    ff = {f["name"]: f for f in (res["form"] or {}).get("fields", [])}
    assert ff["title"]["required"] is True
    assert ff["occurTime"]["required"] is True
    assert ff["reporter"]["required"] is False
    assert ff["reporter"]["readonly"] is True


@case("BO62", "bo", "多选 user/department/dic 长度不足 1000 时放宽，不再截断", "P0",
      ["模板链：显式 length=20 + isMultiple=true（模型爱照示例抄的小值）→ 1000",
       "单选字段长度原样（20 就是 20，不被误放宽）",
       "显式给了更大的长度（2000）保留",
       "AI 链路：build_bo 产出的多选 BoField 经 resolved() 同样放宽"])
def _():
    from pp6kit import ai_bo

    x = pick(build({
        S.S_BO: [{"对象名称": "问题跟踪", "对象编码": "issue_track",
                  "物理表名": "pp_issue_track"}],
        S.S_FIELD: [
            field("issue_track", "上报部门", "部门", 字段编码="reportDept",
                  长度=20, 扩展参数='{"isMultiple": true}'),
            field("issue_track", "上报人", "用户", 字段编码="reporter",
                  长度=20),
            field("issue_track", "标签", "选项", 字段编码="tags",
                  选项值="a,b", 长度=20, 扩展参数='{"isMultiple": true}'),
            field("issue_track", "抄送人", "用户", 字段编码="ccUsers",
                  长度=2000, 扩展参数='{"isMultiple": true}'),
        ],
    }), "bo/")
    by = {attrs(t)["code"]: attrs(t) for t in all_tags(x, "attribute")}
    assert by["reportDept"]["length"] == "1000", by["reportDept"]
    assert by["reporter"]["length"] == "20", by["reporter"]
    assert by["tags"]["length"] == "1000", by["tags"]
    assert by["ccUsers"]["length"] == "2000", by["ccUsers"]

    # AI 链路：模型照 SYSTEM 示例抄 length=20 + options.isMultiple
    bo, _ = ai_bo.build_bo({"name": "问题跟踪", "fields": [
        {"code": "stakeholders", "name": "干系人（报警）", "type": "user",
         "length": 20, "options": {"isMultiple": True}},
        {"code": "reporter", "name": "上报人", "type": "user", "length": 20},
    ]})
    assert bo.field_by_code("stakeholders").resolved()["length"] == 1000
    assert bo.field_by_code("reporter").resolved()["length"] == 20


# ---------------------------------------------------------------- 条目清单型规格表
# 「科技创新成果数据配置项.xlsx」：表头是 条目序号|待填写条目|功能设置|选项，
# 每行一个字段。过去三个识别器全不命中 → 落进数据表分支，AI 只看到 4 个「列」。

_ITEMLIST_A = [
    ["条目序号", "待填写条目", "功能设置", "选项"],
    [1, "华润方签约法人单位*（必填）", "下拉选项；可多选",
     "公司内部企业名称、研究院名称；可通过输入关键字检索"],
    [2, "“一体两翼”归属单位*（必填）", "下拉选项，单选", "华润三九、天士力、昆药集团"],
    [3, "合作方（高校、医院或科研机构等，需明确到具体学院、科室和部室）*（必填）",
     "手动输入；可通过关键字检索", None],
    [4, "合作方式：包括但不限于成果转让、技术开发（委托研发/合作研发）、人才培养、"
        "共建实体（含成立公司、研发中心、中试基地等）*（必填）", "下拉选项；多选",
     "成果转让、技术开发（委托研发/合作研发）、人才培养、共建实体、其他"],
    [5, "合作成立时间（签约时间）*（必填）",
     "弹出日历，手动选择具体日期，固定展示格式，20XX-XX-XX", None],
    [6, "项目经费总额（万元）*（必填）", "手动输入文本", None],
    [7, "实体研究组织地点",
     "关联上一选项；若是，则手动输入文本； 若否；则无需填写", None],
    [8, "合同执行年限*（必填）", "X年/长期", None],
    # 整行只有一格的备注行：不是字段
    [None, "只统计共建平台类产学研合作。直接项目合作协议等不纳入统计范围。",
     None, None],
]


@case("BO63", "bo", "条目清单型规格表（条目序号|待填写条目|功能设置|选项）识别成表单规格", "P0",
      ["变体 A：识别成 kind=form，每行一个字段（不再是 4 个「列」）",
       "必填标记被剥掉、括号连同内容全删（「合作方（高校…）」→「合作方」、「项目经费总额（万元）」→「项目经费总额」）",
       "被删掉的括号原文进 descNote（说明），原写法留在 rawLabel",
       "「XX：包括但不限于…」只取 XX 当字段名",
       "下拉/单选/多选字段拿到 values；手动输入字段没有 values",
       "选项列原文永远单独给出去（optRaw），解析层不替模型判断",
       "「关联上一选项」这类联动说明不当候选值",
       "整行只有一格的备注行不算字段",
       "render_summary 输出「功能设置：…｜候选值：…｜选项列：…｜必填｜说明：…｜原写法：…」"])
def _():
    from pp6kit import ai_sheet

    summary = ai_sheet.summarize(_raw_xlsx(_ITEMLIST_A))
    sh = summary["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    by = {f["label"]: f for f in sh["fields"]}
    # 备注行不算字段：8 个数据行 + 1 个备注行 → 8 个字段
    assert len(sh["fields"]) == 8, [f["label"] for f in sh["fields"]]
    assert "只统计共建平台类产学研合作" not in "".join(by)

    # 必填标记剥掉、括号连同内容全删（2026-12-18 口径）
    assert "华润方签约法人单位" in by
    assert by["华润方签约法人单位"]["required"] is True
    assert by["华润方签约法人单位"]["rawLabel"] == "华润方签约法人单位*（必填）"
    assert "合作方" in by, list(by)
    assert "合作方（高校" not in "".join(by)
    assert "合作成立时间" in by, list(by)
    assert "项目经费总额" in by, list(by)
    assert "合作方式" in by, list(by)
    assert not any("（" in lb or "(" in lb for lb in by), [lb for lb in by if "（" in lb]
    # 被删掉的括号原文 → 说明（descNote）；「（必填）」这类标记不算
    assert by["合作方"]["descNote"] == "高校、医院或科研机构等，需明确到具体学院、科室和部室"
    assert by["合作成立时间"]["descNote"] == "签约时间"
    assert by["项目经费总额"]["descNote"] == "万元"
    assert "descNote" not in by["华润方签约法人单位"]      # 只有（必填）标记
    # 原写法仍是源表原文（required/只读判定与「原写法：」用）
    assert by["合作方"]["rawLabel"].startswith("合作方（高校、医院或科研机构等")
    assert by["项目经费总额"]["rawLabel"] == "项目经费总额（万元）*（必填）"

    # 下拉类有候选值。解析层不替模型判断「这是不是候选值」，
    # 所以「可通过输入关键字检索」这种解释句也原样进了 values（宁可多给）
    assert by["华润方签约法人单位"]["values"] == [
        "公司内部企业名称", "研究院名称", "可通过输入关键字检索"]
    # 选项列原文永远单独给出去（optRaw），不靠 note 兜底
    assert by["华润方签约法人单位"]["optRaw"] == (
        "公司内部企业名称、研究院名称；可通过输入关键字检索")
    assert by["华润方签约法人单位"]["note"] == "下拉选项；可多选"
    assert by["“一体两翼”归属单位"]["values"] == ["华润三九", "天士力", "昆药集团"]
    assert by["合作方式"]["values"] == [
        "成果转让", "技术开发（委托研发/合作研发）", "人才培养", "共建实体", "其他"]
    # 手动输入 / 日历 / 联动说明：没有 values
    for label in ("合作方", "合作成立时间", "项目经费总额",
                  "实体研究组织地点", "合同执行年限"):
        assert "values" not in by[label], (label, by[label].get("values"))
    # 功能设置原文进 note，选项列原文在非下拉时也并进 note
    assert by["合同执行年限"]["note"] == "X年/长期"
    assert "关联上一选项" in by["实体研究组织地点"]["note"]

    # inventory 按 form 计数
    assert summary["inventory"][0]["kind"] == "form"
    assert summary["inventory"][0]["fieldCount"] == 8

    text = ai_sheet.render_summary(summary)
    assert "【表单 Sheet1】" in text
    assert "候选值：华润三九、天士力、昆药集团" in text
    assert "功能设置：下拉选项，单选" in text
    assert "必填" in text
    # 没有 values 的字段，选项列原文走「选项列：」这一段
    assert "选项列：" not in text  # 本样本非下拉行的选项列都是空的
    for f in sh["fields"]:
        assert f["label"] in text, f["label"]
    # 说明与原来写法都给模型看（不要再写回字段名）
    assert "说明：万元" in text
    assert "说明：签约时间" in text
    assert "原写法：项目经费总额（万元）*（必填）" in text


@case("BO64", "bo", "条目清单的子字段名列：字段名取子字段、待填写条目变分组", "P0",
      ["字段名列与功能设置列之间表头为空的那一列是子字段名列",
       "子字段格有值 → 它才是字段名，待填写条目的值作为 section",
       "子字段格为空 → 待填写条目就是字段名",
       "分组在 render_summary 里以〔分组〕出现"])
def _():
    from pp6kit import ai_sheet

    rows = [["条目序号", "待填写条目", None, "功能设置", "选项"],
            [1, "姓名*（必填）", None, "手动输入文本，如张XX", "填写，如张XX"],
            [3, "人才类型", "类别*（必填）", "下拉选项，单选",
             "国家级/省部级/市级/区级/集团级/公司级/其他"],
            [4, None, "国家级人才计划或人才称号【注2】*（必填）",
             "下拉选项；如中国科学院院士、国务院特殊津贴、百人计划等", None],
            [5, None, "除国家级外，其余人才计划或人才称号*（必填）", "手动输入文本", None],
            [6, None, "获得人才称号时间*（必填）", "手动输入文本。固定格式，20xx年x月", None],
            [7, "工作情况", "本企业任职岗位*（必填）",
             "根据姓名，直接关联组织架构中的人员岗位； 并请填报人核验", None],
            [8, None, "人员情况", "下拉选项；单选", "在职/离职/退休/退休返聘"]]
    summary = ai_sheet.summarize(_raw_xlsx(rows))
    sh = summary["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    labels = [f["label"] for f in sh["fields"]]
    assert labels == ["姓名", "类别", "国家级人才计划或人才称号【注2】",
                      "除国家级外，其余人才计划或人才称号", "获得人才称号时间",
                      "本企业任职岗位", "人员情况"], labels
    by = {f["label"]: f for f in sh["fields"]}
    # 子字段格为空 → 待填写条目就是字段名，分组为空
    assert by["姓名"]["section"] == ""
    # 子字段格有值 → 待填写条目的值是分组
    assert by["类别"]["section"] == "人才类型"
    assert by["国家级人才计划或人才称号【注2】"]["section"] == "人才类型"
    assert by["本企业任职岗位"]["section"] == "工作情况"
    assert by["人员情况"]["section"] == "工作情况"
    assert by["类别"]["values"] == ["国家级", "省部级", "市级", "区级",
                                    "集团级", "公司级", "其他"]
    # 手动输入的字段不给 values，但选项列原文必须给出去（示例提示由模型自己判）
    assert "values" not in by["姓名"]
    assert by["姓名"]["optRaw"] == "填写，如张XX"
    text = ai_sheet.render_summary(summary)
    assert "〔人才类型〕" in text


@case("BO65", "bo", "条目清单的并列多块：两块都被识别、块标题进 section", "P0",
      ["变体 C：隔一个整列全空的列后出现第二块（序号|字段名|功能设置|选项）",
       "变体 D：块标题落在各块的字段名列，块只有「字段名|功能设置」两列",
       "块标题行（功能设置为空）记为该块后续行的 section",
       "跨块重名字段按分组区分，不合并成一个"])
def _():
    from pp6kit import ai_sheet

    # ---- 变体 C：第二块有自己的序号列和选项列
    c_rows = [
        ["条目序号", "待填写条目", "功能设置", "选项", None, None, None, None, None],
        [1, "批件类型*（必填）", "下拉选项，单选", "生产批件，临床批件",
         None, None, None, None, None],
        ["若为生产批件，则", None, None, None, None, "若为临床批件，则", None, None, None],
        [2, "批件附件*（必填）", "上传附件，jpg、png、tiff、pdf等格式。", None,
         None, 2, "批件附件*（必填）", "上传附件，jpg、png、tiff、pdf等格式。", None],
        [3, "产品名称*（必填）",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None,
         None, 3, "通知书编号*（必填）",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None],
        [4, "类别*（必填）",
         "单选（根据上传的文件AI自动识别，识别完成后请填报人核验）",
         "中药/化药/生物药",
         None, 4, "规格",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None],
    ]
    s = ai_sheet.summarize(_raw_xlsx(c_rows))
    sh = s["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    assert "若为生产批件，则" in sh["sections"], sh["sections"]
    assert "若为临床批件，则" in sh["sections"], sh["sections"]
    by = {f["label"]: f for f in sh["fields"]}
    # 第一块：块标题之后的数据行归到「若为生产批件，则」；
    # 跨块重名全组统一带父条目名（2026-12-17：不再第一块落单、第二块才带前缀）
    assert by["若为生产批件，则·批件附件"]["section"] == "若为生产批件，则"
    assert by["类别"]["values"] == ["中药", "化药", "生物药"]
    # 第二块同样被识别，且重名字段按分组区分
    assert "通知书编号" in by
    assert by["通知书编号"]["section"] == "若为临床批件，则"
    dupes = [x for x in by if x.startswith("若为临床批件，则·")]
    assert "若为临床批件，则·批件附件" in dupes, list(by)

    # ---- 变体 D：块标题落在字段名列，后面的块只有「字段名|功能设置」
    # 真实排版：块标题行落在各块的字段名列（1 / 5 / 8 / 11），
    # 第 2、3、4 块只有「字段名|功能设置」两列，块间各隔一个整列全空的列。
    d_rows = [
        ["条目序号", "待填写条目", "功能设置", "选项"] + [None] * 9,
        [1, "合作类别*（必填）", "下拉选项，单选",
         "合作项目组织、合办国际机构、签订合作交流协议、参加国际组织"] + [None] * 9,
        [None, "合作项目组织", None, None, None, "合办国际机构", None, None,
         "签订合作交流协议", None, None, "参加国际组织", None],
        [2, "项目名称*（必填）", "手动输入文本", None, None,
         "机构名称*（必填）", "手动输入文本", None,
         "协议名称*（必填）", "手动输入文本", None,
         "国际组织名称*（必填）", "手动输入文本"],
        [3, "一体两翼所属单位*（必填）", "下拉选项，单选", "华润三九/昆药/天士力", None,
         "国家(地区)*（必填）", "手动输入文本", None,
         "签字日期*（必填）", "手动输入文本", None,
         "组织类型*（必填）", "手动输入文本"],
        [4, "国家（地区）", "手动输入文本", None, None,
         "机构法人类型*（必填）", "手动输入文本", None,
         "有效期限*（必填）", "手动输入文本", None,
         "会员类别*（必填）", "手动输入文本"],
    ]
    s2 = ai_sheet.summarize(_raw_xlsx(d_rows))
    sh2 = s2["sheets"][0]
    assert sh2["kind"] == "form", sh2.get("kind")
    for sec in ("合作项目组织", "合办国际机构", "签订合作交流协议", "参加国际组织"):
        assert sec in sh2["sections"], sh2["sections"]
    by2 = {f["label"]: f for f in sh2["fields"]}
    assert by2["项目名称"]["section"] == "合作项目组织"
    assert by2["机构名称"]["section"] == "合办国际机构"
    assert by2["协议名称"]["section"] == "签订合作交流协议"
    assert by2["国际组织名称"]["section"] == "参加国际组织"
    assert by2["一体两翼所属单位"]["values"] == ["华润三九", "昆药", "天士力"]


@case("BO66", "bo", "条目清单识别的防误判护栏：真数据表不被劫持", "P0",
      ["表头带「字段名称」的五列数据表仍走 table 分支",
       "名称|编码 对照表仍走 table 分支",
       "名称|类型 这种泛表头、没有选项列时不认",
       "功能设置列不是控件词汇（选项列存在也不认）",
       "条目数不足且表头不是硬词时不认"])
def _():
    from pp6kit import ai_sheet

    # ① 五列数据表：表头第一列含「字段」，仍然当数据表
    five = [["字段名称", "编码", "数量", "金额", "日期"]]
    five += [[f"物料{i}", f"WL{i:03d}", i * 10, i * 100.5, "2026-01-0%d" % (i + 1)]
             for i in range(1, 8)]
    s = ai_sheet.summarize(_raw_xlsx(five))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")

    # ② 名称|编码 对照表
    duo = [["名称", "编码"]] + [[f"项目{i}", f"PJ{i:03d}"] for i in range(1, 9)]
    s = ai_sheet.summarize(_raw_xlsx(duo))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")

    # ③ 名称|类型：泛表头且没有选项列 → 不认
    weak = [["名称", "类型"]] + [[f"字段{i}", "文本"] for i in range(1, 9)]
    s = ai_sheet.summarize(_raw_xlsx(weak))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")

    # ④ 有选项列，但「类型」列写的是普通数据、不是控件词汇 → 不认
    notctrl = [["条目序号", "待填写条目", "类型", "选项"]]
    notctrl += [[i, f"条目{i}", f"类别{i}", f"取值{i}"] for i in range(1, 9)]
    s = ai_sheet.summarize(_raw_xlsx(notctrl))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")

    # ⑤ 条目太少、且表头不是「功能设置/控件/填写方式」硬词 → 不认
    few = [["条目序号", "待填写条目", "类型", "选项"]]
    few += [[i, f"条目{i}", "下拉选项，单选", "是/否"] for i in range(1, 4)]
    s = ai_sheet.summarize(_raw_xlsx(few))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")


@case("BO67", "bo", "条目清单的 SHEET_EXTRA 映射口径进提示词", "P1",
      ["第四种输入形态有专门一段说明",
       "功能设置 → 类型：下拉 dic、手动输入 varchar、日历 datetime、附件 attachment",
       "候选值原样填进 values、不改写不增删",
       "字段名清洗口径：括号连同内容一律删掉（不再叫「保留语义括号」）、"
       "「XX：包括但不限于…」只取 XX、删掉的括号原文进 desc",
       "「关联上一选项」是联动说明，不当类型也不当候选值",
       "每个条目都要输出，一个都不能少"])
def _():
    from pp6kit import ai_sheet

    extra = ai_sheet.SHEET_EXTRA
    for kw in ("条目清单型规格表", "条目序号", "待填写条目", "功能设置",
               "候选值", "下拉选项", "手动输入", "弹出日历", "上传附件",
               "自动带出", "readonly", "包括但不限于", "关联上一选项",
               "一个都不能少", "全删"):
        assert kw in extra, f"SHEET_EXTRA 缺少口径关键词：{kw}"
    # 旧口径（括号保留在字段名里）必须已经改掉——别让模型两头看到矛盾的话
    assert "保留在字段名里" not in extra
    assert "保留语义括号" not in extra
    # 第四段必须在第三段之后
    assert extra.index("条目清单型规格表") > extra.index("无【】标记的字段清单")


@case("BO68", "bo", "真实样本：科技创新成果数据配置项.xlsx 26 张表全部识别成条目清单", "P0",
      ["26 张 sheet 全部 kind=form（原来全是 table、只有 4 列）",
       "字段数明显大于 4（原来每张只有 4 个「列」）",
       "render_summary 出现「候选值」与「功能设置：」",
       "只读样本文件，不写回"])
def _():
    from pathlib import Path

    from pp6kit import ai_sheet
    from tests._harness import skip

    real = Path("/Users/asaki/Downloads/科技创新成果数据配置项.xlsx")
    if not real.is_file():
        skip("缺少真实样本 科技创新成果数据配置项.xlsx")
    raw = real.read_bytes()
    summary = ai_sheet.summarize(raw)
    inv = summary["inventory"]
    assert len(inv) == 26, len(inv)
    not_form = [i for i in inv if i["kind"] != "form"]
    assert not not_form, not_form
    # 硬验收线：字段数逐张钉死（科研平台/高层次人才因「备注」行不算字段各少 1）
    expect = {
        "产学研合作": 25, "科技奖项": 16, "标准": 14, "软件著作": 11,
        "科研平台": 12, "课题": 20, "高层次人才": 17, "生产临床批件": 29,
        "植物新品种": 12, "论文": 13, "企业资质认定": 13, "中试平台": 17,
        "企业科技创新成果转化情况": 19, "开展国际合作": 37, "新增专有技术": 9,
        "采购首台套": 8, "孵化器平台": 21, "科技产业园区": 17,
        "产业技术创新联盟": 11, "参与区域创新发展详情": 6, "企业科普": 35,
        "国家级标准化平台": 6, "科技成果应用推广": 14, "国产产品应用": 3,
        "登记技术合同": 7, "新产品收益": 6,
    }
    got = {i["name"]: i["fieldCount"] for i in inv}
    assert got == expect, {k: (got.get(k), v) for k, v in expect.items()
                           if got.get(k) != v}

    text = ai_sheet.render_summary(summary)
    assert "候选值：" in text
    assert "功能设置：" in text
    # 只读：不改样本文件
    assert real.read_bytes() == raw


# ------------------------------------------------ 条目清单的截断 / 选项列 / 混合表
# QA 独立验证打出的问题，逐条钉回归。编号从 BO69 起（BO63~BO68 是首版）。

def _big_itemlist(rows: int) -> list[list]:
    """造一份 rows 行的条目清单（每行一个字段）。"""
    out = [["条目序号", "待填写条目", "功能设置", "选项"]]
    for i in range(1, rows + 1):
        if i % 3 == 0:
            out.append([i, f"字段{i}*（必填）", "下拉选项，单选", "是/否"])
        else:
            out.append([i, f"字段{i}", "手动输入文本", None])
    return out


@case("BO69", "bo", "条目清单读全表：80 行清单必须出 80 个字段，不许静默截断", "P0",
      ["60 行快判上限对条目清单是静默丢字段——必须重读整张表",
       "80 行清单出 80 个字段",
       "真超过上限时 summary 带 truncated 标记 + notices 提示，不静默丢"])
def _():
    from pp6kit import ai_sheet

    s = ai_sheet.summarize(_raw_xlsx(_big_itemlist(80)))
    sh = s["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    assert len(sh["fields"]) == 80, len(sh["fields"])
    assert not s.get("notices"), s.get("notices")

    # 真超过上限：行数超过 ITEMLIST_READ_ROWS 时必须如实报告
    assert ai_sheet.ITEMLIST_READ_ROWS >= 1000
    huge = _big_itemlist(ai_sheet.ITEMLIST_READ_ROWS + 50)
    s2 = ai_sheet.summarize(_raw_xlsx(huge))
    sh2 = s2["sheets"][0]
    assert sh2["kind"] == "form"
    # 上限含表头行，所以字段数是上限 - 1
    assert len(sh2["fields"]) == ai_sheet.ITEMLIST_READ_ROWS - 1, len(sh2["fields"])
    assert sh2.get("truncated"), sh2.get("truncated")
    assert any("只读到前" in n for n in s2.get("notices") or []), s2.get("notices")


@case("BO70", "bo", "选项列原文永远给出去：功能设置不是下拉词时也出「选项列：」", "P0",
      ["功能设置是「手动输入文本/AI自动识别」但选项列写着真枚举时，不能只拼进 note",
       "字段带 optRaw，render_summary 输出「选项列：<原文>」",
       "下拉类字段仍然出「候选值」，不重复出选项列",
       "SHEET_EXTRA 写清选项列的判断口径（固定取值→dic、示例→不是候选值、拿不准判 dic）"])
def _():
    from pp6kit import ai_sheet

    rows = [["条目序号", "待填写条目", "功能设置", "选项"],
            [1, "权利取得方式", "根据上传的文件AI自动识别，识别完成后请填报人核验",
             "原始取得/继受取得"],
            [2, "首次发表日期", "根据上传的文件AI自动识别，识别完成后请填报人核验",
             "未发表/具体日期"],
            [3, "企业所属层级", "手动输入文本", "集团级/二级子公司/三级子公司/其他层级"],
            [4, "姓名", "手动输入文本，如张XX", "填写，如张XX"],
            [5, "是否在效期内", "根据证书获得时间和效期年限自动计算", "是/否"],
            [6, "一体两翼归属单位", "下拉选项，单选", "华润三九/天士力/昆药集团"]]
    s = ai_sheet.summarize(_raw_xlsx(rows))
    sh = s["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    by = {f["label"]: f for f in sh["fields"]}
    # 非下拉：没有 values，但选项列原文必须拿得到
    for label, raw in (("权利取得方式", "原始取得/继受取得"),
                       ("首次发表日期", "未发表/具体日期"),
                       ("企业所属层级", "集团级/二级子公司/三级子公司/其他层级"),
                       ("姓名", "填写，如张XX"),
                       ("是否在效期内", "是/否")):
        assert by[label].get("optRaw") == raw, (label, by[label].get("optRaw"))
        assert "values" not in by[label], label
    # 下拉：仍然是候选值
    assert by["一体两翼归属单位"]["values"] == ["华润三九", "天士力", "昆药集团"]

    text = ai_sheet.render_summary(s)
    assert "选项列：原始取得/继受取得" in text
    assert "选项列：未发表/具体日期" in text
    assert "选项列：集团级/二级子公司/三级子公司/其他层级" in text
    assert "候选值：华润三九、天士力、昆药集团" in text

    extra = ai_sheet.SHEET_EXTRA
    for kw in ("选项列：", "固定取值", "示例或格式提示", "拿不准就判 `dic`"):
        assert kw in extra, f"SHEET_EXTRA 缺少选项列口径关键词：{kw}"


@case("BO71", "bo", "混合表不许静默丢数据：数据表在上不劫持、数据表在下要截断并提示", "P0",
      ["表头行之上有 ≥2 行、每行 ≥3 个非空格 → 那是数据表，回退 table",
       "数据区中途出现另一张表的表头 → 在那一行截断，之后不再当字段",
       "截断必须出 notice，不静默丢"])
def _():
    from pp6kit import ai_sheet

    data6 = [[f"物料{i}", f"WL{i:03d}", i * 10, i * 100.5, f"2026-01-0{i}"]
             for i in range(1, 7)]
    items = [[i, f"字段{chr(64 + i)}", "手动输入文本", None] for i in range(1, 7)]

    # A：数据表在上、条目清单在下 → 不许劫持（改前上面 6 行被整段丢掉）
    a = [["物料", "编码", "数量", "金额", "日期"]] + data6
    a += [["条目序号", "待填写条目", "功能设置", "选项"]] + items
    sa = ai_sheet.summarize(_raw_xlsx(a))
    assert sa["sheets"][0]["kind"] == "table", sa["sheets"][0].get("kind")

    # B：条目清单在上、数据表在下 → 截断 + notice
    b = [["条目序号", "待填写条目", "功能设置", "选项"]] + items
    b += [["字段名称", "编码", "数量", "金额", "日期"]] + data6[:2]
    sb = ai_sheet.summarize(_raw_xlsx(b))
    shb = sb["sheets"][0]
    assert shb["kind"] == "form", shb.get("kind")
    assert [f["label"] for f in shb["fields"]] == [f"字段{chr(64 + i)}"
                                                  for i in range(1, 7)], \
        [f["label"] for f in shb["fields"]]
    assert any("另一张数据表" in n for n in sb.get("notices") or []), sb.get("notices")


@case("BO72", "bo", "选项列的解释尾巴在原文层截断，不连带丢掉真值", "P0",
      ["「是/否 文本框后备注：…」→ 是、否（否不能丢）",
       "「甲/乙/丙 说明：…」→ 甲、乙、丙",
       "「甲/乙/丙（备注：解释）」→ 甲、乙、丙",
       "整格就是「如：…」→ 整格丢弃",
       "切分后只按长度丢单个超长段"])
def _():
    from pp6kit import ai_sheet as A

    assert A._clean_option_values("是/否 文本框后备注：国家级包含国家科技进步奖") == ["是", "否"]
    assert A._clean_option_values("甲/乙/丙 说明：这是解释") == ["甲", "乙", "丙"]
    assert A._clean_option_values("甲/乙/丙（备注：解释）") == ["甲", "乙", "丙"]
    assert A._clean_option_values("如：20xx年国家科学技术进步奖、20xx年四川省科学技术进步奖") == []
    # 超长段只丢它自己，同段里已经切开的短真值保留
    long_seg = "甲/乙/" + "丙" * 80
    got = A._clean_option_values(long_seg)
    assert got == ["甲", "乙"], got


@case("BO73", "bo", "名称｜类型｜选项 字典定义表不被劫持（强/弱控件词两级）", "P0",
      ["文本/数字/日期 只算弱词，命中率护栏只认强词",
       "名称｜类型｜选项 的字典定义表仍走 table",
       "弱字段名表头 + 无硬词 + 无序号列时，命中率门槛提到 0.8"])
def _():
    from pp6kit import ai_sheet

    d = [["名称", "类型", "选项"]]
    d += [[f"字段{i}", ["文本", "数字", "日期"][i % 3], "男/女"] for i in range(1, 9)]
    s = ai_sheet.summarize(_raw_xlsx(d))
    assert s["sheets"][0]["kind"] == "table", s["sheets"][0].get("kind")
    assert [c["header"] for c in s["sheets"][0]["columns"]] == ["名称", "类型", "选项"]

    # 弱词不算命中：整列都是「文本/数字/日期」时强命中率 = 0 → 不认
    assert not ai_sheet._ctrl_hit("文本")
    assert not ai_sheet._ctrl_hit("数字")
    assert ai_sheet._ctrl_hit("下拉选项，单选")
    assert ai_sheet._ctrl_hit("上传附件，jpg、png")

    # 弱名表头 + 无硬词 + 无序号列 + 强命中率不到 0.8 → 不认
    weak = [["名称", "类型", "选项"]]
    weak += [[f"字段{i}", "下拉选项，单选" if i <= 3 else "文本", "是/否"]
             for i in range(1, 9)]
    s2 = ai_sheet.summarize(_raw_xlsx(weak))
    assert s2["sheets"][0]["kind"] == "table", s2["sheets"][0].get("kind")


@case("BO74", "bo", "选项列顿号切分逐段判断，不再全有或全无", "P0",
      ["短段照拆、超长段原样保留（不再整段不切）",
       "「甲、乙 丙、丁」里的空白漏网要补切",
       "完全没有分隔符时按空白切"])
def _():
    from pp6kit import ai_sheet as A

    assert A._split_option_values(
        "甲、乙、丙、对产品方法或者其改进所提出的新的技术方案") == [
        "甲", "乙", "丙", "对产品方法或者其改进所提出的新的技术方案"]
    assert A._split_option_values("甲、乙 丙、丁") == ["甲", "乙", "丙", "丁"]
    assert A._split_option_values(
        "国家重点研发计划 国家自然科学基金研发成果 《目录(2020年、2022年)》成果") == [
        "国家重点研发计划", "国家自然科学基金研发成果", "《目录(2020年、2022年)》成果"]
    # 括号里的分隔符不动
    assert A._split_option_values("成果转让、技术开发（委托研发/合作研发）、人才培养") == [
        "成果转让", "技术开发（委托研发/合作研发）", "人才培养"]


@case("BO75", "bo", "字段名清洗：括号连同内容全删；冒号只在括号深度 0 时截断", "P0",
      ["括号里的冒号连同整段括号一起删掉（项目名称（说明：如附件）→ 项目名称）",
       "全角半角、嵌套括号都删；删完为空才退回原名",
       "深度 0 的「XX：包括但不限于…」仍然只取 XX",
       "截出的前半段必须 ≤20 字"])
def _():
    from pp6kit import ai_sheet as A

    # 2026-12-18 口径：括号连同里面的内容一律删掉（用户：「字段后面括号里面的全删掉」）
    assert A._clean_label("项目名称（说明：如附件）") == "项目名称"
    assert A._clean_label("合作方（高校、医院等，说明：指具体学院）") == "合作方"
    assert A._clean_label("字段（注：即金额）") == "字段"
    assert A._clean_label("项目经费总额（万元）*（必填）") == "项目经费总额"
    assert A._clean_label("项目名称（含子项（甲、乙））") == "项目名称"
    assert A._clean_label("(此字段已废弃)项目编号") == "项目编号"
    assert A._clean_label("合作模式（合作各方出资类型、比例、方式)*（必填）") == "合作模式"
    # 删完为空 → 退回原样（不能把字段名删成空）
    assert A._clean_label("（纯括号）") == "（纯括号）"
    # 不配对的左括号：从第一个左括号起截断（后面整段都是注记）
    assert A._clean_label("项目（说明") == "项目"
    # 共享函数 naming.clean_field_name 同一口径
    from pp6kit import naming
    assert naming.clean_field_name("创新平台名称（参考附件2 ，如有请填具体名称，其余填否）") \
        == "创新平台名称"
    assert naming.clean_field_name(None) == ""
    # 删掉的括号原文可取出（进字段说明用）
    assert naming.paren_texts("合作方（高校、医院…）*（必填）") == ["高校、医院…", "必填"]
    assert naming.paren_texts("项目名称（含子项（甲、乙））") == ["含子项（甲、乙）", "甲、乙"]

    assert A._clean_label("合作方式：包括但不限于成果转让、技术开发") == "合作方式"
    # 前半段超过 20 字 → 不截
    long_head = "这是一个特别长的字段名字用来撑过二十个字符上限的边界测试"
    raw = long_head + "：包括但不限于甲、乙"
    assert A._clean_label(raw) == raw


@case("BO76", "bo", "条目清单的必填 / 只读 / 备注行口径", "P0",
      ["裸「必填」两字不算 required（是否必填 / 必填说明 / 必填项清单）",
       "带 * 或括号组（必填）/（必填项）/（必填，…）才算",
       "note 含 自动计算 判只读；含 核验/确认/修改/补充/更正 时不判只读",
       "「备注」这类字段名且功能设置/选项列都空 → 不当字段",
       "跨块重名字段带 alias，补齐链路不误判缺失"])
def _():
    from pp6kit import ai_sheet as A

    # required 只认标记形态
    for raw in ("是否必填", "必填说明", "必填项清单"):
        assert A._is_required(raw) is False, raw
    for raw in ("姓名*（必填）", "平台名称*（必填，以批复文件为准）",
                "是否存在企业内关联项目（必填项）", "合同执行年限*"):
        assert A._is_required(raw) is True, raw

    # readonly：自动计算算，含「核验」不算
    assert A._is_readonly("根据证书获得时间和效期年限自动计算。若证书已过期") is True
    assert A._is_readonly(
        "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）") is False
    assert A._is_readonly("根据关联项目名称自动带出项目编码") is True

    # 备注行：功能设置与选项列都空 → 不当字段
    rows = [["条目序号", "待填写条目", "功能设置", "选项"],
            [1, "字段A*（必填）", "手动输入文本", None],
            [2, "字段B", "下拉选项，单选", "是/否"],
            [3, "字段C", "手动输入文本", None],
            [4, "字段D", "上传附件", None],
            [5, "字段E", "手动输入文本", None],
            [6, "备注", None, None]]
    s = A.summarize(_raw_xlsx(rows))
    labels = [f["label"] for f in s["sheets"][0]["fields"]]
    assert "备注" not in labels, labels

    # 跨块重名字段带 alias
    c_rows = [
        ["条目序号", "待填写条目", "功能设置", "选项", None, None, None, None, None],
        [1, "批件类型*（必填）", "下拉选项，单选", "生产批件，临床批件",
         None, None, None, None, None],
        ["若为生产批件，则", None, None, None, None, "若为临床批件，则", None, None, None],
        [2, "批件附件*（必填）", "上传附件，jpg、png、tiff、pdf等格式。", None,
         None, 2, "批件附件*（必填）", "上传附件，jpg、png、tiff、pdf等格式。", None],
        [3, "产品名称*（必填）",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None,
         None, 3, "通知书编号*（必填）",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None],
        [4, "类别*（必填）",
         "单选（根据上传的文件AI自动识别，识别完成后请填报人核验）",
         "中药/化药/生物药",
         None, 4, "规格",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None],
    ]
    s2 = A.summarize(_raw_xlsx(c_rows))
    by = {f["label"]: f for f in s2["sheets"][0]["fields"]}
    dup = by["若为临床批件，则·批件附件"]
    assert dup["alias"] == "批件附件", dup
    # 老链路没有 alias，缺省必须兼容
    assert A._fieldlist_from_grid([["字段", "字段类型"]]
                                  + [[f"字段{i}", "文本"] for i in range(1, 7)]) is not None


# ---------------------------------------- 第三轮：护栏误伤 + 候选值切分回归（BO77+）
def _variant_d(nblocks: int) -> list[list]:
    """造一份 nblocks 个并列块的变体 D（块标题落在各块的字段名列）。

    版式：块 1 占 col0~3（序号|字段名|功能设置|选项），col4 是整列全空的分隔列，
    块 k（k≥2）占 name=5+(k-2)*3 / func=6+(k-2)*3。**每块 4 行数据**，
    所以字段数正好是 nblocks * 4。
    """
    width = 5 + (nblocks - 1) * 3 + 1
    hdr = ["条目序号", "待填写条目", "功能设置", "选项"] + [None] * (width - 4)
    title = [None] * width
    title[1] = "块1"
    for k in range(2, nblocks + 1):
        title[5 + (k - 2) * 3] = f"块{k}"
    rows = [hdr, title]
    for i in range(1, 5):
        r = [i, f"块1字段{i}", "手动输入文本", None] + [None] * (width - 4)
        for k in range(2, nblocks + 1):
            base = 5 + (k - 2) * 3
            r[base] = f"块{k}字段{i}"
            r[base + 1] = "手动输入文本"
        rows.append(r)
    return rows


@case("BO77", "bo", "并列块 ≥5 个时块标题行不许被当成「另一张表的表头」", "P0",
      ["块数 ≥5 时块标题行有 ≥5 个非空格，不能命中截断判据",
       "截断必须同时满足：已收集 ≥3 个字段 + 连续 ≥2 行像表头 + 本块功能设置不是控件词",
       "5/6/7 个并列块都正常识别，不再整表回退 table"])
def _():
    from pp6kit import ai_sheet

    for n in (2, 3, 4, 5, 6, 7):
        s = ai_sheet.summarize(_raw_xlsx(_variant_d(n)))
        sh = s["sheets"][0]
        assert sh["kind"] == "form", (n, sh.get("kind"))
        # 每块 4 行 → 字段数必须正好 n*4（>=6 太松，n=2 丢 2 个也过）
        assert len(sh["fields"]) == n * 4, (n, len(sh["fields"]), n * 4)
        assert not s.get("notices"), (n, s.get("notices"))


@case("BO78", "bo", "字段数核对用多重集：模型输出重名字段不塌缩、不静默丢", "P0",
      ["模型输出两次同名（两块各一个）时 Counter 不塌缩",
       "label 与 alias 任一命中即算已输出，且每命中一次扣减一次",
       "扣不上的才算缺失 → 补齐分支真的被触发",
       "老链路没有 alias 时缺省兼容"])
def _():
    import json as _json

    from pp6kit import ai_bo, ai_sheet
    from pp6kit.nlq import llm as _llm

    c_rows = [
        ["条目序号", "待填写条目", "功能设置", "选项", None, None, None, None, None],
        [1, "批件类型*（必填）", "下拉选项，单选", "生产批件，临床批件",
         None, None, None, None, None],
        ["若为生产批件，则", None, None, None, None, "若为临床批件，则", None, None, None],
        [2, "批件附件*（必填）", "上传附件，jpg、png、tiff、pdf等格式。", None,
         None, 2, "批件附件*（必填）", "上传附件，jpg、png、tiff、pdf等格式。", None],
        [3, "产品名称*（必填）",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None,
         None, 3, "通知书编号*（必填）",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None],
        [4, "类别*（必填）",
         "单选（根据上传的文件AI自动识别，识别完成后请填报人核验）",
         "中药/化药/生物药",
         None, 4, "规格",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None],
    ]
    summary = ai_sheet.summarize(_raw_xlsx(c_rows))
    labels = [f["label"] for f in summary["sheets"][0]["fields"]]
    assert "若为临床批件，则·批件附件" in labels, labels

    calls: list[str] = []

    def fake_chat(cfg, msgs, timeout=120, max_tokens=0):
        calls.append(msgs[-1]["content"])
        if len(calls) == 1:
            # 模型只输出原名「批件附件」两次（两块各一个）
            return _json.dumps({"name": "批件", "fields": [
                {"code": "a", "name": "批件附件", "type": "attachment"},
                {"code": "b", "name": "批件附件", "type": "attachment"},
            ]}, ensure_ascii=False), {"model": "mock"}
        return _json.dumps({"fields": []}, ensure_ascii=False), {"model": "mock"}

    class _Bo:
        fields: list = []
        code = "pp"
        name = "批件"

    orig = (_llm.chat_any, ai_bo._pick_provider, ai_bo.build_bo,
            ai_bo.fix_cascade_groups, ai_bo.fill_table_columns)
    _llm.chat_any = fake_chat
    ai_bo._pick_provider = lambda cfg: {"name": "mock"}
    ai_bo.build_bo = lambda spec, pool, strict_objects=True: (_Bo(), [])
    ai_bo.fix_cascade_groups = lambda bo, cfg: []
    ai_bo.fill_table_columns = lambda bo, cfg, hint="": []
    try:
        ai_sheet.analyze(summary, {}, known_objects=[])
    finally:
        (_llm.chat_any, ai_bo._pick_provider, ai_bo.build_bo,
         ai_bo.fix_cascade_groups, ai_bo.fill_table_columns) = orig

    assert len(calls) == 2, f"补齐分支没被触发（只调了 {len(calls)} 次）"
    assert "===== 补充任务 =====" in calls[1]
    # 只看「补充任务」那一段（前半段是表格概要，里面本来就有全部字段名）
    task = calls[1].split("===== 补充任务 =====")[1]
    # 两个「批件附件」都被 alias 命中扣掉，剩下 5 个才是真缺失
    for name in ("批件类型", "产品名称", "类别", "通知书编号", "规格"):
        assert name in task, name
    assert "若为临床批件，则·批件附件" not in task
    assert "批件附件" not in task


@case("BO79", "bo", "候选值切分：顿号只在「全短」或「≥3 段且短段 ≥2」时才切", "P0",
      ["对产品、方法或者其改进所提出的新的技术方案 → 整段一个值",
       "甲、乙、丙、对产品方法…方案 → 4 段 3 短 → 切",
       "甲、乙 丙、丁 → 全短 → 切，剩余带空白的段再按空白补一刀",
       "真实样本 新增专有技术/专有技术类型 正好 3 个值"])
def _():
    from pathlib import Path

    from pp6kit import ai_sheet as A
    from tests._harness import skip

    assert A._split_option_values("对产品、方法或者其改进所提出的新的技术方案") == [
        "对产品、方法或者其改进所提出的新的技术方案"]
    assert A._split_option_values(
        "甲、乙、丙、对产品方法或者其改进所提出的新的技术方案") == [
        "甲", "乙", "丙", "对产品方法或者其改进所提出的新的技术方案"]
    assert A._split_option_values("甲、乙 丙、丁") == ["甲", "乙", "丙", "丁"]
    # 括号里的分隔符仍然不动
    assert A._split_option_values("成果转让、技术开发（委托研发/合作研发）、人才培养") == [
        "成果转让", "技术开发（委托研发/合作研发）", "人才培养"]

    real = Path("/Users/asaki/Downloads/科技创新成果数据配置项.xlsx")
    if not real.is_file():
        skip("缺少真实样本 科技创新成果数据配置项.xlsx")
    from openpyxl import load_workbook

    import io as _io
    wb = load_workbook(_io.BytesIO(real.read_bytes()), data_only=True, read_only=True)
    ws = wb["新增专有技术"]
    grid, _ = A._read_grid_info(ws, A.ITEMLIST_READ_ROWS, A.ITEMLIST_READ_COLS)
    got = A._itemlist_from_grid(grid, "新增专有技术")
    f = {x["label"]: x for x in got["fields"]}["专有技术类型"]
    assert len(f["values"]) == 3, f["values"]


@case("BO80", "bo", "疑似粘连的提示放在候选值外面，不许写进值里", "P0",
      ["render_summary 输出成 候选值：a、b、c〔其中 c 疑似粘连，请核对〕",
       "值本身不带任何标记",
       "SHEET_EXTRA 写清〔…〕里的内容不要写进 values"])
def _():
    from pp6kit import ai_sheet

    vals = ["国家重点研发计划", "创新联合体成果其他省部级重大科技项目研发成果", "其他"]
    text = ai_sheet._render_option_values(vals)
    assert text.startswith("、".join(vals))
    assert text.endswith("〔其中 创新联合体成果其他省部级重大科技项目研发成果 疑似粘连，请核对〕")
    for v in vals:
        assert "疑似粘连" not in v

    extra = ai_sheet.SHEET_EXTRA
    assert "绝对不要写进" in extra
    assert "疑似粘连" in extra


@case("BO81", "bo", "表头信息块（编制单位/版本/密级）不许把真规格表整张误拒", "P0",
      ["门槛提到 ≥3 行 × ≥3 格，且这些行的非空格子数彼此一致",
       "1~2 行的键值信息块不再触发回退 table"])
def _():
    from pp6kit import ai_sheet

    items = [[i, f"字段{chr(64 + i)}", "手动输入文本", None] for i in range(1, 7)]
    rows = [["编制单位", "华润集团", "编制日期", "2026-01-01"],
            ["版本", "V1.0", "密级", "内部"],
            ["条目序号", "待填写条目", "功能设置", "选项"]] + items
    s = ai_sheet.summarize(_raw_xlsx(rows))
    sh = s["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    assert len(sh["fields"]) == 6, len(sh["fields"])

    # 真数据表在上（3 行 × 5 格且列数一致）→ 仍然不劫持
    data3 = [[f"物料{i}", f"WL{i:03d}", i * 10, i * 100.5, f"2026-01-0{i}"]
             for i in range(1, 4)]
    a = [["物料", "编码", "数量", "金额", "日期"]] + data3
    a += [["条目序号", "待填写条目", "功能设置", "选项"]] + items
    sa = ai_sheet.summarize(_raw_xlsx(a))
    assert sa["sheets"][0]["kind"] == "table", sa["sheets"][0].get("kind")


@case("BO82", "bo", "下半部分是 3~4 列数据表时也要截断并出 notice", "P0",
      ["HEADERLIKE_CELLS 降到 3，配合「连续 ≥2 行像表头」",
       "3 列数据表在下 → 截断 + notice，不再产出垃圾字段"])
def _():
    from pp6kit import ai_sheet

    items = [[i, f"字段{chr(64 + i)}", "手动输入文本", None] for i in range(1, 7)]
    rows = [["条目序号", "待填写条目", "功能设置", "选项"]] + items
    rows += [["编码", "数量", "金额"], ["WL001", 10, 100.5], ["WL002", 20, 200.5]]
    s = ai_sheet.summarize(_raw_xlsx(rows))
    sh = s["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    assert [f["label"] for f in sh["fields"]] == [f"字段{chr(64 + i)}"
                                                  for i in range(1, 7)], \
        [f["label"] for f in sh["fields"]]
    assert any("另一张数据表" in n for n in s.get("notices") or []), s.get("notices")


@case("BO83", "bo", "只读口径写进提示词：含「核验/确认/修改」时不要设只读", "P1",
      ["SHEET_EXTRA 出现「核验」二字",
       "自动计算也算只读触发词",
       "同时给出「不要设只读」的例外"])
def _():
    from pp6kit import ai_sheet

    extra = ai_sheet.SHEET_EXTRA
    for kw in ("核验", "自动计算", "不要**设只读"):
        assert kw in extra, f"SHEET_EXTRA 缺少只读口径关键词：{kw}"


@case("BO84", "bo", "强弱控件词门槛：基础 0.5 计强弱一起算，0.8 只在弱表头时生效", "P0",
      ["功能设置列只有弱词（文本/数字/日期）的真条目清单恢复成 form",
       "名称｜类型｜选项 的字典定义表仍然是 table",
       "0.8 强词门槛只在「弱字段名 + 无硬词 + 无序号列」时生效"])
def _():
    from pp6kit import ai_sheet

    # J1：弱词功能设置 + 有选项列
    j1 = [["条目序号", "待填写条目", "功能设置", "选项"]]
    j1 += [[i, f"字段{i}", "文本", None] for i in range(1, 7)]
    assert ai_sheet.summarize(_raw_xlsx(j1))["sheets"][0]["kind"] == "form"

    # J2：弱词功能设置 + 硬表头无选项列
    j2 = [["条目序号", "待填写条目", "功能设置"]]
    j2 += [[i, f"字段{i}", "数字", None] for i in range(1, 7)]
    assert ai_sheet.summarize(_raw_xlsx(j2))["sheets"][0]["kind"] == "form"

    # A6：名称｜类型｜选项 字典定义表（弱表头 + 无硬词 + 无序号列）→ 仍 table
    a6 = [["名称", "类型", "选项"]]
    a6 += [[f"字段{i}", ["文本", "数字", "日期"][i % 3], "男/女"] for i in range(1, 9)]
    assert ai_sheet.summarize(_raw_xlsx(a6))["sheets"][0]["kind"] == "table"


@case("BO85", "bo", "条目清单的兜底：并列块无空列分隔、尾部空行不报截断、notices 只跟被选中的表", "P0",
      ["两块之间没有整列全空时，第二块也要识别出来并出 notice",
       "尾部全是空行不算截断（不误导用户去分批）",
       "summary['notices'] 只保留被选中 sheet 的提示",
       "24 列之外的内容用 64 列重读一次再判定 empty",
       "values 存在且选项列原文还有剩余内容时，追加「选项列原文：」"])
def _():
    import io as _io

    from openpyxl import Workbook

    from pp6kit import ai_sheet

    # ---- R10：两块之间没有整列全空
    rows = [["条目序号", "待填写条目", "功能设置", "选项", "字段名2", "功能设置2"]]
    for i in range(1, 7):
        rows.append([i, f"字段{chr(64 + i)}", "手动输入文本", None,
                     f"块2字段{i}", "手动输入文本"])
    s = ai_sheet.summarize(_raw_xlsx(rows))
    sh = s["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    assert len(sh["fields"]) == 12, len(sh["fields"])
    assert any("没有整列全空" in n for n in s.get("notices") or []), s.get("notices")

    # ---- R11：6 行数据 + 1500 行空行 → 不报截断
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    for r in [["条目序号", "待填写条目", "功能设置", "选项"]] + [
            [i, f"字段{chr(64 + i)}", "手动输入文本", None] for i in range(1, 7)]:
        ws.append(list(r))
    for _ in range(1500):
        ws.append([None, None, None, None])
    buf = _io.BytesIO()
    wb.save(buf)
    s2 = ai_sheet.summarize(buf.getvalue())
    assert len(s2["sheets"][0]["fields"]) == 6
    assert not s2.get("notices"), s2.get("notices")

    # ---- R12：only= 只保留被选中 sheet 的提示
    wb2 = Workbook()
    big = wb2.active
    big.title = "大表"
    big.append(["条目序号", "待填写条目", "功能设置", "选项"])
    for i in range(1, ai_sheet.ITEMLIST_READ_ROWS + 100):
        big.append([i, f"字段{i}", "手动输入文本", None])
    small = wb2.create_sheet("小表")
    small.append(["条目序号", "待填写条目", "功能设置", "选项"])
    for i in range(1, 7):
        small.append([i, f"小字段{i}", "手动输入文本", None])
    buf2 = _io.BytesIO()
    wb2.save(buf2)
    s3 = ai_sheet.summarize(buf2.getvalue(), only="小表")
    assert not s3.get("notices"), s3.get("notices")
    s4 = ai_sheet.summarize(buf2.getvalue(), only="大表")
    assert any("只读到前" in n for n in s4.get("notices") or []), s4.get("notices")

    # ---- R14：values 存在且原文还有剩余 → 追加「选项列原文：」
    assert ai_sheet._opt_has_leftover("甲/乙/丙 说明：这是解释", ["甲", "乙", "丙"]) is True
    # 子串关系不能误判（「标准」是「标准化指导性技术文件」的子串）
    assert ai_sheet._opt_has_leftover(
        "标准、技术规范（TS）、标准化指导性技术文件",
        ["标准", "技术规范（TS）", "标准化指导性技术文件"]) is False
    rows14 = [["条目序号", "待填写条目", "功能设置", "选项"],
              [1, "字段A", "下拉选项，单选", "甲/乙/丙 说明：这是解释"],
              [2, "字段B", "手动输入文本", None],
              [3, "字段C", "手动输入文本", None],
              [4, "字段D", "上传附件", None],
              [5, "字段E", "手动输入文本", None],
              [6, "字段F", "手动输入文本", None]]
    s5 = ai_sheet.summarize(_raw_xlsx(rows14))
    text = ai_sheet.render_summary(s5)
    assert "选项列原文：甲/乙/丙 说明：这是解释" in text, text


# ---------------------------------------- 第四轮：边界稳健性（BO86+，QA 第三轮）
@case("BO86", "bo", "块标题豁免必须同时要求「每个块的字段名格都有值」", "P0",
      ["外部表头行的字段名格是它自己的列名、未必落在每个块的字段名列上",
       "两块条目清单 + 下半表头占 col0/1/3/4 → 必须截断 + notice",
       "不再产出「编码」「WL001」这种垃圾字段"])
def _():
    from pp6kit import ai_sheet

    rows = [["条目序号", "待填写条目", "功能设置", "选项", None,
             "字段名2", "功能设置2"]]
    for i in range(1, 7):
        rows.append([i, f"字段{chr(64 + i)}", "手动输入文本", None, None,
                     f"块2字段{i}", "手动输入文本"])
    rows.append(["编码", "数量", None, "金额", "日期", None, None])
    rows.append(["WL001", "10", None, "100.5", "2026-01-01", None, None])
    rows.append(["WL002", "20", None, "200.5", "2026-01-02", None, None])

    s = ai_sheet.summarize(_raw_xlsx(rows))
    sh = s["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    labels = [f["label"] for f in sh["fields"]]
    assert len(labels) == 12, labels
    for junk in ("编码", "数量", "金额", "日期", "WL001", "WL002"):
        assert junk not in labels, (junk, labels)
    assert any("另一张数据表" in n for n in s.get("notices") or []), s.get("notices")


@case("BO87", "bo", "右侧还有内容没读进来时必须出 notice（不强求锚点词）", "P0",
      ["下半数据表在最后一块右侧（编码|数量 不命中控件词）",
       "字段数正确，但必须提示「右侧还有内容没读进来」"])
def _():
    from pp6kit import ai_sheet

    rows = [["条目序号", "待填写条目", "功能设置", "选项", None,
             "字段名2", "功能设置2", None, "编码", "数量"]]
    for i in range(1, 7):
        rows.append([i, f"字段{chr(64 + i)}", "手动输入文本", None, None,
                     f"块2字段{i}", "手动输入文本", None, f"WL00{i}", i * 10])

    s = ai_sheet.summarize(_raw_xlsx(rows))
    sh = s["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    assert len(sh["fields"]) == 12, len(sh["fields"])
    assert any("还有内容没读进来" in n for n in s.get("notices") or []), s.get("notices")


@case("BO88", "bo", "表头信息块（3 行键值交替）不许误拒，真数据表仍不劫持", "P0",
      ["3 行 × 4 格的编制/版本/审核信息块 → 必须 form",
       "3 行 × 5 格的真数据表在上 → 必须仍是 table",
       "反向判据：控件词 + 首列纯数字 + 键值交替"])
def _():
    from pp6kit import ai_sheet

    items = [[i, f"字段{chr(64 + i)}", "手动输入文本", None] for i in range(1, 7)]

    # 3 行表头信息块（键值交替）→ 不能被当成数据表
    info = [["编制单位", "华润集团", "编制日期", "2026-01-01"],
            ["版本", "V1.0", "密级", "内部"],
            ["审核人", "张三", "审核日期", "2026-01-02"],
            ["条目序号", "待填写条目", "功能设置", "选项"]] + items
    s = ai_sheet.summarize(_raw_xlsx(info))
    sh = s["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    assert len(sh["fields"]) == 6, len(sh["fields"])

    # 3 行 × 5 格的真数据表在上 → 仍然不许劫持
    data3 = [[f"物料{i}", f"WL{i:03d}", i * 10, i * 100.5, f"2026-01-0{i}"]
             for i in range(1, 4)]
    real = [["物料", "编码", "数量", "金额", "日期"]] + data3
    real += [["条目序号", "待填写条目", "功能设置", "选项"]] + items
    s2 = ai_sheet.summarize(_raw_xlsx(real))
    assert s2["sheets"][0]["kind"] == "table", s2["sheets"][0].get("kind")

    # 键值交替判据本身
    assert ai_sheet._above_rows_are_kv(
        [["编制单位", "华润集团", "编制日期", "2026-01-01"],
         ["版本", "V1.0", "密级", "内部"]]) is True
    assert ai_sheet._above_rows_are_kv(
        [["物料1", "WL001", "10", "100.5", "2026-01-01"]]) is False


@case("BO89", "bo", "候选值切分：2~3 个子段、其中 1 个超长时也要切", "P0",
      ["甲、乙、某某…（20 字）→ 3 子段 2 短 → 切",
       "2 个子段含长段（对产品、方法…方案）仍然不切",
       "真实样本 专有技术类型 仍正好 3 个值"])
def _():
    from pathlib import Path

    from pp6kit import ai_sheet as A
    from tests._harness import skip

    assert A._split_option_values("甲、乙、" + "某" * 20) == ["甲", "乙", "某" * 20]
    # 2 个子段 + 长段 → 仍然整段保留
    assert A._split_option_values("对产品、方法或者其改进所提出的新的技术方案") == [
        "对产品、方法或者其改进所提出的新的技术方案"]

    real = Path("/Users/asaki/Downloads/科技创新成果数据配置项.xlsx")
    if not real.is_file():
        skip("缺少真实样本 科技创新成果数据配置项.xlsx")
    import io as _io

    from openpyxl import load_workbook

    wb = load_workbook(_io.BytesIO(real.read_bytes()), data_only=True, read_only=True)
    ws = wb["新增专有技术"]
    grid, _ = A._read_grid_info(ws, A.ITEMLIST_READ_ROWS, A.ITEMLIST_READ_COLS)
    got = A._itemlist_from_grid(grid, "新增专有技术")
    f = {x["label"]: x for x in got["fields"]}["专有技术类型"]
    assert len(f["values"]) == 3, f["values"]


@case("BO90", "bo", "只勾选的对象才进包：未勾选对象不留任何残留条目", "P0",
      ["bo/ 下对象数 = 勾选数（不多不少）",
       "未勾选对象的表单 / 列表 / 数据集一并消失，不留残条",
       "不带 X-Objects 时产物与改动前逐字节一致"])
def _():
    import json

    from tests._harness import _bo

    codes = ["alpha", "beta", "gamma", "delta"]
    sheets = {
        S.S_BO: [_bo(**{"对象名称": f"对象{c}", "对象编码": c,
                        "物理表名": f"pp_{c}"}) for c in codes],
        S.S_FIELD: [field(c, "名称", "字符串") for c in codes],
        S.S_FORM: [{"表单key": f"create_{c}", "表单名称": f"新建{c}",
                    "对象编码": c, "表单类型": "新建表单"} for c in codes],
        S.S_FORMFIELD: [{"表单key": f"create_{c}", "字段编码": "mingCheng",
                         "显示标签": "名称", "控件类型": "text"} for c in codes],
        S.S_LIST: [{"列表key": f"{c}_list", "列表名称": f"{c}列表",
                    "对象编码": c, "视图类型": "grid"} for c in codes],
    }
    data = xlsx(sheets)

    body, _ = webui.build_zip(data)
    got_all = texts(body)
    assert sum(1 for n in got_all if n.startswith("bo/")) == 4, sorted(got_all)

    # 只勾 3 个 → 包里只有这 3 个对象及其表单/列表
    keep = ["alpha", "beta", "gamma"]
    body3, _ = webui.build_zip(data, objects_header=json.dumps(keep))
    got = texts(body3)
    bos = [n for n in got if n.startswith("bo/")]
    assert len(bos) == 3, bos
    for code in keep:
        assert any(code in t for t in (got[n] for n in bos)), f"{code} 没进包"
    # 未勾选对象不留任何残留：表单 / 列表 / 数据集里都不能出现 delta
    for name, text in got.items():
        assert "delta" not in text, f"{name} 里还有未勾选对象的残留"
    assert not any("delta" in n for n in got), sorted(got)

    # 不带 X-Objects / 发头全选（= 全部对象）：产物必须与不发头完全一致
    # （除每次新生成的 id 与报告里的生成时间外），含 zip comment。
    from tests._harness import norm_zip

    base, _ = webui.build_zip(data)
    again, _ = webui.build_zip(data, objects_header=None)
    assert norm_zip(base) == norm_zip(again), "不带 X-Objects 的产物变了"

    full, _ = webui.build_zip(data, objects_header=json.dumps(codes))
    names, xmls, comment = norm_zip(full)
    assert (names, xmls, comment) == norm_zip(base), \
        "发头全选的 zip 与不发头不一致（报告多写了一行或条目变了）"
    assert "对象筛选" not in comment, "k == N 时不该写「对象筛选」行"

    # 编码不存在 → 400 级报错，不静默丢
    try:
        webui.build_zip(data, objects_header=json.dumps(["alpha", "nope"]))
        raise AssertionError("编码不存在时没有报错")
    except ValueError as exc:
        assert "nope" in str(exc), str(exc)


@case("BO92", "bo", "跨分组同名字段：全组统一带父条目名（不再第一组落单）", "P0",
      ["登记技术合同 样本：〔登记技术合同书〕与〔登记技术合同成交金额（万元）〕"
       "下的 输出技术/吸纳技术/合计 两组都带父条文前缀",
       "第一组不再孤零零叫「输出技术」——界面上能看出它属于哪个父条目",
       "没有重名的普通字段不受影响（企业名称 保持原名）"])
def _():
    from pp6kit import ai_sheet

    rows = [
        ["条目序号", "待填写条目", None, "功能设置", "选项"],
        [1, "登记技术合同信息", "企业名称", "手动输入文本", None],
        [2, "登记技术合同书", "输出技术", "手动输入文本", None],
        [3, None, "吸纳技术", "手动输入文本", None],
        [4, None, "合计", "手动输入文本", None],
        [5, "登记技术合同成交金额（万元）", "输出技术", "手动输入文本", None],
        [6, None, "吸纳技术", "手动输入文本", None],
        [7, None, "合计", "手动输入文本", None],
    ]
    s = ai_sheet.summarize(_raw_xlsx(rows, sheet="登记技术合同"))
    sh = s["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    labels = [f["label"] for f in sh["fields"]]
    assert "登记技术合同书·输出技术" in labels, labels
    assert "登记技术合同书·吸纳技术" in labels, labels
    assert "登记技术合同书·合计" in labels, labels
    assert "登记技术合同成交金额（万元）·输出技术" in labels, labels
    assert "登记技术合同成交金额（万元）·吸纳技术" in labels, labels
    assert "登记技术合同成交金额（万元）·合计" in labels, labels
    # 没有落单的裸名
    assert "输出技术" not in labels, labels
    assert "吸纳技术" not in labels, labels
    assert "合计" not in labels, labels
    # 无重名字段不受影响
    assert "企业名称" in labels, labels
    # 每个重名字段都能追溯到父条目
    by = {f["label"]: f for f in sh["fields"]}
    assert by["登记技术合同书·输出技术"]["section"] == "登记技术合同书"
    assert by["登记技术合同成交金额（万元）·输出技术"]["section"] == "登记技术合同成交金额（万元）"


@case("BO93", "bo", "功能设置写「手动输入文本」但字段名是数量/金额 → 校正为 number", "P0",
      ["提示词：数量/金额语义优先于「手动输入文本→varchar」的例外",
       "字段名里删括号后，「项目经费总额」仍判 number（「总额」在主干里）",
       "纯文本（项目名称 / 地址 / 备注 / 合作方式）不被误翻",
       "不是手动输入的字段（下拉 / 附件 / 日期）不碰"])
def _():
    from pp6kit import ai_sheet

    # 提示词里有这条口径
    assert "数量/金额语义优先" in ai_sheet.SHEET_EXTRA

    rows = [
        ["条目序号", "待填写条目", "功能设置", "选项"],
        [1, "项目经费总额（万元）*（必填）", "手动输入文本", None],
        [2, "项目名称*（必填）", "手动输入文本", None],
        [3, "合作模式（合作各方出资类型、比例、方式)", "手动输入文本", None],
        [4, "项目地址", "手动输入文本", None],
        [5, "备注", "手动输入文本", None],
        [6, "项目类别", "下拉选项，单选", "甲/乙"],
        [7, "项目附件", "上传附件", None],
    ]
    s = ai_sheet.summarize(_raw_xlsx(rows))
    sh = s["sheets"][0]
    spec = {"name": "项目", "fields": [
        {"code": f"f{i}", "name": f["label"], "type": "varchar"}
        for i, f in enumerate(sh["fields"])]}
    notes = ai_sheet._fix_manual_text_numbers(spec, s)
    by = {r["name"]: r for r in spec["fields"]}
    # label 已去括号：项目经费总额、项目名称、合作模式
    assert "项目经费总额" in by, list(by)
    assert by["项目经费总额"]["type"] == "number", by["项目经费总额"]
    assert any("项目经费总额" in n for n in notes), notes
    for keep in ("项目名称", "合作模式", "项目地址", "备注", "项目类别", "项目附件"):
        assert by[keep]["type"] == "varchar", (keep, by[keep]["type"])
    # 带单位的原写法直接喂给判定函数仍认数量（函数层口径不动，BO96 也靠它）
    assert ai_sheet._looks_numeric_field("项目经费总额（万元）", "") is True
    assert ai_sheet._looks_numeric_field("项目经费总额", "") is True


@case("BO94", "bo", "课题在词典里的译名是 project；AI 给了别的合法英文则听 AI 的", "P0",
      ["用户 2026-12-17：「课题你给我翻译成 project」",
       "AI 没给编码时，课题 → project（词典口径）",
       "AI 给了合法英文（research_project 等）→ 采信 AI，不再被词典覆盖回 project"])
def _():
    from pp6kit import ai_bo, naming

    assert naming.object_code("课题") == "project"
    assert not naming.has_pinyin("课题")

    # AI 没给编码 → 用词典译名 project
    bo, _ = ai_bo.build_bo({"name": "课题", "code": "", "fields": []})
    assert bo.code == "project", bo.code

    # AI 给了合法英文 → 听 AI 的（用户 2026-12-17：「字典没有 ai 生成的好」）
    bo, _ = ai_bo.build_bo({"name": "课题", "code": "research_project", "fields": []})
    assert bo.code == "research_project", bo.code
    # AI 给的是拼音长串（>18 字符、无下划线）→ 不采信，继续走词典（兜底 project）
    bo, _ = ai_bo.build_bo(
        {"name": "课题", "code": "chong_fu_biao_dan_ming_cheng_chao_chang_pin_yin_chuan", "fields": []})
    assert bo.code == "project", bo.code


@case("BO95", "bo", "模型把原表同一条目输出两遍（短名 + 全名）→ 去重后才进 build_bo", "P0",
      ["用户 2026-12 实测：产学研合作原表 25 条，模型输出 29 条（4 条重复），"
       "短名与全名「对不上号」躲过了多重集缺失核对",
       "归一同名 / 前缀 / sourceColumn 相同任一成立即同源 → 只留第一个，后面的丢掉",
       "去重后 bo 字段数 = 源表字段数，build_bo 不再把编码撞成 xxx2",
       "不误杀：原表本来就有两条同名（两个分组各一份「批件附件」）一条都不丢",
       "去重必须出声：notice 点名被去掉的字段与它同源的那条"])
def _():
    import copy
    import json as _json

    from pp6kit import ai_bo, ai_sheet
    from pp6kit.nlq import llm as _llm

    # ① 条目清单型表：6 个条目，名字都带语义括号（产学研那 4 条就是这样）
    rows = [
        ["条目序号", "待填写条目", "功能设置", "选项"],
        [1, "华润方签约法人单位*（必填）", "下拉选项，单选", "公司内部企业名称、研究院名称"],
        [2, "合作方（高校、医院或科研机构等，需明确到具体学院、科室和部室）",
         "手动输入文本", None],
        [3, "创新平台名称（参考附件2，如有请填具体名称，其余填否）", "手动输入文本", None],
        [4, "创新平台级别（可参考附件2）", "下拉选项，单选", "国家级、省部级、其他"],
        [5, "合作模式（合作各方出资类型、比例、方式）", "下拉选项，单选", "资金、技术、人才"],
        [6, "合作科学家", "手动输入文本", None],
    ]
    summary = ai_sheet.summarize(_raw_xlsx(rows))
    sh = summary["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    assert len(sh["fields"]) == 6, len(sh["fields"])

    # 模型的输出：先给短名，后面又照抄原表全名各来一遍（+ 一条半角右括号的抄写）
    spec_json = {
        "code": "industry_academia_cooperation",
        "name": "产学研合作",
        "fields": [
            {"code": "signLegalUnit", "name": "华润方签约法人单位", "type": "dic",
             "values": ["公司内部企业名称", "研究院名称"]},
            {"code": "partner", "name": "合作方", "type": "varchar"},
            {"code": "innovPlatformName", "name": "创新平台名称", "type": "varchar"},
            {"code": "platformLevel", "name": "创新平台级别", "type": "dic",
             "values": ["国家级", "省部级", "其他"]},
            {"code": "coopPattern", "name": "合作模式", "type": "dic",
             "values": ["资金", "技术", "人才"]},
            {"code": "cooperScientist", "name": "合作科学家", "type": "varchar"},
            # ↓ 照抄原表全名，重复输出
            {"code": "partner",
             "name": "合作方（高校、医院或科研机构等，需明确到具体学院、科室和部室）",
             "type": "varchar"},
            {"code": "innovPlatformName",
             "name": "创新平台名称（参考附件2，如有请填具体名称，其余填否）", "type": "varchar"},
            {"code": "platformLevel", "name": "创新平台级别（可参考附件2）", "type": "dic",
             "values": ["国家级", "省部级", "其他"]},
            {"code": "coopPattern", "name": "合作模式（合作各方出资类型、比例、方式）",
             "type": "dic", "values": ["资金", "技术", "人才"]},
            # ↓ 原表是全角右括号、模型抄成半角的第三次输出
            {"code": "coopPattern", "name": "合作模式（合作各方出资类型、比例、方式)",
             "type": "dic", "values": ["资金", "技术", "人才"]},
        ],
    }
    calls: list[str] = []
    specs: list[dict] = []

    def fake_chat(cfg, msgs, timeout=120, max_tokens=0):
        calls.append(msgs[-1]["content"])
        if len(calls) == 1:
            return _json.dumps(spec_json, ensure_ascii=False), {"model": "mock"}
        return _json.dumps({"fields": []}, ensure_ascii=False), {"model": "mock"}

    orig_build = ai_bo.build_bo

    def spy_build(spec, pool=None, strict_objects=False, **kw):
        specs.append(copy.deepcopy(spec))
        return orig_build(spec, pool, strict_objects=strict_objects, **kw)

    orig = (_llm.chat_any, ai_bo._pick_provider, ai_bo.build_bo)
    _llm.chat_any = fake_chat
    ai_bo._pick_provider = lambda cfg: {"name": "mock"}
    ai_bo.build_bo = spy_build
    try:
        out = ai_sheet.analyze(summary, {}, known_objects=[])
    finally:
        _llm.chat_any, ai_bo._pick_provider, ai_bo.build_bo = orig

    # ② 去重后的 spec 才送进 build_bo：11 条 → 6 条（短名那 6 条留下，全名的全丢掉）
    assert len(specs) == 1, len(specs)
    sent = [f["name"] for f in specs[0]["fields"]]
    assert sent == ["华润方签约法人单位", "合作方", "创新平台名称", "创新平台级别",
                    "合作模式", "合作科学家"], sent

    # ③ bo 字段数 = 源表字段数，不再撞出 partner2 / platformLevel2 这种编码
    assert len(out["bo"].fields) == len(sh["fields"]) == 6, len(out["bo"].fields)
    assert [f.name for f in out["bo"].fields] == sent, [f.name for f in out["bo"].fields]
    assert not any(f.code[-1:].isdigit() for f in out["bo"].fields), \
        [f.code for f in out["bo"].fields]

    # ④ 去重必须出声：点名被去掉的字段与它同源的那条
    dupe = [n for n in out["notices"] if "同一条目输出了两遍" in n]
    assert len(dupe) == 1, out["notices"]
    note = dupe[0]
    assert "已去掉重复字段" in note, note
    assert "partner「合作方（高校" in note, note
    assert "（与 partner「合作方」同源）" in note, note
    # 半角右括号的抄写也被认成同一条目（原表是全角）
    assert "合作模式（合作各方出资类型、比例、方式)」" in note, note
    # 5 条都被点出来（没超过上限，不带「等 N 个」）
    assert note.count("同源）") == 5 and "等 5 个" not in note, note
    # 超过上限时只列 5 条，尾巴上补「等 N 个」
    many = ai_sheet._dupe_notice(
        [({"code": f"c{i}", "name": f"字段{i}"}, {"code": "k", "name": "字段"})
         for i in range(7)])
    assert many.count("同源）") == 5 and "等 7 个" in many, many

    # ⑤ 去重放在缺失补齐之后：不多跑一轮，也就不会把刚去掉的全名补回来
    assert len(calls) == 1, len(calls)

    # ⑥ 不误杀：原表本来就有两条同名（生产批件 / 临床批件 各一份「批件附件」）
    #    → 模型照着输出两条，一条都不许丢
    c_rows = [
        ["条目序号", "待填写条目", "功能设置", "选项", None, None, None, None, None],
        [1, "批件类型*（必填）", "下拉选项，单选", "生产批件，临床批件",
         None, None, None, None, None],
        ["若为生产批件，则", None, None, None, None, "若为临床批件，则", None, None, None],
        [2, "批件附件*（必填）", "上传附件，jpg、png、tiff、pdf等格式。", None,
         None, 2, "批件附件*（必填）", "上传附件，jpg、png、tiff、pdf等格式。", None],
        [3, "产品名称*（必填）", "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None,
         None, 3, "通知书编号*（必填）",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None],
        [4, "类别*（必填）", "单选（根据上传的文件AI自动识别，识别完成后请填报人核验）",
         "中药/化药/生物药", None, 4, "规格",
         "文本（根据上传的文件AI自动识别，识别完成后请填报人核验）", None],
    ]
    summary2 = ai_sheet.summarize(_raw_xlsx(c_rows))
    assert ai_sheet._src_name_capacity(summary2)["批件附件"] == 2
    spec2 = {"name": "批件", "fields": [
        {"code": "a", "name": "批件附件", "type": "attachment"},
        {"code": "b", "name": "批件附件", "type": "attachment"},
    ]}
    calls2: list[str] = []

    def fake_chat2(cfg, msgs, timeout=120, max_tokens=0):
        calls2.append(msgs[-1]["content"])
        if len(calls2) == 1:
            return _json.dumps(spec2, ensure_ascii=False), {"model": "mock"}
        return _json.dumps({"fields": []}, ensure_ascii=False), {"model": "mock"}

    orig = (_llm.chat_any, ai_bo._pick_provider)
    _llm.chat_any = fake_chat2
    ai_bo._pick_provider = lambda cfg: {"name": "mock"}
    try:
        out2 = ai_sheet.analyze(summary2, {}, known_objects=[])
    finally:
        _llm.chat_any, ai_bo._pick_provider = orig

    assert len(out2["bo"].fields) == 2, [f.name for f in out2["bo"].fields]
    assert not any("同一条目输出了两遍" in n for n in out2["notices"]), out2["notices"]

    # 〔分组〕不同的同名字段一律不算同源（护栏写死在判定里，别的路径调用也一样）
    assert not ai_sheet._same_source_field(
        {"name": "批件附件", "section": "若为生产批件，则"},
        {"name": "批件附件", "section": "若为临床批件，则"})
    assert ai_sheet._same_source_field({"name": "合作方"}, {"name": "合作方（高校…）"})
    assert ai_sheet._same_source_field({"name": "创新平台名称参考"},
                                       {"name": "创新平台名称"})
    # 前缀判定要求短名 ≥2 字：1 个字的绝不当前缀（免得把不相关字段合掉）
    assert not ai_sheet._same_source_field({"name": "费"}, {"name": "费用合计"})


@case("BO96", "bo", "省份/地区类字段被判成 number → 改回字符串；number 的 length 收敛到能建表的位数", "P0",
      ["用户 2026-12 实测：导入后在目标系统点「生成表」报 bad SQL grammar，"
       "CREATE TABLE ... province_ DECIMAL(200,0) —— AI 把「所在地区(省份)」判成 number、length 200",
       "build_bo：地区/文本语义的名字 + type=number → varchar(200) 并出 notice",
       "number 的 length > 38 → 默认 20 并出 notice；1..38 的合法值（10 / 22）原样保留",
       "不误伤：办公面积/省级科普基地数量/入驻企业数 仍是 number；项目名称/项目地址 仍是 varchar",
       "括号里带「单位」（项目工期(单位:分钟)）不算文本语义 —— 克隆要逐键一致",
       "ai_sheet 与 ai_bo 共用同一份词表（不再各写一份）；resolved() 是最后一道闸"])
def _():
    from pp6kit import ai_bo, ai_sheet
    from pp6kit.model import BoField

    # ① 用户的真实输入：AI 原始输出 {"name":"所在地区(省份)","type":"number","length":100}
    bo, notices = ai_bo.build_bo({"name": "孵化器平台", "fields": [
        {"code": "province", "name": "所在地区(省份)", "type": "number", "length": 100},
    ]})
    f = bo.fields[0]
    assert f.type_new == "varchar", (f.type_new, f.length)
    assert f.length == 200, f.length                      # 用 varchar 的默认长度，不沿用数字的 100
    hit = [n for n in notices if "所在地区(省份)" in n]
    assert len(hit) == 1, notices
    for kw in ("被判成「数字」", "地区/文本语义", "已改为「字符串」"):
        assert kw in hit[0], hit[0]
    # 包里的 200 那个版本（024-domestic_product_application / 017-incubator_platform 同款）
    bo2, _ = ai_bo.build_bo({"name": "孵化器平台", "fields": [
        {"code": "province", "name": "所在地区(省份)", "type": "number", "length": 200},
    ]})
    assert (bo2.fields[0].type_new, bo2.fields[0].length) == ("varchar", 200), bo2.fields[0]

    # ② number 的 length 收敛：>38 → 默认 20，并出声
    bo3, n3 = ai_bo.build_bo({"name": "合同", "fields": [
        {"code": "amount", "name": "金额", "type": "number", "length": 200},
        {"code": "year", "name": "立项年份", "type": "number", "length": 10},
        {"code": "totalBudget", "name": "总预算", "type": "number", "length": 22},
        {"code": "noLen", "name": "数量", "type": "number"},
        {"code": "badLen", "name": "比例", "type": "number", "length": 0},
    ]})
    by = {x.code: x for x in bo3.fields}
    # 编码会被 pm_terms 对齐成原生口径（金额→contractAmount），按字段名找更稳
    by_name = {x.name: x for x in bo3.fields}
    assert by_name["金额"].length == 20, by_name["金额"].length
    assert by_name["金额"].type_new == "number", by_name["金额"].type_new
    assert any("金额" in n and "超出数据库能建的位数上限" in n for n in n3), n3
    # 1..38 的合法值一个都不许动：线上真实包里有 length=22 的「总预算」，
    # 克隆/按项目覆盖要求逐键一致（tests/test_clone.py CLONE02、test_projlink.py PL53）
    assert by_name["立项年份"].length == 10, by_name["立项年份"].length
    assert by_name["总预算"].length == 22, by_name["总预算"].length
    assert by_name["数量"].length == 20, by_name["数量"].length      # 缺省 → 默认
    assert by_name["比例"].length == 20, by_name["比例"].length      # <=0 → 默认
    # 超限的字段才出 notice，合法的 10 / 22 安静通过
    assert not any("总预算" in n or "立项年份" in n for n in n3), n3

    # ③ 不误伤：数字语义的名字一律留在 number
    bo4, n4 = ai_bo.build_bo({"name": "平台", "fields": [
        {"code": "officeArea", "name": "办公面积(平方米)", "type": "number", "length": 20},
        {"code": "baseCount", "name": "省级科普基地数量", "type": "number", "length": 20},
        {"code": "tenantCount", "name": "入驻企业数", "type": "number", "length": 20},
        {"code": "firstSet", "name": "当年应用首台（套）", "type": "number", "length": 20},
        {"code": "duration", "name": "项目工期(单位:分钟)", "type": "number", "length": 10},
    ]})
    by4 = {x.code: x for x in bo4.fields}
    for code, name in (("officeArea", "办公面积(平方米)"), ("baseCount", "省级科普基地数量"),
                       ("tenantCount", "入驻企业数"), ("firstSet", "当年应用首台（套）"),
                       ("duration", "项目工期(单位:分钟)")):
        assert by4[code].type_new == "number", (name, by4[code].type_new)
    assert by4["duration"].length == 10, by4["duration"].length
    assert not [n for n in n4 if "位数上限" in n or "已改为「字符串」" in n], n4

    # ④ 不误伤：本来就是 varchar 的文本字段照旧（规则只对 number 生效）
    bo5, n5 = ai_bo.build_bo({"name": "项目", "fields": [
        {"code": "name", "name": "项目名称", "type": "varchar", "length": 200},
        {"code": "addr", "name": "项目地址", "type": "varchar", "length": 120},
    ]})
    by5 = {x.name: x for x in bo5.fields}
    assert (by5["项目名称"].type_new, by5["项目名称"].length) == ("varchar", 200), by5["项目名称"]
    assert (by5["项目地址"].type_new, by5["项目地址"].length) == ("varchar", 120), by5["项目地址"]
    assert not [n for n in n5 if "位数上限" in n or "已改为「字符串」" in n], n5

    # ⑤ 词表同源：ai_sheet 用的就是 ai_bo 那一份，不存在两套口径
    assert ai_sheet._NUM_FIELD_WORDS is ai_bo.NUM_FIELD_WORDS
    assert ai_sheet._TEXT_FIELD_WORDS is ai_bo.TEXT_FIELD_WORDS
    # BO93 的口径没被改坏：仍认数量/金额，仍不把文本/地区名当数字
    assert ai_sheet._looks_numeric_field("项目经费总额（万元）", "")
    assert not ai_sheet._looks_numeric_field("项目名称", "")
    assert not ai_sheet._looks_numeric_field("所在地区(省份)", "")
    # 新口径：数字词优先，地区词抢不走「省级科普基地数量」
    assert ai_bo._looks_text_field("省级科普基地数量") == ""
    assert ai_bo._looks_text_field("所在地区(省份)") == "所在地区"
    assert ai_bo._looks_text_field("孵化器数量") == ""
    # 〔对称性〕两个方向同一口径：带地区词的数量名**两边都认成数字**
    # （_TEXT_FIELD_WORDS 里现在有「区域/城市」，不做数字优先就会被它们否掉）
    for nm in ("区域面积", "城市数量", "区域企业数量"):
        assert ai_sheet._looks_numeric_field(nm, "") is True, nm
        assert ai_bo._looks_text_field(nm) == "", nm
    assert ai_sheet._looks_numeric_field("所在地区", "") is False
    assert ai_sheet._looks_numeric_field("所在地区(省份)", "") is False
    # 括号里是长注记时里面的「比例」不算数字（BO93 的这条既有断言靠它）
    assert ai_sheet._looks_numeric_field("合作模式（合作各方出资类型、比例、方式)", "") is False
    # 括号里就是一个计量单位 → 算数字
    assert ai_sheet._looks_numeric_field("项目经费总额（万元）", "") is True
    assert ai_sheet._looks_numeric_field("授权专利（个）", "") is True

    # ⑥ resolved() 是最后一道闸：不管哪个路径漏出来的 200，XML 里都不会写成 DECIMAL(200,0)
    assert BoField(bo_code="x", code="p", name="省份", type_new="number",
                   length=200).resolved()["length"] == 20
    assert BoField(bo_code="x", code="b", name="总预算", type_new="number",
                   length=22).resolved()["length"] == 22      # 合法值原样
    # 脏长度不许抛异常：字符串 / 布尔 / 小数 / None 一律落默认 20
    for dirty in ("200", "20", True, False, 20.5, None, "", "abc"):
        got = BoField(bo_code="x", code="d", name="金额", type_new="number",
                      length=dirty).resolved()["length"]
        assert got == 20, (dirty, got)
    # ⑦ 默认长度与字典一致：fieldtypes.json 里 number.length = 20
    from pp6kit import fieldtypes
    assert ai_bo._DEFAULT_LEN["number"] == fieldtypes.specs()["number"]["length"] == 20


@case("BO97", "bo", "字段名清洗统一口径：括号连同内容全删（解析 / 生成 / 出包 / 预览回传）", "P0",
      ["用户 2026-12：字段名后面括号里的内容一律删掉（含单位括号，单位不留名字里）",
       "ai_sheet 条目清单：创新平台名称（参考附件…）→ 创新平台名称；项目经费总额（万元）→ 项目经费总额",
       "删掉的括号原文进 descNote → build_bo 落进 BoField.desc（数字语义判定仍按原写法）",
       "ai_bo.build_bo 兜底：模型照抄全名（项目经费总额（万元））也清洗成 项目经费总额",
       "预览回传路径（webui._apply_ai_item）同样清洗，不因为用户改过名字就漏",
       "必填判定不受影响（（必填）标记仍是 required=True），克隆（trust_codes）逐键照抄不清洗"])
def _():
    import json as _json

    from pp6kit import ai_bo, ai_sheet, webui
    from pp6kit.nlq import llm as _llm

    # ① 条目清单解析：括号全删、说明留下、必填照旧
    rows = [
        ["条目序号", "待填写条目", "功能设置", "选项"],
        [1, "创新平台名称（参考附件2，如有请填具体名称，其余填否）", "手动输入文本", None],
        [2, "项目经费总额（万元）*（必填）", "手动输入文本", None],
        [3, "合作成立时间（签约时间）*（必填）", "弹出日历", None],
        [4, "合作方（高校、医院或科研机构等，需明确到具体学院、科室和部室）*（必填）",
         "手动输入文本", None],
        [5, "共建实验室/研究院/创新平台、框架协议名称*（必填，需与合同系统中的名称保持一致）",
         "手动输入文本", None],
    ]
    summary = ai_sheet.summarize(_raw_xlsx(rows))
    sh = summary["sheets"][0]
    assert sh["kind"] == "form", sh.get("kind")
    by = {f["label"]: f for f in sh["fields"]}
    assert "创新平台名称" in by, list(by)
    assert "项目经费总额" in by, list(by)
    assert "合作成立时间" in by, list(by)
    assert "合作方" in by, list(by)
    assert not any("（" in lb or "(" in lb for lb in by)
    assert by["创新平台名称"]["descNote"] == "参考附件2，如有请填具体名称，其余填否"
    assert by["项目经费总额"]["descNote"] == "万元"
    assert by["项目经费总额"]["required"] is True            # （必填）照旧判必填
    assert by["合作方"]["descNote"] == "高校、医院或科研机构等，需明确到具体学院、科室和部室"
    # （必填，需与合同系统中的名称保持一致）：必填标记剥掉、后半段进说明
    assert "共建实验室/研究院/创新平台、框架协议名称" in by
    assert by["共建实验室/研究院/创新平台、框架协议名称"]["descNote"] == "需与合同系统中的名称保持一致"
    assert by["共建实验室/研究院/创新平台、框架协议名称"]["required"] is True

    # ② 模型照抄全名（没听「括号全删」）→ build_bo 兜底清洗，desc 记括号原文
    spec = {"code": "industry_academia_cooperation", "name": "产学研合作", "fields": [
        {"code": "platformName", "name": "创新平台名称（参考附件2，如有请填具体名称，其余填否）",
         "type": "varchar"},
        {"code": "fundingTotal", "name": "项目经费总额（万元）", "type": "number", "length": 20},
        {"code": "coopTime", "name": "合作成立时间（签约时间）", "type": "datetime"},
        {"code": "partner", "name": "合作方（高校、医院或科研机构等）", "type": "varchar"},
        {"code": "plain", "name": "合作科学家", "type": "varchar"},
    ]}
    bo, notes = ai_bo.build_bo(spec)
    got = {f.code: f for f in bo.fields}
    assert got["platformName"].name == "创新平台名称", got["platformName"].name
    assert got["platformName"].desc == "参考附件2，如有请填具体名称，其余填否"
    assert got["fundingTotal"].name == "项目经费总额" and got["fundingTotal"].type_new == "number"
    assert got["fundingTotal"].desc == "万元"
    assert got["coopTime"].name == "合作成立时间" and got["coopTime"].desc == "签约时间"
    assert got["partner"].name == "合作方" and got["partner"].desc == "高校、医院或科研机构等"
    assert got["plain"].name == "合作科学家" and got["plain"].desc == ""
    # 预览结构（to_dict）带出 desc，前端「说明」列能看见
    d = ai_bo.to_dict(bo)
    df = {f["code"]: f for f in d["fields"]}
    assert df["fundingTotal"]["desc"] == "万元", df["fundingTotal"].get("desc")
    assert df["fundingTotal"]["name"] == "项目经费总额"

    # ③ analyze 端到端：模型把全名抄回来 → 字段名仍是干净主干、desc 也带上
    full_spec = {"code": "industry_academia_cooperation", "name": "产学研合作", "fields": [
        {"code": "platformName", "name": "创新平台名称（参考附件2，如有请填具体名称，其余填否）",
         "type": "varchar", "desc": "参考附件2，如有请填具体名称，其余填否"},
        {"code": "fundingTotal", "name": "项目经费总额（万元）", "type": "number",
         "length": 20, "desc": "万元", "required": True},
        {"code": "coopTime", "name": "合作成立时间（签约时间）", "type": "datetime",
         "desc": "签约时间", "required": True},
        {"code": "partner", "name": "合作方（高校、医院或科研机构等，需明确到具体学院、科室和部室）",
         "type": "varchar", "desc": "高校、医院或科研机构等，需明确到具体学院、科室和部室",
         "required": True},
        {"code": "frameworkName", "name": "共建实验室/研究院/创新平台、框架协议名称",
         "type": "varchar", "desc": "需与合同系统中的名称保持一致", "required": True},
    ]}
    calls: list[str] = []

    def fake_chat(cfg, msgs, timeout=120, max_tokens=0):
        calls.append(msgs[-1]["content"])
        return _json.dumps(full_spec, ensure_ascii=False), {"model": "mock"}

    orig = (_llm.chat_any, ai_bo._pick_provider)
    _llm.chat_any = fake_chat
    ai_bo._pick_provider = lambda cfg: {"name": "mock"}
    try:
        out = ai_sheet.analyze(summary, {}, known_objects=[])
    finally:
        _llm.chat_any, ai_bo._pick_provider = orig
    bof = {f.name: f for f in out["bo"].fields}
    assert set(bof) == {"创新平台名称", "项目经费总额", "合作成立时间", "合作方",
                        "共建实验室/研究院/创新平台、框架协议名称"}, list(bof)
    assert bof["项目经费总额"].type_new == "number"
    assert bof["项目经费总额"].desc == "万元"
    assert bof["项目经费总额"].required is True
    # 模型把全名抄回来时，缺失核对按归一化名认得出来（不误补一轮）→ 只调一次模型
    assert len(calls) == 1, calls

    # ④ 预览回传（webui._apply_ai_item）同样清洗：用户手改带括号的名字也不带进包
    from pp6kit import webui as W
    proj = W.Project()
    item = {"bo": {
        "code": "demo_clean", "name": "演示清洗", "desc": "",
        "fields": [
            {"code": "amount", "name": "项目经费总额（万元）", "type": "number", "length": 20},
            {"code": "note", "name": "备注（可空）", "type": "varchar", "length": 200,
             "desc": "可空"},
        ],
    }}
    ctx = W._ApplyCtx(None, {}, [])
    W._apply_ai_item(proj, item, ctx)
    rb = proj.bo("demo_clean")
    assert rb is not None
    rbf = {f.code: f for f in rb.fields}
    assert rbf["amount"].name == "项目经费总额", rbf["amount"].name
    assert rbf["amount"].desc == "万元", rbf["amount"].desc
    assert rbf["note"].name == "备注" and rbf["note"].desc == "可空"

    # ⑤ 克隆（trust_codes）逐键照抄：源对象名字里带括号也原样保留
    bo_c, _ = ai_bo.build_bo({"name": "克隆测试", "fields": [
        {"code": "duration", "name": "项目工期(单位:分钟)", "type": "number", "length": 10},
    ]}, trust_codes=True, prefer_code=True)
    assert bo_c.fields[0].name == "项目工期(单位:分钟)", bo_c.fields[0].name


@case("BO98", "bo", "选项值按顿号/逗号切分时，括号与书名号里的分隔符不切", "P0",
      ["《…目录(2020年、2022年、2023年版)》成果 是一个值，不被拆成 3 个",
       "技术开发（委托研发/合作研发）里的 / 是值的一部分",
       "2_字段 模板Excel → reader._parse_choices 读出的 8 行选项值，出包字典仍是 8 项",
       "ai_bo._split_choice_text / ai_sheet._split_kids 同样不切括号内"])
def _():
    from pp6kit import ai_sheet, reader, ai_bo

    src = ("国家重点研发计划\n国家自然科学基金研发成果\n"
           "《中央企业科技创新成果推荐目录(2020年、2022年、2023年版)》成果\n"
           "1025专项\"一期成果\n\"1025专项\"二期成果\n"
           "原创技术策源地成果\n创新联合体成果其他省部级重大科技项目研发成果\n其他")
    vals = reader._parse_choices(src)
    assert len(vals) == 8, vals
    assert vals[2] == "《中央企业科技创新成果推荐目录(2020年、2022年、2023年版)》成果"
    assert "2022年" not in vals

    assert reader._split_choices("甲、乙（丙/丁）、戊") == ["甲", "乙（丙/丁）", "戊"]
    assert reader._split_choices("技术开发（委托研发/合作研发）、人才培养") == [
        "技术开发（委托研发/合作研发）", "人才培养"]
    assert reader._split_choices("A、N/A、B/C") == ["A", "N/A", "B", "C"]
    assert ai_bo._split_choice_text("技术开发（委托研发/合作研发）、人才培养") == [
        "技术开发（委托研发/合作研发）", "人才培养"]
    assert ai_sheet._split_kids("技术开发（委托研发/合作研发）、人才培养") == [
        "技术开发（委托研发/合作研发）", "人才培养"]

    # 模型照抄 8 个候选值出包：字典项数与值完整
    bo_c, _ = ai_bo.build_bo({"code": "t", "name": "T", "fields": [
        {"code": "resultSource", "name": "成果来源", "type": "dic", "values": vals}]})
    assert bo_c.fields[0].choices == vals, bo_c.fields[0].choices
    assert len(bo_c.fields[0].choices) == 8


@case("BO99", "bo", "各生成入口都注入本机「全局指令」（个人口径），未配置时不注入", "P0",
      ["ai_bo.with_instructions 拼在默认规则之后、带「冲突时以此为准」的说明",
       "ai_sheet.analyze / ai_bo.generate / ai_form.generate / ai_list.generate 的 system 都带全局指令",
       "没配全局指令时 system 与原来一致，不多出一段",
       "Nlq 与生成共用同一份 ~/.pp6kit/nlq.json 的 instructions"])
def _():
    import json as _json

    from pp6kit import ai_bo, ai_form, ai_list, ai_sheet
    from pp6kit.nlq import llm, store

    # ① 注入函数的语义
    s = ai_bo.with_instructions("BASE", "我的口径：金额按万元")
    assert "BASE" in s and "我的口径：金额按万元" in s
    assert "=== 全局指令" in s and "冲突时以此为准" in s
    assert s.index("BASE") < s.index("全局指令"), "指令要拼在默认规则之后"
    assert ai_bo.with_instructions("BASE", "") == "BASE"
    assert ai_bo.with_instructions("BASE", None) == ai_bo.with_instructions("BASE", ai_bo.user_instructions())

    # ② 端到端：设一条全局指令，各入口发出去的 system 都带它
    store.save_instructions("BO99口径：金额一律按万元")
    captured: list[str] = []

    def fake_chat_any(cfg, msgs, timeout=60, max_tokens=None, **kw):
        captured.append(msgs[0]["content"])
        return _json.dumps({"code": "demo", "name": "演示", "fields": [
            {"code": "amount", "name": "金额", "type": "number", "length": 20}]},
            ensure_ascii=False), {"model": "mock"}

    cfg = {"channels": [{"base_url": "http://x", "api_key": "k", "model": "m", "enabled": True}]}
    orig = llm.chat_any
    llm.chat_any = fake_chat_any
    try:
        summary = {"sheets": [{"name": "表1", "title": "表1", "kind": "form",
                               "fields": [{"label": "金额", "note": "手动输入文本"}]}],
                   "inventory": [], "sheetCount": 1, "notices": [], "crossDupes": []}
        ai_sheet.analyze(summary, cfg, known_objects=[])
        assert "BO99口径" in captured[-1], "analyze 没带全局指令"
        captured.clear()
        bo = ai_bo.generate("演示对象", cfg, known_objects=[])["bo"]
        assert "BO99口径" in captured[-1], "generate 没带全局指令"
        captured.clear()
        ai_form.generate(bo, cfg)
        assert "BO99口径" in captured[-1], "form 没带全局指令"
        captured.clear()
        ai_list.generate(bo, cfg)
        assert "BO99口径" in captured[-1], "list 没带全局指令"
    finally:
        llm.chat_any = orig
        store.save_instructions("")

    # ③ 没配全局指令：system 里不该有这一段，也不该出现空段
    msgs = ai_bo.with_instructions("BASE", "")
    assert "全局指令" not in msgs or msgs == "BASE"
    assert ai_bo.with_instructions(ai_bo.SYSTEM, "") == ai_bo.SYSTEM

    # ④ 设置页：有独立「仅保存指令」按钮，不重测 Key 也能保存口径
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "query.js").read_text(encoding="utf-8")
    assert 'id="qSaveInstr"' in html and 'id="qInstr"' in html
    assert "qSaveInstr" in js and "全局指令已保存" in js
    assert "本机个人的口径" in html and "对外生成" in html


@case("BO100", "bo", "name 是系统内置字段：AI 把「XX名称」输出成 code=name 时改道具名业务编码，不再派生 name2",
      "P0", ["build_bo 产出 awardName/standardName，无 name/name2",
             "同对象内非系统撞码仍派生 foo2",
             "撞系统字段（version）同样重推导并提示",
             "「名称」单独出现被跳过，不留 name 业务字段"])
def _():
    from pp6kit import ai_bo

    bo, notices = ai_bo.build_bo({
        "code": "tech_award", "name": "科技奖项",
        "fields": [
            {"code": "name", "name": "奖项名称", "type": "varchar", "length": 200},
            {"code": "name", "name": "标准名称", "type": "varchar"},
            {"code": "name", "name": "名称"},
            {"code": "amount", "name": "奖金金额", "type": "number"},
        ],
    })
    codes = [f.code for f in bo.fields]
    assert codes == ["awardName", "standardName", "amount"], codes
    assert "name" not in codes and "name2" not in codes and "name3" not in codes
    assert [f.name for f in bo.fields] == ["奖项名称", "标准名称", "奖金金额"]
    assert all(not f.is_system for f in bo.fields), "业务字段不能标成系统字段"
    txt = "\n".join(notices)
    assert "系统内置字段" in txt and "awardName" in txt, notices

    # 同对象内非系统撞码照旧派生
    bo2, _ = ai_bo.build_bo({
        "code": "demo", "name": "演示",
        "fields": [
            {"code": "foo", "name": "第一"},
            {"code": "foo", "name": "第二"},
        ],
    })
    assert [f.code for f in bo2.fields][:2] == ["foo", "foo2"]

    # AI 把 version 当业务字段：同样重推导并提示（不再是 version2）
    bo3, n3 = ai_bo.build_bo({
        "code": "demo", "name": "演示",
        "fields": [{"code": "version", "name": "版本号", "type": "varchar"}],
    })
    assert "version" not in [f.code for f in bo3.fields]
    assert any("version" in x and "系统内置字段" in x for x in n3), n3

    # SYSTEM_CODES 与 builder.SYSTEM_FIELDS 同一份 12 个口径
    from pp6kit import builder
    assert set(ai_bo.SYSTEM_CODES) == {s["code"] for s in builder.SYSTEM_FIELDS}
    assert "name" in ai_bo.SYSTEM_CODES


@case("BO101", "bo", "旧 Excel / 预览回传的 name 业务字段与表单控件出包归一：BO 拉回系统口径，表单不留 name 控件",
      "P0", ["2_字段 里 code=name「奖项名称」varchar 200 → 出包 name=名称 varchar 10 isDefault:true",
             "新建/详情表单都不含 name=\"name\" 控件，业务字段控件保留",
             "4_表单控件 name 控件的 label 能对上业务字段 awardName 时补回该字段控件",
             "预览回传（ai_apply_bo）里的 name 字段与控件一律不收"])
def _():
    import re as _re

    from pp6kit import reader

    def _sheets(fields, form_fields):
        return {
            S.S_BO: [{"对象名称": "科技奖项", "对象编码": "tech_award", "物理表名": "pp_tech_award",
                      "对象类型": "object", "记录变更日志": "是", "流程驱动": "否", "关系类型": "PARENT"}],
            S.S_FIELD: list(fields),
            S.S_FORM: [{"表单key": "create_tech_award", "表单名称": "新建科技奖项",
                        "对象编码": "tech_award", "表单类型": "新建表单", "布局": "一行两列",
                        "状态": "deploy", "补隐藏字段": "是"}],
            S.S_FORMFIELD: list(form_fields),
        }

    # ① 旧 Excel：name 当业务字段（varchar 200、isDefault:false）+ name 控件
    z = build(_sheets(
        [{"对象编码": "tech_award", "字段编码": "name", "字段名称": "奖项名称", "数据类型": "字符串",
          "长度": 200, "允许空": "是", "建索引": "否", "扩展参数": '{"isDefault":false}'},
         field("tech_award", "奖金金额", "数字", 精度=2)],
        [{"表单key": "create_tech_award", "字段编码": "name", "显示标签": "奖项名称",
          "控件类型": "text", "必填": "是"},
         {"表单key": "create_tech_award", "字段编码": "奖金金额", "显示标签": "奖金金额",
          "控件类型": "number", "必填": "是"}],
    ))
    t = texts(z)
    bo = next(v for k, v in t.items() if k.startswith("bo/"))
    attr = next((a for a in all_tags(bo, "attribute") if attrs(a).get("code") == "name"), "")
    assert attr, "出包 BO 里必须有系统 name 字段"
    a = attrs(attr)
    assert a.get("length") == "10" and a.get("datatype") == "varchar", attr[:200]
    assert "isDefault&quot;:true" in attr or '"isDefault":true' in attr or "&quot;isDefault&quot;:true" in attr, attr[:260]
    assert a.get("name") == "奖项名称", "保留原来的中文显示名"
    assert 'code="name2"' not in bo and "name2" not in bo, "不能派生 name2"

    forms = {k: v for k, v in t.items() if k.startswith("form/")}
    assert forms, "至少要有一张表单"
    for k, v in forms.items():
        assert not _re.search(r'<formField[^>]*\sname="name"', v), \
            f"{k} 里还有 name 控件（name 是系统内置字段，不该上表单）"
    create = next(v for k, v in forms.items() if "create_tech_award" in k)
    assert "奖金金额" in create, "业务字段控件不能被顺手删掉"

    # ② 字段编码已经是业务编码 awardName，控件还填 name：reader 要把它改连到业务字段
    data2 = xlsx(_sheets(
        [{"对象编码": "tech_award", "字段编码": "awardName", "字段名称": "奖项名称", "数据类型": "字符串",
          "长度": 200, "允许空": "是", "建索引": "否"},
         {"对象编码": "tech_award", "字段编码": "amount", "字段名称": "奖金金额", "数据类型": "数字",
          "精度": 2, "允许空": "是", "建索引": "否"}],
        [{"表单key": "create_tech_award", "字段编码": "name", "显示标签": "奖项名称",
          "控件类型": "text", "必填": "是"},
         {"表单key": "create_tech_award", "字段编码": "amount", "显示标签": "奖金金额",
          "控件类型": "number", "必填": "是"}],
    ))
    import tempfile
    from pathlib import Path

    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as fh:
        fh.write(data2)
        p = Path(fh.name)
    try:
        proj, errs, stats = reader.read_workbook(p)
    finally:
        p.unlink(missing_ok=True)
    ff = [(x.name, x.label) for x in proj.forms[0].fields]
    assert ("awardName", "奖项名称") in ff, ff
    assert "name" not in [x[0] for x in ff], ff
    assert any("系统内置字段" in x and "awardName" in x for x in proj.auto_notes), proj.auto_notes

    # ③ 预览回传：bo.fields / 表单控件里带 name 的一律不收
    from pp6kit import ai_bo
    payload = {"bo": {
        "code": "tech_award2", "name": "科技奖项二",
        "fields": [
            {"code": "name", "name": "奖项名称", "type": "varchar", "length": 200, "required": True},
            {"code": "amount", "name": "奖金金额", "type": "number"},
        ]},
        "form": {"key": "create_tech_award2", "name": "新建科技奖项二", "fields": [
            {"name": "name", "label": "奖项名称", "type": "text", "required": True},
            {"name": "amount", "label": "奖金金额", "type": "number"},
        ]}}
    xdata, _n = webui.ai_apply_bo(payload)
    xdata = webui.build_zip(xdata)[0]
    xt = texts(xdata)
    xbo = next(v for k, v in xt.items() if k.startswith("bo/"))
    xa = next((attrs(a) for a in all_tags(xbo, "attribute") if attrs(a).get("code") == "name"), {})
    assert xa.get("length") == "10" and "isDefault&quot;:true" in next(
        (a for a in all_tags(xbo, "attribute") if attrs(a).get("code") == "name"), ""), "预览回传的 name 也要拉回系统口径"
    for k, v in xt.items():
        if k.startswith("form/"):
            assert not _re.search(r'<formField[^>]*\sname="name"', v), f"{k} 里还有 name 控件"


@case("BO102", "bo", "字段编码校验归一：非法编码（数字开头/下划线/中文/超长/脏字符）洗成合规小驼峰并出声",
      "P0", ["build_bo 输出恒满足 _FIELD_CODE_RE 且不撞系统字段",
             "_norm_field_code 回退路径不再产出 '____' / 60 个 a / 'x_' 这类脏编码",
             "撞码截短到 39 再拼序号，不会死循环",
             "不合规编码有 notice 说明改成了什么"])
def _():
    from pp6kit import ai_bo

    bad_inputs = [
        ("1abc", "", "f1abc"),
        ("foo_bar", "", "fooBar"),
        ("${x}", "", "x"),
        ("中文编码", "", "field"),
        ("a" * 60, "", "a" * 40),
        ("---", "", "field"),
        ("___", "", "field"),
    ]
    for raw, name, want in bad_inputs:
        got = ai_bo._norm_field_code(raw, set(), name=name)
        assert got == want, (raw, got, want)
        assert ai_bo._FIELD_CODE_RE.match(got) and got not in ai_bo.SYSTEM_CODES, (raw, got)

    # 撞码：40 位的串 + 已在 used → 截短到 39 再拼序号，不截回原串死循环
    used = {"a" * 40}
    got = ai_bo._norm_field_code("a" * 40, used, name="")
    assert got == "a" * 39 + "2" and len(got) == 40, got
    assert ai_bo._FIELD_CODE_RE.match(got)

    # build_bo 端到端：AI 给的脏编码全部归一，列名合法且带尾下划线
    bo, notices = ai_bo.build_bo({
        "code": "tech_award", "name": "科技奖项",
        "fields": [
            {"code": "1abc", "name": "数字开头", "type": "varchar"},
            {"code": "foo_bar", "name": "下划线", "type": "varchar"},
            {"code": "order", "name": "顺序", "type": "number"},
            {"code": "name", "name": "奖项名称", "type": "varchar"},
            {"code": "foo", "name": "第一"},
            {"code": "foo", "name": "第二"},
            {"code": "名称", "name": "名称"},
            {"code": "姓名", "name": "姓名"},
        ],
    })
    codes = [f.code for f in bo.fields]
    assert codes == ["shuZiKaiTou", "xiaHuaXian", "order", "awardName", "foo", "foo2"], codes
    for f in bo.fields:
        assert ai_bo._FIELD_CODE_RE.match(f.code), f.code
        col = f.resolved_field_name()
        assert re.match(r"^[a-z][a-z0-9_]*_$", col), (f.code, col)
    txt = "\n".join(notices)
    assert "不合规" in txt and "shuZiKaiTou" in txt, notices
    assert "重复" in txt and "foo2" in txt, notices
    assert "奖项名称" in txt and "awardName" in txt, notices


@case("BO103", "bo", "物理列名校验：编码天然带尾下划线，手填列名非法/关键字/重复出包前报 error/warn",
      "P0", ["合法编码 → 列名 <camel_to_snake>_，validate 不报编码/列名 error",
             "数字开头/下划线/关键字编码出包前 validate 给 error/warn",
             "物理列名手填成数据库关键字/重复 → error；不以下划线结尾 → warn"])
def _():
    from pp6kit import validate

    # ① 合法编码：validate 不报该字段的编码/列名类问题
    proj, _, _ = project_of(xlsx({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [field("contract", "合同金额", "数字")],
    }))
    iss = validate.validate(proj)
    bad = [i for i in iss if "字段 contract." in i.where and ("编码" in i.message or "列名" in i.message)]
    assert not bad, [(i.level, i.where, i.message) for i in bad]

    # ② 数字开头/下划线/关键字列名：validate 按原有口径拦
    proj2, _, _ = project_of(xlsx({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [
            {"对象编码": "contract", "字段编码": "1abc", "字段名称": "数字开头",
             "数据类型": "字符串", "长度": 50},
            {"对象编码": "contract", "字段编码": "foo_bar", "字段名称": "下划线",
             "数据类型": "字符串", "长度": 50},
            {"对象编码": "contract", "字段编码": "order", "字段名称": "顺序",
             "数据类型": "数字", "精度": 2, "物理列名": "order"},
            {"对象编码": "contract", "字段编码": "remark", "字段名称": "备注",
             "数据类型": "字符串", "长度": 50, "物理列名": "b-列"},
        ],
    }))
    iss2 = validate.validate(proj2)
    msgs = {(i.level, i.message) for i in iss2}
    assert any(lv == "error" and "只能含字母数字下划线" in m for lv, m in msgs), msgs
    assert any(lv == "warn" and "含下划线" in m for lv, m in msgs), msgs
    # 编码 order 本身只是 warn（列名会自动补尾下划线 order_）；物理列名写坏了
    # （b-列_）报「不符合下划线风格」
    assert any(lv == "warn" and "编码 order 是数据库关键字" in m for lv, m in msgs), msgs
    assert any(lv == "warn" and "不符合下划线风格" in m for lv, m in msgs), msgs

    # ③ 物理列名重复：两个字段列名都填成同一个 → error
    proj3, _, _ = project_of(xlsx({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [
            {"对象编码": "contract", "字段编码": "amount1", "字段名称": "金额一",
             "数据类型": "数字", "精度": 2, "物理列名": "same_col_"},
            {"对象编码": "contract", "字段编码": "amount2", "字段名称": "金额二",
             "数据类型": "数字", "精度": 2, "物理列名": "same_col_"},
        ],
    }))
    iss3 = validate.validate(proj3)
    assert any(i.level == "error" and "物理列名 same_col_ 与" in i.message for i in iss3), \
        [(i.level, i.message) for i in iss3]

    # ④ 物理列名不以下划线结尾：出包前 reader 已补（naming.field_column），
    #    读进来的 field_name 永远带 _；validate 对纯编码推出的列名也不会报
    proj4, _, _ = project_of(xlsx({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [{"对象编码": "contract", "字段编码": "amount", "字段名称": "金额",
                     "数据类型": "数字", "精度": 2, "物理列名": "amount"}],
    }))
    assert proj4.bos[0].fields[0].resolved_field_name() == "amount_", \
        proj4.bos[0].fields[0].resolved_field_name()


@case("BO104", "bo", "预览回传的字段编码校验归一：不合规/重复编码归一、表单/列表/隐藏规则引用同步改",
      "P0", ["1abc/foo_bar/超长/未填 均归一成合规编码，BO XML 字段编码与列名合法",
             "撞码 → 加序号，不丢字段",
             "表单控件引用旧编码 → 同步改成新编码，控件不丢",
             "列表列/标题字段引用旧编码 → 同步改",
             "归一有 notice 说明"])
def _():
    from pp6kit import webui

    payload = {
        "bo": {"code": "demo_bo", "name": "演示对象", "fields": [
            {"code": "1abc", "name": "数字开头", "type": "varchar", "length": 50},
            {"code": "foo_bar", "name": "下划线", "type": "varchar"},
            {"code": "foo_bar", "name": "重复下划线", "type": "varchar"},
            {"code": "order", "name": "顺序", "type": "number"},
            {"code": "", "name": "未填编码", "type": "varchar"},
            {"code": "a" * 60, "name": "超长编码", "type": "varchar"},
        ]},
        "form": {"key": "create_demo_bo", "name": "新建演示对象", "fields": [
            {"name": "1abc", "label": "数字开头", "type": "text"},
            {"name": "foo_bar", "label": "下划线", "type": "text"},
            {"name": "order", "label": "顺序", "type": "number"},
            {"name": "", "label": "未填编码", "type": "text"},
        ]},
        "list": {"columns": [{"code": "1abc"}, {"code": "foo_bar"}, {"code": "order"}],
                 "titleField": "1abc"},
    }
    collected: list[str] = []
    xdata, _n = webui.ai_apply_bo(payload, notices=collected)
    zipb = webui.build_zip(xdata)[0]
    xt = texts(zipb)
    xbo = next(v for k, v in xt.items() if k.startswith("bo/"))
    pairs = re.findall(r'<tns:attribute\s+code="([^"]+)"\s+fieldName="([^"]+)"\s+name="([^"]+)"', xbo)
    got = [(c, fn, nm) for c, fn, nm in pairs if nm not in ("数字开头", "下划线", "重复下划线",
                                                           "顺序", "未填编码", "超长编码")]
    # 业务字段（非系统）的编码与列名
    biz = [(c, fn) for c, fn, nm in pairs if c not in ("name", "id", "tenantId", "ip", "createBy",
        "createTime", "updateBy", "updateTime", "deleted", "version", "baselineVersion",
        "isDraft", "processNode", "processHandler", "processDefId", "processInstanceId")]
    assert [c for c, _ in biz] == ["shuZiKaiTou", "xiaHuaXian", "chongFuXiaHuaXian",
                                   "order", "weiTianBianMa", "chaoChangBianMa"], biz
    for c, fn in biz:
        assert re.match(r"^[a-z][a-zA-Z0-9]{0,39}$", c), c
        assert fn == re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", c).lower() + "_" or fn.endswith("_"), (c, fn)
        assert re.match(r"^[a-z][a-z0-9_]*_$", fn), (c, fn)

    # 表单控件引用同步：旧编码 1abc/foo_bar 不再出现；新建表单里第一条 foo_bar
    # 控件改挂 xiaHuaXian（去重的第二条 chongFuXiaHuaXian 没被表单引用 → 不出现）
    form = next(v for k, v in xt.items() if k.startswith("form/") and "create_demo_bo" in k)
    for old in ('name="1abc"', 'name="foo_bar"'):
        assert old not in form, f"表单控件还引用旧编码 {old}"
    for new in ("shuZiKaiTou", "xiaHuaXian", "order"):
        assert f'name="{new}"' in form, f"表单控件缺 {new}：{form[:500]}"
    # 详情表单按对象全部业务字段重出 → 去重后的第二条字段也在
    detail = next(v for k, v in xt.items() if k.startswith("form/") and "detail_demo_bo" in k)
    for new in ("shuZiKaiTou", "xiaHuaXian", "chongFuXiaHuaXian", "order", "weiTianBianMa"):
        assert f'name="{new}"' in detail, f"详情表单缺 {new}"

    # 列表列引用同步：列表 XML 里列按物理列名（xia_hua_xian_）写，
    # 用编码回读确认列 / 标题字段都改成了新编码
    from pp6kit import reader as _reader
    import tempfile as _tf
    from pathlib import Path as _P
    with _tf.NamedTemporaryFile(suffix=".xlsx", delete=False) as _fh:
        _fh.write(xdata)
        _p = _P(_fh.name)
    try:
        _proj, _errs, _ = _reader.read_workbook(_p)
    finally:
        _p.unlink(missing_ok=True)
    _lst = _proj.lists[0]
    assert _lst.columns == ["shuZiKaiTou", "xiaHuaXian", "order"], _lst.columns
    assert _lst.title_field == "shuZiKaiTou", _lst.title_field

    txt = "\n".join(collected)
    assert "1abc" in txt and "shuZiKaiTou" in txt, collected
    assert "foo_bar" in txt and "xiaHuaXian" in txt, collected


@case("BO105", "bo", "反解旧包时保留 name 业务字段、系统字段标 is_system、字典候选值回填",
      "P1", ["inspect 不再吞掉 code=name 的业务字段（业务名收进 options 扩展）",
             "id/createTime 等系统字段 is_system=True；流程字段 is_system=False",
             "BO_ATTR 自定义字典的候选值按 sn 回填 choices（反解 Excel 选项值列不为空）"])
def _():
    import zipfile as _zipfile
    import tempfile as _tf
    from pathlib import Path as _Path

    from pp6kit import inspect as _ins
    from pp6kit.inspect import _NAME_MARK

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<tns:bodefs xmlns:tns="http://www.ankepower.com/iform-bo-def">'
        '<tns:bodefentity id="1" tblName="pp_demo_old" code="demo_old" name="演示旧包" '
        'boType="object" isCreateTable="Y" pk="id" moduleId="9" mode="workflow">'
        '<tns:attribute code="name" fieldName="name_" name="专有技术名称" desc="填写，如一种XXX技术" '
        'type="base" datatype="varchar" dataTypeNew="varchar" options="{&quot;isDefault&quot;:false}" '
        'isnull="Y" isindex="N" sn="1" length="200"/>'
        '<tns:attribute code="techType" fieldName="tech_type_" name="专有技术类型" type="base" '
        'datatype="varchar" dataTypeNew="dic" objectType="demo_old_techType" '
        'options="{&quot;isMultiple&quot;:false,&quot;optionSource&quot;:&quot;BO_ATTR_DIC_TYPE&quot;,&quot;isDefault&quot;:false}" '
        'isnull="Y" isindex="N" sn="2" length="200"/>'
        '<tns:attribute code="id" fieldName="id_" name="主键" type="base" datatype="varchar" '
        'dataTypeNew="varchar" options="{&quot;isDefault&quot;:true}" isnull="Y" isindex="Y" sn="3" length="64"/>'
        '<tns:attribute code="createTime" fieldName="create_time_" name="创建时间" type="base" '
        'datatype="datetime" dataTypeNew="datetime" options="{&quot;isDefault&quot;:true}" '
        'isnull="Y" isindex="N" sn="4"/>'
        '</tns:bodefentity>'
        '<tns:dictionaryTypeList>'
        '<tns:dictionaryType typeKey="demo_old_techType" name="专有技术类型选项" struType="0" sn="1" typeScope="BO_ATTR"/>'
        '</tns:dictionaryTypeList>'
        '<tns:dictionaryList>'
        '<tns:dictionary typeKey="demo_old_techType" key="a2462300" name="对产品" sn="1" disabled="false"/>'
        '<tns:dictionary typeKey="demo_old_techType" key="a1bbcd36" name="方法或者其改进" sn="2" disabled="false"/>'
        '</tns:dictionaryList></tns:bodefs>'
    )
    with _tf.NamedTemporaryFile(suffix=".zip", delete=False) as fh:
        zp = _Path(fh.name)
    with _zipfile.ZipFile(zp, "w") as z:
        z.writestr("bo/001-demo_old.xml", xml)
    try:
        proj, _notes = _ins.inspect_path(zp)
        bo = proj.bos[0]
        by = {f.code: f for f in bo.fields}
        # name 业务字段被保留，业务名收进扩展
        assert "name" in by and by["name"].options.get(_NAME_MARK) == "专有技术名称", by.get("name")
        assert by["name"].name == "专有技术名称" and by["name"].length == 200
        # 系统字段标 is_system；业务字段不标
        assert "id" not in by and "createTime" not in by, list(by)
        assert not by["techType"].is_system
        # 自定义字典候选值按 sn 回填
        assert by["techType"].choices == ["对产品", "方法或者其改进"], by["techType"].choices
    finally:
        zp.unlink(missing_ok=True)


@case("BO106", "bo", "出包归一：name 被当业务字段的旧包 → name 拉回系统口径（varchar 10/isDefault）",
      "P0", ["name 拉回 varchar 10 isDefault=true（系统内置）",
             "原「专有技术名称」换到具名业务编码 proprietaryTechName，长度/类型不变",
             "name 的显示名保留业务中文名，desc 回填字段说明",
             "≤10 字中文名落成 name 的显示名；>10 字用系统「名称」且 XML 不残留 _import_* 键"])
def _():
    import json as _json
    import re as _re

    def _mk(nm: str, desc: str):
        return build({
            S.S_BO: [{"对象名称": "新增专有技术", "对象编码": "prop_tech",
                      "物理表名": "pp_prop_tech", "流程驱动": "是"}],
            S.S_FIELD: [
                {"对象编码": "prop_tech", "序号": 1, "字段编码": "name",
                 "字段名称": nm, "数据类型": "字符串", "长度": 200,
                 "扩展参数": _json.dumps({"_import_name": nm, "_import_desc": desc},
                                         ensure_ascii=False),
                 "字段说明": desc},
            ],
        })

    import html as _html
    x = pick(_mk("专有技术名称", "填写，如一种XXX技术"), "bo/")
    tags = {a["code"]: a for a in (attrs(t) for t in all_tags(x, "attribute"))}
    nm = tags["name"]
    assert nm["length"] == "10" and nm["dataTypeNew"] == "varchar", nm
    assert nm["name"] == "专有技术名称" and nm["desc"] == "填写，如一种XXX技术", nm
    opt = _json.loads(_html.unescape(nm["options"]))
    assert opt["isDefault"] is True and "_import_desc" not in opt, opt
    assert "proprietaryTechnologyName" in tags, list(tags)
    bf = tags["proprietaryTechnologyName"]
    assert bf["name"] == "专有技术名称" and bf["length"] == "200", bf
    assert bf["fieldName"] == "proprietary_technology_name_", bf
    assert "_import_" not in x

    # ≤10 字：「奖项名称」直接落成 name 的显示名（系统本来就允许中文显示名）
    x2 = pick(_mk("奖项名称", "获奖名称"), "bo/")
    t2 = {a["code"]: a for a in (attrs(t) for t in all_tags(x2, "attribute"))}
    assert t2["name"]["name"] == "奖项名称" and t2["name"]["length"] == "10", t2["name"]
    assert "awardName" in t2, list(t2)


@case("BO107", "bo", "反解：列级 flowDetail 还原成「流程详情」，隐藏列不进显示字段", "P0",
      ["cascade_configuration.type=flowDetail → detail_type=flow + detail_field",
       "fieldType=hidden 的列不进 columns（否则「下载 Excel → 拖回出包」会变成可见列）",
       "级联列在包里是物理列名，反解要换回字段编码",
       "form 档级联保持现状（不还原）"])
def _():
    import json
    import pathlib
    import tempfile
    import zipfile

    from pp6kit import inspect as _ins

    bo_xml = (
        '<bodefs><bodefentity id="1" tblName="pp_domestic" code="domestic" '
        'name="国内产品申请" boType="object" pk="id" mode="normal">'
        '<attribute code="mingCheng" fieldName="ming_cheng_" name="名称" type="base" '
        'datatype="varchar" dataTypeNew="varchar" sn="1" length="200"/>'
        '<attribute code="zhuangTai" fieldName="zhuang_tai_" name="状态" type="base" '
        'datatype="varchar" dataTypeNew="varchar" sn="2" length="200"/>'
        '<attribute code="processInstanceId" fieldName="process_instance_id_" '
        'name="流程实例" type="base" datatype="varchar" dataTypeNew="varchar" '
        'sn="3" length="36"/>'
        '</bodefentity></bodefs>'
    )

    def col(name, label, **kw):
        base = {"name": name, "label": label, "origLabel": label,
                "objName": "pp_domestic", "objLabel": "国内产品申请",
                "dataType": "varchar", "align": "left", "same": "N",
                "rights": [{"type": "all"}], "sortable": False}
        base.update(kw)
        return base

    def tpl_xml(cols):
        attrs = json.dumps({"template_renderview_type": "grid"}, ensure_ascii=False) \
            .replace('"', "&quot;")
        cols_json = json.dumps(cols, ensure_ascii=False).replace('"', "&quot;")
        def_attrs = json.dumps({"boCode": "domestic"}, ensure_ascii=False) \
            .replace('"', "&quot;")
        return (
            '<dataTemplate><dataTemplateDefs>'
            f'<dataTemplateDef id="1" key="domestic_list" name="国内产品申请列表" '
            f'type="default" datasetKey="domestic" attrs="{def_attrs}"/>'
            '<dataTemplateField id="2" templateId="1" name="pp_domestic" '
            'label="国内产品申请列表" objName="pp_domestic"/>'
            f'<dataTemplateTpl id="3" templateId="1" attrs="{attrs}" '
            f'displayColumns="{cols_json}"/>'
            '</dataTemplateDefs></dataTemplate>'
        )

    cascade = {
        "bind_template_key": None, "formKey": None, "requiredMsg": "",
        "dataType": "edit", "boKey": "id", "zoom": True, "bpmnType": None,
        "inheritanceFormSetting": True, "templateId": None, "type": "flowDetail",
        "params": [], "url": None, "required": False, "openType": "dialog",
        "bind_bpmn_key": None, "id": "0f9gx8d", "casadeFields": [], "close": "topRight",
        "processInstanceIdField": "process_instance_id_", "bpmnValue": None,
    }
    flow_cols = [
        col("ming_cheng_", "名称", cascade_configuration=cascade,
            enabledCascade=True, triggerEvent="font"),
        col("zhuang_tai_", "状态"),
        col("process_instance_id_", "流程实例", fieldType="hidden", field_type="hidden"),
    ]
    form_cols = [
        col("ming_cheng_", "名称",
            cascade_configuration={"type": "form", "openType": "fullscreen",
                                   "formKey": "domestic_details"},
            enabledCascade=True, triggerEvent="font"),
        col("zhuang_tai_", "状态"),
    ]

    def inspect(cols):
        zp = pathlib.Path(tempfile.mkdtemp()) / "pkg.zip"
        with zipfile.ZipFile(zp, "w") as z:
            z.writestr("bo/001-domestic.xml", bo_xml)
            z.writestr("data_template/001-domestic_list.xml", tpl_xml(cols))
        return _ins.inspect_path(zp)

    proj, notes = inspect(flow_cols)
    lst = proj.lists[0]
    assert lst.detail_type == "flow", (lst.detail_type, notes)
    assert lst.detail_field == "mingCheng", lst.detail_field
    assert lst.columns == ["mingCheng", "zhuangTai"], lst.columns
    assert "processInstanceId" not in lst.columns, "隐藏列被当成了显示字段"

    # form 档级联不还原（保持现状，别扩大范围）
    proj2, _ = inspect(form_cols)
    lst2 = proj2.lists[0]
    assert lst2.detail_type == "" and lst2.detail_field == ""
    assert lst2.columns == ["mingCheng", "zhuangTai"], lst2.columns


@case("BO108", "bo", "反解：列表引用的对象不在包里时，级联详情不能静默停在物理列名上", "P0",
      ["只有列表没有 BO 的包（用户给的样本就是这种）以前整段 continue，notes 是空的",
       "detail_field 停在物理列名上、detail_type 留着 flow → 出包会拿它当字段编码用",
       "现在必须出声并整档关掉；包里没有级联的列表不产生噪音"])
def _():
    import json
    import pathlib
    import tempfile
    import zipfile

    from pp6kit import inspect as _ins

    def col(name, label, **kw):
        base = {"name": name, "label": label, "origLabel": label,
                "objName": "pp_domestic", "objLabel": "国内产品申请",
                "dataType": "varchar", "align": "left", "same": "N",
                "rights": [{"type": "all"}], "sortable": False}
        base.update(kw)
        return base

    def tpl_xml(cols):
        attrs = json.dumps({"template_renderview_type": "grid"}, ensure_ascii=False) \
            .replace('"', "&quot;")
        cols_json = json.dumps(cols, ensure_ascii=False).replace('"', "&quot;")
        def_attrs = json.dumps({"boCode": "domestic"}, ensure_ascii=False) \
            .replace('"', "&quot;")
        return (
            '<dataTemplate><dataTemplateDefs>'
            f'<dataTemplateDef id="1" key="domestic_list" name="国内产品申请列表" '
            f'type="default" datasetKey="domestic" attrs="{def_attrs}"/>'
            '<dataTemplateField id="2" templateId="1" name="pp_domestic" '
            'label="国内产品申请列表" objName="pp_domestic"/>'
            f'<dataTemplateTpl id="3" templateId="1" attrs="{attrs}" '
            f'displayColumns="{cols_json}"/>'
            '</dataTemplateDefs></dataTemplate>'
        )

    def inspect(cols):
        zp = pathlib.Path(tempfile.mkdtemp()) / "pkg.zip"
        with zipfile.ZipFile(zp, "w") as z:
            # 只有列表，**没有 bo/**
            z.writestr("data_template/001-domestic_list.xml", tpl_xml(cols))
        return _ins.inspect_path(zp)

    cascade = {
        "bind_template_key": None, "formKey": None, "requiredMsg": "",
        "dataType": "edit", "boKey": "id", "zoom": True, "bpmnType": None,
        "inheritanceFormSetting": True, "templateId": None, "type": "flowDetail",
        "params": [], "url": None, "required": False, "openType": "dialog",
        "bind_bpmn_key": None, "id": "0f9gx8d", "casadeFields": [], "close": "topRight",
        "processInstanceIdField": "process_instance_id_", "bpmnValue": None,
    }

    # ① 带 flowDetail 级联、但包里没有对象：出声 + 整档关掉
    proj, notes = inspect([
        col("first_set_count_", "首套数量", cascade_configuration=cascade,
            enabledCascade=True, triggerEvent="font"),
        col("process_instance_id_", "流程实例", fieldType="hidden", field_type="hidden"),
    ])
    lst = proj.lists[0]
    assert lst.detail_type == "" and lst.detail_field == "", (lst.detail_type, lst.detail_field)
    assert any("不在包内" in n and "已按不开级联处理" in n for n in notes), notes
    # 列名在没有 BO 时换不回字段编码（既有行为，不在本次范围内）：原样留着，
    # 但隐藏列仍然不进 columns
    assert lst.columns == ["first_set_count_"], lst.columns

    # ② 没有任何级联的列表：不该因为「对象不在包内」凭空多一条提示
    proj2, notes2 = inspect([col("first_set_count_", "首套数量")])
    assert not [n for n in notes2 if "不在包内" in n], notes2
