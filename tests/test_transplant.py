"""字段移植（v8，2026-11-28）：从别的业务对象照搬字段到当前对象。

守四条：
  1. 字段定义来自**包解析 / 目标库元数据**，不是模型转写（长度、选项、全局
     字典 typeKey 都必须原样到目标对象）；
  2. 系统内置字段不参与移植；目标已有的字段只配联动，不新增；
  3. 联动映射写进「4_表单控件」的「联动字段」列（导出 Excel 重新出包才带得动）；
  4. 目标库只读：只拼 SELECT，不写库。
"""
from __future__ import annotations

import contextlib
import io
import re
import zipfile
from pathlib import Path

from pp6kit import patch, transplant
from tests._harness import case, native_zip, skip

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "docs" / "原生包样本-20261112" / "native-121230.zip"
DIC_SRC = ROOT / "out" / "加字段示例" / "项目-加字段-完整包-20261111.zip"


def _native() -> bytes:
    if not NATIVE.is_file():
        skip("缺少原生包样本 native-121230.zip")
    return NATIVE.read_bytes()


def _target_file(data: bytes, code: str) -> str:
    for o in patch.inspect_package(data)["objects"]:
        if o["code"] == code:
            return o["file"]
    raise AssertionError(f"包里没有 {code}")


@contextlib.contextmanager
def _fake_db(fields: dict, dics: dict | None = None):
    """模拟「已连目标库 + 读到了对象定义」：只替换读函数，不碰连接层。"""
    from pp6kit import objects

    old_info, old_dics, old_ready = (objects.db_object_info, objects.dics,
                                     objects._db_ready)
    objects.db_object_info = lambda code: ({"id": "1", "fields": fields}
                                           if code else {})
    objects.dics = lambda force=False: dict(dics or {})
    objects._db_ready = lambda: {"database": "unit-test"}
    try:
        yield
    finally:
        objects.db_object_info, objects.dics, objects._db_ready = (
            old_info, old_dics, old_ready)


@case("TP01", "transplant", "本包内移植：字段定义 + 已有/系统/关联复用判定", "P0",
      ["来源字段带类型/长度/物理列名（联动要用）",
       "目标已有按编码判、系统字段标记出来",
       "目标已有指向来源的关联字段 → linkReuse，不再新建",
       "包里有目标对象的表单 → hasForm=True"])
def pack_preview():
    raw = _native()
    tf = _target_file(raw, "pp_project_report")
    out = transplant.preview(raw, tf, "pack", "cs")
    assert out["ok"] is True
    assert out["target"]["code"] == "pp_project_report", out["target"]
    assert out["source"]["code"] == "cs", out["source"]
    assert out["hasForm"] is True, "样本包里有 WeeklyReport 表单"

    by_code = {f["code"]: f for f in out["fields"]}
    assert by_code["ceShi1"]["exists"] is False
    assert by_code["ceShi1"]["system"] is False
    assert by_code["ceShi1"]["column"] == "ce_shi_1_", by_code["ceShi1"]
    assert by_code["id"]["exists"] is True
    assert by_code["id"]["system"] is True, "id 是系统内置字段，必须折进系统区"
    assert out["linkReuse"] is None

    # 同一个对象不能移植给自己
    try:
        transplant.preview(raw, tf, "pack", "pp_project_report")
        raise AssertionError("同对象移植没报错")
    except ValueError as exc:
        assert "同一个" in str(exc), exc


@case("TP02", "transplant", "上传来源 zip：先列对象、再读该对象字段", "P0",
      ["不带 code = 对象清单（界面先让用户选）",
       "带 code = 完整字段定义（含全局字典引用）",
       "目标包里没有目标对象的表单 → hasForm=False（界面要提前说清）"])
def upload_preview():
    target = native_zip("需求.zip")
    tf = _target_file(target, "requirement_category")
    src = DIC_SRC.read_bytes() if DIC_SRC.is_file() else b""
    if not src:
        skip("缺少「项目-加字段-完整包」样本")
    listing = transplant.preview(target, tf, "upload", "", source_data=src)
    codes = [o["code"] for o in listing["objects"]]
    assert "project" in codes, listing

    out = transplant.preview(target, tf, "upload", "project", source_data=src)
    assert out["source"]["kind"] == "upload"
    assert out["hasForm"] is False, "需求.zip 里没有表单"
    f = next(x for x in out["fields"] if x["code"] == "huiBaoLeiXing")
    assert f["type"] == "dic", f
    assert f["dictRef"] == "report_type", f
    assert f["dictName"] == "项目汇报类型", f
    assert len(f["dictItems"]) >= 4, f
    assert f["dictItems"][0]["key"], "全局字典候选值必须带固定业务码"


@case("TP03", "transplant", "目标库来源：长度/关联目标/字典引用都从元数据来", "P1",
      ["只读：注入的读函数代替真库",
       "dic 字段引用系统字典（不重造）",
       "目标已有关联字段时复用"])
def db_preview():
    raw = native_zip("项目.zip")
    tf = _target_file(raw, "project")
    fields = {
        "industry": {"name": "行业", "type_new": "dic", "datatype": "varchar",
                     "length": 32, "object_type": "industry_type"},
        "customerId": {"name": "客户", "type_new": "object", "datatype": "varchar",
                       "length": 64, "object_type": "customer"},
        "id": {"name": "主键", "type_new": "varchar", "datatype": "varchar",
               "length": 64, "object_type": ""},
    }
    dics = {"industry_type": {"key": "industry_type", "name": "行业",
                              "values": ["制造", "金融"]}}
    with _fake_db(fields, dics):
        out = transplant.preview(raw, tf, "db", "classification")
    by_code = {f["code"]: f for f in out["fields"]}
    assert by_code["industry"]["length"] == "32", by_code["industry"]
    assert by_code["industry"]["dictRef"] == "industry_type", by_code["industry"]
    assert by_code["industry"]["dictName"] == "行业"
    assert by_code["industry"]["choices"] == [], "引用字典时不能同时带一份选项值"
    assert by_code["id"]["system"] is True
    # 项目.zip 已有指向 classification 的关联字段（classificationId）→ 复用
    assert out["linkReuse"] and out["linkReuse"]["code"] == "classificationId", out["linkReuse"]


@case("TP04", "transplant", "移植字段真的进对象 XML，关联字段指向来源对象", "P0",
      ["新增 ceShi1 属性行",
       "关联字段 objectType=来源编码",
       "不动来源对象、不删已有字段"])
def build_fields():
    raw = _native()
    tf = _target_file(raw, "pp_project_report")
    spec = {
        "targets": [tf], "scope": "full", "mode": "skip",
        "fields": [
            {"code": "cs", "name": "测试", "type": "object", "objectType": "cs"},
            {"code": "ceShi1", "name": "测试1", "type": "varchar", "length": 200},
        ],
    }
    body, _name, report = patch.build_patch(raw, spec)
    text = zipfile.ZipFile(io.BytesIO(body)).read(tf).decode("utf-8")
    assert re.search(r'<[^>]*attribute[^>]*code="ceShi1"[^>]*>', text), "新字段没进包"
    link = re.search(r'<[^>]*attribute[^>]*code="cs"[^>]*>', text)
    assert link and 'objectType="cs"' in link.group(0), link.group(0) if link else ""
    assert report["changed"][tf]["fieldCountAfter"] == report["changed"][tf]["fieldCountBefore"] + 2


@case("TP05", "transplant", "联动映射写进规格 Excel 的「联动字段」列", "P0",
      ["列在 4_表单控件，格式 来源列=本控件（links._linkage 读的那份）",
       "没勾「同步补齐控件」也要给映射目标补控件，否则联动无处可挂"])
def workbook_linkage():
    raw = _native()
    tf = _target_file(raw, "pp_project_report")
    spec = {
        "targets": [tf], "scope": "full", "mode": "skip",
        "fields": [
            {"code": "cs", "name": "测试", "type": "object", "objectType": "cs"},
            {"code": "ceShi1", "name": "测试1", "type": "varchar"},
        ],
        "transplant": {
            "targetFile": tf,
            "link": {"code": "cs", "name": "测试"},
            "maps": [{"column": "ce_shi_1_", "field": "ceShi1", "label": "测试1"}],
        },
    }
    body, _name = patch.patched_workbook(raw, spec)
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(body))
    ws = wb["4_表单控件"]
    heads = [c.value for c in ws[1]]
    rows = [dict(zip(heads, r)) for r in ws.iter_rows(min_row=2, values_only=True)]
    link = next((r for r in rows if r.get("字段编码") == "cs"), None)
    assert link is not None, "关联控件没写进 4_表单控件"
    assert link.get("联动字段") == "ce_shi_1_=ceShi1", link.get("联动字段")
    assert any(r.get("字段编码") == "ceShi1" for r in rows), "映射目标控件没补出来"


@case("TP06", "transplant", "移植来的全局字典字段：引用同一 typeKey + 固定候选码", "P0",
      ["不重造一份同名字典（报表统计会对不上）",
       "候选值 key 原样保留，不按 md5 重算"])
def global_dict_copy():
    if not DIC_SRC.is_file():
        skip("缺少「项目-加字段-完整包」样本")
    target = native_zip("需求.zip")
    tf = _target_file(target, "requirement_category")
    src = DIC_SRC.read_bytes()
    out = transplant.preview(target, tf, "upload", "project", source_data=src)
    f = next(x for x in out["fields"] if x["code"] == "huiBaoLeiXing")
    spec = {"targets": [tf], "scope": "full", "mode": "skip", "fields": [{
        "code": f["code"], "name": f["name"], "type": f["type"],
        "dictRef": f["dictRef"], "dictName": f["dictName"],
        "dictStru": f["dictStru"], "dictItems": f["dictItems"]}]}
    body, _name, _report = patch.build_patch(target, spec)
    text = zipfile.ZipFile(io.BytesIO(body)).read(tf).decode("utf-8")
    attr = re.search(r'<[^>]*attribute[^>]*code="huiBaoLeiXing"[^>]*>', text)
    assert attr and 'dataTypeNew="dic"' in attr.group(0), attr
    assert 'objectType="report_type"' in attr.group(0), attr.group(0)
    assert re.search(r'<[^>]*dictionaryType[^>]*typeKey="report_type"[^>]*typeScope="GLOBAL"', text)
    assert re.search(r'<[^>]*dictionary [^>]*typeKey="report_type"[^>]*key="MonthlyReportModules"', text)
    assert "project_huiBaoLeiXing" not in text, "不该另造自定义字典"


@case("TP07", "transplant", "导出的规格 Excel 重新出包：linkdata + link_linkage 都带上", "P0",
      ["复用已有值来源时，联动的列必须补进「返回字段」",
       "否则重新出包后映射被静默丢掉：界面配好了，选记录带不出值"])
def linkage_end_to_end():
    import json
    from xml.etree import ElementTree as ET

    from pp6kit import webui
    from tests.test_links import link_sample

    base = link_sample()          # 含 create_demo_link 新建表单 + project_value 值来源
    snap = patch.inspect_package(base)
    tf = [o["file"] for o in snap["objects"] if o["code"] == "demo_link"][0]
    spec = {
        "targets": [tf], "scope": "full", "mode": "skip",
        "fields": [{"code": "xiangMuMingCheng", "name": "项目名称",
                    "type": "varchar", "length": 200}],
        "transplant": {
            "targetFile": tf,
            "link": {"code": "suoShuXiangMu", "name": "所属项目"},
            "linkReuse": True,
            "maps": [{"column": "xiang_mu_ming_cheng_", "field": "xiangMuMingCheng"},
                     {"column": "zhuan_ye_", "field": "zhuanYe"}],
        },
    }
    xls, _name = patch.patched_workbook(base, spec)
    body, _zip_name = webui.build_zip(xls)
    text = zipfile.ZipFile(io.BytesIO(body)).read("form/004-create_demo_link.xml").decode("utf-8")
    root = ET.fromstring(text)
    loc = lambda tag: tag.rsplit("}", 1)[-1]
    hit = next((el for el in root.iter()
                if loc(el.tag) == "formField" and el.attrib.get("name") == "suoShuXiangMu"), None)
    assert hit is not None
    opts = json.loads(hit.attrib.get("fieldOptions", "{}"))
    pairs = {it["name"]: it["field"] for it in opts.get("link_linkage") or []}
    assert pairs.get("xiang_mu_ming_cheng_") == "xiangMuMingCheng", pairs
    assert pairs.get("zhuan_ye_") == "zhuanYe", pairs
    assert opts.get("linkdata") == "project_value", opts.get("linkdata")


@case("TP08", "transplant", "界面：入口在模板链接之下、弹窗宽度提权、脚本接线完整", "P1",
      ["#patchTransplant 在 .v5a-tpl 之后", "弹窗用 id 提权压过 v3 的 560px",
       "v3 的 body 内边距归零", "前端调用 /api/patch/transplant/inspect"])
def wiring():
    html = (ROOT / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "pp6kit" / "static" / "patch.js").read_text(encoding="utf-8")
    css = (ROOT / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    web = (ROOT / "pp6kit" / "webui.py").read_text(encoding="utf-8")

    assert html.index('id="patchTplInput"') < html.index('id="patchTransplant"'), \
        "移植入口必须放在模板链接之后"
    for need in ('id="ptMask"', 'id="ptBody"', 'id="ptFootHint"', 'id="ptGo"'):
        assert need in html, need
    assert "#ptMask .pl-modal.pt-modal" in css
    assert "body.v3 .pl-modal-body.pt-body" in css
    assert "padding: 0" in css[css.index("body.v3 .pl-modal-body.pt-body"):][:200]
    assert "api/patch/transplant/inspect" in js and "pTransApply" in js
    assert "transplant@" in js, "来源列要认移植标记"
    assert '"/api/patch/transplant/inspect"' in web
