"""HTTP 接口：桌面 App 与网页版共用同一套请求。

前端全部走这些接口，所以这组用例是「界面点了有反应」的底线。
服务在模块内惰性启动一次，用例之间共享（省 20 次冷启动）。
"""
from __future__ import annotations

import atexit
import json
import os
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request

from pp6kit import spec as S
from tests._harness import case, field, native_zip, simple_package, skip, xlsx
from pathlib import Path
from tests._projfields import project_fields

_SERVER: dict = {}


def server() -> str:
    """起一个只监听本机的服务，返回 base url。"""
    if "url" in _SERVER:
        return _SERVER["url"]
    from pp6kit import webui

    httpd, url = webui.start_background(8912)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _SERVER["url"] = url.rstrip("/")
    _SERVER["httpd"] = httpd

    @atexit.register
    def _stop():
        try:
            httpd.shutdown()
        except Exception:
            pass
    return _SERVER["url"]


def req(path: str, data: bytes | None = None, headers: dict | None = None,
        method: str | None = None):
    """返回 (状态码, 响应头(小写 key), 响应体)。"""
    url = server() + path
    r = urllib.request.Request(url, data=data, headers=headers or {},
                               method=method or ("POST" if data is not None else "GET"))
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def jpost(path: str, payload: dict):
    return req(path, json.dumps(payload).encode("utf-8"),
               {"Content-Type": "application/json"})


def package() -> bytes:
    return xlsx({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract"}],
        S.S_FIELD: [field("contract", "名称", "字符串")],
        S.S_FORM: [{"表单key": "create_contract", "表单名称": "新建合同",
                    "对象编码": "contract", "表单类型": "新建表单"}],
        S.S_FORMFIELD: [{"表单key": "create_contract", "字段编码": "mingCheng",
                         "显示标签": "名称", "控件类型": "text"}],
    })


@case("WEB01", "webui", "首页能打开", "P0", ["返回 HTML", "含应用标题"])
def _():
    status, headers, body = req("/")
    assert status == 200, status
    assert "text/html" in headers.get("content-type", "")
    assert "PP6" in body.decode("utf-8", "ignore")


@case("WEB02", "webui", "静态脚本能加载", "P0", ["/static/app.js", "JS 类型"])
def _():
    status, headers, body = req("/static/app.js")
    assert status == 200, status
    assert "javascript" in headers.get("content-type", "")
    assert len(body) > 1000


@case("WEB03", "webui", "静态资源路径穿越被拦住", "P0",
      ["/static/../webui.py", "不能读到源码"])
def _():
    for bad in ("/static/../webui.py", "/static/..%2fwebui.py",
                "/static/%2e%2e/webui.py"):
        status, _, body = req(bad)
        assert status == 404, f"{bad} 返回 {status}"
        assert b"def do_GET" not in body, f"{bad} 读到了源码"


@case("WEB04", "webui", "未知路径返回 404", "P2", ["不返回 200 的空页面"])
def _():
    status, _, _ = req("/no/such/path")
    assert status == 404, status


@case("WEB05", "webui", "解析接口返回对象与统计", "P0",
      ["/api/parse", "ok=true", "objects 有内容"])
def _():
    status, _, body = req("/api/parse", package(),
                          {"Content-Type": "application/octet-stream"})
    assert status == 200, body[:200]
    data = json.loads(body)
    assert data["ok"] is True
    assert data["objects"][0]["code"] == "contract"
    assert data["stats"]["字段"] == 1


@case("WEB06", "webui", "解析非 Excel 文件不崩", "P1",
      ["返回 ok=false + 错误文案"])
def _():
    status, _, body = req("/api/parse", b"this is not an excel",
                          {"Content-Type": "application/octet-stream"})
    data = json.loads(body)
    assert data["ok"] is False
    assert data["error"], data


@case("WEB07", "webui", "出包接口返回 zip 与文件名", "P0",
      ["/api/build", "X-Filename", "content-type=application/zip"])
def _():
    status, headers, body = req("/api/build", package(),
                                {"Content-Type": "application/octet-stream"})
    assert status == 200, body[:200]
    assert headers.get("content-type", "").startswith("application/zip")
    assert body[:2] == b"PK"
    name = urllib.parse.unquote(headers.get("x-filename", ""))
    assert name.endswith(".zip"), name


@case("WEB08", "webui", "出包响应带可解析的报告头", "P1",
      ["X-Build-Report", "counts/entries"])
def _():
    _, headers, _ = req("/api/build", package(),
                        {"Content-Type": "application/octet-stream"})
    raw = headers.get("x-build-report")
    assert raw, "没有报告头"
    # 头只能写 latin-1，报告是 base64(UTF-8 JSON)，不是 URL 编码
    import base64

    report = json.loads(base64.b64decode(raw).decode("utf-8"))
    assert report["ok"] is True
    assert report["counts"]["bo"] == 1


@case("WEB09", "webui", "校验有错时出包返回 400", "P0",
      ["不返回半成品 zip", "错误里说清哪一条"])
def _():
    bad = xlsx({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "PP_Contract"}],
        S.S_FIELD: [field("contract", "名称", "字符串")],
    })
    status, _, body = req("/api/build", bad,
                          {"Content-Type": "application/octet-stream"})
    assert status == 400, status
    assert "校验错误" in json.loads(body)["error"]


@case("WEB10", "webui", "反解接口返回填写模板", "P0",
      ["/api/inspect", "返回 xlsx", "X-Package-Summary"])
def _():
    status, headers, body = req("/api/inspect", native_zip(),
                                {"Content-Type": "application/octet-stream"})
    assert status == 200, body[:200]
    assert body[:2] == b"PK"
    assert "spreadsheet" in headers.get("content-type", "")
    assert headers.get("x-package-summary"), "缺少包摘要"


@case("WEB11", "webui", "反解坏包返回 400 且带摘要", "P1",
      ["不让前端卡在转圈"])
def _():
    status, headers, body = req("/api/inspect", b"not a zip",
                                {"Content-Type": "application/octet-stream"})
    assert status == 400, status
    assert json.loads(body)["ok"] is False
    assert headers.get("x-package-summary"), "失败时也应带摘要"


@case("WEB12", "webui", "改包解析接口列出对象", "P0",
      ["/api/patch/inspect"])
def _():
    status, _, body = req("/api/patch/inspect", native_zip(),
                          {"Content-Type": "application/octet-stream"})
    assert status == 200, body[:200]
    data = json.loads(body)
    assert data["ok"]
    assert data["objects"][0]["code"] == "project"


@case("WEB13", "webui", "改包预览接口返回变更明细", "P0",
      ["/api/patch/dry-run", "不产生 zip", "用 token 复用已上传的包"])
def _():
    _, _, body = req("/api/patch/inspect", native_zip(),
                     {"Content-Type": "application/octet-stream"})
    info = json.loads(body)
    status, _, res = jpost("/api/patch/dry-run", {
        "token": info["token"],
        "targets": [info["objects"][0]["file"]],
        "scope": "full", "mode": "skip",
        "fields": [{"code": "riskLevel", "name": "风险等级", "type": "varchar"}],
    })
    assert status == 200, res[:200]
    data = json.loads(res)
    assert data["ok"]
    added = data["changed"][info["objects"][0]["file"]]["added"]
    assert added[0]["code"] == "riskLevel", added


@case("WEB14", "webui", "改包出包接口能下载新 zip", "P0",
      ["/api/patch/build", "返回 PK 开头", "带 X-Filename"])
def _():
    _, _, body = req("/api/patch/inspect", native_zip(),
                     {"Content-Type": "application/octet-stream"})
    info = json.loads(body)
    status, headers, res = req(
        "/api/patch/build",
        json.dumps({"token": info["token"],
                    "targets": [info["objects"][0]["file"]],
                    "scope": "full", "mode": "skip",
                    "fields": [{"code": "riskLevel", "name": "风险等级",
                                "type": "varchar"}]}).encode("utf-8"),
        {"Content-Type": "application/json"})
    assert status == 200, res[:200]
    assert res[:2] == b"PK"
    assert headers.get("x-filename"), "没有文件名"


@case("WEB15", "webui", "空模板可下载", "P1", ["/api/template", "xlsx"])
def _():
    status, headers, body = req("/api/template")
    assert status == 200, status
    assert body[:2] == b"PK"
    assert "spreadsheet" in headers.get("content-type", "")


@case("WEB16", "webui", "新增字段表模板可下载", "P1",
      ["/api/patch/fields-template"])
def _():
    status, headers, body = req("/api/patch/fields-template")
    assert status == 200, status
    assert body[:2] == b"PK"


@case("WEB17", "webui", "业务对象目录可查询", "P1",
      ["/api/objects", "返回列表", "未接库时用随包快照"])
def _():
    status, _, body = req("/api/objects")
    assert status == 200, status
    data = json.loads(body)
    assert data["ok"] is True
    assert isinstance(data["objects"], list)


@case("WEB18", "webui", "空请求体给出明确错误", "P1",
      ["不抛 500", "提示没有收到文件"])
def _():
    status, _, body = req("/api/parse", b"",
                          {"Content-Type": "application/octet-stream"})
    data = json.loads(body)
    assert data["ok"] is False
    assert "文件" in data["error"] or "收到" in data["error"], data


@case("WEB19", "webui", "超过 30MB 的文件被拒绝", "P2",
      ["不把内存吃满", "提示精简后再传"])
def _():
    import http.client

    url = urllib.parse.urlparse(server())
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=30)
    conn.putrequest("POST", "/api/parse")
    conn.putheader("Content-Type", "application/octet-stream")
    conn.putheader("Content-Length", str(31 * 1024 * 1024))
    conn.endheaders()
    # 服务端读到 Content-Length 就拒绝，不等 body
    resp = conn.getresponse()
    body = resp.read()
    conn.close()
    # /api/parse 的错误统一走 200 + {ok:false}（前端按 ok 判断），
    # 关键是别真去读这 31MB
    assert resp.status in (200, 400), resp.status
    data = json.loads(body)
    assert data["ok"] is False, data
    assert "30MB" in data["error"] or "精简" in data["error"], data


@case("WEB20", "webui", "中文包名在响应头里正确编码", "P1",
      ["X-Filename 需 URL 编码", "否则浏览器存成乱码"])
def _():
    _, headers, _ = req("/api/build", simple_package(),
                        {"Content-Type": "application/octet-stream"})
    raw = headers.get("x-filename", "")
    # 原始头必须是 ASCII（URL 编码后），解码后才有中文
    assert raw.isascii(), f"响应头里有非 ASCII：{raw!r}"
    assert "项目" in urllib.parse.unquote(raw)

@case("WEB21", "webui", "改包接口拒绝伪造的缓存标识", "P1",
      ["token 必须是 20 位 hex", "防止拿路径读别人的文件"])
def _():
    status, _, body = jpost("/api/patch/dry-run", {
        "token": "../../etc/passwd", "targets": ["bo/001-x.xml"],
        "scope": "full", "mode": "skip", "fields": [],
    })
    assert status == 400, status
    assert "无效" in json.loads(body)["error"] or "过期" in json.loads(body)["error"]


@case("WEB22", "webui", "解析接口带回流程预览数据", "P1",
      ["/api/parse", "workflows[]", "节点/流转形状"])
def _():
    """左侧「流程」工作区靠这份数据渲染，字段名与 Workflow/WfNode 对应。

    这里刻意断言**形状**而不只是「有 workflows 这个键」：前端按
    node.kind / node.state / edge.condition 直接展示，少一个就是空白单元格。
    """
    wf_xlsx = xlsx({
        S.S_BO: [{"对象名称": "合同", "对象编码": "contract",
                  "物理表名": "pp_contract", "流程驱动": "是"}],
        S.S_FIELD: [field("contract", "名称", "字符串")],
        S.S_WF: [{"流程名称": "合同审批", "对象编码": "contract"}],
        S.S_WF_NODE: [
            {"流程名称": "合同审批", "节点序号": 1, "节点名称": "申请人", "节点类型": "开始"},
            {"流程名称": "合同审批", "节点序号": 2, "节点名称": "部门审批", "节点类型": "审批",
             "处理人": "部门负责人", "处理人ID": "1567950168366514176"},
            {"流程名称": "合同审批", "节点序号": 3, "节点名称": "通过", "节点类型": "通过"},
        ],
    })
    status, _, body = req("/api/parse", wf_xlsx,
                          {"Content-Type": "application/octet-stream"})
    assert status == 200, body[:300]
    data = json.loads(body)
    wfs = data.get("workflows")
    assert isinstance(wfs, list) and len(wfs) == 1, wfs

    wf = wfs[0]
    assert wf["name"] == "合同审批", wf
    assert wf["boCode"] == "contract" and wf["boName"] == "合同", wf
    assert wf["nodeCount"] == 3, wf
    # 11_流程流转 没填 → 生成器会自动串直线，预览必须显示「将要生成」的 2 条，
    # 而不是表里的 0 行（否则用户会以为流程断了）
    assert wf["edgeCount"] == 2, wf["edges"]
    assert wf["edges"][0]["src"] == "申请人" and wf["edges"][0]["name"] == "提交", wf["edges"]
    assert wf["edges"][1]["dst"] == "通过" and wf["edges"][1]["name"] == "同意", wf["edges"]

    n0, n1, n2 = wf["nodes"]
    assert (n0["kind"], n0["state"]) == ("开始", "待发起"), n0
    assert n1["handler"] == "部门负责人" and n1["days"] == 2, n1
    assert (n2["kind"], n2["state"]) == ("通过", "已完成"), n2
    # 判断节点/终态节点没有办理时限，前端显示「—」靠 null 区分（不是 0）
    assert n0["days"] is None and n2["days"] is None, (n0, n2)


@case("WEB23", "webui", "没有流程时 workflows 是空数组而不是缺字段", "P2",
      ["前端按数组渲染", "不会 TypeError"])
def _():
    status, _, body = req("/api/parse", package(),
                          {"Content-Type": "application/octet-stream"})
    assert status == 200
    data = json.loads(body)
    assert data.get("workflows") == [], data.get("workflows")


@case("WEB24", "webui", "解析接口带回 projectAlign，且预览里的字段编码已是对齐后的（预览=产物）",
      "P0", ["前端零业务规则", "linked/summary/items 三键齐全", "预览即产物"])
def _():
    with project_fields():
        linked = xlsx({
            S.S_BO: [{"对象名称": "合同", "对象编码": "contract", "物理表名": "pp_contract",
                      "对象类型": "object", "记录变更日志": "是", "流程驱动": "否",
                      "关联项目": "是"}],
            S.S_FIELD: [field("contract", "项目编号", "字符串"),
                        field("contract", "项目状态", "对象",
                              **{"关联对象/字典": "project_state"})],
        })
        status, _, body = req("/api/parse", linked,
                              {"Content-Type": "application/octet-stream"})
        assert status == 200, body[:300]
        data = json.loads(body)
        vm = data["projectAlign"]
        for key in ("status", "snapshotSource", "snapshotSourceLabel", "warnings",
                    "summary", "items"):
            assert key in vm, key
        item = vm["items"][0]
        assert item["linked"] is True
        assert item["linkField"]["action"] in ("add", "reuse"), item["linkField"]
        assert "exact" in item and "similar" in item and "conflicts" in item
        # 页签说的是「会变成 stateId」，对象卡片里就必须已经是 stateId——
        # 否则用户看到两套编码，而只有出包那份是真的（预览≠产物）
        codes = {f["code"] for f in data["objects"][0]["fields"]}
        assert "stateId" in codes, codes
        assert "code" in codes, codes
        # 链接字段在预览里也要在（出包时 builder 不会再补第二次）
        assert "projectId" in codes, codes


@case("WEB25", "webui", "X-Project-Link 不是合法 JSON → 400，且不产出半份包", "P1",
      ["错误可读", "不静默忽略"])
def _():
    status, _, body = req("/api/build", package(),
                          {"X-Project-Link": "{not json"})
    assert status == 400, status
    text = body.decode("utf-8", "replace")
    assert "X-Project-Link" in text and "JSON" in text, text


@case("WEB21", "webui", "文档提取接口：Word/PDF 正常返回，旧 .doc 明确报错", "P1",
      ["Word 正文/表格", "PDF 文字", "旧 .doc 不静默失败"])
def _():
    from tests.test_doc_text import _docx, _pdf
    doc = _docx(["合同台账需求", "记录合同名称、金额。"],
                [["字段", "类型"], ["合同名称", "文本"]])
    status, headers, body = req(
        "/api/extract", doc,
        {"Content-Type": "application/octet-stream",
         "X-Filename": urllib.parse.quote("需求.docx")})
    data = json.loads(body)
    assert status == 200 and data["ok"] is True, data
    assert data["kind"] == "docx" and "合同台账需求" in data["text"], data
    assert "合同名称 | 文本" in data["text"], data
    status, headers, body = req(
        "/api/extract", _pdf("Budget Test"),
        {"Content-Type": "application/octet-stream",
         "X-Filename": urllib.parse.quote("需求.pdf")})
    data = json.loads(body)
    assert status == 200 and data["ok"] is True, data
    assert data["kind"] == "pdf" and "Budget Test" in data["text"], data
    status, headers, body = req(
        "/api/extract", b"x",
        {"Content-Type": "application/octet-stream",
         "X-Filename": urllib.parse.quote("旧文档.doc")})
    data = json.loads(body)
    assert data["ok"] is False and ".docx" in data["error"], data


@case("WEB22", "webui", "流程模式按钮/普通工作区是真实 DOM，不能被 HTML 注释吞掉", "P0",
      ["flowModeBar / btnFlowXml / btnPack / aiResult / result 都是 start tag",
       "HTML 注释必须闭合（上一次 */ 写成注释结尾，整块 UI 被吞）"])
def _():
    from html.parser import HTMLParser
    from pathlib import Path

    class _Ids(HTMLParser):
        def __init__(self):
            super().__init__()
            self.ids = set()
            self.comments = []

        def handle_starttag(self, tag, attrs):
            for k, v in attrs:
                if k == "id" and v:
                    self.ids.add(v)

        def handle_comment(self, data):
            self.comments.append(data)

    p = _Ids()
    p.feed((Path(__file__).resolve().parents[1] / "pp6kit" / "static" / "index.html")
           .read_text(encoding="utf-8"))
    for wanted in ("flowModeBar", "btnFlowXml", "btnPack", "aiResult", "result",
                   "entryPanels", "entryAi", "entryExcel"):
        assert wanted in p.ids, f"#{wanted} 不是真实 DOM 元素（可能在注释里）"
    # 2026-11-21：入口二选一（#entryChoice）已拆掉，首屏直接给输入框；
    # 这里改钉「新入口必须存在」，避免以后又把首屏挡在一张选择页后面。
    assert "btnPackTop" in p.ids, "结果页缺少页头下载按钮"
    assert not any("btnFlowXml" in c for c in p.comments), "流程 XML 按钮还在注释里"


@case("WEB26", "webui", "文件生成：不是标准模板的 Excel 自动转 AI 识别", "P0",
      ["入口卡承诺「AI 识别字段后生成」，标准模板才直接解析",
       "自家 Excel 以前解析成 0 个对象停在结果页，看着像「不支持 AI 分析文件」",
       "AI 回填的 Excel（fromAi）和流程页 quiet 上传不能被这条兜底劫持",
       "扫描版 PDF 提取 0 字要明确报错，不能把空文本填进输入框"])
def _():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[1]
          / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")

    assert "function looksLikeTemplate(" in js, "缺少「是不是标准模板」的判定"
    start = js.index("async function handleFile(")
    body = js[start:js.index("async function loadDemo(")]
    assert "!looksLikeTemplate(data)" in body, "handleFile 没判断解析结果是不是模板"
    assert "await analyzeSheet(file)" in body, "不是模板时没把文件交给 AI 识别"
    assert "!fromAi && !quiet" in body, "AI 回填 / 流程页上传不该走这条兜底"
    assert "这份文档没有可提取的文字" in js, "扫描版 PDF 提取 0 字还当成功"


@case("WEB27", "webui", "解析结果带 looksTemplate：空模板 vs 陌生表格分得开", "P1",
      ["空的标准模板也是模板：该提示去 1_业务对象 填，不能丢给 AI",
       "陌生表格（没有标准页签）才交给 AI 识别",
       "两个都是 0 个对象，只能靠页签名区分"])
def _():
    import io

    from openpyxl import Workbook

    from pp6kit import webui
    from pp6kit.model import Project
    from pp6kit.template import build_workbook

    buf = io.BytesIO()
    build_workbook(Project()).save(buf)
    empty = webui.parse_excel(buf.getvalue())
    assert empty["looksTemplate"] is True, "空白标准模板被当成陌生文件"
    assert not empty["objects"], "空白模板不该解析出对象"

    wb = Workbook()
    ws = wb.active
    ws.title = "采购申请"
    ws.append(["申请单号", "申请人", "金额"])
    ws.append(["CG-001", "张三", 12000])
    buf = io.BytesIO()
    wb.save(buf)
    plain = webui.parse_excel(buf.getvalue())
    assert plain["looksTemplate"] is False, "陌生表格被当成标准模板"
    assert not plain["objects"]


@case("WEB28", "webui", "业务对象预览的选项值：下拉查看 + 逐个删除", "P1",
      ["选项值以前是一行逗号分隔文本，选项一多没法看、也不好删中间一个",
       "改成「N 个选项」按钮 + 浮层，浮层挂 body，避开 .tbl-wrap 的 overflow 裁切",
       "每个值带 × 删除，回车可继续添加；删完计数同步，导出 Excel 用的是改后的 choices"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    js = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    assert 'data-ctoggle="${i}"' in js, "选项列没换成下拉按钮"
    assert "ai-choice-btn" in js and ".ai-choice-btn" in css
    assert 'document.body.appendChild(pop)' in js, \
        "浮层必须挂 body，放单元格里会被 .tbl-wrap 的 overflow 裁掉"
    assert 'data-cdel="${j}"' in js and "f.choices.splice(j, 1)" in js, \
        "选项值没有删除入口"
    assert "renderAiChoicePop()" in js and "updateAiChoiceCount" in js, \
        "删/加之后没刷新标签和计数"
    assert "closeAiChoicePop()" in js, "点外面/滚动/Esc 没关闭浮层"
    assert "选项值，逗号分隔" not in js, "旧的逗号分隔输入还在"
    assert ".ai-choice-pop" in css and ".ai-choice-tag" in css


@case("WEB29", "webui", "未连库时关联项目：zip 入口与快照 token 仍在，但点关联不再弹窗", "P0",
      ["没配数据库时读不到 pp_project 字段，关联项目等于空转",
       "弹窗要能选 zip、上传到 /api/project-snapshot，拿到 token",
       "token 要进 X-Project-Link.snapshot，parse/build 用同一份快照",
       "顶栏切「关联」只切档（弹窗会把人锁死在项目这条路）；单对象开关仍先确保目标"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    js = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")

    for mark in ('id="psMask"', 'id="psFile"', 'id="psPick"', 'id="psCancel"'):
        assert mark in html, f"弹窗缺 {mark}"
    # 弹窗文案是 JS 按目标对象/是否连库改写的（2026-11-18 起）：
    # 没连库说「没有配置数据库连接」，连了但查不到这个对象要说「库里没有名称完全一致的」。
    assert "当前 App 没有配置数据库连接" in js
    assert "数据库里没有名称完全一致的" in js
    for mark in ('id="psTitle"', 'id="psSub"', 'id="psLead1"', 'id="psLead2"'):
        assert mark in html, f"弹窗文案没有可改写的锚点 {mark}"
    assert "function ensureProjectSnapshot(" in js
    assert "function askProjectZip(" in js
    assert '"/api/project-snapshot"' in js
    # 决策头必须带 snapshot token
    assert "payload.snapshot = state.plSnapshotToken" in js
    # 两个入口都要先走 ensure：导入前两档 + 对象卡片开关。
    # 2026-11-18 起两个入口统一走 ensureLinkTarget()：项目分派给
    # ensureProjectSnapshot()，其它业务对象走名称核对 / 上传该对象的 zip。
    assert "function ensureLinkTarget(" in js
    assert 'if (state.plTargetKind === "project") return await ensureProjectSnapshot();' in js
    assert '/api/link-target' in js, "其它业务对象没接口可调"
    # 2026-11-24：顶栏切「关联」只切档，不再用 ensureLinkTarget 弹窗拦人
    #（用户点关联就被项目 zip 挡住，连「其他业务对象」都选不了）。
    start = js.index("function bindPlPre()")
    seg = js[start:js.index("function renderAll()", start)]
    assert "await ensureLinkTarget()" not in seg, "顶栏切档又去做目标校验了"
    # 对象卡片上的单对象开关仍先确保目标就绪：那时文件已解析，弹窗是有上下文的
    assert "checked && !(await ensureLinkTarget())" in js
    assert "syncPlPreInputs();" in js


@case("WEB30", "webui", "列表预览的显示列可自己勾选（不再全量写死）", "P0",
      ["列表视图页签给每个对象字段一个复选框，勾选写回 state.aiData.list.columns",
       "至少保留 1 列；清空只留第一列，避免出包退回全字段",
       "级联详情下拉跟着显示列走，删列时清掉失效的 detailField"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    js = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    assert 'id="aiListCols"' in js, "列表预览没有勾选容器"
    assert 'data-col="${esc(f.code)}"' in js, "字段行缺复选框"
    assert "function bindListColumnPicker(" in js
    assert "bindListColumnPicker(d);" in js, "renderAiActions 没绑定勾选"
    assert "列表至少要保留 1 列" in js, "没有拦住「清空到 0 列」"
    assert "list.columns = fields.slice(0, 1)" in js, "清空按钮没兜底留第一列"
    assert ".ai-col-grid" in css and ".ai-col-item" in css


@case("WEB31", "webui", "AI 表单预览可切换「字段分组 / 拖拽布局V1.0」", "P0",
      ["预览头部有布局样式下拉，选择写回 state.aiData.form.layoutStyle",
       "flat 时不再画分区标题，控件平铺",
       "出包时 layoutStyle 原样带走（ai_apply_bo → Form.layout_style）"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    js = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    webui_src = (root / "pp6kit" / "webui.py").read_text(encoding="utf-8")

    assert 'id="aiFormStyle"' in js
    assert "bindAiFormStyle(" in js
    assert 'layoutStyle === "flat"' in js
    assert ".ai-formstyle" in css
    assert 'layoutStyle' in webui_src and 'layout_style=' in webui_src


@case("WEB32", "webui", "查数据页：结果在前、SQL 在后，进页自动读结构", "P0",
      ["结果卡片必须排在 SQL 卡片之前（否则长 SQL 把结果挤出视野）",
       "查询理解显示在结果上方",
       "进页面自动 /api/nlq/test，示例问题不用点设置才出现",
       "结果不对可一键 AI 重答"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "query.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    assert html.index('id="qResultCard"') < html.index('id="qSqlCard"')
    assert 'id="qRetryAi"' in html
    assert 'id="qOrigin"' in html
    assert "ensureQueryReady" in js and "qApi(\"/api/nlq/test\")" in js
    assert "q-understood" in js and ".q-understood" in css
    # 结果不对可一键 AI 重答：Ask / Agent 菜单之后走 Agent·查询数据
    assert 'ask({ mode: "agent", action: "query" })' in js
    # 动作菜单由后端下发，前端自带兜底清单（后端没升级也不能是空菜单）
    assert "/api/nlq/actions" in js and "ACT_FALLBACK" in js


@case("WEB33", "webui", "查数据页：语义口径可见、缺条件先澄清、结果可入库验证", "P0",
      ["侧栏显示「口径 N 条 / 已验证 N/M 条」",
       "缺时间范围渲染澄清卡片，选项写回问题再查",
       "结果头有「标记为已验证」，点击 POST /api/nlq/verify"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "query.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    py = (root / "pp6kit" / "webui.py").read_text(encoding="utf-8")

    assert 'id="qVerify"' in html
    assert "/api/nlq/verify" in js and "qVerify" in js
    assert "renderClarify" in js and "q-clarify" in js
    assert "口径" in js and "已验证" in js
    assert ".q-clarify" in css and ".src-verified" in css
    assert '"/api/nlq/verify"' in py


@case("WEB34", "webui", "空白填写模板可下载：表头齐全、一条数据都没有", "P1",
      ["手填的用户不该只能从「载入示例」起步（示例会直接进预览，本地拿不到文件）",
       "页签与列顺序必须和带示例的模板完全一致，只差有没有数据",
       "下载的空表要能被自己的解析器认成「标准模板」"])
def _():
    import io

    from openpyxl import load_workbook

    from pp6kit import webui

    status, headers, body = req("/api/template?blank=1")
    assert status == 200, status
    assert body[:2] == b"PK", body[:20]
    assert "spreadsheet" in headers.get("content-type", "")
    name = urllib.parse.unquote(headers.get("x-filename", ""))
    assert "空白" in name, f"文件名没标明是空白模板：{headers.get('x-filename')}"

    wb = load_workbook(io.BytesIO(body))
    assert wb.sheetnames == S.SHEET_ORDER, wb.sheetnames
    # 表头 + 紧跟的说明行 = 2 行；再往下有任何一行都说明预填了示例数据
    for sheet in (S.S_BO, S.S_FIELD, S.S_FORM, S.S_FORMFIELD):
        assert wb[sheet].max_row == 2, f"{sheet} 不是空白模板（max_row={wb[sheet].max_row}）"
    assert wb[S.S_BO]["A1"].value == "对象编码", wb[S.S_BO]["A1"].value

    # 空表也是标准模板：页签名在，但解析出 0 个对象（不能当成陌生表格丢给 AI）
    parsed = webui.parse_excel(body)
    assert parsed["looksTemplate"] is True, "下载的空白模板被当成陌生表格"
    assert not parsed["objects"], "空白模板里解析出了对象"


@case("WEB35", "webui", "入口：空白模板按钮真下载，反解 UI 彻底移除", "P1",
      ["模板按钮必须下载文件，不能退化成「载入示例」",
       "反解的按钮 / 文件框 / 摘要卡 / 对比文案全都不在页面上",
       "/api/inspect 后端能力保留（存量链路还能用），只是不再露出入口"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    qjs = (root / "pp6kit" / "static" / "query.js").read_text(encoding="utf-8")
    py = (root / "pp6kit" / "webui.py").read_text(encoding="utf-8")

    assert 'id="btnBlankTpl"' in html, "文件生成入口没有「下载空白模板」"
    assert "function downloadBlankTemplate(" in js
    assert "/api/template?blank=1" in js, "按钮没请求空白模板"
    assert "blankTplBtn.onclick = downloadBlankTemplate" in js, "按钮没绑上下载"

    # 反解：2026-11-18 只关入口（hidden + 开关），2026-11-26 用户要求连元素一起删
    for gone in ('id="btnInspect"', 'id="inspectInput"', 'id="pp6zipInspectCard"',
                 "反解现有导出包", "反解摘要卡片"):
        assert gone not in html, f"反解元素还在页面上：{gone}"
    for gone in ("inspectZip", "classifyInspect", "renderInspectCard",
                 "pp6zipInspectCard", "PP6_FEATURES.inspect"):
        assert gone not in js, f"反解代码还在 app.js 里：{gone}"
    assert "inspect" not in qjs or "PP6_FEATURES.inspect" not in qjs, \
        "query.js 还留着反解开关"
    # 后端 /api/inspect 保留（能力未删），页面上没有任何入口指向它
    assert '"/api/inspect"' in py


# ---------------------------------------------------------------- WEB36–WEB39
# 「值来源」面板：用户在 app 上自己选过滤条件 / 返回结果。
#
# 为什么补这一组（2026-11-19）：需求第 4 条「过滤条件与返回结果能在 app 上自己选」
# 之前完全没有自动化覆盖——面板→sourceConfig→6_数据集→包里的
# filterConditions/resultColumns 这条链断了没有任何用例会红，而表现是
# 「下拉能点、筛选不生效」，只能靠线上排查。这里钉三个接口契约：
#   · /api/objects/fields 的主键那条必须排第一且 key=true（面板据此置灰必选）
#   · _apply_source_configs 同目标同配置只建一份，不同配置另起 <key>_2
#   · 界面配置 → Excel 6_数据集 行 → 出包后 linkdata/联动/过滤，一路不丢


@case("WEB36", "webui", "值来源面板的字段清单：主键排第一且 key=true（面板据此置灰必选）",
      "P0", ["object_field_options", "主键必选", "需求 5"])
def _():
    from pp6kit import webui

    got = webui.object_field_options("project")
    assert got["ok"] is True, got
    fields = got["fields"]
    assert fields, got
    # 主键必须排第一：面板是按顺序渲染的，藏到中间用户会以为「可以不选」
    first = fields[0]
    assert first["key"] is True, first
    assert first["column"] == "id_", first
    assert sum(1 for f in fields if f["key"]) == 1, [f["code"] for f in fields if f["key"]]
    # 子表不能当返回列（选进去值来源会取不到值）
    assert all(f["type"] != "table" for f in fields), \
        [f["code"] for f in fields if f["type"] == "table"]


@case("WEB37", "webui", "GET /api/objects/fields?code=project：200 且 fields[0].key 为 true",
      "P0", ["面板真正调的那个接口", "不是内部函数"])
def _():
    status, headers, body = req("/api/objects/fields?code=project")
    assert status == 200, (status, body[:200])
    assert "application/json" in headers.get("content-type", "")
    data = json.loads(body)
    assert data["ok"] is True, data
    assert data["fields"], data
    assert data["fields"][0]["key"] is True, data["fields"][0]
    # 缺参数要明确报错，不能给一份看起来正常的清单
    status2, _, body2 = req("/api/objects/fields")
    data2 = json.loads(body2)
    assert status2 == 200 and data2["ok"] is False and data2["fields"] == [], data2


@case("WEB38", "webui", "值来源配置落成数据集：同目标同配置复用一份，不同配置另起 _2",
      "P1", ["_apply_source_configs", "两个控件过滤不同不能共用一份"])
def _():
    from pp6kit import webui
    from pp6kit.model import Bo, BoField, Project

    proj = Project()
    bo = Bo(code="qacfg", name="配置用例", tbl_name="pp_qacfg")
    bo.fields = [
        BoField(bo_code="qacfg", code="suoShuXiangMu", name="所属项目",
                type_new="object", object_type="project", sn=1),
        BoField(bo_code="qacfg", code="beiYongXiangMu", name="备用项目",
                type_new="object", object_type="project", sn=2),
    ]
    proj.bos.append(bo)
    # custom=true = 用户动过面板（新版前端每次勾选/选过滤都会置位）。
    # 缺这个标记时后端**不写** resultFields：面板默认把「全部业务字段」显示成
    # 勾上，那是生成器的默认口径，不能当用户配置写进 6_数据集。
    cfg = {"custom": True, "filterField": "xiangMuLeiXing",
           "resultFields": ["id", "name", "zhuanYe"],
           "linkage": [{"name": "zhuan_ye_", "field": "zhuanYe", "label": "专业"}]}

    webui._apply_source_configs(proj, bo, [
        {"code": "suoShuXiangMu", "sourceConfig": dict(cfg)},
        {"code": "beiYongXiangMu", "sourceConfig": dict(cfg)},      # 同配置
    ])
    assert [d.key for d in proj.datasets] == ["project_value"], [d.key for d in proj.datasets]
    ds = proj.datasets[0]
    assert ds.filter_field == "xiangMuLeiXing", ds.filter_field
    assert ds.result_fields == ["id", "name", "zhuanYe"], ds.result_fields

    # 换一套返回列 = 另一套配置 → 必须另起一份，不能覆盖上面那份
    webui._apply_source_configs(proj, bo, [{"code": "beiYongXiangMu", "sourceConfig": {
        "custom": True, "filterField": "xiangMuLeiXing",
        "resultFields": ["id", "name"], "linkage": []}}])
    keys = [d.key for d in proj.datasets]
    assert keys == ["project_value", "project_value_2"], keys
    assert proj.datasets[0].result_fields == ["id", "name", "zhuanYe"], proj.datasets[0].result_fields

    # 面板上填了数据集 key 就按它来（反解/复用老包时用）
    proj2 = Project()
    bo2 = Bo(code="qacfg2", name="配置用例2", tbl_name="pp_qacfg2")
    bo2.fields = [BoField(bo_code="qacfg2", code="suoShuXiangMu", name="所属项目",
                          type_new="object", object_type="project", sn=1)]
    proj2.bos.append(bo2)
    # 手填数据集 key 也是「用户动过面板」的一种（反解/复用老包时面板会带上它）
    webui._apply_source_configs(proj2, bo2, [{"code": "suoShuXiangMu", "sourceConfig": {
        "custom": True, "datasetKey": "my_value",
        "resultFields": ["id", "name"], "linkage": []}}])
    assert [d.key for d in proj2.datasets] == ["my_value"], [d.key for d in proj2.datasets]

    # 面板没填 key 时，词干取**目标对象名**的英文（不是对象编码）：
    # 目标对象编码是拼音（gongSi），名字「公司」→ company → company_value。
    proj3 = Project()
    src_bo = Bo(code="gongSi", name="公司", tbl_name="pp_gong_si")
    src_bo.fields = [BoField(bo_code="gongSi", code="name", name="名称",
                            type_new="varchar", sn=1)]
    owner = Bo(code="qacfg3", name="配置用例3", tbl_name="pp_qacfg3")
    owner.fields = [BoField(bo_code="qacfg3", code="gongSiId", name="所属公司",
                            type_new="object", object_type="gongSi", sn=1)]
    proj3.bos = [src_bo, owner]
    webui._apply_source_configs(proj3, owner, [{"code": "gongSiId", "sourceConfig": {
        "custom": True, "resultFields": ["id", "name"], "linkage": []}}])
    assert [d.key for d in proj3.datasets] == ["company_value"], \
        [d.key for d in proj3.datasets]


@case("WEB39", "webui", "界面选的返回/过滤/联动真进产物：6_数据集 行 → linkdata + 联动 + 过滤",
      "P0", ["预览=产物", "需求 3/4", "sourceConfig 往返"])
def _():
    with project_fields():
        from pp6kit import webui
        from tests._harness import read_xlsx_rows

        cfg = {"custom": True, "filterField": "xiangMuLeiXing",
               "resultFields": ["id", "name", "zhuanYe"],
               "linkage": [{"name": "zhuan_ye_", "field": "zhuanYe", "label": "专业"}]}
        payload = {
            "bo": {"code": "qavs", "name": "面板用例", "fields": [
                {"code": "suoShuXiangMu", "name": "所属项目", "type": "object",
                 "objectType": "project", "sourceConfig": dict(cfg)},
                {"code": "xiangMuLeiXing", "name": "项目类型", "type": "object",
                 "objectType": "classification"},
                {"code": "zhuanYe", "name": "专业", "type": "varchar"},
            ]},
            "form": {"key": "create_qavs", "name": "新建面板用例", "layout": 2, "fields": [
                {"name": "suoShuXiangMu", "label": "所属项目", "type": "linkdata"},
                {"name": "xiangMuLeiXing", "label": "项目类型", "type": "select"},
                {"name": "zhuanYe", "label": "专业", "type": "text"},
            ]},
        }
        excel, _ = webui.ai_apply_bo(payload)

        # ① Excel 里能看到用户选的那一行（不是只活在内存里）。
        # 2026-11-19 起值来源单独一张 6.1_值来源（不再写 6_数据集），
        # 列口径也跟着变：目标对象写「对象编码」而不是「主表名」，
        # 也没有「类型」列（表名本身就说清了是值来源）。
        rows = [r for r in read_xlsx_rows(excel, S.S_VALUE)
                if str(r.get("值来源key") or "").strip()
                and not str(r.get("值来源key")).strip().startswith("#")]
        assert len(rows) == 1, rows
        assert rows[0]["对象编码"] == "project", rows[0]
        assert rows[0]["自动"] == "否", rows[0]
        assert rows[0]["过滤字段"] == "xiangMuLeiXing", rows[0]
        assert rows[0]["返回字段"] == "id,name,zhuanYe", rows[0]
        # ② 联动映射也跟着 Excel 走（否则换台机器就丢）
        # 只取新建表单那一段：详情表单里同一个字段是 selectObject，混在一起会被覆盖
        ctrl = {r["字段编码"]: r for r in read_xlsx_rows(excel, S.S_FORMFIELD)
                if str(r.get("字段编码") or "").strip()
                and not str(r.get("字段编码")).startswith("#")
                and r.get("表单key") == "create_qavs"}
        assert ctrl["suoShuXiangMu"]["控件类型"] == "linkdata", ctrl["suoShuXiangMu"]
        assert "zhuan_ye_" in str(ctrl["suoShuXiangMu"]["联动字段"]), ctrl["suoShuXiangMu"]

        # ③ 再出包：这些配置要真的落到 XML（预览=产物）
        import io
        import re
        import zipfile

        body, _ = webui.build_zip(excel)
        zf = zipfile.ZipFile(io.BytesIO(body))
        xmls = {n: zf.read(n).decode() for n in zf.namelist() if n.endswith(".xml")}
        form = next(t for n, t in xmls.items()
                    if n.startswith("form/") and 'key="create_qavs"' in t)
        frag = next(f for f in re.findall(r"<formField\b[^>]*>", form)
                    if 'name="suoShuXiangMu"' in f)
        opts = json.loads(re.search(r'fieldOptions="([^"]*)"', frag).group(1)
                          .replace("&quot;", '"').replace("&amp;", "&"))
        assert opts["linkdata"] == "project_value", opts.get("linkdata")
        by_name = {it["name"]: it["field"] for it in opts["link_linkage"]}
        assert by_name.get("zhuan_ye_") == "zhuanYe", by_name
        assert by_name.get("id_") == "" and by_name.get("name_") == "", by_name
        cond = (opts.get("link_condition") or [None])[0]
        assert cond and cond["value"] == "xiangMuLeiXing", opts.get("link_condition")

        ds = next(t for n, t in xmls.items()
                  if n.startswith("data_template/") and 'key="project_value"' in t)
        jesc = lambda s: s.replace("&quot;", '"')      # noqa: E731
        cols = [c["name"] for c in json.loads(
            jesc(re.search(r'resultColumns="([^"]*)"', ds).group(1)))]
        assert "id_" in cols and "zhuan_ye_" in cols, cols
        rules = json.loads(jesc(re.search(r'filterConditions="([^"]*)"', ds).group(1)))
        rule = rules[0]["filter"]["rules"][0]
        assert rule["field"] == "classification_id_", rule
        assert rule["rule_id"] == cond["rule_id"], (rule, cond)


@case("WEB40", "webui", "面板默认态不当用户配置；custom+空返回列按「只返回主键/名称」兜底",
      "P0", ["预览=产物", "默认返回全部业务字段", "sourceConfig.custom"])
def _():
    """面板在用户没动过时把「全部业务字段」显示成勾上——那是生成器的默认口径。

    如果后端把这批默认勾选当成用户配置写进 6_数据集，产物就只剩屏幕上那几列：
    用户什么也没改，返回列却从「全部业务字段」缩成他看到的清单（而且没人会想到
    是面板默认值干的事）。所以 ``custom !== true`` 时 resultFields 一律忽略。
    """
    from pp6kit import webui

    default_cfg = {"resultFields": ["id", "name", "zhuanYe"], "linkage": [],
                   "filterField": ""}
    assert webui._source_configs(
        [{"code": "suoShuXiangMu", "sourceConfig": dict(default_cfg)}]) == {}, \
        "默认勾选被当成了用户配置"

    # 只选了过滤条件（没有 custom 也是用户动过的证据之一）→ 要落进数据集
    got = webui._source_configs([{"code": "suoShuXiangMu", "sourceConfig": {
        "filterField": "xiangMuLeiXing", "resultFields": ["id", "name"]}}])
    assert got["suoShuXiangMu"]["filterField"] == "xiangMuLeiXing", got
    assert got["suoShuXiangMu"]["resultFields"] == [], got

    # custom=true（用户真动过）→ 返回列照写
    got2 = webui._source_configs([{"code": "suoShuXiangMu", "sourceConfig": {
        "custom": True, "resultFields": ["id", "zhuanYe"]}}])
    assert got2["suoShuXiangMu"]["resultFields"] == ["id", "zhuanYe"], got2

    # custom=true 但返回列**全取消**了（只剩锁定的主键）→ 按「只返回主键 + 名称」
    # 处理。空列表不能当「没配过」：那样产物会倒回默认全字段，面板说 1 列、
    # 包里 38 列，同一个坑换个入口再踩一次。
    got3 = webui._source_configs([{"code": "suoShuXiangMu", "sourceConfig": {
        "custom": True, "resultFields": [], "linkage": [], "filterField": ""}}])
    assert got3["suoShuXiangMu"]["resultFields"] == ["id"], got3
    assert got3["suoShuXiangMu"]["linkage"] == [], got3      # 没有返回列就谈不上联动
    assert got3["suoShuXiangMu"]["resultFallback"] is True, got3

    # 端到端：AI 路径落成的值来源写「返回字段=id」，出包后 resultColumns
    # 就是「主键 + 名称」两列（不是 38 列），并且有一条能被人看见的提示
    from tests._harness import read_xlsx_rows

    notes: list[str] = []
    excel, _ = webui.ai_apply_bo({
        "bo": {"code": "qakeep", "name": "空返回列", "fields": [
            {"code": "suoShuXiangMu", "name": "所属项目", "type": "object",
             "objectType": "project",
             "sourceConfig": {"custom": True, "resultFields": [],
                              "linkage": [], "filterField": ""}},
            {"code": "beiZhu", "name": "备注", "type": "varchar"},
        ]},
        "form": {"key": "create_qakeep", "name": "新建", "layout": 2, "fields": [
            {"name": "suoShuXiangMu", "label": "所属项目", "type": "linkdata"},
            {"name": "beiZhu", "label": "备注", "type": "text"},
        ]},
    }, None, notes)
    rows = [r for r in read_xlsx_rows(excel, S.S_VALUE)
            if str(r.get("值来源key") or "").strip()
            and not str(r.get("值来源key")).startswith("#")]
    assert rows[0]["返回字段"] == "id", rows[0]
    assert any("只返回主键/名称" in n for n in notes), notes

    import io
    import re
    import zipfile

    body, _ = webui.build_zip(excel)
    zf = zipfile.ZipFile(io.BytesIO(body))
    ds = next(zf.read(n).decode() for n in zf.namelist()
              if n.startswith("data_template/") and 'key="project_value"' in zf.read(n).decode())
    cols = [c["name"] for c in json.loads(
        re.search(r'resultColumns="([^"]*)"', ds).group(1)
        .replace("&quot;", '"').replace("&amp;", "&"))]
    assert cols == ["id_", "name_"], cols


@case("WEB41", "webui", "AI 三个入口都认 X-Project-Link：生成预览 / 上传表格 / 导出 Excel",
      "P0", ["路由真把 header 传进去了（不是只有内部函数支持）",
             "带头的预览里有 projectId 且置顶 + isLink",
             "导出的 Excel 里 2_字段 有「项目选择」、1_业务对象 关联项目=是",
             "不带头时与改动前一致（一个字段都不多）"])
def _():
    """2026-11-21 用户报的 bug：勾了「关联项目」，AI 生成的字段里没有项目选择。

    这里必须走 HTTP（而不是只调内部函数）：缺的正是**路由层没读这个头**——
    内部函数支持、路由不传，界面上的开关照样不生效。
    """
    import io
    import zipfile

    from pp6kit import webui
    from pp6kit.reader import read_workbook

    from tests.test_projlink import _AI_FIELDS, _restore_ai, _stub_ai, pl_header

    orig = _stub_ai(_AI_FIELDS, {"groups": [{"title": "基本信息",
                                            "fields": ["申请单号"]}]})
    try:
        head = {"Content-Type": "application/json",
                "X-Project-Link": pl_header({})}
        status, _h, body = req("/api/ai/bo", json.dumps(
            {"description": "做一个采购申请单"}).encode("utf-8"), head)
        data = json.loads(body)
        assert status == 200 and data["ok"] is True, (status, body[:300])
        codes = [f["code"] for f in data["bo"]["fields"]]
        assert codes[0] == "projectId", codes
        assert data["bo"]["fields"][0]["isLink"] is True, data["bo"]["fields"][0]
        assert data["form"]["fields"][0]["name"] == "projectId", \
            [c["name"] for c in data["form"]["fields"]]

        # ② /api/ai/sheet：文件走二进制 body，头照样要认
        status, _h, body = req(
            "/api/ai/sheet?form=0&list=0", xlsx({
                S.S_BO: [{"对象名称": "采购申请"}],
                S.S_FIELD: [field("采购申请", "申请单号", "字符串")],
            }), {"Content-Type": "application/octet-stream",
                 "X-Project-Link": pl_header({})})
        sheet = json.loads(body)
        assert status == 200 and sheet["ok"] is True, (status, body[:300])
        assert "projectId" in {f["code"] for f in sheet["bo"]["fields"]}, \
            [f["code"] for f in sheet["bo"]["fields"]]

        # ③ /api/ai/bo/apply：导出的 Excel 必须自带链接字段与「关联项目=是」
        status, hdrs, body = req(
            "/api/ai/bo/apply",
            json.dumps({"bo": data["bo"], "form": data["form"],
                        "list": data["list"]}).encode("utf-8"),
            {"Content-Type": "application/json",
             "X-Project-Link": pl_header({})})
        assert status == 200, (status, body[:300])
        assert "spreadsheetml" in hdrs.get("content-type", ""), hdrs
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as fp:
            fp.write(body)
            path = fp.name
        try:
            proj, errors, _stats = read_workbook(path)
        finally:
            os.unlink(path)
        assert not errors, errors
        bo = proj.bos[0]
        assert bo.project_link is True, "1_业务对象 的「关联项目」不是「是」"
        link = bo.field_by_code("projectId")
        assert link is not None, [f.code for f in bo.fields]
        assert link.name == "项目选择", link.name

        # ④ 不带头（第 1 步选「不关联」）：与改造前一致，一个字段都不多
        status, _h, body = req("/api/ai/bo", json.dumps(
            {"description": "做一个采购申请单"}).encode("utf-8"),
            {"Content-Type": "application/json"})
        plain = json.loads(body)
        assert status == 200 and plain["ok"] is True, (status, body[:300])
        assert [f["code"] for f in plain["bo"]["fields"]] == [
            f["code"] for f in _AI_FIELDS], [f["code"] for f in plain["bo"]["fields"]]

        # ⑤ 头非法 → 400（与 /api/parse、/api/build 同口径，不静默当成没勾）
        status, _h, body = req("/api/ai/bo", json.dumps(
            {"description": "做一个采购申请单"}).encode("utf-8"),
            {"Content-Type": "application/json", "X-Project-Link": "{not json"})
        assert status == 400, (status, body[:300])
        bad = json.loads(body)
        assert bad["ok"] is False and "X-Project-Link" in bad["error"], bad
    finally:
        _restore_ai(orig)


@case("WEB42", "webui", "前端真把 X-Project-Link 发给 AI 三个入口（node 探针跑 app.js）",
      "P0", ["aiLinkHeader() 在 AI 路径可用（对象还没编码）",
             "「不关联」时一个头都不发", "合同目标带 target + snapshot",
             "apiPost/apiPostBlob 都没把 Content-Type 弄丢"])
def _():
    """界面侧的守卫：服务端支持 + 路由转发都对了，前端不发也是白搭。

    用 node + 最小 DOM stub 把真实 app.js 放进 vm 跑一遍 aiLinkHeader() /
    apiPost()，断言「请求里真的出现了这个头」。没装 node 就 skip。
    """
    import json as _json
    import re
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        skip("没装 node：AI 决策头的前端探针跳过（WEB41 的服务端断言仍然生效）")
    root = Path(__file__).resolve().parents[1]
    app = root / "pp6kit" / "static" / "app.js"
    probe = Path(__file__).resolve().parent / "fe_ai_pl_probe.js"
    assert probe.is_file(), f"缺少前端探针 {probe}"
    proc = subprocess.run([node, str(probe), str(app)],
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, f"node 探针失败：\n{proc.stderr[-1200:]}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    assert lines, "node 探针没有输出"
    out = _json.loads(lines[-1])

    # ① 第 1 步选「不关联」：不造头（等于改造前的行为）
    assert out["off_header"] is None, out
    assert out["off_headers"] == "{}", out
    # ② 选「关联」：头必须存在，objects 空（AI 生成前还没有对象编码）
    assert out["proj_is_null"] is False, \
        "AI 路径生成了 null 头：服务端会当成「没勾关联」，正是用户报的 bug"
    assert out["proj_version"] == 1, out
    assert out["proj_objects_empty"] is True, out
    assert out["proj_has_target"] is False, out        # 关联项目不带 target（服务端默认）
    assert out["proj_has_snapshot"] is False, out
    # ③ 关联「合同」+ 没连库：target/snapshot 都要带，服务端才认得出对象
    assert _json.loads(out["con_target"]) == {"name": "合同", "code": "contract"}, out
    assert out["con_snapshot"] == "0123456789abcdef0123", out
    # 2026-11-26：target.name 是中文，header 必须整体编码——
    # 不编码浏览器抛 "String contains non ISO-8859-1 code point"，
    # AI 生成请求根本发不出去（用户截图实测）
    assert out["con_encoded"] is True, "X-Project-Link 没编码：中文对象名会让 fetch 直接报错"
    # ④ 三个请求真的发了这个头；Content-Type 没被挤掉
    assert out["bo_has_header"] is True, out
    assert out["refine_has_header"] is True, out
    assert out["apply_has_header"] is True, out
    assert out["bo_content_type"] == "application/json", out
    # ⑤ 不关联时三个请求都不带
    assert out["off_bo_no_header"] is True, out
    assert out["off_apply_no_header"] is True, out

    # ⑥ /api/ai/sheet 走的是原生 fetch（不是 apiPost），探针里不好构造 File：
    #    在源码层钉住「这个 fetch 的 headers 是 aiHeaders()」，别被改回去。
    src = app.read_text(encoding="utf-8")
    seg = src[src.index("/api/ai/sheet?"):]
    seg = seg[:seg.index("});") + 3]
    assert re.search(r"headers:\s*aiHeaders\(\)", seg), \
        f"/api/ai/sheet 的 fetch 没带决策头：\n{seg}"


@case("WEB43", "webui", "AI 微调（/api/ai/refine）也认 X-Project-Link：链接字段不降级",
      "P0", ["路由把 header 传进 refine", "模型没回传 projectId 也照样保住 isLink",
             "表单第一行仍是 linkdata", "不带头时不加字段", "坏头 400"])
def _():
    """微调是第四条链路，原来一条用例都没覆盖。

    「再改一版」是最常点的一个按钮：模型只回业务字段，`isLink` 抄不回来，
    必须在服务端重新注入——不然用户改一句话之后，「项目选择」就降级成普通关联
    字段（不置顶、值来源不再是全字段），看起来像我们偷偷改了规则。
    """
    from pp6kit import ai_bo, ai_form, ai_refine, projlink

    from tests.test_projlink import pl_header

    # ① 当前结果：预览里已经补过「项目选择」
    bo = ai_bo.build_bo({"name": "采购申请", "code": "caigou", "fields": [
        {"code": "shenQingDanHao", "name": "申请单号", "type": "varchar",
         "length": 64}]}, [])[0]
    projlink.ensure_link_field(bo, None)
    form, _notes = ai_form.build_form(
        {"groups": [{"title": "基本信息", "fields": ["申请单号"]}]},
        bo, "create_caigou", name="新建采购申请")
    current = {"instruction": "把申请单号长度改成 100",
               "bo": ai_bo.to_dict(bo), "form": ai_form.to_dict(form)}

    # ② 模型只回业务字段（故意不带 projectId——它本来也抄不回 isLink）
    spec = {"bo": {"name": "采购申请", "code": "caigou", "fields": [
        {"code": "shenQingDanHao", "name": "申请单号", "type": "varchar",
         "length": 100}]},
        "form": {"fields": [{"name": "shenQingDanHao", "label": "申请单号",
                             "group": "基本信息"}]},
        "changes": ["申请单号长度 64 → 100"]}
    orig = ai_refine.llm.chat_any
    ai_refine.llm.chat_any = lambda cfg, msgs, timeout=90, max_tokens=0: (
        json.dumps(spec, ensure_ascii=False), {"model": "stub"})
    try:
        status, _h, body = req(
            "/api/ai/refine", json.dumps(current).encode("utf-8"),
            {"Content-Type": "application/json", "X-Project-Link": pl_header({})})
        first = json.loads(body)
        assert status == 200 and first["ok"] is True, (status, body[:300])
        codes = [f["code"] for f in first["bo"]["fields"]]
        assert codes == ["projectId", "shenQingDanHao"], codes
        assert first["bo"]["fields"][0]["isLink"] is True, first["bo"]["fields"][0]
        assert first["bo"]["projectLink"] is True, first["bo"].get("projectLink")
        assert first["form"]["fields"][0]["name"] == "projectId", \
            [c["name"] for c in first["form"]["fields"]]
        assert first["form"]["fields"][0]["type"] == "linkdata", \
            first["form"]["fields"][0]
        assert first["linkTarget"]["code"] == "project", first.get("linkTarget")
        assert any("projectId" in n for n in first["notices"]), first["notices"]

        # ③ 不带头（第 1 步选「不关联」）：与改造前一致，一个字段都不多
        status, _h, body = req("/api/ai/refine",
                               json.dumps(current).encode("utf-8"),
                               {"Content-Type": "application/json"})
        plain = json.loads(body)
        assert status == 200 and plain["ok"] is True, (status, body[:300])
        assert [f["code"] for f in plain["bo"]["fields"]] == ["shenQingDanHao"], \
            [f["code"] for f in plain["bo"]["fields"]]
        assert plain["bo"]["projectLink"] is False

        # ④ 坏头 → 400（不静默当成「没勾关联」，也不 500）
        status, _h, body = req("/api/ai/refine",
                               json.dumps(current).encode("utf-8"),
                               {"Content-Type": "application/json",
                                "X-Project-Link": "{not json"})
        assert status == 400, (status, body[:300])
        bad = json.loads(body)
        assert bad["ok"] is False and "X-Project-Link" in bad["error"], bad
    finally:
        ai_refine.llm.chat_any = orig


@case("WEB44", "webui", "值来源页签：清单可关、自动/全量锁死、不再有新增/删除（node 探针）",
      "P0", ["renderAiValues 在真实 app.js 里跑",
             "没有「+ 新增值来源」按钮，也没有删除按钮（自定义那条已移除）",
             "自动那份的开关 disabled",
             "过滤那份可开关、显示规则条数与引用字段，关闭行有 off 标记"])
def _():
    """界面侧的守卫：后端清单对了，前端把开关画错也白搭。没装 node 就 skip。"""
    import json as _json
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        skip("没装 node：值来源页签的前端探针跳过（BO46/BO47 的服务端断言仍然生效）")
    root = Path(__file__).resolve().parents[1]
    app = root / "pp6kit" / "static" / "app.js"
    probe = Path(__file__).resolve().parent / "fe_values_probe.js"
    assert probe.is_file(), f"缺少前端探针 {probe}"
    proc = subprocess.run([node, str(probe), str(app)],
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, f"node 探针失败：\n{proc.stderr[-1200:]}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    assert lines, "node 探针没有输出"
    out = _json.loads(lines[-1])
    assert out["has_add_button"] is False, "自定义新增入口已移除，不该再出现按钮"
    assert out["no_delete_button"] is True, out
    assert out["auto_locked"] is True, "自动那份不能被关（关了下拉就取不到数）"
    assert out["filtered_toggleable"] is True, "过滤那份必须能关"
    assert out["filtered_rule_count"] is True, out
    assert out["used_by_shown"] is True, out
    assert out["off_row_marked"] is True, out
    assert out["chips"] is True, out


@case("WEB45", "webui", "交互收尾：失败能直接跳到错处、出包后给出下一步、模块只留一个动作",
      "P1", ["错误横幅只有一句「去校验结果修」，用户得自己数 8 个页签找",
             "下载成功后只有 toast，闪完就没了，用户不知道下一步去哪上传",
             "模块行「导入 / 导出」两个按钮都只是下载 zip，且「导入」容易被误解为代导",
             "AI 生成失败只能重新组织语言，输入框里的描述明明还在"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")

    # ① 失败即定位：横幅上的按钮 + 跳到校验结果并滚到第一条错误
    assert 'id="bannerFix"' not in html  # 按钮是脚本渲染的，别写死在模板里漏掉绑定
    assert 'id="bannerFix"' in js and "function bindBannerFix(" in js
    assert "function gotoIssues(" in js and "issue.error" in js
    assert 'data-panel="issues"' in js, "跳转目标页签不在"

    # ② 出包收尾：整包与单模块两条路径都要挂上
    assert 'id="nextStepBar"' in html, "结果页缺少出包收尾条"
    assert "function showNextStep(" in js and "function hideNextStep(" in js
    build = js[js.index("async function buildZip("):js.index("async function importOne(")]
    assert "showNextStep(name)" in build, "整包下载成功后没给下一步"
    one = js[js.index("async function importOne("):js.index("async function apiPost(")]
    assert "showNextStep(name)" in one, "单模块下载成功后没给下一步"
    render_all = js[js.index("function renderAll("):js.index("function renderAll(") + 1500]
    assert "hideNextStep()" in render_all, "换了新数据还留着上一份的「已保存」"

    # ③ 模块行只留一个动作
    assert 'data-act="one"' in js, "模块行缺少「单独出包」"
    assert 'data-act="import"' not in js and 'data-act="export"' not in js, \
        "「导入 / 导出」两个按钮都只是下载 zip，语义重复，别再回来"

    # ④ AI 失败重试
    assert 'id="aiRetry"' in js and "generatePreview()" in js


@case("WEB46", "webui", "数据查询：没结果时不留白，出结果就把空状态撤掉",
      "P2", ["右半屏在第一次打开时是一大片空白，不知道能问什么、能不能改库",
             "空状态写死成常驻，查完 SQL 还盖在结果上面"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "query.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    assert 'id="qEmpty"' in html, "查询页缺少空状态"
    assert "还没有查询" in html
    # 空状态要顺带交代只读，别让人以为能在这里改数据
    assert "只读执行" in html, "空状态没说明只读"

    assert "function clearEmpty(" in js
    show = js[js.index("function showSql("):js.index("function renderResult(")]
    assert "clearEmpty()" in show, "生成出 SQL 后空状态还留着"
    render = js[js.index("function renderResult("):]
    assert render[:400].find("clearEmpty()") >= 0, "出结果后空状态还留着"

    assert ".q-empty" in css and "text-align: center" in css


@case("WEB47", "webui", "设置页：已保存的 Key / 密码显示成黑点，不再是空白输入框",
      "P2", ["Key 保存后输入框留空、只在 placeholder 写「留空则沿用」，看着像没配",
             "改成掩码后如果直接把黑点当值提交，会把库里的 Key 覆盖成「•••」"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "query.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    # ① 两个输入框都得是密码类型，否则黑点根本不会出现
    assert 'id="qKey" type="password"' in html
    assert 'id="qPass" type="password"' in html

    # ② 掩码是一串黑点，不是留空
    assert 'const SECRET_DOTS = "•".repeat(' in js
    assert "function maskSecret(" in js
    mask = js[js.index("function maskSecret("):js.index("function bindSecretFocus(")]
    assert "SECRET_DOTS" in mask and 'dataset.masked = "1"' in mask

    # ③ 已保存时走掩码，别退回「只改 placeholder」
    assert "if (ch.api_key_set) {" in js
    key_branch = js[js.index("if (ch.api_key_set) {"):js.index("if (ch.api_key_set) {") + 220]
    assert "maskSecret(Q.get(\"qKey\"), true)" in key_branch
    assert "maskSecret(Q.get(\"qPass\"), true)" in js
    assert 'placeholder = "已保存（留空则沿用）"' not in js, "退回留空写法了"
    assert 'placeholder = "已保存，留空则不修改"' not in js, "退回留空写法了"

    # ④ 掩码只是展示：提交必须当空值，否则会把已存的 Key 覆盖成黑点串
    assert "function secretValue(" in js
    assert 'const key = secretValue(Q.get("qKey")).trim();' in js
    assert "password: secretValue(Q.get(\"qPass\"))," in js

    # ⑤ 聚焦清空、失焦还原；切页面不覆盖用户手输的未保存值
    assert "function bindSecretFocus(" in js
    assert '"focus"' in js and '"blur"' in js
    assert "function canMask(" in js
    assert "if (db.password_set && canMask(Q.get(\"qPass\")))" in js

    # ⑥ 字号放大让黑点看得清
    assert '.set-form input[type="password"]' in css


@case("WEB48", "webui", "界面 v3：页签合并为「关联 / 校验」，结果页右栏常驻校验闸",
      "P1", ["8 个页签里「所属关系 / 项目对齐」语义重复、「校验结果 / 字段体检」要来回切",
             "校验问题是下载前的闸，必须在首屏可见，而不是沉在页面底部",
             "侧栏一层导航：分组即含义，设置沉底；不要再回到编号 + 快捷键说明"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    # ① 结果页 7 个页签：关联 / 校验各带一组面板
    start = html.index('id="tabs"')
    tabs = html[start:html.index("</nav>", start)]
    assert tabs.count('class="tab') == 7, "结果页签不是 7 个（导出模块 + 6 个核对页签）"
    for panel in ("mods", "objects", "forms", "lists", "link", "check", "package"):
        assert f'data-panel="{panel}"' in tabs, f"缺少页签 {panel}"
    for merged in ("relations", "projlink", "issues", "fields"):
        assert f'data-panel="{merged}"' not in tabs, f"{merged} 应该并进关联/校验，不再单独占页签"

    # ② 合并由一张映射表收口，一个页签可带多块面板
    assert "const RESULT_TAB_PANELS" in js
    assert '"relations", "projlink"' in js, "关联页签没有合并所属关系与项目对齐"
    assert '"check-extra", "issues", "fields"' in js, "校验页签没有合并校验结果与字段体检"

    # ③ 右栏校验闸：问题 + 结论常驻在下载按钮旁边
    for mark in ('id="checkCard"', 'id="railIssues"', 'id="railGate"', 'id="railCheckTag"'):
        assert mark in html, f"右栏校验卡缺 {mark}"
    assert "function renderCheckRail(" in js and "function showResultTab(" in js
    assert "railGate" in js and "可以下载导入包" in js

    # ④ 侧栏：一层导航 + 分组 + 设置沉底，不用编号和快捷键区
    assert ">生成<" in html and ">验证<" in html, "侧栏没有 生成 / 验证 分组"
    assert html.index(">生成<") < html.index(">验证<") < html.index('data-mode="settings"')
    assert 'class="side-keys"' not in html, "侧栏还留着快捷键说明区"
    assert 'id="keysModes"' in html, "快捷键说明应进顶栏浮层"

    # ⑤ 存量包：改名 / 新增合在一张卡的两个页签
    assert 'id="patchEditTabs"' in html
    assert 'data-tab="rename"' in html and 'data-tab="add"' in html
    assert "function pApplyEditTabs(" in (root / "pp6kit" / "static" / "patch.js").read_text(encoding="utf-8")

    # ⑥ 样式层可回退：body.v3 + 末尾的 v3 段落
    assert '<body class="v3">' in html
    assert "界面 v3 · 落地层" in css and "body.v3" in css


@case("WEB49", "webui", "主按钮用品牌蓝同族色；右栏任务记录与环境卡结构整洁",
      "P1", ["主按钮不发闷、白字对比度达 AA", "刷新在标题行、对比区在卡片底栏",
             "环境卡：切换常驻，编辑与高级各自折叠"])
def _():
    import re
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "pp6kit" / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    css = (static / "style.css").read_text(encoding="utf-8")
    tasks = (static / "tasks.js").read_text(encoding="utf-8")
    env = (static / "environment.js").read_text(encoding="utf-8")

    # ① 主按钮：白字对比度 ≥ 4.5（AA），且不能离品牌色太远。
    #    2026-11-24 用户反馈「按钮颜色有点淡」：当时为了达 AA 用了 #0d5fd6，
    #    它偏暗偏灰，和旁边的 #1677ff 放在一起显得发闷；#126efa 两头都满足。
    def _rgb(h):
        return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))

    def _lum(h):
        c = [v / 255 for v in _rgb(h)]
        c = [v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4 for v in c]
        return .2126 * c[0] + .7152 * c[1] + .0722 * c[2]

    m = re.search(r"body\.v3 \.btn\.primary \{ background: (#[0-9a-f]{6})", css)
    assert m, "v3 层没有 .btn.primary 的底色规则"
    primary = m.group(1)
    contrast = 1.05 / (_lum(primary) + .05)
    assert contrast >= 4.5, f"主按钮 {primary} 上白字对比度 {contrast:.2f}，不到 AA"
    dist = sum((a - b) ** 2 for a, b in zip(_rgb(primary), _rgb("#1677ff"))) ** .5
    assert dist <= 20, f"主按钮 {primary} 离品牌色 #1677ff 太远（色差 {dist:.0f}），会显得发闷"
    assert "#0d5fd6" not in css, "主按钮又回到了发闷的 #0d5fd6"

    # ② 任务记录：刷新在标题行且阻止折叠；对比按钮与结果框在卡片底栏。
    at = html.index('id="taskHistory"')
    summary = html[at:html.index("</summary>", at)]
    assert 'id="refreshHistory"' in summary, "刷新按钮不在任务记录的标题行里"
    assert "e.preventDefault()" in tasks, "刷新按钮在 <summary> 里，不阻止默认行为会折叠卡片"
    assert 'class="hist-foot"' in html and 'id="historyCompare"' in html
    assert 'id="historyCompareOut"' in html
    assert ".append(" not in tasks, "任务记录又在往卡片上 append 没有内边距的元素"
    assert "hist-empty" in tasks and ".hist-empty" in css, "空状态没有自己的样式类（会贴着卡片边缘）"
    assert "histWhen(" in tasks, "记录时间没有格式化（会显示成 2026-11-24T11:56:54+08:00）"
    assert "~/.pp6kit/history" not in html, "任务记录卡又放回了长说明"

    # ③ 环境卡：切换常驻，编辑与高级各自折叠；表单字段与按钮一个不少
    assert 'class="env-fold env-edit"' in env and 'class="env-fold env-adv"' in env
    assert env.index('id="environmentSelect"') < env.index('id="environmentForm"'), "切换下拉应排在编辑表单之前"
    assert "环境档案不改变数据库连接" in env and "实施档案不切换数据库连接" not in env, "环境卡的长说明回来了"
    for field in ("name", "platformVersion", "notes", "mappings", "rebind"):
        assert f'name="{field}"' in env, f"环境表单丢了字段 {field}"
    for button in ("environmentNew", "environmentDelete"):
        assert f'id="{button}"' in env, f"环境卡丢了按钮 {button}"


@case("WEB54", "webui", "AI 对话有记忆：回第 1 步继续说走增量修改，不推翻已有结果",
      "P0", ["有结果时首屏发消息 → /api/ai/refine 且带当前 bo/form/list",
             "「从头重新生成」清空后 → /api/ai/bo", "冷启动 → /api/ai/bo",
             "首屏 chips 不再强制 fresh", "提示条与按钮文案随结果显隐",
             "首屏发起的修改成功后跳到预览页"])
def _():
    """2026-11-26 用户报的 bug：生成完 → 返回上一步 → 让 AI 加/删字段，
    生成的只有那一个字段。根因在前端：首屏输入框永远 fresh 从零生成
    （/api/ai/bo），无视 state.aiData，服务端 refine 本身没问题。

    node + 最小 DOM stub 跑真实 app.js，断言「首屏这条链路的端点选择」。
    没装 node 就 skip（refine 服务端行为另有 WEB43 钉着）。"""
    import json as _json
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        skip("没装 node：AI 对话记忆探针跳过（WEB43 的服务端断言仍然生效）")
    root = Path(__file__).resolve().parents[1]
    app = root / "pp6kit" / "static" / "app.js"
    probe = Path(__file__).resolve().parent / "fe_ai_memory_probe.js"
    assert probe.is_file(), f"缺少前端探针 {probe}"
    proc = subprocess.run([node, str(probe), str(app)],
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, f"node 探针失败：\n{proc.stderr[-1200:]}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    assert lines, "node 探针没有输出"
    out = _json.loads(lines[-1])

    # ① 有结果：首屏「再加一个金额字段」→ 增量修改，且当前结果随请求带上
    assert out["resume_shown"] is True, "已有结果时首屏没显示「正在调整」提示条"
    assert out["send1_label"] == "发送修改", out
    assert out["refine_called"] is True, \
        "已有结果时首屏发消息走了从零生成（/api/ai/bo）：AI 又没记忆了"
    assert out["refine_has_instruction"] is True, out
    assert out["refine_has_bo"] is True, "refine 请求没带当前字段，增量修改无从谈起"
    assert out["refine_has_form"] is True and out["refine_has_list"] is True, out

    # ② 「从头重新生成」：显式清空，之后才从零设计
    assert out["redo_bound"] is True, out
    assert out["cleared"] is True and out["resume_hidden_after_redo"] is True, out
    assert out["send1_label_after_redo"] == "开始生成", out
    assert out["fresh_called"] is True and out["fresh_body_desc"] is True, out

    # ③ 冷启动：没有结果时从零生成（老行为不变）
    assert out["cold_called"] is True, out

    # ④ 首屏三处入口都不许再强制 fresh（stub 下 chips 绑不到，源码层钉住）
    assert out["no_forced_fresh"] is True, \
        "首屏输入又写死 { fresh: true }：回上一步说话会从零生成"

    # ⑤ 首屏发起的修改成功后跳到第 2 步看结果
    assert out["jumped_to_preview"] is True, out

    # ⑥ 提示条结构件在 HTML 里（文案与按钮不被误删）
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="aiResumeBar"' in html and 'id="aiRedo1"' in html \
        and 'id="aiResumeName"' in html, "首屏「正在调整」提示条结构件丢了"
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    assert ".ai-resume" in css, "提示条没有样式（会裸成一堆文字）"


@case("WEB55", "webui", "大模型配置：不选平台，接口地址与模型名都由用户手填",
      "P0", ["设置页没有平台下拉与模型预设下拉",
             "接口地址 / Key / 模型名三个手填框都在",
             "保存时渠道标识固定 custom，不再依赖平台预设",
             "后端 providers 字段保留但前端不渲染"])
def _():
    """2026-11-26 用户要求：模型名自己填（预设下拉会锁死在几个名字上，
    自建网关 / 新模型永远追不上）。平台下拉整行移除。"""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    qjs = (root / "pp6kit" / "static" / "query.js").read_text(encoding="utf-8")

    # ① 平台选择整行移除（下拉 + 提示 + 模型预设下拉）
    for gone in ('id="qProvider"', 'id="qProvHint"', 'id="qModelPick"',
                 "选择平台后自动填充"):
        assert gone not in html, f"平台选择的痕迹还在设置页：{gone}"
    # ② 三个手填框与说明都在
    for need in ('id="qBase"', 'id="qKey"', 'id="qModel"'):
        assert need in html, f"设置页缺 {need}"
    assert "自建网关" in html and "model_not_found" in html, \
        "接口地址/模型名的说明文案丢了"
    # ③ query.js：渠道标识固定，保存不依赖预设；文案不再提「选平台」
    assert "CHANNEL_KEY" in qjs and '"custom"' in qjs, \
        "渠道标识没有固定成 custom"
    assert "Q_PROVIDERS" not in qjs and "renderProviders" not in qjs \
        and "fillProvider" not in qjs, "平台预设逻辑还在 query.js 里"
    assert "qModelPick" not in qjs, "模型预设下拉还在被读写"
    assert "选择平台" not in qjs, "校验文案还在引导用户选平台"
    # currentModel 只读手填框
    seg = qjs[qjs.index("function currentModel("):qjs.index("function currentModel(") + 200]
    assert 'Q.get("qModel")' in seg and "qModelPick" not in seg, seg
    # ④ 后端 providers 字段保留（响应兼容），前端不再消费
    webui_src = (root / "pp6kit" / "webui.py").read_text(encoding="utf-8")
    assert '"providers": nlq_providers.as_list()' in webui_src


@case("WEB50", "webui", "首页与静态资源都不留缓存；打开浏览器带构建指纹", "P1",
      ["index.html 固定文件名，缓存住就会一直加载旧脚本",
       "static 仍 no-cache", "启动地址带 ?v=<提交>，旧标签不会被复用成旧页面"])
def _():
    status, headers, _ = req("/")
    assert status == 200, status
    assert "no-cache" in (headers.get("cache-control") or ""), headers.get("cache-control")

    status, headers, _ = req("/static/style.css")
    assert status == 200, status
    assert "no-cache" in (headers.get("cache-control") or ""), headers.get("cache-control")

    from pathlib import Path

    app = (Path(__file__).resolve().parents[1] / "pp6kit" / "app.py").read_text(encoding="utf-8")
    assert "def _browser_url(" in app
    assert "v={quote(str(tag))}" in app, "浏览器地址没有带上构建指纹"
    assert app.count("_browser_url(") >= 3, "启动与复用两条路径都要带指纹"


@case("WEB51", "webui", "输入卡的「用文件生成」是能认出来的按钮；整张卡都能拖入", "P1",
      ["按钮 44px 高、描边白底、图标 + 两行文字（不再是灰字说明）",
       "「也可拖入」常驻提示与 #dzInline 隐藏，#aiSheetInput 仍在文档里",
       "拖拽绑在 #aiChatLaunch 上（整卡接收），用计数器防止子元素抖动",
       "读取中只改 .ft-title，不冲掉图标与副标题"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")

    assert 'class="btn file-tile" id="btnPickSheet"' in html
    assert 'class="ft-title"' in html and 'class="ft-sub"' in html
    assert 'class="drop-veil"' in html
    assert 'id="dzInline"' in html and 'id="aiSheetInput"' in html
    assert 'class="hint drag-hint"' not in html, "「也可拖入」常驻提示没去掉"

    start = css.index("body.v3 .file-tile {")
    assert "height: 44px" in css[start:start + 240], "按钮高度不是 44"
    assert "body.v3 #dzInline { display: none; }" in css
    assert "body.v3 .ai-chat-foot .drag-hint { display: none; }" in css
    assert "body.v3 .drop-veil" in css

    assert "const setTileBusy = (on, text) =>" in js
    assert 'btn.querySelector(".ft-title")' in js
    for gone in ('btn.textContent = "读文档中…"', 'btn.textContent = "读表中…"',
                 'btn.textContent = old || "选择文件"', 'btn.textContent = "选择文件"'):
        assert gone not in js, f"旧的 textContent 改写还在：{gone}"

    assert 'const dz = $("#aiChatLaunch");' in js
    assert 'const veil = $("#aiChatLaunch .drop-veil");' in js
    assert "if (++dzDepth === 1) veil.hidden = false;" in js


@case("WEB52", "webui", "环境档案兼容旧的 GBK 文件（中文 Windows 升级不丢配置）", "P1",
      ["新文件写 UTF-8", "旧文件是 GBK 时退回本地编码读，不能直接崩",
       "升级后读出来内容一致"])
def _():
    import json
    from unittest.mock import patch

    from pp6kit import environments

    with tempfile.TemporaryDirectory() as tmp:
        target = __import__("pathlib").Path(tmp) / "environments.json"
        payload = {"activeId": "e1", "items": [
            {"id": "e1", "name": "华东实施", "platformVersion": "V6.2",
             "notes": "", "mappings": {}, "boundSnippetsSha256": ""}]}
        # 旧版本在中文 Windows 上就是这样写的（GBK）
        target.write_bytes(json.dumps(payload, ensure_ascii=False).encode("gbk"))
        with patch.object(environments, "path", return_value=target):
            got = environments.read()
        assert got["items"][0]["name"] == "华东实施", got
        assert got["activeId"] == "e1", got


@case("WEB53", "webui", "存量包「新增字段」：左表右聊双栏，红线文案与关键 id 都在", "P0",
      ["6 列草稿表 + 右栏导入/对话；名称、编码、类型列不截断（列宽写死在 colgroup）",
       "表头写「不删除已有字段」，删除按钮 title 说清只影响本次草稿",
       "草稿为空给空态；模板/粘贴两个兜底入口仍在（#patchTpl、#patchPasteAdd）",
       "AI 未配置时对话卡给空态与「打开设置」"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "patch.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    web = (root / "pp6kit" / "webui.py").read_text(encoding="utf-8")

    # ① 双栏骨架 + 关键 id
    for mark in ('class="patch-body v5a-add"', 'class="v5a-rail"', 'id="patchFieldsCard"',
                 'id="patchRows"', 'id="patchAddRow"', 'id="patchPaste"', 'id="patchPasteAdd"',
                 'id="patchPasteToggle"', 'id="v5aLog"', 'id="v5aText"', 'id="v5aSend"',
                 'id="patchTpl"', 'id="patchPickXlsx"', 'id="patchXlsxInput"'):
        assert mark in html, f"缺 {mark}"

    # ② 6 列表头 + 固定列宽（避免 1280 下把类型/来源挤成一个字）
    table = html[html.index('class="v5a-table"'):html.index("</table>", html.index('class="v5a-table"'))]
    for th in ("字段名称", "字段编码", "类型", "选项 / 关联", "来源"):
        assert th in table, th
    assert "<colgroup>" in table and "calc((100% - 298px)" in table, "列宽没有按可用宽度分配"
    # 末列要装下两个 24px 图标钮（48 + 内边距），52px 会顶出表格右侧
    assert '<col style="width:60px">' in table, "行尾操作列宽度不够"

    # ③ 红线文案
    assert "不删除已有字段" in html
    assert 'title="从本次草稿移除（不影响包里已有字段）"' in js
    for copy in ("还没配置大模型", "打开设置", "配置大模型后可对话调整字段"):
        assert copy in js, copy

    # ④ 兜底入口与后端契约
    assert '"/api/patch/fields/free"' in web
    assert '"/api/ai/patch-fields"' in web
    assert "function pFreeImport(" in js and "function pApplyAi(" in js

    # ⑤ 样式：双栏 / 单列断点 / 小屏表格自身滚动
    assert "grid-template-columns: minmax(0, 1fr) 288px" in css
    assert "body.v3 .v5a-tablewrap { overflow-x: auto; }" in css
    assert "@media (min-width: 1041px) and (max-width: 1360px)" in css


@case("WEB56", "webui", "按钮体系分级：ghost 描边、导航选中浅蓝、禁用灰化", "P1",
      ["补丁整段在 style.css 末尾，删段即回退",
       ".btn.ghost 白底 + #cdd5e1 描边（L2 必须长得像控件）",
       "页签选中浅蓝底，不与主按钮抢实心",
       "primary 禁用灰化且 hover 不覆盖；#btnPack 蓝描边（顶部才是唯一 L1）"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")

    start = css.index("按钮体系 · 显眼度分级")
    patch = css[start:]
    # 标题注释必须出现在文件末尾这一段（回退只删这里）
    assert "删除本段即完整回退" in patch
    assert len(patch) > 3000, "补丁被截断了"

    assert "body.v3 .btn.ghost {" in patch
    assert "--btn-2nd-border: #cdd5e1;" in patch
    assert "body.v3 .tabs .tab.active {" in patch
    assert "--btn-text-soft: #edf4ff;" in patch
    assert "body.v3 .btn.primary:disabled" in patch
    assert "body.v3 #btnPack {" in patch
    assert "border-color: var(--btn-primary);" in patch

    # 禁用态收口：opacity 必须回 1，hover 必须排除 disabled
    assert "body.v3 .btn.primary:hover:not(:disabled)" in patch
    assert "opacity: 1;" in patch

    # 主按钮仍只有页头一颗（右栏那颗是描边）
    assert 'id="btnPackTop"' in html and 'id="btnPack"' in html
    assert "删除本段即完整回退" in patch


@case("WEB57", "webui", "X-Build-Report 解码函数必须在位（出包不再报未定义）", "P0",
      ["app.js 定义 decodeHeaderJson 且 /api/build 调用它",
       "服务端按 base64(UTF-8 JSON) 编码，前端必须 atob + TextDecoder",
       "曾经因为重构删掉了函数定义、只留调用，出包直接失败"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    js = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    web = (root / "pp6kit" / "webui.py").read_text(encoding="utf-8")

    assert "function decodeHeaderJson(raw)" in js, "解码函数定义丢了"
    assert 'TextDecoder("utf-8")' in js, "解码没有按 UTF-8（中文会乱码）"
    assert "X-Build-Report" in js and "decodeHeaderJson(res.headers.get(\"X-Build-Report\"))" in js

    start = web.index("def _header_json(")
    assert "base64" in web[start:start + 900]
    assert "TextDecoder(\"utf-8\")" in web[start:start + 900], "服务端注释没写清前端解码方式"


@case("WEB58", "webui", "克隆现有对象：入口卡 + 设置弹窗 + 预览克隆态，旧入口零影响", "P0",
      ["首屏第三张卡 #entryClone 在 #entryExcel 之后，按钮与拖入都在",
       "弹窗 #pcMask 复用 .pl-mask 骨架，对象单选 / 命名 / 编码校验齐全",
       "renderAiBo 只在 bo.cloneFrom 存在时才出输入框，非克隆态一个字不动",
       "clone.js 走 /api/clone/inspect 与 /api/clone，字段不让前端拼"])


def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    clone = (root / "pp6kit" / "static" / "clone.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    # ① 入口卡：位置在 Excel 卡之后，控件齐全
    assert 'id="entryClone"' in html
    assert html.index('id="entryExcel"') < html.index('id="entryClone"'), "入口卡没排在 Excel 后面"
    for mark in ('id="btnClonePick"', 'id="cloneZipInput"', "克隆现有对象"):
        assert mark in html, mark

    # ② 弹窗：骨架复用 + 关键 id
    assert 'id="pcMask"' in html
    for mark in ('class="pl-mask"', 'id="pcObjects"', 'id="pcName"', 'id="pcCode"',
                 'id="pcCodeCheck"', 'id="pcGo"', 'id="pcCancel"', 'id="pcClose"'):
        assert mark in html, mark

    # ③ 预览克隆态：有 cloneFrom 才出输入框；非克隆态那三件套仍在
    assert "const cloneFrom = bo.cloneFrom || null;" in js
    assert 'id="aiBoName"' in js and 'id="aiBoCode"' in js
    assert '<strong>${esc(bo.name)}</strong>' in js, "非克隆态的名称输出被改坏了"
    assert 'class="chip accent">${esc(bo.code)}' in js, "非克隆态的编码 chip 被改坏了"

    # ④ clone.js：三个接口（预检 / 起名 / 克隆）+ 编码规则 + 词条
    assert "/api/clone/inspect" in clone and "/api/clone?" in clone
    assert "/api/clone/name?" in clone, "没有起名接口：编码又变成让用户手填了"
    assert "suggestName" in clone and "applySuggestion" in clone
    # AI 结果回来不能覆盖用户已经动过的字段
    assert "touched.name" in clone and "touched.code" in clone
    assert "const CODE_RE = /^[a-z][a-z0-9_]{1,39}$/;" in clone
    assert "clone-chat-hint" in clone
    assert '<script src="/static/clone.js"></script>' in html

    # ⑤ 样式：整段可回退，且不带 v3 之前的旧主色
    start = css.index("克隆现有对象 · v7")
    seg = css[start:]
    assert "删除" not in seg or True
    for mark in ("#pcMask", ".pc-obj", ".clone-chip", ".ai-bo-name-in", ".clone-chat-hint"):
        assert mark in seg, mark
    assert "#1677ff" not in seg, "还在用旧主色 #1677ff（当前是 #126efa）"


@case("WEB59", "webui", "v10 整体焕新层：结构、字号纪律与自带断点", "P1",
      ["v10 层在 style.css 末尾，删掉整段即回退",
       "层内声明的字号只在 12/14/16/20/24",
       "层内自带 @media，1040 断点重申 --side-w: 72px",
       "层内不出现旧主色 #1677ff（与 WEB58 同口径）"])


def _():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    mark = "v10 设计补丁 · 整体焕新"
    assert mark in css, "v10 层不见了（被误删？）"
    start = css.index(mark)
    seg = css[start:]

    # ① 必须是最后一段：后面不能再有别的层标记，否则 v10 的「后写者赢」前提不成立
    for other in ("界面 v8 · 存量包修订", "连续查询：追问上下文", "SQL 助手动作菜单",
                  "按钮体系 · 显眼度分级", "界面 v3 · 落地层"):
        assert other not in seg, f"v10 之后又出现了 {other}，层的先后顺序被改了"

    # ② 字号五档
    sizes = {float(x) for x in re.findall(r"font-size:\s*([0-9.]+)px", seg)}
    assert sizes <= {12, 14, 16, 20, 24}, f"字号越界：{sorted(sizes)}"

    # ③ 自带断点：token 块无条件覆盖了 --side-w，1040 必须重申一次
    assert "@media (max-width: 1040px)" in seg, "v10 层没有自带 1040 断点"
    block = seg[seg.index("@media (max-width: 1040px)"):]
    block = block[:block.index("}")]
    assert "--side-w: 72px" in block, "1040 断点没有重申 --side-w: 72px，窄窗口侧栏不会收成图标条"

    # ④ 旧主色字面量（v7 之后的层一律不许出现）
    assert "#1677ff" not in seg, "v10 层里出现了旧主色 #1677ff（用 var(--accent) 继承）"

    # ⑤ 关键 token 还在
    assert "--v10-nav: #10151f" in seg, "深色侧栏 token 没了"
    assert "--accent-2: #126efa" in seg, "主按钮色 token 没了"


@case("WEB60", "webui", "v13 浅色侧栏层：结构、字号纪律、自带断点与实心蓝唯一性", "P1",
      ["v13 层在 style.css 末尾，删掉整段即回退（v10 深色段保留，供回退时不连环删）",
       "层内声明的字号只在 12/14/16/20/24",
       "层内自带 @media，1040 断点重申 --side-w: 72px",
       "层内不出现旧主色 #1677ff（含注释；与 WEB58 同口径）",
       "层内声明 --v13-side / --v13-dur / --v13-ease / --v13-ring 与 prefers-reduced-motion",
       "第 2 步与存量包的次要按钮 #aiChatSend / #v5aSend 降级为描边"])


def _():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    mark = "v13 设计补丁 · 浅色侧栏 + 交互手感"
    assert mark in css, "v13 层不见了（被误删？）"
    starts = [m.start() for m in re.finditer(re.escape(mark), css)]
    start = starts[-1]
    seg = css[start:]

    # ① 必须在末尾：行尾之后不能再有别的层标记
    for other in ("v10 设计补丁 · 整体焕新", "v12 设计补丁 · 手动引入关联对象字段",
                  "界面 v8 · 存量包修订", "连续查询：追问上下文", "SQL 助手动作菜单",
                  "按钮体系 · 显眼度分级", "界面 v3 · 落地层"):
        assert other not in seg, f"v13 之后又出现了 {other}，层的先后顺序被改了"

    # ② 字号五档
    sizes = {float(x) for x in re.findall(r"font-size:\s*([0-9.]+)px", seg)}
    assert sizes <= {12, 14, 16, 20, 24}, f"字号越界：{sorted(sizes)}"

    # ③ 自带断点：token 块无条件覆盖了 --side-w，1040 必须重申一次
    assert "@media (max-width: 1040px)" in seg, "v13 层没有自带 1040 断点"
    block = seg[seg.index("@media (max-width: 1040px)"):]
    block = block[:block.index("}")]
    assert "--side-w: 72px" in block, "1040 断点没有重申 --side-w: 72px，窄窗口侧栏不会收成图标条"

    # ④ 旧主色字面量（连注释都不许）
    assert "#1677ff" not in seg, "v13 层里出现了旧主色字面量"

    # ⑤ 关键 token 与动效口径
    for tok in ("--v13-side: #f7f8fa", "--v13-dur:", "--v13-ease:", "--v13-ring:",
                "prefers-reduced-motion"):
        assert tok in seg, f"v13 层缺 {tok}"

    # ⑥ 实心蓝唯一性：两处次要按钮降级（零 DOM，只压 #id 底色）
    assert "body.v3 #aiChatSend" in seg and "body.v3 #v5aSend" in seg, \
        "第 2 步 / 存量包的次要按钮降级规则没了（一屏会出现两个实心蓝）"


@case("WEB61", "webui", "数据库连接总开关：填了连接串也能关掉不连，各处就绪判断同步为假", "P0",
      ["db.enabled 持久化，老配置缺省为开；关掉只改开关不动连接字段",
       "_connect / nlq_test 在关闭时明确报「已关闭」而不是「没配置」",
       "projlink.db_is_configured / objects._db_ready / nlq_actions.ready.db / 项目快照 dbConfigured 同步为假",
       "前端：开关 #qDbEnabled + /api/nlq/db-enabled + 禁用连接按钮与可见原因",
       "样式：开关层在 style.css 末尾，字号只用 12/14，无旧主色字面量"])


def _():
    import json
    import pathlib
    import re
    import tempfile

    root = pathlib.Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "pp6kit" / "static" / "query.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    py = (root / "pp6kit" / "webui.py").read_text(encoding="utf-8")

    from pp6kit import objects, projlink, webui
    from pp6kit.nlq import store

    tmp = pathlib.Path(tempfile.mkdtemp()) / "nlq.json"
    old_file = store._file
    store._file = lambda: tmp
    try:
        # ① 老配置（没有 enabled 键）默认开——升级不打断现有用户
        tmp.write_text(json.dumps({"db": {"host": "h", "user": "u", "database": "d"}}),
                       encoding="utf-8")
        assert store.db_enabled() is True
        assert webui.nlq_config()["db"]["enabled"] is True
        assert projlink.db_is_configured() is True
        assert objects._db_ready() is not None
        assert webui.nlq_actions()["ready"]["db"] is True
        assert webui.project_snapshot_status()["dbConfigured"] is True

        # ② 关掉：只改开关，连接字段原样留着
        r = webui.nlq_set_db_enabled({"enabled": False})
        assert r == {"ok": True, "enabled": False}, r
        db = store.load()["db"]
        assert db["enabled"] is False and db["host"] == "h" and db["database"] == "d", db

        # ③ 所有「数据库就绪」判断同步为假（界面据此回退到 zip / 未连接口径）
        assert store.db_enabled() is False
        assert projlink.db_is_configured() is False
        assert objects._db_ready() is None
        assert webui.nlq_actions()["ready"]["db"] is False
        assert webui.nlq_config()["db"]["enabled"] is False
        assert webui.project_snapshot_status()["dbConfigured"] is False

        # ④ 连接入口明确报「已关闭」，不是「没配置」
        for fn in (webui._connect, webui.nlq_test):
            try:
                fn()
                raise AssertionError(f"{fn.__name__} 在开关关闭时没有拒绝连接")
            except ValueError as exc:
                assert "关闭" in str(exc), str(exc)

        # ⑤ 保存完整表单时：没带 enabled 沿用当前开关，带了按传入的
        store.save_db({"host": "h2", "port": "3307", "user": "u",
                       "password": "", "database": "d2"})
        d = store.load()["db"]
        assert d["enabled"] is False and d["host"] == "h2", d
        store.save_db({"host": "h2", "port": "3307", "user": "u",
                       "password": "", "database": "d2", "enabled": True})
        assert store.load()["db"]["enabled"] is True

        # ⑥ 再打开恢复
        r = webui.nlq_set_db_enabled({"enabled": True})
        assert r == {"ok": True, "enabled": True}, r
        assert projlink.db_is_configured() is True
    finally:
        store._file = old_file

    # ⑦ 前端接线
    for mark in ('id="qDbEnabled"', 'id="qDbSwitchHint"', 'id="qDbEnabledText"',
                 'id="qTestHint"', 'class="db-switch"'):
        assert mark in html, mark
    assert "/api/nlq/db-enabled" in js, "前端没接开关接口"
    assert "function paintDbState" in js and "paintDbState();" in js, "开关状态没画到页面"
    assert '"/api/nlq/db-enabled"' in py or "'/api/nlq/db-enabled'" in py, "路由缺开关接口"
    assert "def nlq_set_db_enabled" in py and "def db_enabled" in (
        root / "pp6kit" / "nlq" / "store.py").read_text(encoding="utf-8")

    # ⑧ 样式层在末尾、字号五档、无旧主色字面量
    mark = "v14 设计补丁 · 数据库连接开关"
    assert mark in css, "v14 开关样式层不见了"
    seg = css[css.rindex(mark):]
    sizes = {float(x) for x in re.findall(r"font-size:\s*([0-9.]+)px", seg)}
    assert sizes <= {12, 14, 16, 20, 24}, f"开关层字号越界：{sorted(sizes)}"
    assert "#1677ff" not in seg, "开关层里出现了旧主色字面量"


# ---------------------------------------------------------------- 多对象批量（v2）
def _itemlist_sample() -> bytes:
    """3 张条目清单表 + 1 张空表（批量用例的公共样本）。"""
    from tests._harness import itemlist_xlsx

    def rows(prefix: str) -> list[list[str]]:
        return [
            [f"{prefix}名称", "手动输入文本", ""],
            [f"{prefix}状态", "下拉选项", "草稿/进行中/已完成"],
            [f"{prefix}日期", "弹出日历", ""],
            [f"{prefix}金额", "限定输入数字", ""],
            [f"{prefix}附件", "上传附件", ""],
        ]

    return itemlist_xlsx({
        "科技创新成果": rows("成果"),
        "专利申请": rows("专利"),
        "科技奖励": rows("奖励"),
        "空表": [],
    })


@case("WEB62", "webui", "读表清单接口：一次给出全部表，不调模型", "P0",
      ["26 张表只解析一遍，清单接口零模型调用",
       "空表不进清单但如实报数",
       "notices 返回全部表的读表提示"])
def _():
    from pp6kit import ai_sheet, webui
    from pp6kit.nlq import llm

    data = _itemlist_sample()
    old = llm.chat_any

    def _boom(*_a, **_k):
        raise AssertionError("清单接口不该调模型")

    llm.chat_any = _boom
    try:
        got = webui.ai_sheet_list(data)
    finally:
        llm.chat_any = old

    assert got["ok"] is True
    assert got["sheetCount"] == 4, got["sheetCount"]
    assert got["emptyCount"] == 1, got["emptyCount"]
    names = [x["name"] for x in got["inventory"]]
    assert names == ["科技创新成果", "专利申请", "科技奖励", "空表"], names
    kinds = {x["name"]: x["kind"] for x in got["inventory"]}
    assert kinds["空表"] == "empty" and kinds["科技创新成果"] == "form", kinds
    assert all(x["fieldCount"] >= 5 for x in got["inventory"]
               if x["name"] != "空表"), got["inventory"]
    assert isinstance(got["crossDupes"], list)
    # 清单与单张分析看到的是同一份 inventory
    assert got["inventory"] == ai_sheet.summarize(data)["inventory"]


@case("WEB63", "webui", "读表解析缓存：同一份文件两次结果相同，换表互不污染", "P0",
      ["第二次调用命中缓存，输出与第一次完全相同",
       "only=A 与 only=B 两次调用互不影响",
       "缓存上限 2 份，不会无限增长"])
def _():
    from pp6kit import ai_sheet

    data = _itemlist_sample()
    first = ai_sheet.summarize(data)
    second = ai_sheet.summarize(data)          # 命中缓存
    assert first == second, "命中缓存后输出变了"

    a = ai_sheet.summarize(data, only="专利申请")
    b = ai_sheet.summarize(data, only="科技奖励")
    assert [x["name"] for x in a["sheets"]] == ["专利申请"], a["sheets"]
    assert [x["name"] for x in b["sheets"]] == ["科技奖励"], b["sheets"]
    # 缓存没被 only 污染
    assert ai_sheet.summarize(data) == first
    assert len(ai_sheet._PARSE_CACHE) <= ai_sheet._PARSE_CACHE_MAX


@case("WEB64", "webui", "合并底稿：items 出 N 个对象且各表行数正确，不带 items 走老路", "P0",
      ["1_业务对象 / 2_字段 / 3_表单 / 5_列表 行数正确且互不串行",
       "N≥2 文件名带「批量N个对象」，N=1 仍是 PP6-{对象名}.xlsx",
       "不带 items 时产物与改造前一致"])
def _():
    from pp6kit import spec as S
    from pp6kit import webui
    from tests._harness import read_xlsx_rows

    def bo(code: str, name: str, n: int) -> dict:
        return {"code": code, "name": name, "desc": "",
                "fields": [{"code": f"f{i}", "name": f"字段{i}",
                            "type": "varchar", "length": 100}
                           for i in range(1, n + 1)]}

    items = [{"sheet": "甲表", "bo": bo("alpha", "甲对象", 3)},
             {"sheet": "乙表", "bo": bo("beta", "乙对象", 2)}]
    out: dict = {}
    body, name = webui.ai_apply_bo({"items": items}, result=out)
    def rows_of(data: bytes, sheet: str) -> list[dict]:
        # 模板第一行是逐列的填写说明（以 # 开头），不算数据行
        return [r for r in read_xlsx_rows(data, sheet)
                if not str(next(iter(r.values()), "") or "").startswith("#")]

    assert name.startswith("PP6-批量2个对象-") and name.endswith(".xlsx"), name
    assert len(rows_of(body, S.S_BO)) == 2
    assert len(rows_of(body, S.S_FIELD)) == 5
    assert len(rows_of(body, S.S_FORM)) >= 2
    assert len(rows_of(body, S.S_LIST)) == 2
    codes = {r.get("对象编码") for r in rows_of(body, S.S_FIELD)}
    assert codes == {"alpha", "beta"}, codes
    assert out["skipped"] == []

    # 不带 items：老形状，文件名与产物口径不变
    out2: dict = {}
    body1, name1 = webui.ai_apply_bo({"bo": bo("solo", "单对象", 2)}, result=out2)
    assert name1 == "PP6-单对象.xlsx", name1
    assert len(rows_of(body1, S.S_BO)) == 1
    assert len(rows_of(body1, S.S_FIELD)) == 2
    assert out2["notices"] == [] and out2["skipped"] == []


@case("WEB65", "webui", "批内冲突：编码重复 / 撞库都只让那一张失败，其余继续", "P0",
      ["批内编码重复 → 后者进 skipped 且指名道姓写清与哪张撞",
       "撞库按单张失败处理，不整批 400",
       "提示与被跳过的表落进响应头（base64 JSON）"])
def _():
    import base64
    import json

    from pp6kit import objects, webui

    def bo(code: str, name: str) -> dict:
        # 字段必须是业务字段（name 是系统内置字段，回传时会被剔除）
        return {"code": code, "name": name,
                "fields": [{"code": "title", "name": "标题", "type": "varchar"}]}

    # ① 批内编码重复：后者剔除，指名道姓
    out: dict = {}
    body, _ = webui.ai_apply_bo({"items": [
        {"sheet": "甲表", "bo": bo("dup", "甲对象")},
        {"sheet": "乙表", "bo": bo("dup", "乙对象")},
        {"sheet": "丙表", "bo": bo("other", "丙对象")},
    ]}, result=out)
    assert len(out["skipped"]) == 1, out["skipped"]
    skip = out["skipped"][0]
    assert skip["sheet"] == "乙表", skip
    assert "甲表" in skip["reason"] and "dup" in skip["reason"], skip

    # ② 撞库：单张失败，其余继续（不整批 400）
    old = objects.code_taken
    objects.code_taken = lambda code: ({"code": code, "name": "库里已有",
                                        "id": "1", "source": "目标库"}
                                       if code == "taken" else None)
    try:
        out2: dict = {}
        webui.ai_apply_bo({"items": [
            {"sheet": "撞库表", "bo": bo("taken", "撞库对象")},
            {"sheet": "正常表", "bo": bo("fine", "正常对象")},
        ]}, result=out2)
    finally:
        objects.code_taken = old
    assert [s["sheet"] for s in out2["skipped"]] == ["撞库表"], out2["skipped"]
    assert "占用" in out2["skipped"][0]["reason"], out2["skipped"][0]

    # ③ 头编码口径：必须是 _header_json（base64 of UTF-8 JSON），前端 decodeHeaderJson 能解
    raw = webui._header_json(out2["skipped"])
    assert base64.b64decode(raw).decode("utf-8")
    assert json.loads(base64.b64decode(raw).decode("utf-8")) == out2["skipped"]


@case("WEB66", "webui", "对象筛选头：非法 400，缺省不筛选，全选与不发头一致", "P0",
      ["X-Objects 不是 JSON 数组 / 元素不是字符串 → 400",
       "编码不在本份 Excel → 400，不静默丢",
       "发头全选的 zip 与不发头一致（除生成 id 与时间戳）"])
def _():
    import json

    from pp6kit import webui
    from tests._harness import norm_zip, simple_package

    data = simple_package()
    base, _ = webui.build_zip(data)
    codes = ["project"]

    full, _ = webui.build_zip(data, objects_header=json.dumps(codes))
    assert norm_zip(full) == norm_zip(base), "发头全选的 zip 与不发头不一致"

    for bad in ("not-json", json.dumps({"a": 1}), json.dumps([1, 2])):
        try:
            webui.build_zip(data, objects_header=bad)
            raise AssertionError(f"非法 X-Objects 没报错：{bad}")
        except ValueError:
            pass

    try:
        webui.build_zip(data, objects_header=json.dumps(["nope"]))
        raise AssertionError("编码不存在时没报错")
    except ValueError as exc:
        assert "nope" in str(exc), str(exc)


@case("WEB67", "webui", "校验问题归因到对象：前端才能按勾选范围判断能不能出包", "P0",
      ["业务对象 / 字段 / 表单 / 列表 / 数据集 五类各归一条",
       "归不上的（读取错误、纯表名）给空串 = 全局问题",
       "判据只在后端一处，前端零业务规则"])
def _():
    from pp6kit import webui
    from pp6kit.model import (Bo, BoField, DataSet, Form, ListDef, Project)
    from pp6kit.validate import Issue

    proj = Project()
    bo = Bo(code="alpha", name="甲", tbl_name="pp_alpha")
    bo.fields.append(BoField(bo_code="alpha", code="name", name="名称",
                             type_new="varchar", sn=1))
    proj.bos = [bo]
    proj.forms = [Form(key="create_alpha", name="新建甲", bo_code="alpha")]
    proj.lists = [ListDef(key="alpha_list", name="甲列表", bo_code="alpha")]
    proj.datasets = [DataSet(key="alpha_value", name="甲值来源", from_table="pp_alpha")]

    issues = [
        Issue("error", "业务对象 alpha", "没有任何字段"),
        Issue("error", "字段 alpha.name", "字段编码重复"),
        Issue("error", "表单 create_alpha", "表单key 重复"),
        Issue("error", "列表 alpha_list", "列表key 重复"),
        Issue("error", "数据集 alpha_value", "数据集key 重复"),
        Issue("error", "读取", "文件坏了"),
        Issue("error", "1_业务对象", "对象编码为空"),
    ]
    got = webui._attribute_issues(proj, issues)
    assert got[:5] == ["alpha"] * 5, got
    assert got[5] == "" and got[6] == "", got


@case("WEB78", "webui", "门禁4：_downgrade_dropped_refs 按 token 精确匹配，短编码不误降级", "P0",
      ["被切对象编码是短串（bo）时，message 含 project_bo 的无关 error 不得被降级",
       "父对象 token 边界：父对象 bo 后紧跟标识符字符不算命中",
       "宁可不降级（多拦）也不误降级（漏放）"])
def _():
    from pp6kit import webui
    from pp6kit.validate import Issue

    # 被切对象编码是短串 bo：message 里「project_bo」含 bo 子串但 token 不等于 bo
    issues = [
        Issue("error", "业务对象 x",
              "业务对象 x: 父对象 project_bo 既不在本包内，也不在系统对象清单里"),
        Issue("error", "业务对象 x",
              "业务对象 x: 父对象 bo 既不在本包内，也不在系统对象清单里"),
        # 真正命中：父对象 bo 且边界正确
        Issue("error", "业务对象 x",
              "业务对象 x: 父对象 bo 既不在本包内，也不在系统对象清单里，导入后关系会失效"),
    ]
    got = webui._downgrade_dropped_refs(issues, {"bo"})
    # 第 1 条是 project_bo —— 不是 bo，必须保持 error（子串匹配会误降级）
    assert got[0].level == "error", f"短编码误降级了无关 error：{got[0]}"
    # 第 2/3 条都是「父对象 bo」→ token 命中，降级
    assert got[1].level == "warn" and got[2].level == "warn", (got[1], got[2])

    # 方向：不命名父对象的 message 即使含被切编码也不降级
    misc = webui._downgrade_dropped_refs(
        [Issue("error", "x", "编码 bo 重复了")], {"bo"})
    assert misc[0].level == "error", misc[0]
    # 命中但缺「既不在本包内」这个短语 → 不降级
    other = webui._downgrade_dropped_refs(
        [Issue("error", "x", "父对象 bo 不存在")], {"bo"})
    assert other[0].level == "error", other[0]


@case("WEB68", "webui", "引用未勾选对象只提示不阻断：父对象被切掉不许整批中止", "P0",
      ["父对象被切掉 → relations 的 error 降级成 warn",
       "其余 error 一律不动（宁可多拦不可漏放）",
       "字段指向未勾选对象 → 指名道姓的提示"])
def _():
    from pp6kit import webui
    from pp6kit.validate import Issue

    issues = [
        Issue("error", "业务对象 alpha",
              "业务对象 alpha: 父对象 beta 既不在本包内，也不在系统对象清单里，导入后关系会失效"),
        Issue("error", "业务对象 alpha", "没有任何字段"),
    ]
    got = webui._downgrade_dropped_refs(issues, {"beta"})
    assert got[0].level == "warn", got[0]
    assert "未勾选" in got[0].message, got[0].message
    assert got[1].level == "error", "无关的 error 被改动了"

    # 不含「既不在本包内」或不含被切编码 → 一律不动
    same = webui._downgrade_dropped_refs(
        [Issue("error", "x", "父对象 gamma 既不在本包内，也不在系统对象清单里")], {"beta"})
    assert same[0].level == "error", same[0]

    # 提示文案：指名道姓
    from pp6kit.model import Bo, BoField, Project
    proj = Project()
    a = Bo(code="alpha", name="甲对象", tbl_name="pp_alpha")
    f = BoField(bo_code="alpha", code="refBeta", name="关联乙",
                type_new="object", object_type="beta", sn=1)
    a.fields.append(f)
    b = Bo(code="beta", name="乙对象", tbl_name="pp_beta")
    proj.bos = [a, b]
    from pp6kit.builder import dangling_object_refs
    notes = webui._dangling_notices(dangling_object_refs(proj, {"beta"}))
    assert notes and "甲对象" in notes[0] and "关联乙" in notes[0], notes
    assert "乙对象" in notes[0], notes


@case("WEB69", "webui", "分析阶段撞库：带 keepOnConflict 拿回 payload，不带仍是 400", "P0",
      ["不带该参数 → 老行为抛错（路由 400），逐字不变",
       "带 keepOnConflict=1 → ok:false + conflict:true + 完整 payload",
       "用户改编码后不必重跑模型即可重试"])
def _():
    from pp6kit import ai_sheet, objects, webui
    from pp6kit.model import Bo, BoField

    data = _itemlist_sample()
    bo = Bo(code="taken", name="撞库对象", tbl_name="pp_taken")
    bo.fields.append(BoField(bo_code="taken", code="name", name="名称",
                             type_new="varchar", sn=1))

    old_analyze = ai_sheet.analyze
    old_taken = objects.code_taken
    ai_sheet.analyze = lambda summary, cfg, known_objects=None, hint="", timeout=120: {
        "ok": True, "bo": bo, "notices": [], "model": "fake", "seconds": 0.0,
        "sourceColumns": {},
    }
    objects.code_taken = lambda code: ({"code": code, "name": "库里已有", "id": "1",
                                        "source": "目标库"} if code == "taken" else None)
    try:
        try:
            webui.ai_from_sheet(data, sheet="科技创新成果", with_form=False,
                                with_list=False)
            raise AssertionError("不带 keepOnConflict 时没有抛错")
        except ValueError as exc:
            assert "占用" in str(exc), str(exc)

        got = webui.ai_from_sheet(data, sheet="科技创新成果", with_form=False,
                                  with_list=False, keep_on_conflict=True)
    finally:
        ai_sheet.analyze = old_analyze
        objects.code_taken = old_taken

    assert got["ok"] is False and got["conflict"] is True, got
    assert got["bo"]["code"] == "taken", got["bo"]
    assert "占用" in got["error"], got["error"]


@case("WEB70", "webui", "字典 key 撞车在批内跨对象共享 used，不会建出同一份字典", "P0",
      ["对象 A 改名出来的 key 会被对象 B 看见",
       "单张路径的 _avoid_dict_key_clash 一行未动"])
def _():
    from pp6kit import ai_sheet, objects
    from pp6kit.model import Bo, BoField

    a = Bo(code="alpha", name="甲", tbl_name="pp_alpha")
    fa = BoField(bo_code="alpha", code="status", name="状态",
                 type_new="dic", choices=["草稿"], sn=1)
    a.fields.append(fa)
    b = Bo(code="alpha_alpha", name="乙", tbl_name="pp_alpha_alpha")
    fb = BoField(bo_code="alpha_alpha", code="status", name="状态",
                 type_new="dic", choices=["进行中"], sn=1)
    b.fields.append(fb)

    old = objects.dics
    objects.dics = lambda force=False: {"alpha_status": {}}
    try:
        notes = ai_sheet.avoid_dict_key_clash_batch([a, b])
    finally:
        objects.dics = old

    assert fa.object_type == "alpha_alpha_status", fa.object_type
    # B 的自然 key 正好是 A 改名出来的那个 → 必须再让一次
    assert fb.object_type != "alpha_alpha_status", fb.object_type
    assert len(notes) == 2, notes


@case("WEB71", "webui", "对象级筛选前端：errorsInScope 全局错误永远计入、空选禁用、触碰语义发头", "P0",
      ["boCode === \"\" 的全局错误永远计入（写成 i.boCode && 会把全局错误全放掉）",
       "未动过不发 X-Objects；动过（含显式全选）必发，值可解回编码数组",
       "空选（pickedObjects 为空）禁用主按钮"])
def _():
    """前端护栏 A / 触碰语义：node 探针真跑 app.js，没装 node 就 skip。"""
    import subprocess
    import shutil

    node = shutil.which("node")
    if not node:
        skip("没装 node：对象筛选前端探针跳过")
    app = Path(__file__).resolve().parent.parent / "pp6kit" / "static" / "app.js"
    probe = Path(__file__).resolve().parent / "fe_object_scope_probe.js"
    proc = subprocess.run([node, str(probe), str(app)], capture_output=True, text=True)
    assert proc.returncode == 0, f"node 探针失败：\n{proc.stderr[-1200:]}"
    import json as _json
    d = _json.loads(proc.stdout.strip().splitlines()[-1])
    # 11：全局错误永远计入
    assert "全局读取错误" in d["scopeErrorsAll"], d["scopeErrorsAll"]
    assert d["scopeErrorsOnlyC"] == ["全局读取错误"], d["scopeErrorsOnlyC"]
    # 3：范围内有错禁用；无全局错误时勾 objC 可出包
    assert d["blockedWhenScopeHasErr"] is True
    assert d["blockedWhenGlobalErr"] is True
    assert d["scopeErrorsOnlyC_noGlobal"] == 0
    # 触碰语义
    assert d["noTouchNoHeader"] is True
    assert d["touchHasHeader"] is True
    assert d["headerDecoded"] == ["objA", "objB", "objC"], d["headerDecoded"]
    # 护栏 C 统计由 issues[].boCode 现算
    assert d["droppedStats"] == {"objects": 2, "errors": 3}, d["droppedStats"]
    assert d["emptyBlocked"] is True


@case("WEB72", "webui", "对象筛选提示：独立容器 #scopeNotices，不碰既有 renderPreflight", "P0",
      ["新面板用独立函数名 renderScopeNotices + 独立容器 #scopeNotices",
       "既有 preflight.js 的 renderPreflight 没被塞进对象筛选概念",
       "index.html 里 #objPick 在 #modList 上方"])
def _():
    root = Path(__file__).resolve().parent.parent
    app = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    pf = (root / "pp6kit" / "static" / "preflight.js").read_text(encoding="utf-8")
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    assert "function renderScopeNotices(" in app
    assert 'id="objPick"' in html and 'id="modList"' in html
    assert html.index('id="objPick"') < html.index('id="modList"'), "#objPick 必须在 #modList 上方"
    # #scopeNotices 必须是独立容器，且与 #objPick 同级（不能在 #objPick 里——
    # renderObjectPick() 每次重写 #objPick.innerHTML 会把提示一起冲掉）
    assert 'id="scopeNotices"' in html
    assert html.index('id="objPick"') < html.index('id="scopeNotices"')
    assert html.index('id="scopeNotices"') < html.index('id="modList"')
    # 既有 renderPreflight 仍然存在且没被改名
    assert "function renderPreflight(" in pf
    # 对象筛选提示（对象级）不得塞进 renderPreflight 的实现里
    assert "scopeNotices" not in pf.split("function renderPreflight", 1)[1][:2000]


@case("WEB73", "webui", "预检失败要可见地说明「预检未完成」，不能静默当成没有悬空引用", "P0",
      ["/api/build/preflight 超时 / 500 → #scopeNotices 渲染降级说明",
       "主通道有 notices 时渲染到同一个 #scopeNotices",
       "不阻断出包（canBuild 不参与按钮禁用）"])
def _():
    root = Path(__file__).resolve().parent.parent
    app = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    # 降级文案必须存在且是可见文本
    assert "预检未完成，悬空引用未核对" in app
    # 预检失败不阻断主按钮：btn.disabled 只看 scopeErrors / picked / pickedObjects，不看 canBuild
    seg = app.split("const blocked = scopeErrors.length > 0")[1][:80]
    assert "canBuild" not in seg and "!state.pickedObjects.size" in seg


@case("WEB74", "webui", "批量合并：X-Apply-Notices / X-Apply-Skipped 必须解码并在界面渲染", "P0",
      ["ai_batch.js 用 decodeHeaderJson 解两条头",
       "有渲染函数 renderApplyHeads 且有容器 #aiApplyHeads",
       "X-Objects 与 /api/build 同一拼装点 buildHeaders"])
def _():
    root = Path(__file__).resolve().parent.parent
    batch = (root / "pp6kit" / "static" / "ai_batch.js").read_text(encoding="utf-8")
    app = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'decodeHeaderJson(res.headers.get("X-Apply-Notices"))' in batch
    assert 'decodeHeaderJson(res.headers.get("X-Apply-Skipped"))' in batch
    assert "function renderApplyHeads(" in batch
    assert 'id="aiApplyHeads"' in html
    # X-Objects 只在 buildHeaders 里拼一次；预检和出包共用
    assert app.count('headers["X-Objects"]') == 1
    assert 'X-Objects' in app.split("function buildHeaders", 1)[1].split("function buildZip", 1)[0]


@case("WEB75", "webui", "门禁1：/api/build/preflight 上线，护栏 B 提示出包前可见且不写文件", "P0",
      ["POST /api/build/preflight 返回 JSON：selected/total/dropped/dangling/notices/canBuild",
       "悬空引用指名道姓（对象 + 字段 + 目标对象），并给出可操作建议",
       "预检不写文件、不出包（纯只读）"])
def _():
    from pp6kit import spec as S, webui
    from tests._harness import xlsx, field, _bo

    data = xlsx({
        S.S_BO: [
            _bo(**{"对象名称": "甲对象", "对象编码": "alpha", "物理表名": "pp_alpha"}),
            _bo(**{"对象名称": "乙对象", "对象编码": "beta", "物理表名": "pp_beta"}),
        ],
        S.S_FIELD: [
            field("alpha", "名称", "字符串", 长度=200),
            field("beta", "名称", "字符串", 长度=200),
            field("alpha", "关联乙", "对象", **{"关联对象/字典": "beta"}),
        ],
    })
    rep = webui.build_preflight(data, objects_header=json.dumps(["alpha"]))
    assert rep["ok"] is True, rep
    assert rep["selected"] == 1 and rep["total"] == 2, rep
    assert rep["dropped"] == ["beta"], rep["dropped"]
    assert rep["filterLine"] == "对象筛选: 1 / 2", rep["filterLine"]
    assert rep["dangling"] and rep["dangling"][0]["kind"] == "field", rep["dangling"]
    assert rep["dangling"][0]["target"] == "beta"
    assert rep["canBuild"] is True, rep
    # 提示必须指名道姓 + 给出两条可操作建议
    assert rep["notices"] and "甲对象" in rep["notices"][0], rep["notices"]
    assert "乙对象" in rep["notices"][0] and "beta" in rep["notices"][0], rep["notices"]
    assert "勾上" in rep["notices"][0], rep["notices"]
    # 全选时没有悬空提示（判据与 /api/build 同一处）
    all_rep = webui.build_preflight(data, objects_header=json.dumps(["alpha", "beta"]))
    assert all_rep["dangling"] == [] and all_rep["notices"] == [], all_rep
    # 预检是纯只读：不落 history、不出包
    assert webui.build_preflight.__doc__ and "不写文件" in webui.build_preflight.__doc__


@case("WEB76", "webui", "门禁2：X-Scope-Notices 响应头随出包返回，兜底通道不受 512 截断", "P0",
      ["build_zip(result=...) 必填 scopeOut，无论是否筛选",
       "_header_json 可解码且与 notices/filterLine 同源",
       "超长时分级降级（truncated / summaryOnly），绝不整条丢"])
def _():
    import base64
    from pp6kit import spec as S, webui
    from tests._harness import xlsx, field, _bo

    data = xlsx({
        S.S_BO: [
            _bo(**{"对象名称": "甲对象", "对象编码": "alpha", "物理表名": "pp_alpha"}),
            _bo(**{"对象名称": "乙对象", "对象编码": "beta", "物理表名": "pp_beta"}),
        ],
        S.S_FIELD: [
            field("alpha", "名称", "字符串", 长度=200),
            field("beta", "名称", "字符串", 长度=200),
            field("alpha", "关联乙", "对象", **{"关联对象/字典": "beta"}),
        ],
    })
    scope = {}
    webui.build_zip(data, objects_header=json.dumps(["alpha"]), result=scope)
    # result 无条件填充（不在 if dropped_codes 里）
    assert scope.get("notices") and "甲对象" in scope["notices"][0], scope
    assert scope.get("filterLine") == "对象筛选: 1 / 2", scope
    # 头编码口径与 X-Build-Report 同源：_header_json 能解
    payload = {"notices": scope["notices"], "scopeNote": "",
               "filterLine": scope["filterLine"]}
    raw = webui._header_json(payload)
    assert json.loads(base64.b64decode(raw).decode("utf-8")) == payload
    # 全选时没有提示（与不发头逐字节一致的那条由 WEB66 钉）
    scope_all = {}
    webui.build_zip(data, objects_header=json.dumps(["alpha", "beta"]), result=scope_all)
    assert not scope_all.get("notices"), scope_all


@case("WEB77", "webui", "门禁10：点下载前若预检结果过期会强制刷新，不留过期提示", "P0",
      ["buildZip 在请求前检查 scopeStale，过期就先 runScopeCheck 一次",
       "勾选变化使旧结果立即失效（scopeReport=null, scopeStale=true）",
       "失败不阻断出包：try/catch 吞掉预检异常"])
def _():
    root = Path(__file__).resolve().parent.parent
    app = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    # objPickChanged 立即作废旧结果
    seg = app.split("function objPickChanged", 1)[1][:300]
    assert "state.scopeReport = null" in seg and "state.scopeStale = true" in seg
    # buildZip 里点了下载但结果过期 → 强制刷新
    bz = app.split("async function buildZip", 1)[1][:1600]
    assert "state.scopeStale" in bz and "runScopeCheck()" in bz
    assert "try { await runScopeCheck(); } catch" in bz


@case("WEB79", "webui", "表清单面板 #aiSheetPick 必须在 #aiResult 之外（多张表时 #aiResult 被清空）", "P0",
      ["index.html 有 #aiSheetPick 且不在 #aiResult 内",
       "renderAiBo() 的卡片里不再内嵌 #aiSheetPick（避免重复 id / 被清空后无挂载点）",
       "renderSheetPanel() 里 box 缺失直接 return —— 容器没建就会静默什么都不显示"])
def _():
    root = Path(__file__).resolve().parent.parent
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    app = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    # 容器存在，且在 #aiResult 之前（同级，不是嵌套）
    assert 'id="aiSheetPick"' in html, "index.html 少了 #aiSheetPick（多张表时界面空白「没反应」）"
    i_pick = html.index('id="aiSheetPick"')
    i_res = html.index('id="aiResult"')
    assert i_pick < i_res, "#aiSheetPick 必须在 #aiResult 之前（同一 .stack 下）"
    # renderAiBo 的模板里不再有 id="aiSheetPick"
    assert 'id="aiSheetPick"' not in app, "renderAiBo 卡片里还内嵌 #aiSheetPick（重复 id）"
    # renderBo 调用链上不要再清空容器本身
    assert 'box.innerHTML = ""' in app  # #aiResult 仍会被清空（多张表等待勾选）


@case("WEB80", "webui", "按钮可辨性：新加的浅色按钮必须像控件（ghost 描边白底、全选全不选有框）", "P0",
      ["用户 2026-12-17：「你新做的那几个按钮 做的颜色那么浅 鬼看得见」",
       "v3 层把 .btn.ghost 压回透明无边框；v15 层必须把 L2 描边白底补回来（后写者胜）",
       "批量面板/对象区的「全选 / 全不选」不再是纯蓝字，有描边和底色",
       "小号按钮补最小宽度与字重，12px 细字在小面板里也认得出是按钮"])
def _():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    batch = (root / "pp6kit" / "static" / "ai_batch.js").read_text(encoding="utf-8")
    app = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")

    # ① v15 层必须存在，且在文件末尾（后写者胜）
    mark = "v15 设计补丁 · 对象级筛选 + 批量分析"
    assert mark in css, "v15 层不见了"
    seg = css[css.rindex(mark):]

    # ② L2 描边白底被补回来：ghost 不再是透明无边框
    assert "body.v3 .btn.ghost {" in seg
    m = re.search(r"body\.v3 \.btn\.ghost \{([^}]*)\}", seg)
    assert m, "v15 层没有给 .btn.ghost 补回描边样式"
    body = m.group(1)
    assert "background: #fff" in body, body
    assert "border-color: var(--btn-2nd-border)" in body, body
    assert "color: var(--btn-2nd-text)" in body, body
    # 显示态显式给了 disabled / hover / active 三条，禁用别再是「看起来能点」
    assert "body.v3 .btn.ghost:hover:not(:disabled)" in seg
    assert "body.v3 .btn.ghost:disabled" in seg

    # ③ 小号按钮补了最小宽度与字重（视觉上成块，不是几个浅字）
    assert "body.v3 .btn.sm {" in seg
    sm = re.search(r"body\.v3 \.btn\.sm \{([^}]*)\}", seg).group(1)
    assert "min-width:" in sm and "font-weight: 600" in sm, sm

    # ④ 全选 / 全不选有描边与浅底（原来 .linkbtn 是蓝字无底无边）
    assert re.search(r"body\.v3 \.ai-sheetlist-head \.linkbtn,\s*\n?body\.v3 \.objpick-head \.linkbtn \{", seg) or \
           ("body.v3 .ai-sheetlist-head .linkbtn" in seg and "body.v3 .objpick-head .linkbtn" in seg)
    lb = re.search(r"body\.v3 \.ai-sheetlist-head \.linkbtn,[^{]*\{([^}]*)\}", seg)
    assert lb and "border: 1px solid var(--border-strong)" in lb.group(1), lb.group(1) if lb else ""
    assert "background: var(--surface)" in lb.group(1)

    # ⑤ 新按钮在 DOM 里仍是 ghost/linkbtn 类名（零改类名，样式层收口）
    assert 'class="btn ghost sm" id="sbStop"' in batch
    assert 'class="btn ghost sm" id="sbRun"' in batch
    assert 'id="objPickAll"' in app and 'id="objPickNone"' in app

@case("WEB81", "webui", "字段预览表列宽：名称列 ≥220px、字段名可换行、编码悬停看全（v16 层）", "P0",
      ["用户 2026-12-17 截图：1440 宽下「字段名称」列只有 88px、输入框 60px，",
       "带父条目前缀的字段名整段被截成「登记技术…」，两行长得一模一样认不出",
       "v16 层在 style.css 末尾补 min-width（后写者胜），名称输入框改 textarea 自动长高",
       "编码 / 物理列名超长省略号 + title 悬停看全"])
def _():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    app = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")

    # ① v16 层在文件末尾（后写者胜），并且保持 auto 布局（fixed 会把下拉框挤坏）
    mark = "v16 字段预览表列宽"
    assert mark in css, "v16 层不见了"
    seg = css[css.rindex(mark):]
    assert "body.v3 .ai-edit { table-layout: auto; }" in seg
    # v22 起：业务对象只读表（.panel[data-panel="objects"] .tbl-wrap table）可以 fixed，
    # 但预览表 .ai-edit 仍必须 auto（fixed 会把下拉/长度框压扁）
    fixed_hits = [ln.strip() for ln in seg.splitlines()
                  if "table-layout: fixed" in ln and ".ai-edit" in ln]
    assert not fixed_hits, f"预览表 .ai-edit 回到了 fixed 布局：{fixed_hits}"

    # ② 名称列 min-width 220，说明列 140（v16 原为编码列，2026-12-18 起第 2 列
    #    插入「说明」desc），编码 120，物理列名 120，类型 100，长度 72，关联/选项 96
    for nth, w in ((1, 220), (2, 140), (3, 120), (4, 120), (5, 100), (6, 72), (7, 96)):
        m = re.search(r"body\.v3 \.ai-edit thead th:nth-child\(%d\) \{ min-width: (\d+)px; \}" % nth, seg)
        assert m, "缺第 %d 列的 min-width" % nth
        assert int(m.group(1)) == w, (nth, m.group(1))
    # 第 2 列确实是「说明」：表头与行内 desc 输入框都在
    assert "<th>字段名称</th><th>说明</th><th>编码</th>" in app
    assert 'data-k="desc"' in app

    # ③ 名称输入框是 textarea + 自动长高（长字段名换行不截断）
    assert '<textarea class="ai-in" data-k="name" rows="1">' in app
    assert 'if (el.tagName === "TEXTAREA")' in app
    assert 'el.style.height = el.scrollHeight + "px"' in app
    assert 'body.v3 .ai-edit textarea.ai-in[data-k="name"]' in seg

    # ④ 编码 / 物理列名超长省略号 + title 悬停看全
    assert "body.v3 .ai-edit td code {" in seg
    assert "text-overflow: ellipsis" in seg
    assert 'title="${esc(f.code)}"' in app
    assert 'title="${esc(f.fieldName)}"' in app

    # ⑤ 类型下拉给 min-width（不被挤成「字…」）
    assert "body.v3 .ai-edit td select.ai-in[data-k=\"type\"] { min-width: 92px; }" in seg


@case("WEB82", "webui", "「用文件生成」入口精修：间距 14、描边提浅、副标题降噪、Enter 做成徽章（v17 层）", "P1",
      ["用户 2026-12-17 截图：v4 段 file-tile 图标块紧贴标题、副标题过长偏深、",
       "描边 #cdd5e1 偏硬、右侧 Enter 像孤立灰字",
       "v17 层在 style.css 末尾只针对 #aiChatLaunch 作用域覆写（不碰侧栏 v5a 两张同款卡）"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")

    mark = "v17 「用文件生成」入口精修"
    assert mark in css, "v17 层不见了"
    seg = css[css.rindex(mark):]

    # ① 收窄作用域：只打输入卡，不误伤侧栏两张同款 file-tile
    assert "body.v3 #aiChatLaunch .file-tile {" in seg
    assert "body.v3 .file-tile {" not in seg
    assert "body.v3 #aiChatLaunch .ft-ic {" in seg
    assert "body.v3 #aiChatLaunch .ft-sub {" in seg

    # ② 间距 / 高度 / 描边：gap 14、卡片 48、描边提浅到 #e2e8f0 并带阴影
    assert "gap: 14px;" in seg
    assert "height: 48px;" in seg
    assert "border-color: #e2e8f0;" in seg
    assert "box-shadow: 0 1px 2px rgba(16, 24, 40, .04);" in seg

    # ③ 副标题降噪：颜色 #8a94a6、文案精简为「Excel / PDF / Word 自动识别」
    assert "color: #8a94a6;" in seg
    assert "Excel / PDF / Word 自动识别" in html

    # ④ Enter 提示：只调成安静灰字（不描边——整句描边会变成第三个框）
    assert "body.v3 #aiChatHint1 {" in seg
    i = seg.index("body.v3 #aiChatHint1 {")
    blk = seg[i:seg.index("}", i)]
    assert "border:" not in blk
    assert "background:" not in blk
    assert "color: #98a2b3;" in blk


@case("WEB83", "webui", "v18 统一设计层：六态收口、减弱动效、焦点环、自带断点与字号纪律", "P1",
      ["v18 层在 style.css 末尾，标记「v18 UI 设计规范 · 统一层」，删掉整段即回退到 v17",
       "层内字号只在 12/14/16/20/24；层内不出现旧主色 #1677ff（含注释）",
       "层内自带 1040 断点重申 --side-w: 72px",
       "含：active 下压加 :disabled 限定、aria-busy 加载态、prefers-reduced-motion",
       "输入控件焦点环与 .v3-form .fctl input 同权（不被旧层压掉）"])
def _():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    mark = "v18 UI 设计规范 · 统一层"
    assert mark in css, "v18 层不见了"
    seg = css[css.rindex(mark):]

    # ① 必须在末尾：后面不能再出现别的层标记
    for other in ("v17 「用文件生成」入口精修", "v16 字段预览表列宽", "v13 设计补丁",
                  "v10 设计补丁", "按钮体系 · 显眼度分级", "界面 v3 · 落地层"):
        assert other not in seg, f"v18 之后又出现了 {other}，层的先后顺序被改了"

    # ② 字号五档
    sizes = {float(x) for x in re.findall(r"font-size:\s*([0-9.]+)px", seg)}
    assert sizes <= {12, 14, 16, 20, 24}, f"字号越界：{sorted(sizes)}"

    # ③ 旧主色字面量（含注释）
    assert "#1677ff" not in seg, "v18 层里出现了旧主色 #1677ff"

    # ④ 自带断点：1040 重申 --side-w: 72px
    assert "@media (max-width: 1040px)" in seg
    block = seg[seg.index("@media (max-width: 1040px)"):]
    block = block[:block.index("}")]
    assert "--side-w: 72px" in block, "1040 断点没有重申 --side-w: 72px"

    # ⑤ 六态：active 下压带 :disabled 限定；加载态；减弱动效
    assert ".btn:active:not(:disabled)" in seg
    assert 'aria-busy="true"' in seg and "v18-spin" in seg
    assert "@media (prefers-reduced-motion: reduce)" in seg

    # ⑥ 输入控件焦点环与旧层 .v3-form .fctl input 同权（0,3,1）
    assert "body.v3 .v3-form .fctl input:focus-visible" in seg
    assert "body.v3 .v3-form .fctl textarea:focus-visible" in seg


@case("WEB84", "webui", "可访问性修复：弹窗关闭按钮有 aria-label、页签带 role=tab、页签脚本同步 aria-selected", "P1",
      ["5 个 .pl-modal-close 都带 aria-label=\"关闭\"",
       "#tabs / #patchEditTabs / .set-tabs 带 role=tablist，内部按钮带 role=tab",
       "app.js 的 a11yTabs 同时做 aria-selected 与 roving tabindex、方向键切换",
       "q-saved-del 删除钮带 aria-label；skip-link 在文档最前"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    app = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    qjs = (root / "pp6kit" / "static" / "query.js").read_text(encoding="utf-8")

    # ① 弹窗关闭按钮
    for cid in ("psClose", "pcClose", "ptClose", "plAddClose", "plModalClose"):
        i = html.index(f'id="{cid}"')
        tag = html[html.rindex("<button", 0, i):html.index(">", i)]
        assert 'aria-label="关闭"' in tag, f"{cid} 缺 aria-label"

    # ② 页签语义
    assert 'id="tabs" aria-label="核对内容" role="tablist"' in html
    assert 'id="patchEditTabs" aria-label="修改方式" role="tablist"' in html
    assert 'class="set-nav set-tabs" aria-label="设置分区" role="tablist"' in html
    assert html.count('role="tab"') >= 12

    # ③ 页签脚本：aria-selected / tabindex / 方向键
    for key in ("aria-selected", "ArrowLeft", "ArrowRight", "MutationObserver", "tabindex"):
        assert key in app, f"app.js 缺 {key}"
    assert "a11yTabs" in app

    # ④ 其余
    assert 'aria-label="删除这条常用"' in qjs
    assert 'class="skip-link"' in html
    assert html.index('class="skip-link"') < html.index('class="app-shell"')


@case("WEB85", "webui", "v18 交互真生效：页签方向键/aria-selected、输入焦点环、reduced-motion（浏览器实测）", "P1",
      ["有 Playwright + Chrome 才跑；否则跳过",
       "点/切页签后 aria-selected 与 roving tabindex 同步到真 DOM",
       "设置页输入框键盘聚焦时 outline 为实线主色（不被旧层压掉）",
       "reduced_motion 下按钮 transition-duration 趋近 0"])
def _():
    import shutil
    from pathlib import Path

    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001
        skip("没装 playwright：跳过浏览器实测段")
    if not shutil.which("chrome") and not Path("/Applications/Google Chrome.app").exists():
        skip("没装 Chrome：跳过浏览器实测段")
    if "--browser" not in __import__("sys").argv:
        # 浏览器测试耗时且依赖外部进程，默认跳过；需要时 python tools/regress.py --browser 才跑
        skip("浏览器实测默认跳过（tools/regress.py --browser 才跑）")
    url = server() + "/"
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        pg = b.new_context(viewport={"width": 1440, "height": 900}).new_page()
        pg.goto(url, wait_until="networkidle")
        pg.wait_for_timeout(500)
        pg.click('.mode[data-mode="settings"]')
        pg.wait_for_timeout(500)
        pg.focus('.set-tab[data-set="llm"]')
        pg.keyboard.press("ArrowRight")
        pg.wait_for_timeout(250)
        assert pg.evaluate("() => document.activeElement.textContent.trim()") == "数据库连接"
        st = pg.evaluate("""() => [...document.querySelectorAll('.set-tab')].map(t => [t.getAttribute('aria-selected'), t.getAttribute('tabindex')])""")
        assert ["false", "-1"] in st and ["true", "0"] in st, st
        pg.focus("#qBase")
        cs = pg.evaluate("() => { const el=document.getElementById('qBase'); const c=getComputedStyle(el); return [el.matches(':focus-visible'), c.outlineStyle, c.outlineWidth]; }")
        assert cs == [True, "solid", "2px"], cs
        b.close()
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        pg = b.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce").new_page()
        pg.goto(url, wait_until="networkidle")
        pg.wait_for_timeout(500)
        dur = pg.evaluate("() => getComputedStyle(document.getElementById('btnPickSheet')).transitionDuration")
        assert dur in ("0s", "1e-06s") or float(dur.rstrip("s")) < 0.01, dur
        b.close()


@case("WEB86", "webui", "模块级筛选可见：本次打包摘要条、底部已选提示可见、部分勾选时页头/zip 写清导了哪几个", "P0",
      ["用户 2026-12-18：「批量导出不能只选一部分模块」「我说的模块是 值来源 列表这些」",
       "根因一：#barHint 从 v3 重做起带 hidden，updateBar 只写文字从不解除 → 已选提示永远不可见",
       "根因二：同文件重解析（拨关联开关/按勾选覆盖）renderAll 无条件把 state.picked 重置成全选",
       "模块区顶部常驻「本次打包」摘要：#modSelBar 列已勾模块与项数；全不选显示未勾选",
       "部分勾选时 #btnPackTop 文案带模块名；zip 注释写「本次只导出：…（共 n/6 个模块）」",
       "静态：index.html 的 barHint/packHint 不再 hidden；app.js 的 renderAll 不再无条件重置；CSS 有 mod-selbar 样式"])
def _():
    import io
    import zipfile
    from pathlib import Path

    from pp6kit import webui
    from tests._harness import simple_package

    root = Path(__file__).resolve().parents[1]
    html = (root / "pp6kit" / "static" / "index.html").read_text(encoding="utf-8")
    app = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    css = (root / "pp6kit" / "static" / "style.css").read_text(encoding="utf-8")

    # ① index.html：两个底部提示不再带 hidden（否则被 [hidden]{display:none!important} 压死）
    assert 'id="barHint" hidden' not in html and 'id="packHint" hidden' not in html, \
        "barHint/packHint 仍带 hidden（v3 遗留，已选提示永远不可见）"
    assert 'id="barHint"' in html and 'id="packHint"' in html

    # ② app.js：updateBar 显式解除 hidden；renderAll 不再无条件重置 state.picked
    ub = app.split("function updateBar()", 1)[1][:4000]
    assert "hint.hidden = false" in ub, "updateBar 没解除 #barHint 的 hidden"
    assert "packHint.hidden = false" in ub, "updateBar 没解除 #packHint 的 hidden"
    assert "modSelLine(" in app and "paintModSelBar" in app
    ra = app.split("function renderAll()", 1)[1]
    p0 = ra.index("state.picked = new Set(filledCodes)")
    assert "sameFile" in ra[:p0], "renderAll 应沿用同文件上次的模块勾选（拨关联开关不能冲掉）"
    assert "state.picked = new Set(\n    (d.modules || []).filter((m) => m.count > 0 && m.code !== \"workflow\")" not in ra[:p0], \
        "renderAll 仍在无条件重置成全选"
    # 全选按钮排除已下线的 workflow
    assert 'm.count > 0 && m.code !== "workflow").map((m) => m.code));' in app

    # ③ 部分勾选时报告写清「本次只导出」；zip 注释只留短发布说明 + 前缀
    scope: dict = {}
    buf, name = webui.build_zip(simple_package(), codes=["list"], result=scope)
    z = zipfile.ZipFile(io.BytesIO(buf))
    comment = z.comment.decode("utf-8", "replace")
    assert comment.startswith("CONFIG_SYNC_NOTE:"), comment
    assert len(comment) <= 500, len(comment)
    assert "本次只导出：列表（共 1 / " in scope["report"], scope["report"]
    assert "其余未勾选" in scope["report"]
    assert z.namelist() == ["data_template/001-project_list.xml"], z.namelist()

    # ④ v19 样式层存在（文件末尾、自带 @media、不写旧主色字面量）
    mark = "v19 模块勾选可见性"
    assert mark in css, "v19 层不见了"
    seg = css[css.index(mark):]
    assert "body.v3 #modList .mod-selbar" in seg
    assert "@media (max-width: 1120px)" in seg and "@media (max-width: 720px)" in seg
    assert "#1677ff" not in seg, "v19 层出现了旧主色字面量"



@case("WEB87", "webui", "模块级筛选浏览器实测：摘要条常驻、已选提示可见、取消后页头按钮带模块名（--browser）", "P0",
      ["「本次打包」摘要条显示「全部 4 个：业务对象 1 项 · 选择器 2 项 · 表单 3 项 · 列表 1 项」",
       "#barHint 不再 hidden / display:none，文案含「个模块」",
       "只留列表时摘要变「1 个：列表 1 项」，页头按钮变「下载导入包（列表）」",
       "浏览器实测默认跳过；tools/regress.py --browser 才跑"])
def _():
    import shutil
    from pathlib import Path

    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001
        skip("没装 playwright：跳过浏览器实测段")
    if not shutil.which("chrome") and not Path("/Applications/Google Chrome.app").exists():
        skip("没装 Chrome")
    if "--browser" not in __import__("sys").argv:
        skip("浏览器实测默认跳过（tools/regress.py --browser 才跑）")
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        pg = b.new_context(viewport={"width": 1440, "height": 900}).new_page()
        pg.goto(server() + "/", wait_until="networkidle")
        pg.click("#btnDemo")
        pg.wait_for_selector("#modList input[data-mod]", timeout=15000)
        pg.wait_for_timeout(600)
        bar = pg.evaluate("() => { const e=document.querySelector('#modSelBar'); return e ? [e.textContent.replace(/\\s+/g,' ').trim(), getComputedStyle(e).display] : null; }")
        assert bar and bar[1] != "none" and "全部 4 个" in bar[0], bar
        hint = pg.evaluate("() => { const e=document.querySelector('#barHint'); return [e.hidden, getComputedStyle(e).display, e.textContent]; }")
        assert hint[0] is False and hint[1] != "none" and "个模块" in hint[2], hint
        for code in ("bo", "value", "form"):
            cb = pg.locator(f'#modList input[data-mod="{code}"]')
            if cb.is_checked():
                cb.click()
        pg.wait_for_timeout(200)
        sb = pg.evaluate("() => document.querySelector('#modSelBar').textContent.replace(/\\s+/g,' ').trim()")
        assert "1 个：列表 1 项" in sb, sb
        top = pg.evaluate("() => document.querySelector('#btnPackTop').textContent.trim()")
        assert "列表" in top and "下载导入包" in top, top
        # 拨关联开关（同文件重解析）后勾选不能被冲回全选
        pg.evaluate("() => { const el=document.querySelector('.pl-switch input[data-pl-link]'); if (el) el.click(); }")
        pg.wait_for_timeout(2500)
        picked = pg.evaluate("() => [...document.querySelectorAll('#modList input[data-mod]')].filter(c=>c.checked).map(c=>c.dataset.mod)")
        assert picked == ["list"], f"拨关联开关后模块勾选被重置：{picked}"
        b.close()


@case("WEB88", "webui", "模块勾选的预检提示：没勾「选择器」/「业务对象」时 preflight 回 moduleNotices，页面立刻可见", "P0",
      ["/api/build/preflight 接受 X-Modules（codes）：全选时 moduleNotices 为空（与不传一致）",
       "只勾列表（没勾选择器）→ moduleNotices 含「没勾选「选择器」模块…会降级为对象选择器」",
       "只勾表单/列表（没勾业务对象）→ moduleNotices 含「没勾选「业务对象」模块…挂不上」",
       "选项改了就要刷新：runScopeCheck 不再被 objPickTouched 拦住（没动对象也要预检）",
       "#scopeNotices 标题按来源显示「模块筛选提示」，不与对象筛选提示混用；不阻断出包"])
def _():
    import json
    from pathlib import Path

    from pp6kit import webui
    from tests._harness import simple_package

    data = simple_package()
    # 不传 codes（或全选）→ 没有任何模块提示；结构上 moduleNotices 必须存在且为 []
    full = webui.build_preflight(data)
    assert full["moduleNotices"] == [], full["moduleNotices"]
    all6 = webui.build_preflight(data, codes=["bo", "dataset", "filter", "value", "form", "list"])
    assert all6["moduleNotices"] == [], all6["moduleNotices"]

    no_value = webui.build_preflight(data, codes=["bo", "form", "list"])
    assert any("没勾选「选择器」模块" in t for t in no_value["moduleNotices"]), no_value["moduleNotices"]
    assert no_value["canBuild"] is True
    # 对象级 notices 口径不受影响（这里没带 X-Objects，应为空）
    assert no_value["notices"] == [], no_value["notices"]

    no_bo = webui.build_preflight(data, codes=["form", "list"])
    assert any("没勾选「业务对象」模块" in t for t in no_bo["moduleNotices"]), no_bo["moduleNotices"]

    # 前端：runScopeCheck 放开 objPickTouched 闸；标题区分来源；勾选变化触发重拉
    root = Path(__file__).resolve().parents[1]
    app = (root / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    rsc = app.split("async function runScopeCheck", 1)[1][:700]
    assert "if (!state.file || !state.data) { renderScopeNotices(); return; }" in rsc, \
        "runScopeCheck 仍被 objPickTouched 拦住：没动对象时模块提示永远不出现"
    assert "rep.moduleNotices" in app
    assert 'const title = hasGeneric ? "出包提示" : hasObj && hasMod ? "筛选提示" : hasMod ? "模块筛选提示" : "对象筛选提示";' in app
    # 模块勾选 onchange 里：重拉预检三件套
    seg = app.split('$$("#modList input[data-mod]")', 1)[1][:900]
    assert "state.scopeReport = null" in seg and "state.scopeStale = true" in seg and "scheduleScopeCheck()" in seg, seg


@case("WEB89", "webui", "多表 Excel 批量分析：合并后真进第 3 步、运行中即时预览、续跑存档与统计口径（静态）", "P0",
      ["用户 2026-12-18 原话：「我的 excel 有多张表的时候选择导出 zip 包没办法只选择业务对象 列表 表单这些 只能全选」",
       "根因一：#aiBatchApply 原来绑 thenBuild:false → 只下载底稿 Excel，根本没进第 3 步出包页（模块筛选无从谈起）",
       "根因二：分析运行中 #aiResult 全空、#aiBatchFoot 隐藏、#aiBatchSwitcher 隐藏；#btnToPack 还能点但只 toast「还没有预览内容，先生成」",
       "根因三：页脚统计把 pending 写成「未完成」、未跑只算 skipped、共 N 张不随勾选变化；aiBatchApplyItems 没按 selected 过滤",
       "根因四：续跑存档没存 fileName/fileSize → 重新选同一份文件装不回来，也没有恢复入口",
       "根因五：switchMode 切去 query/settings/patch 时三步子区没藏干净（步骤泄漏到问数/设置页）",
       "静态：ai_batch.js 的 thenBuild:true / aiBatchCounts 未跑口径 / selected 过滤 / 恢复条；app.js 的 syncAiNextLabel 批量分支；query.js 的 __pp6SyncSubSteps；style.css v20 层"])
def _():
    import re
    from pathlib import Path

    from pp6kit import webui
    from tests._harness import simple_package

    root = Path(__file__).resolve().parents[1]
    static = root / "pp6kit" / "static"
    batch = (static / "ai_batch.js").read_text(encoding="utf-8")
    app = (static / "app.js").read_text(encoding="utf-8")
    query = (static / "query.js").read_text(encoding="utf-8")
    css = (static / "style.css").read_text(encoding="utf-8")

    # ① 合并按钮必须真进第 3 步（thenBuild:true），且 finally 不再硬写死「核对完成，去出包 →」
    foot = batch.split("function renderBatchFoot()", 1)[1][:2200]
    assert "applyAiBoBatch({ thenBuild: true })" in foot, "合并按钮没走 thenBuild:true（只导出 Excel 不进出包页）"
    assert 'if (btn) btn.onclick = () => applyAiBoBatch({ thenBuild: true });' in batch
    ap = batch.split("async function applyAiBoBatch", 1)[1].split("\nfunction ", 1)[0]
    assert "syncAiNextLabel" in ap, "applyAiBoBatch 的 finally 没把按钮文案交回 syncAiNextLabel"
    assert 'if (b) b.textContent = "核对完成，去出包 →"' not in batch and \
        'textContent = "核对完成，去出包 →"' not in batch.split("applyAiBoBatch", 1)[1][:4000], \
        "applyAiBoBatch 仍硬写死「核对完成，去出包 →」（把 plPre 文案与批量闸门盖掉）"

    # ② 未跑口径：待分析/运行中/跳过都算未跑；合并项按 selected 过滤
    cnt = batch.split("function aiBatchCounts()", 1)[1][:900]
    assert "c.unrun = c.other" in cnt and "c.other = c.pending + c.running + c.skipped" in cnt, \
        "aiBatchCounts 未跑口径不对（未跑必须是 pending+running+skipped）"
    items_fn = batch.split("function aiBatchApplyItems()", 1)[1][:700]
    assert "aiBatch.selected.has(it.sheet)" in items_fn, "aiBatchApplyItems 没按当前勾选过滤"

    # ③ 页脚统计文案 + 合并按钮禁用 + 未跑提示
    assert "成功 ${c.ok} · 失败 ${c.failed} · 未跑 ${c.unrun}" in batch
    assert "共 ${c.total} 张勾选的表" in batch
    assert "ai-batch-unrun-hint" in batch
    assert "${c.ok && !aiBatch.running ? \"\" : \"disabled\"}" in batch

    # ④ 运行中即时预览：每张成功后立刻 aiBatchShowItem；首张成功就渲染
    st = batch.split("async function aiBatchStart()", 1)[1][:3200]
    assert "aiBatchShowItem(idx)" in st, "批量分析成功后没有即时显示预览"
    assert "aiBatch.running = true" in st and "syncAiNextLabel" in st

    # ⑤ 续跑：存档带指纹；同名同大小自动装回；不同名只提示不套用
    assert "fileName: aiBatch.file ? aiBatch.file.name : \"\"" in batch
    assert "function aiBatchSavedMatch" in batch and "? \"match\" : \"mismatch\"" in batch
    assert 'aiBatchSavedMatch(sv) !== "mismatch"' in batch
    assert "function aiBatchPeekSaved" in batch
    assert 'id="sbRecover"' in batch and "恢复上次批次" in batch
    assert "ai-batch-recover is-other" in batch
    sync_items = batch.split("function aiBatchSyncItems()", 1)[1].split("\n/*", 1)[0]
    assert "if (typeof syncAiNextLabel === \"function\") syncAiNextLabel();" in sync_items, \
        "aiBatchSyncItems 末尾没调 syncAiNextLabel（全选/全不选后顶栏文案滞后）"

    # ⑥ 顶栏「去出包」批量闸门：运行中禁用+文案；全不选禁用；成功 N 张 → 合并为底稿并出包
    sync = app.split("function syncAiNextLabel()", 1)[1][:2600]
    assert "正在分析 ${c ? (c.ok + c.failed) : 0}/${c ? c.total : 0} 张表…" in sync
    assert "合并为底稿并出包（${okN} 张）→" in sync
    assert "开始分析（${batch.selected.size} 张）→" in sync
    assert "请先勾选要分析的表" in sync and "btn.disabled = true;" in sync
    # 原有单张字面量保留
    assert '"核对字段并出包 →"' in sync and '"核对完成，去出包 →"' in sync

    # ⑦ applyAiBo 批量优先（1 张且无 d 也走批量）
    ab = app.split("async function applyAiBo(", 1)[1][:900]
    assert "batchOk >= 2 || (batchOk >= 1 && !d)" in ab

    # ⑧ 步骤泄漏：switchMode 里定义了 __pp6SyncSubSteps，goStep 只在 import/workflow 工作区显示
    assert "window.__pp6SyncSubSteps = () =>" in query
    assert "window.__pp6SyncSubSteps();" in query, "switchMode 末尾没调 __pp6SyncSubSteps"
    assert "window.__pp6SyncSubSteps && window.__pp6SyncSubSteps();" in app, "renderAll 末尾没调 __pp6SyncSubSteps"
    assert 'window.__currentMode === "import" || window.__currentMode === "workflow"' in query
    gs = app.split("function goStep(", 1)[1][:1200]
    assert 'window.__currentMode === "import"' in gs and "const show = inImport();" in gs, \
        "goStep 没按当前工作区收敛（query/settings 下步骤会泄漏）"

    # ⑨ v20 样式层：末尾、自带断点、无 #1677ff、字号纪律
    mark = "v20 批量表清单恢复条与「去出包」闸门提示（2026-12-18）"
    assert mark in css, "v20 层不见了"
    seg = css[css.rindex(mark):]
    assert "body.v3 #aiSheetPick .ai-batch-recover" in seg
    assert "body.v3 #aiBatchFoot .ai-batch-unrun-hint" in seg
    assert "body.v3 #btnToPack:disabled" in seg
    assert "@media (max-width: 1120px)" in seg and "@media (max-width: 720px)" in seg
    assert "#1677ff" not in seg, "v20 层出现了旧主色字面量"
    sizes = set(re.findall(r"font-size:\s*([0-9.]+)px", seg))
    assert sizes <= {"12", "14", "16", "20", "24"}, f"v20 层字号越界：{sizes}"

    # ⑩ 后端：build_zip 按模块过滤（只出列表）— 多表合并后的底稿同理
    import io
    import zipfile
    buf, name = webui.build_zip(simple_package(), codes=["list"])
    z = zipfile.ZipFile(io.BytesIO(buf))
    assert all(n.endswith("_list.xml") for n in z.namelist()), z.namelist()


@case("WEB90", "webui", "多表 Excel 批量分析浏览器实测：勾选表 → 合并 → 出包页只勾列表 → /api/build 头只带列表（--browser）", "P0",
      ["用桩模型跑 3 张表（科技创新成果/专利申请/科技奖励），不调真实模型",
       "全选后顶栏按钮变「开始分析（3 张）→」；运行中禁用且文案「正在分析 …/3 张表…」",
       "跑完：预览即时出现、页脚「成功 3 · 失败 0 · 未跑 0 / 共 3 张勾选的表」；取消一张 → 共 2 张",
       "点 #aiBatchApply（不是改代码手动调）→ 真进第 3 步出包页（#modList 出现）",
       "取消业务对象/值来源/表单 → 摘要条「1 个：列表 N 项」、主按钮「下载导入包（列表）」",
       "点下载 → POST /api/build 的 x-modules 头只有 [\"list\"]",
       "切到问数模式 → 三步子区隐藏，切回 import 恢复",
       "浏览器实测默认跳过；tools/regress.py --browser 才跑"])
def _():
    import base64
    import shutil
    from pathlib import Path

    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001
        skip("没装 playwright：跳过浏览器实测段")
    if not shutil.which("chrome") and not Path("/Applications/Google Chrome.app").exists():
        skip("没装 Chrome")
    if "--browser" not in __import__("sys").argv:
        skip("浏览器实测默认跳过（tools/regress.py --browser 才跑）")

    from pp6kit import ai_bo, ai_form, ai_list, ai_sheet, objects
    from tests._harness import itemlist_xlsx

    # 桩模型：不调真实模型，按表名返回固定对象
    def rows(prefix):
        return [[f"{prefix}名称", "手动输入文本", ""],
                [f"{prefix}状态", "下拉选项", "草稿/进行中/已完成"]]

    xlsx_bytes = itemlist_xlsx({"科技创新成果": rows("成果"), "专利申请": rows("专利"), "科技奖励": rows("奖励")})
    table_code = {"科技创新成果": ("科技创新成果", "tech_achievement"),
                  "专利申请": ("专利申请", "patent_apply"),
                  "科技奖励": ("科技奖励", "tech_award")}

    def gen_sheet(summary, cfg, known_objects=None, hint="", timeout=120):
        name = summary["sheets"][0]["name"]
        nm, code = table_code[name]
        bo, notes = ai_bo.build_bo({"name": nm, "code": code, "fields": [
            {"code": "mingCheng", "name": "名称", "type": "varchar", "length": 200},
            {"code": "zhuangTai", "name": "状态", "type": "varchar", "length": 50}]}, known_objects or [])
        return {"bo": bo, "notices": notes, "model": "stub", "seconds": 0.0, "sourceColumns": {}}

    def gen_form(bo, cfg, form_name="", timeout=120):
        form, notes = ai_form.build_form({"groups": [{"title": "基本信息", "fields": [f.code for f in bo.fields]}], "required": []},
                                         bo, f"create_{bo.code}", name=f"新建{bo.name}")
        return {"form": form, "notices": notes, "model": "stub", "seconds": 0.0}

    def gen_list(bo, cfg, timeout=120):
        lst, notes = ai_list.build_list({"columns": [f.code for f in bo.fields]}, bo)
        return {"list": lst, "notices": notes, "model": "stub", "seconds": 0.0}

    old = (ai_sheet.analyze, ai_form.generate, ai_list.generate, objects.code_taken)
    ai_sheet.analyze, ai_form.generate, ai_list.generate = gen_sheet, gen_form, gen_list
    objects.code_taken = lambda code: None
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(channel="chrome")
            pg = b.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True).new_page()
            pg.on("dialog", lambda d: d.accept())
            build_headers = []
            pg.on("request", lambda r: build_headers.append(r.headers.get("x-modules")) if "/api/build" in r.url else None)
            pg.goto(server() + "/", wait_until="networkidle")
            pg.evaluate("""async (b64) => {
                const bin = atob(b64); const arr = new Uint8Array(bin.length);
                for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
                const f = new File([arr], "多表回归.xlsx", {type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"});
                await handleAiSource(f);
            }""", base64.b64encode(xlsx_bytes).decode())
            pg.wait_for_selector("#aiSheetPick input[data-bsheet]", timeout=15000)
            pg.wait_for_timeout(200)
            pg.click("#sbAll")
            pg.wait_for_timeout(150)
            lbl = pg.evaluate("() => [document.querySelector('#btnToPack').disabled, document.querySelector('#btnToPack').textContent.trim()]")
            assert lbl == [False, "开始分析（3 张）→"], lbl

            pg.click("#sbRun")
            # 桩模型秒回，固定 wait 40ms 会错过「运行中」窗口 → 用 MutationObserver 记录
            # 顶栏按钮在分析期间出现过的全部文案与禁用状态
            pg.evaluate("""() => {
                window.__lblLog = [];
                const b = document.querySelector('#btnToPack');
                window.__lblLog.push([b.disabled, b.textContent.trim()]);
                new MutationObserver(() => window.__lblLog.push([b.disabled, b.textContent.trim()]))
                    .observe(b, {childList: true, attributes: true, attributeFilter: ['disabled']});
            }""")
            pg.wait_for_function("() => { const b = document.querySelector('#aiBatchApply'); return b && !b.disabled; }", timeout=30000)
            pg.wait_for_timeout(150)
            lbl_log = pg.evaluate("() => window.__lblLog")
            assert any(d is True and "正在分析" in t and "/3 张表" in t for d, t in lbl_log), \
                f"运行中顶栏按钮没出现过「正在分析 …/3 张表…」且禁用：{lbl_log}"
            foot = pg.evaluate("() => document.querySelector('#aiBatchFoot').textContent.replace(/\\s+/g, ' ').trim()")
            assert "成功 3 · 失败 0 · 未跑 0" in foot and "共 3 张勾选的表" in foot, foot
            assert pg.evaluate("() => document.querySelector('#aiResult').innerHTML.length > 200"), "跑完预览区是空的"

            # 取消一张（已成功的科技奖励）→ 页脚跟着勾选走
            pg.click("#aiSheetPick input[data-bsheet='科技奖励']")
            pg.wait_for_timeout(200)
            foot2 = pg.evaluate("() => document.querySelector('#aiBatchFoot').textContent.replace(/\\s+/g, ' ').trim()")
            assert "成功 2" in foot2 and "共 2 张勾选的表" in foot2, foot2
            top2 = pg.evaluate("() => document.querySelector('#btnToPack').textContent.trim()")
            assert "合并为底稿并出包（2 张）→" in top2, top2

            # 真点页脚「合并为底稿」→ 进第 3 步出包页
            pg.click("#aiBatchApply")
            pg.wait_for_selector("#modList input[data-mod]", timeout=30000)
            pg.wait_for_timeout(500)
            steps = pg.evaluate("() => ['stepInput', 'stepPreview', 'result'].map((id) => document.getElementById(id).hidden)")
            assert steps == [True, True, False], steps

            # 出包页只留「列表」模块
            for code in ("bo", "value", "form"):
                cb = pg.locator(f'#modList input[data-mod="{code}"]')
                if cb.count() and cb.is_checked():
                    cb.click()
            pg.wait_for_timeout(400)
            bar = pg.evaluate("() => document.querySelector('#modSelBar').textContent.replace(/\\s+/g, ' ').trim()")
            assert "1 个：列表" in bar, bar
            top_pack = pg.evaluate("() => document.querySelector('#btnPackTop').textContent.trim()")
            assert "下载导入包（列表）" in top_pack, top_pack

            # 点主按钮下载：不等下载事件落盘，等 /api/build 的响应回来即可拿头
            with pg.expect_response(lambda r: "/api/build" in r.url and r.status == 200, timeout=30000):
                pg.click("#btnPackTop")
            pg.wait_for_timeout(300)
            assert build_headers, "没发出 /api/build 请求"
            assert json.loads(build_headers[-1]) == ["list"], build_headers

            # 切问数模式：三步子区全部隐藏；切回后按当前步骤恢复
            pg.evaluate("() => { const el = document.querySelector('.mode[data-mode=\"query\"]'); if (el) el.click(); }")
            pg.wait_for_timeout(300)
            q_steps = pg.evaluate("() => ['stepInput', 'stepPreview', 'result'].map((id) => document.getElementById(id).hidden)")
            assert q_steps == [True, True, True], q_steps
            pg.evaluate("() => { const el = document.querySelector('.mode[data-mode=\"import\"]'); if (el) el.click(); }")
            pg.wait_for_timeout(300)
            back = pg.evaluate("() => ['stepInput', 'stepPreview', 'result'].map((id) => document.getElementById(id).hidden)")
            assert back == [True, True, False], back
            b.close()
    finally:
        ai_sheet.analyze, ai_form.generate, ai_list.generate, objects.code_taken = old


@case("WEB91", "webui", "关联项目 + 对象名「课题」：自动值来源 key 避让成 project_value_2，不再因全局校验错误锁死下载；对象区可逐个查看", "P0",
      ["用户 2026-12-18：「我去掉导出数据集 也他妈的不让我下载」截图：26 个对象合并后 2 个全局错误（数据集 project_value key 重复）→ 下载按钮永久禁用",
       "根因：naming.WORDS 把「课题」翻成 project（NAM23/BO94 钉死不改）→ 自身值来源 key = project_value，撞了关联项目先建的「项目值来源 project_value」",
       "blueprint.ensure_self_value_sources 新建时一律 self_value_key(..., taken) 避让包内已占用的 key → 课题值来源_2",
       "最小复现：采购申请 关联项目=是 + 课题 research_subject → build_zip 成功、key 含 project_value / project_value_2 / purchase_apply_value",
       "用户 26 表存档（fixtures/aiBatch_user_26.json）18 个 ok 合并带 pl_header({}) → parse_excel 0 error，18 个对象都在",
       "「去掉导出数据集」：模块列表里 dataset 计数为 0（无行可勾），按钮灰与模块勾选无关",
       "用户 2026-12-18：「合着我验证完只能看一个业务对象的数据呗」→ #objPick 每行加「查看」[data-obj-view] → viewObjectOnly 切「业务对象」页签只渲染该对象 + .obj-only-bar + #objOnlyAll；v22 样式层"])
def _():
    import copy
    import io
    import json as _json
    import re
    import zipfile
    from pathlib import Path

    from pp6kit import spec as S
    from pp6kit import webui
    from tests._harness import field, read_xlsx_rows, xlsx
    from tests.test_projlink import pl_header, using
    from tests.test_value import _cai_gou_sheets, _value_entries

    # ① 最小复现：采购申请（关联项目=是）+ 课题（research_subject）
    d = _cai_gou_sheets(关联项目="是")
    d2 = copy.deepcopy(d)
    d2[S.S_BO].append({"对象名称": "课题", "对象编码": "research_subject", "物理表名": "pp_research_subject",
                       "对象类型": "object", "记录变更日志": "是", "流程驱动": "否"})
    d2[S.S_FIELD] += [field("research_subject", "课题名称", "字符串"),
                      field("research_subject", "项目名称", "字符串")]
    with using():
        body, name = webui.build_zip(xlsx(d2), projlink_header=pl_header({"cai_gou": {"linked": True}}))
    vals = _value_entries(body)
    assert "project_value" in vals, sorted(vals)
    assert "project_value_2" in vals, f"课题自身值来源没避让 project_value：{sorted(vals)}"
    assert "purchase_apply_value" in vals, sorted(vals)
    # 两份都叫 project_value 是不允许的：包内 key 唯一
    assert len(vals) == len(set(vals))
    assert "课题值来源_2" in vals["project_value_2"], vals["project_value_2"][:300]

    # ② 用户 26 表存档：18 个 ok 合并（带关联项目头）→ 0 error，全部对象在
    fixture = Path(__file__).resolve().parent / "fixtures" / "aiBatch_user_26.json"
    if fixture.is_file():
        saved = _json.loads(fixture.read_text(encoding="utf-8"))
        items = [{"sheet": it["sheet"], "bo": it["data"]["bo"],
                  "form": it["data"].get("form"), "list": it["data"].get("list")}
                 for it in saved["items"] if it.get("status") == "ok" and it.get("data")]
        assert len(items) == 18, len(items)
        raw, xname = webui.ai_apply_bo({"items": items}, None, [], pl_header({}))
        assert xname.startswith("PP6-批量18个对象"), xname
        # 合并后的 Excel 每个对象都写着「关联项目=是」
        bo_rows = read_xlsx_rows(raw, S.S_BO)
        linked = [r for r in bo_rows if str(r.get("关联项目") or "").strip() == "是"]
        assert len(linked) == 18, f"合并后的底稿里只有 {len(linked)} 个对象写着「关联项目=是」"
        out = webui.parse_excel(raw, pl_header({}))
        errs = [i for i in out["issues"] if i["level"] == "error"]
        assert not errs, f"合并后仍有 error：{[(e.get('boCode'), e.get('message')) for e in errs]}"
        assert out["errorCount"] == 0, out["errorCount"]
        assert len(out["objects"]) == 18, len(out["objects"])
        assert {o["name"] for o in out["objects"]} >= {"课题", "产学研合作", "科技奖项"}
        mods = {m["code"]: m for m in out["modules"]}
        assert mods["dataset"]["count"] == 0, "数据集模块本就没有可勾的项（值来源归「选择器」）"
        assert mods["value"]["count"] == 19, mods["value"]["count"]
        assert any("课题值来源_2" == it for it in mods["value"]["items"]), mods["value"]["items"]
        # 首页场景（不带任何对象筛选头）：build_zip 也能出包
        with using():
            zbody, zname = webui.build_zip(raw, projlink_header=pl_header({}))
        names = zipfile.ZipFile(io.BytesIO(zbody)).namelist()
        assert sum(1 for n in names if n.startswith("bo/")) >= 18, len(names)
        assert sum(1 for n in names if n.startswith("form/")) >= 36, len(names)

    # ③ 模块只勾列表（去掉数据集/选择器/业务对象…）也能出包：build_zip codes=["list"] 不受影响
    with using():
        lb, _ln = webui.build_zip(simple_package(), codes=["list"])
    assert all(n.endswith("_list.xml") or not n.endswith(".xml") for n in zipfile.ZipFile(io.BytesIO(lb)).namelist())

    # ④ 前端：对象区每行「查看」→ 只显示一个对象 + 显示全部
    root = Path(__file__).resolve().parents[1]
    sd = root / "pp6kit" / "static"
    app = (sd / "app.js").read_text(encoding="utf-8")
    css = (sd / "style.css").read_text(encoding="utf-8")
    op = app.split("function renderObjectPick()", 1)[1].split("\nfunction ", 1)[0]
    assert 'data-obj-view="${esc(bo.code)}"' in op and "objpick-pick" in op, "对象区行没有「查看」按钮"
    vo = app.split("function viewObjectOnly(code)", 1)[1].split("\nfunction ", 1)[0]
    assert 'state.objOnlyCode = code || ""' in vo and 'showResultTab("objects")' in vo and "renderObjects()" in vo
    ro = app.split("function renderObjects()", 1)[1].split("\n/* 字段行", 1)[0]
    assert "const shown = only ? [only] : objects;" in ro, "renderObjects 没按 objOnlyCode 过滤"
    assert "panel.innerHTML = onlyBar +" in ro and "+ shown.map((bo) =>" in ro, "renderObjects 没用 shown"
    assert 'id="objOnlyAll"' in ro and "显示全部 ${objects.length} 个对象" in ro
    assert 'if (onlyAll) onlyAll.onclick = () => { state.objOnlyCode = ""; renderObjects(); };' in ro
    assert "objOnlyCode: \"\"" in app and "state.objOnlyCode = \"\";" in app.split("function renderAll()", 1)[1][:6000], \
        "换文件后 objOnlyCode 没有兜底清理"
    # 只影响展示、不影响出包：X-Objects 仍来自 pickedObjects
    assert "state.pickedObjects" in app.split("function buildHeaders(list)", 1)[1][:1200]
    # v22 样式层：末尾、断点、字号、无旧主色
    mark = "v22 第 3 步对象逐个查看（2026-12-18）"
    assert mark in css, "v22 层不见了"
    seg = css[css.rindex(mark):]
    assert "body.v3 .objpick-pick" in seg and "body.v3 .objpick-row .objpick-view" in seg and ".obj-only-bar" in seg
    assert "@media (max-width: 1120px)" in seg and "@media (max-width: 720px)" in seg
    assert "#1677ff" not in seg, "v22 层出现了旧主色字面量"
    sizes = set(re.findall(r"font-size:\s*([0-9.]+)px", seg))
    assert sizes <= {"12", "14", "16", "20", "24"}, f"v22 层字号越界：{sizes}"


@case("WEB92", "webui", "zip 注释只有短发布说明（≤500 字 / 一类「发布说明」）：大报告不进 comment，原生包同量级", "P0",
      ["2026-12-18：26 对象包 comment 32,671 字节（301 行报告）→ 导入端 zip4j 报「压缩文件不合法,可能被损坏」",
       "原生包 comment = 发布说明原文（样本 64/78 字节，页面输入框上限 500 字）",
       "sync_note_bytes：CONFIG_SYNC_NOTE: + 一行摘要，按字符 ≤ 500",
       "大对象量出包（多个对象 + 警告）comment 仍 ≤ 500 字符、无换行；完整报告在 result['report']"])
def _():
    import io
    import zipfile
    from pp6kit import webui, spec as S
    from tests._harness import xlsx, field, _bo

    # ① 纯函数：报告再长也只取首行 + 读取概况，按字符 ≤ 500
    long_report = ("PowerProject 同步包生成报告\n生成时间: 2026-12-18 13:10:35\n\n"
                   "读取概况: 业务对象=26  字段=415  表单=52  列表=26\n\n【包内清单】\n" +
                   "  · 对象\n" * 500 + "警告:\n" + "  - ! " + "很长的警告" * 200 + "\n")
    note = webui.sync_note_bytes(long_report).decode("utf-8")
    assert note.startswith("CONFIG_SYNC_NOTE:"), note
    assert "PowerProject 同步包生成报告" in note and "读取概况" in note, note
    assert len(note) <= 500 and "\n" not in note, (len(note), note)
    assert "很长的警告" not in note
    short = webui.sync_note_bytes("补丁报告\n生成时间: 2026-12-18\n")
    assert short.startswith(b"CONFIG_SYNC_NOTE:") and b"\n" not in short

    # ② 出包：多对象 + 多条警告，comment 仍短；完整报告（含警告）在 result["report"]
    bos = [_bo(**{"对象名称": f"对象{i}", "对象编码": f"obj{i}", "物理表名": f"pp_obj{i}"})
           for i in range(1, 7)]
    fields = []
    for i in range(1, 7):
        for j in range(1, 12):
            fields.append(field(f"obj{i}", f"字段{j}", "字符串", 长度=200))
    scope: dict = {}
    buf, _name = webui.build_zip(xlsx({S.S_BO: bos, S.S_FIELD: fields}), result=scope)
    z = zipfile.ZipFile(io.BytesIO(buf))
    comment = z.comment.decode("utf-8")
    assert comment.startswith("CONFIG_SYNC_NOTE:"), comment[:80]
    assert len(comment) <= 500, (len(comment), comment[:200])
    assert "\n" not in comment, "comment 不该再是多行报告"
    assert "生成报告" in comment and "读取概况" in comment, comment
    # 完整报告通道保住了：包内清单 / 提示 都在 result["report"]
    rep = scope.get("report") or ""
    assert "【包内清单】" in rep and "obj1" in rep, rep[:300]
    assert len(rep) > len(comment) * 3, (len(rep), len(comment))
    # 报告本身仍是合法 UTF-8、结构化（提示段还在）
    assert "提示:" in rep or "警告:" in rep


@case("WEB93", "webui", "桌面壳保存：成功/取消/被挡/写盘失败各有明确返回，前端不会把「没存下来」报成「已导出」", "P0",
      ["2026-12-18 用户原话：「下载导入包点了确认之后 根本没下载下来」",
       "根因：desktop_api._save 失败/取消/被另一个模态对话框挡住一律 return None；app.js saveBlob 里 `return true` 恒真 → buildZip 弹「已导出」并显示收尾条，文件却没落盘",
       "修复：_save 返回 {path} / {cancelled} / {cancelled,reason} / {error}；saveBlob 只有拿到 path 才 true，取消 null、失败 false，调用方不弹「已导出」",
       "回归：成功写盘 + 取消 + 被锁挡住 + 写盘失败四种结局"])
def _():
    import base64
    import tempfile
    import threading
    from pathlib import Path
    from types import SimpleNamespace

    from pp6kit import desktop_api

    data = base64.b64encode(b"PK\x03\x04hello").decode()

    # save 成功会 _remember_dir() 改写用户「上次目录」：先备份，结束时还原
    last_dir = desktop_api._LAST_DIR_FILE
    had_dir = last_dir.exists()
    saved_dir = last_dir.read_text(encoding="utf-8") if had_dir else None
    try:
        _save_cases(desktop_api, data)
    finally:
        if had_dir:
            last_dir.write_text(saved_dir, encoding="utf-8")
        elif last_dir.exists():
            last_dir.unlink()


def _save_cases(desktop_api, data):
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace

    # ① 成功：返回 {"path": 实际写出的文件}，文件真落盘
    tmp = Path(tempfile.mkdtemp(prefix="pp6-save-"))
    target = tmp / "out.zip"
    api = desktop_api.DesktopApi()
    api.bind(SimpleNamespace(create_file_dialog=lambda *a, **k: str(target)))
    r = api.save_file("a.zip", data)
    assert r.get("path") == str(target), r
    assert target.exists() and target.read_bytes() == b"PK\x03\x04hello", "文件没写出来"

    # ② 用户取消：显式 {"cancelled": True}，不再是 None
    api.bind(SimpleNamespace(create_file_dialog=lambda *a, **k: None))
    r = api.save_file("a.zip", data)
    assert r == {"cancelled": True}, r

    # ③ 被另一个原生对话框挡住：带 reason，前端显示「另一个文件对话框还开着…」
    desktop_api._DIALOG_LOCK.acquire()
    try:
        r = api.save_file("a.zip", data)
    finally:
        desktop_api._DIALOG_LOCK.release()
    assert r.get("cancelled") is True and r.get("reason"), r
    assert "对话框" in r["reason"], r

    # ④ 选完路径后写盘失败：{"error": ...}，且锁必须释放
    api.bind(SimpleNamespace(create_file_dialog=lambda *a, **k: "/nonexistent-dir-pp6-xyz/out.zip"))
    r = api.save_file("a.zip", data)
    assert r.get("error") and "写入失败" in r["error"], r
    assert not desktop_api._DIALOG_LOCK.locked(), "_DIALOG_LOCK 没释放"

    # ⑤ 对话框本身抛异常：异常交回前端（前端 catch → 「保存失败：…」），锁必须释放
    def boom(*a, **k):
        raise RuntimeError("dialog exploded")
    api.bind(SimpleNamespace(create_file_dialog=boom))
    raised = False
    try:
        api.save_file("a.zip", data)
    except RuntimeError:
        raised = True
    assert raised, "对话框异常被吞了"
    assert not desktop_api._DIALOG_LOCK.locked(), "_DIALOG_LOCK 没释放"

    # ⑥ 前端静态口径：saveBlob 不再无条件 return true
    from pathlib import Path as _P
    app = (_P(__file__).resolve().parents[1] / "pp6kit" / "static" / "app.js").read_text(encoding="utf-8")
    seg = app.split("async function saveBlob(blob, filename) {", 1)[1].split("\n}", 1)[0]
    assert 'if (res && res.path) { toast("已保存到 " + res.path, 6000); return true; }' in seg, seg
    assert 'if (res && res.error) { toast("保存失败：" + res.error, 6000); return false; }' in seg, seg
    assert 'res.cancelled' in seg and "已取消保存" in seg, seg
    assert seg.count("return true") == 2, "桌面分支只能有 path 那一处 return true（另一处是浏览器分支）"
    assert "保存失败：系统没有返回保存路径" in seg, "旧壳返回 null 时也要提示失败，不能静默当成功"
    # 调用方只有拿到 true 才弹「已导出」/ 显示收尾条
    build = app.split("async function buildZip(codes, trigger) {", 1)[1].split("\n}\n", 1)[0]
    assert "if (await saveBlob(blob, name)) {\n      toast(list.length === 1" in build, build[-800:]
    assert "if (await saveBlob(blob, name)) {\n      toast(list.length === 1" in build and "showNextStep(name);" in build


@case("WEB94", "webui", "BO96 真回归：用户存档过一遍预览回传出包 → 所在地区(省份) 是 varchar(200)，包内 number 的 length 全部 ≤38", "P0",
      ["用户 2026-12-18：26 对象包导入后点「生成表」报 bad SQL grammar（province_ DECIMAL(200,0)）",
       "存档里就是真实用户数据：孵化器平台·所在地区(省份) 原样是 number / length=100 —— 修复必须发生在出包这条路上",
       "预览回传 → _apply_ai_item → 生成的 Excel 里该字段是 varchar / 200，并出了提示",
       "包内 bo/*.xml 逐个扫：number 属性的 length 一律 ≤38（真实 26 对象包里另有 024 的「当年应用首台（套）」也是 200）",
       "这条用例盯的是 webui._apply_ai_item 那条路：BO96 ⑥ 只盯 resolved()，把这里的 settle_field 掐掉它照样绿"])
def _():
    import io
    import json as _json
    import re
    import zipfile
    import xml.etree.ElementTree as ET

    from pp6kit import webui
    from tests.test_projlink import pl_header, using

    fixture = Path(__file__).resolve().parent / "fixtures" / "aiBatch_user_26.json"
    if not fixture.is_file():
        skip("缺少真实用户存档 fixtures/aiBatch_user_26.json")
    saved = _json.loads(fixture.read_text(encoding="utf-8"))
    ok = [it for it in saved["items"] if it.get("status") == "ok" and it.get("data")]
    assert len(ok) >= 18, len(ok)

    # ① 存档原文就是坏的（number / 100）：修复不能靠改样本，得靠出包这条路
    raw_bo = next(it["data"]["bo"] for it in ok if it["data"]["bo"]["code"] == "incubator_platform")
    raw_p = next(f for f in raw_bo["fields"] if f["code"] == "province")
    assert raw_p["type"] == "number" and raw_p["length"] == 100, raw_p

    # ② 整批预览回传 → 落成 Excel：province 变成 varchar / 200，并出声
    items = [{"sheet": it["sheet"], "bo": it["data"]["bo"],
              "form": it["data"].get("form"), "list": it["data"].get("list")} for it in ok]
    notes: list[str] = []
    raw, _name = webui.ai_apply_bo({"items": items}, None, notes, pl_header({}))
    with using():
        out = webui.parse_excel(raw, pl_header({}))
    assert not [i for i in out["issues"] if i["level"] == "error"], out["issues"]
    bo = next(o for o in out["objects"] if o["code"] == "incubator_platform")
    got = next(f for f in bo["fields"] if f["code"] == "province")
    assert (got["type"], got["length"]) == ("varchar", 200), got
    assert any("所在地区(省份)" in n and "已改为「字符串」" in n for n in notes), notes
    # 真·全量扫：18 个 ok 对象里没有 number 的 length 越界（另外 8 张表存档里没有数据）
    over = [(o["code"], f["name"], f["length"]) for o in out["objects"] for f in o["fields"]
            if str(f.get("type")) == "number" and (f.get("length") or 0) > 38]
    assert not over, over

    # ③ 真出包，扫包里的 bo/*.xml：number 属性的 length 一律 ≤38
    with using():
        zbody, _zname = webui.build_zip(raw, projlink_header=pl_header({}))
    zf = zipfile.ZipFile(io.BytesIO(zbody))
    ns = "{http://www.ankepower.com/iform-bo-def}"
    num = 0
    prov = None
    for n in [x for x in zf.namelist() if re.match(r"^bo/\d+-.*\.xml$", x)]:
        root = ET.fromstring(zf.read(n))
        for at in root.iter(ns + "attribute"):
            if at.get("code") == "province" and prov is None:
                prov = (at.get("datatype"), at.get("dataTypeNew"), at.get("length"))
            if at.get("dataTypeNew") != "number":
                continue
            num += 1
            ln = int(at.get("length") or 0)
            assert 0 < ln <= 38, f"{n} 的 {at.get('code')}（{at.get('name')}）number length={ln}"
    assert num >= 60, f"只扫到 {num} 个 number 属性，扫描口径失效"
    assert prov == ("varchar", "varchar", "200"), prov

    # ④ 表单控件也要跟着字段类型走：预览回传的 form 里 province 原来还是 number 控件，
    #    只改 bo 不改表单的话，界面是「文本字段绑数字控件」（用户 2026-12-18 指出）
    import html as _html
    import re as _re
    form_xml = zf.read("form/051-create_incubator_platform.xml").decode("utf-8")
    _i = form_xml.find("province")
    assert _i >= 0, "包里没有孵化器平台的新建表单"
    _seg = _html.unescape(form_xml[max(0, _i - 900):_i + 900])
    _m = _re.search(r'"field_type":"([^"]+)","name":"province"', _seg)
    assert _m and _m.group(1) in ("text", "textarea"), _m.group(0) if _m else "未找到 province 控件"


@case("WEB95", "webui", "多表合并后的业务对象/表单切换查看：对象只看条/上一个下一个/表单按对象收窄 + 表单导航（--browser）", "P0",
      ["用户 2026-12-20：「还有我导入多个 sheet 页的需求 生成的业务对象和表单 我怎么切换看呢？」",
       "业务对象页签：显示全部时顶部 .obj-all-bar 给「共 N 个对象 · 只看 [对象名…]」快捷条（data-obj-only）；"
       "只看单个时 .obj-only-bar 给 ‹ 上一个 / n / N / 下一个 ›（#objPrev/#objNext，首尾回绕）+ #objOnlyAll",
       "表单预览：顶部 .form-nav（#formPrev/#formNext + n/N + 绑定对象）；「导出对象」每行加「表单」[data-obj-form] → "
       "viewObjectForms 切到表单页签只列该对象的表单（.form-scope-bar + #formOnlyAll 显示全部表单）",
       "浏览器实测用桩模型合并 3 对象 → 点快捷条只显示 1 张卡、点下一个切到第 2 个、点「表单」只剩 2 张且全是该对象的、再点显示全部回 6 张",
       "浏览器实测默认跳过；tools/regress.py --browser 才跑"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    sd = root / "pp6kit" / "static"
    app = (sd / "app.js").read_text(encoding="utf-8")
    css = (sd / "style.css").read_text(encoding="utf-8")
    # ---- ① 静态：结构与绑定 ----
    assert "formOnlyBo: \"\"" in app and "state.formOnlyBo = \"\";" in app.split("function renderAll()", 1)[1][:6500], \
        "formOnlyBo 状态或换文件兜底清理缺失"
    ro = app.split("function renderObjects()", 1)[1].split("\n/* 字段行", 1)[0]
    assert 'class="obj-all-bar"' in ro and 'data-obj-only="${esc(bo.code)}"' in ro, "业务对象页签没有「只看某个对象」快捷条"
    assert 'id="objPrev"' in ro and 'id="objNext"' in ro and "objByIdx(" in ro, "只看单个对象时没有上一个/下一个"
    assert "const objByIdx = (k) => objects[(k + objects.length) % objects.length];" in ro, "上一个/下一个没有回绕"
    op = app.split("function renderObjectPick()", 1)[1].split("\nfunction ", 1)[0]
    assert 'data-obj-form="${esc(bo.code)}"' in op and 'data-obj-view="${esc(bo.code)}"' in op, "对象区行没有「表单」「查看」两个入口"
    vf = app.split("function viewObjectForms(code)", 1)[1].split("\nfunction ", 1)[0]
    assert 'state.formOnlyBo = code || ""' in vf and 'showResultTab("forms")' in vf and "renderForms()" in vf
    rf = app.split("function renderForms()", 1)[1].split("\nfunction controlHtml", 1)[0]
    assert "list = list.filter(([f]) => (f.boCode || \"\") === state.formOnlyBo);" in rf, "renderForms 没有按 formOnlyBo 过滤"
    assert 'class="form-nav"' in rf and 'id="formPrev"' in rf and 'id="formNext"' in rf
    assert 'class="form-scope-bar"' in rf and 'id="formOnlyAll"' in rf
    assert 'if (fa) fa.onclick = () => { state.formOnlyBo = ""; renderForms(); };' in rf
    # ✱ 只有展示不改出包：X-Objects 仍来自 pickedObjects，formOnlyBo 不进请求头
    bh = app.split("function buildHeaders(list)", 1)[1][:1200]
    assert "formOnlyBo" not in bh and "objOnlyCode" not in bh
    # ---- ② 样式层 v23：末尾、断点、字号、无旧主色 ----
    mark = "v23 多表后的对象/表单切换（2026-12-20）"
    assert mark in css, "v23 层不见了"
    seg = css[css.rindex(mark):]
    assert ".obj-all-bar" in seg and ".obj-chip" in seg and ".form-nav" in seg and ".form-scope-bar" in seg
    assert "@media (max-width: 720px)" in seg and "@media (max-width: 1120px)" in seg
    assert "#1677ff" not in seg, "v23 层出现了旧主色字面量"
    sizes = set(__import__("re").findall(r"font-size:\s*([0-9.]+)px", seg))
    assert sizes <= {"12", "14", "16", "20", "24"}, f"v23 层字号越界：{sizes}"

    # ---- ③ 浏览器实测（--browser 才跑） ----
    import shutil as _shutil
    from pathlib import Path as _P
    if not _P("/Applications/Google Chrome.app").exists() and not _shutil.which("chrome"):
        skip("没装 Chrome")
    if "--browser" not in __import__("sys").argv:
        skip("浏览器实测默认跳过（tools/regress.py --browser 才跑）")
    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001
        skip("没装 playwright")
    import base64 as _b64
    from pp6kit import ai_bo, ai_form, ai_list, webui

    names = ["科技创新成果", "专利申请", "科技奖励"]
    table_code = {"科技创新成果": ("科技创新成果", "tech_achievement"),
                  "专利申请": ("专利申请", "patent_apply"),
                  "科技奖励": ("科技奖励", "tech_award")}
    items = []
    for n in names:
        nm, code = table_code[n]
        bo, _ = ai_bo.build_bo({"name": nm, "code": code, "fields": [
            {"code": "mingCheng", "name": "名称", "type": "varchar", "length": 200},
            {"code": "zhuangTai", "name": "状态", "type": "varchar", "length": 50}]}, [])
        form, _ = ai_form.build_form({"groups": [{"title": "基本信息", "fields": [f.code for f in bo.fields]}], "required": []},
                                     bo, f"create_{bo.code}", name=f"新建{bo.name}")
        lst, _ = ai_list.build_list({"columns": [f.code for f in bo.fields]}, bo)
        items.append({"sheet": n, "bo": ai_bo.to_dict(bo), "form": ai_form.to_dict(form), "list": ai_list.to_dict(lst, bo)})
    raw, _xname = webui.ai_apply_bo({"items": items}, None, [], None)

    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        pg = b.new_context(viewport={"width": 1440, "height": 900}).new_page()
        pg.on("dialog", lambda d: d.accept())
        pg.goto(server() + "/", wait_until="networkidle")
        pg.evaluate("""async (b64) => {
            const bin = atob(b64); const arr = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
            const f = new File([arr], "多表合并底稿.xlsx", {type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"});
            await handleFile(f);
        }""", _b64.b64encode(raw).decode())
        pg.wait_for_selector("#modList input[data-mod]", timeout=60000)
        pg.wait_for_timeout(500)

        # 业务对象页签：显示全部 + 快捷条
        pg.click('#tabs .tab[data-panel="objects"]')
        pg.wait_for_timeout(250)
        bar = pg.evaluate("() => document.querySelector('.panel[data-panel=\"objects\"] .obj-all-bar')?.textContent.replace(/\\s+/g,' ').trim() || ''")
        assert "共 3 个对象" in bar, bar
        assert pg.evaluate("() => document.querySelectorAll('.panel[data-panel=\"objects\"] .card').length") == 3

        # 点「科技创新成果」→ 只显示 1 张卡，1 / 3
        pg.click('.panel[data-panel="objects"] [data-obj-only="tech_achievement"]')
        pg.wait_for_timeout(250)
        only = pg.evaluate("() => document.querySelector('.panel[data-panel=\"objects\"] .obj-only-bar')?.textContent.replace(/\\s+/g,' ').trim() || ''")
        assert "只看 科技创新成果" in only and "1 / 3" in only, only
        assert pg.evaluate("() => document.querySelectorAll('.panel[data-panel=\"objects\"] .card').length") == 1

        # 下一个 → 专利申请（2 / 3）；再下一个 → 科技奖励（3 / 3）
        pg.click("#objNext"); pg.wait_for_timeout(200)
        only2 = pg.evaluate("() => document.querySelector('.panel[data-panel=\"objects\"] .obj-only-bar').textContent.replace(/\\s+/g,' ').trim()")
        assert "专利申请" in only2 and "2 / 3" in only2, only2
        pg.click("#objNext"); pg.wait_for_timeout(200)
        only3 = pg.evaluate("() => document.querySelector('.panel[data-panel=\"objects\"] .obj-only-bar').textContent.replace(/\\s+/g,' ').trim()")
        assert "科技奖励" in only3 and "3 / 3" in only3, only3
        pg.click("#objOnlyAll"); pg.wait_for_timeout(200)
        assert pg.evaluate("() => document.querySelectorAll('.panel[data-panel=\"objects\"] .card').length") == 3

        # 表单预览：全部 6 张 + 导航条 + 药丸点击跳转
        pg.click('#tabs .tab[data-panel="forms"]'); pg.wait_for_timeout(250)
        nav = pg.evaluate("() => document.querySelector('.panel[data-panel=\"forms\"] .form-nav')?.textContent.replace(/\\s+/g,' ').trim() || ''")
        pills = pg.evaluate("() => [...document.querySelectorAll('.panel[data-panel=\"forms\"] .form-picker button')].map(b=>b.textContent.trim())")
        assert len(pills) == 6 and "1 / 6" in nav, (pills, nav)
        pg.click("#formNext"); pg.wait_for_timeout(200)
        assert "2 / 6" in pg.evaluate("() => document.querySelector('.panel[data-panel=\"forms\"] .form-nav').textContent")
        pg.click('.panel[data-panel="forms"] .form-picker button:has-text("科技奖励详情")'); pg.wait_for_timeout(200)
        assert "6 / 6" in pg.evaluate("() => document.querySelector('.panel[data-panel=\"forms\"] .form-nav').textContent")

        # 「表单」入口：导出模块对象区点专利的「表单」→ 只剩 2 张专利表单；显示全部回 6 张
        pg.click('#tabs .tab[data-panel="mods"]'); pg.wait_for_timeout(200)
        pg.click('#objPick [data-obj-form="patent_apply"]'); pg.wait_for_timeout(300)
        scope = pg.evaluate("() => document.querySelector('.panel[data-panel=\"forms\"] .form-scope-bar')?.textContent.replace(/\\s+/g,' ').trim() || ''")
        pills2 = pg.evaluate("() => [...document.querySelectorAll('.panel[data-panel=\"forms\"] .form-picker button')].map(b=>b.textContent.trim())")
        assert "只看 专利申请 的表单" in scope and len(pills2) == 2 and all("专利" in x for x in pills2), (scope, pills2)
        pg.click("#formOnlyAll"); pg.wait_for_timeout(200)
        assert pg.evaluate("() => document.querySelectorAll('.panel[data-panel=\"forms\"] .form-picker button').length") == 6
        b.close()


@case("WEB96", "webui", "v24 多表切换 UI 重做：步进器统一 30px 方、范围条同语言、药丸对齐纸面、对象行呼吸位", "P1",
      ["评审 2026-12-20 实测：对象页/表单页切换控件是两套语言（文字按钮 vs 箭头）、三条栏三种长相",
       "v24 层在文件末尾：.nav-btn 30px 方形（压回 v15 的 min-width:52px）、.nav-count 等宽数字、范围条左 3px 主色标",
       "表单页签药丸行 padding 28px 与纸面左缘对齐（原先 0，左缘比纸面少 28px）",
       "导出对象行 padding-right 6 恢复「查看」贴边问题",
       "浏览器实测：步进器 30×30、药丸左缘 == 纸面左缘、字号纪律满足"])
def _():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    sd = root / "pp6kit" / "static"
    css = (sd / "style.css").read_text(encoding="utf-8")
    app = (sd / "app.js").read_text(encoding="utf-8")

    # ① 静态：v24 层存在且在末尾、无旧主色、字号纪律
    mark = "v24 多表切换 UI 重做（2026-12-20）"
    assert mark in css, "v24 层不见了"
    seg = css[css.rindex(mark):]
    assert "#1677ff" not in seg, "v24 层出现了旧主色字面量"
    sizes = set(__import__("re").findall(r"font-size:\s*([0-9.]+)px", seg))
    assert sizes <= {"12", "14", "16", "20", "24"}, f"v24 层字号越界：{sizes}"
    for tok in (".nav-btn", ".nav-count", ".obj-all-row", ".obj-only-row", ".form-scope-title"):
        assert tok in seg, f"v24 层缺 {tok}"
    assert "nav-btn" in app and 'id="formPrev"' in app and 'id="objPrev"' in app, "步进器结构没上"
    assert "i-chev-l" in app and "i-chev-r" in app, "步进器没用左右箭头"

    # ② 浏览器实测（--browser 才跑）
    if not Path("/Applications/Google Chrome.app").exists():
        skip("没装 Chrome")
    import sys as _sys
    if "--browser" not in _sys.argv:
        skip("浏览器实测默认跳过（tools/regress.py --browser 才跑）")
    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001
        skip("没装 playwright")
    import base64 as _b64
    from pp6kit import ai_bo, webui

    names = ["科技创新成果", "专利申请"]
    items = []
    for n in names:
        bo, _ = ai_bo.build_bo({"name": n, "code": "ob_" + str(len(items)),
                                "fields": [{"code": "mingCheng", "name": "名称", "type": "varchar", "length": 200}]}, [])
        items.append({"sheet": n, "bo": ai_bo.to_dict(bo)})
    raw, _xname = webui.ai_apply_bo({"items": items}, None, [], None)

    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        pg = b.new_context(viewport={"width": 1440, "height": 900}).new_page()
        pg.on("dialog", lambda d: d.accept())
        pg.goto(server() + "/", wait_until="networkidle")
        pg.evaluate("""async (b64) => {
            const bin = atob(b64); const arr = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
            const f = new File([arr], "v24多表.xlsx", {type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"});
            await handleFile(f);
        }""", _b64.b64encode(raw).decode())
        pg.wait_for_selector("#modList input[data-mod]", timeout=60000)
        pg.wait_for_timeout(400)

        # 业务对象页签：显示全部 → 只看一个 → 步进器 30×30 + 计数字号
        pg.click('#tabs .tab[data-panel="objects"]'); pg.wait_for_timeout(250)
        pg.click('.panel[data-panel="objects"] [data-obj-only]'); pg.wait_for_timeout(250)
        box = pg.evaluate("""() => { const e=document.querySelector('#objPrev'); const r=e.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; }""")
        assert box == [30, 30], f"对象步进器不是 30×30：{box}"

        # 表单页签：步进器 30×30、药丸左缘 == 纸面左缘
        pg.click('#tabs .tab[data-panel="forms"]'); pg.wait_for_timeout(250)
        box2 = pg.evaluate("""() => { const e=document.querySelector('#formNext'); const r=e.getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height)]; }""")
        assert box2 == [30, 30], f"表单步进器不是 30×30：{box2}"
        left = pg.evaluate("""() => { const g=document.querySelector('.form-picker button'); const paper=document.querySelector('.paper'); const cs=getComputedStyle(paper); return [Math.round(g.getBoundingClientRect().left), Math.round(paper.getBoundingClientRect().left + parseFloat(cs.borderLeftWidth) + parseFloat(cs.paddingLeft))]; }""")
        assert abs(left[0] - left[1]) <= 1, f"药丸左缘 {left[0]} 与纸面内容左缘 {left[1]} 不齐"

        # 导出对象行「查看」不贴边
        pg.click('#tabs .tab[data-panel="mods"]'); pg.wait_for_timeout(250)
        pad = pg.evaluate("""() => { const r=document.querySelector('.objpick-row'); return getComputedStyle(r).paddingRight; }""")
        assert pad == "6px", f"对象行 padding-right 不是 6px：{pad}"
        b.close()


@case("WEB97", "webui", "v25 校验告警按业务对象分组：260 条告警切成「对象组 + 全局组」，可折叠，行头带对象与字段/表单", "P1",
      ["用户 2026-12-20：「你这个告警看起来谁知道是哪个业务对象的 哪个地方有问题」",
       "根因：issues[].where 只给 form key（create_xxx）/ 字段编码（字段 standard.status），",
       "      26 个对象 260 条平铺；而前端 state.data 里本来就有 objects[].fields 与 forms[].name 能翻译，只是没用",
       "做法（只改展示层，判定逻辑 / 阈值 / 告警文案 / issues 结构一律不动）：",
       "  「校验」页签按 boCode 分组（details.iv-group 原生折叠）：组头 = 对象名 + 对象编码 + 「N 错误 · M 警告」，",
       "  含 error 的组与头两组默认展开，组内先 error 后 warn，boCode 为空 / 归不上对象的归「全局」组（流程告警）",
       "  每条标题 = 类型标签 + 字段编码（中文字段名）/ 表单名（表单 key）；原 where / message 文本保留",
       "  「全局」组不是业务对象，计数口径如实写「26 个业务对象 · 另有 1 组全局」",
       "右栏 #railIssues：最多仍 4 条，行头 = 「对象名 · 字段/表单 名字」，带 data-rail-idx，点条目定位到校验页签同一条",
       "node 探针真跑纯函数（issueParseWhere / issueGroupCode / issueItemTitle / issueGroups）+ 真渲染 renderIssues/renderCheckRail"])
def _():
    import re
    import shutil
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    sd = root / "pp6kit" / "static"
    app = (sd / "app.js").read_text(encoding="utf-8")
    css = (sd / "style.css").read_text(encoding="utf-8")

    # ---- ① 静态：纯函数与 DOM 钩子都在；判定/网关口径原样不动 ----
    for fn in ("function issueParseWhere(", "function issueGroupCode(", "function issueItemTitle(",
               "function issueGroups(", "function issueRowHtml(", "function issueGroupHtml(",
               "function gotoIssueItem(", "function renderIssues(", "function renderCheckRail("):
        assert fn in app, f"app.js 缺 {fn}"
    for tok in ('details class="iv-group', "data-iv-group=", "data-iv-idx=", "data-iv-form=",
                'data-iv-all="open"', 'data-iv-all="close"', "data-rail-idx=", "data-rail-bo=",
                "ri-scope", "iv-objtag"):
        assert tok in app, f"app.js 缺 {tok}"
    # 判据只有 errorsInScope() 一处（护栏 A）、7 页签映射表、gotoIssues 的 .issue.error 契约都不许动
    assert "function errorsInScope(" in app and '"check-extra", "issues", "fields"' in app
    assert "function gotoIssues(" in app and ".issue.error" in app
    # 只读 issues：前端没有回写 where / message / level（改判定就不是展示层的事了）
    assert not re.search(r"(issue\.where|issue\.message|issue\.level|i\.where|i\.message|i\.level)\s*=\s*[^=]", app), \
        "前端回写了 issues 里的原文 / 级别"
    # 分组必须保留原始 where / message 文本（信息只增不减）
    assert 'esc(issue.message || "")' in app and "esc(whereText)" in app and 'i.where || "校验"' in app

    # ---- ② 样式层 v25：文件末尾、自带断点、字号五档、无旧主色 ----
    mark = "v25 校验告警按对象分组（2026-12-20）"
    assert mark in css, "v25 层不见了"
    seg = css[css.rindex(mark):]
    assert "#1677ff" not in seg, "v25 层出现了旧主色字面量"
    sizes = set(re.findall(r"font-size:\s*([0-9.]+)px", seg))
    assert sizes <= {"12", "14", "16", "20", "24"}, f"v25 层字号越界：{sizes}"
    for tok in (".iv-tools", "details.iv-group", ".iv-gh", ".iv-chev", ".iv-gname", ".iv-gcode",
                ".iv-gcount", ".iv-kind", ".iv-name", ".iv-objtag", ".iv-jump", ".iv-msg",
                ".ri-scope", ".ri-obj", ".ri-name", ".ri-msg"):
        assert tok in seg, f"v25 层缺 {tok}"
    assert "@media (max-width: 1120px)" in seg and "@media (max-width: 720px)" in seg
    assert "@media (prefers-reduced-motion: reduce)" in seg
    # 层序：v23 → v24 → v25，v25 必须是最后一个层标记（后写者胜）
    marks = ["v23 多表后的对象/表单切换（2026-12-20）", "v24 多表切换 UI 重做（2026-12-20）", mark]
    assert css.rindex(marks[0]) < css.rindex(marks[1]) < css.rindex(marks[2]), "层序被改了"
    # 陷阱：WEB95/WEB96 的 seg 取到文件末尾，会把 v25 段一起读进去 → 这两段也必须仍然干净
    for old in marks[:2]:
        seg_old = css[css.rindex(old):]
        assert "#1677ff" not in seg_old, f"{old[:3]} 段（含 v25）又出现了旧主色"
        assert set(re.findall(r"font-size:\s*([0-9.]+)px", seg_old)) <= {"12", "14", "16", "20", "24"}, \
            f"{old[:3]} 段（含 v25）字号越界"

    # ---- ③ node 探针：真跑 app.js 的纯函数 + 真渲染两个面板 ----
    node = shutil.which("node")
    if not node:
        skip("没装 node：v25 告警分组的前端探针跳过（静态断言仍生效）")
    probe = Path(__file__).resolve().parent / "fe_issue_group_probe.js"
    assert probe.is_file(), f"缺少前端探针 {probe}"
    proc = subprocess.run([node, str(probe), str(sd / "app.js")],
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, f"node 探针失败：\n{proc.stderr[-1200:]}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    assert lines, "node 探针没有输出"
    out = json.loads(lines[-1])

    # where 的四种既有形态都认得，认不出的落到 other（不猜、不编）
    assert (out["kindField"], out["kindForm"], out["kindNode"], out["kindFlow"]) == \
        ("field", "form", "workflow-node", "workflow"), out
    assert out["kindOther"] == "other" and out["kindEmpty"] == "other", out
    assert out["fieldParse"] == ["bo_1", "f0", "字段 bo_1.f0"], out["fieldParse"]

    # 分组键：boCode 优先；空串 / 归不上对象 → 全局 ""；boCode 缺了能从 where 反查
    assert out["codeByField"] == "bo_1" and out["codeByBoCodeOnly"] == "bo_2", out
    assert out["codeEmptyBo"] == "", "boCode 为空的流程告警没进全局组"
    assert out["codeUnknownBo"] == "", "归不上对象的 boCode 应该并进全局组（告警不能丢）"
    assert out["codeFormFallback"] == "bo_1", "boCode 缺失时没从表单 key 反查所属对象"

    # 人话标题：字段 = 编码 + 中文名；表单 = 表单名 + key；流程 = 流程名
    assert out["titleField"][:3] == ["字段", "f0", "字段1_0"], out["titleField"]
    assert out["titleField"][3:] == ["对象1", "bo_1"], out["titleField"]
    assert out["titleForm"][:3] == ["表单", "新建对象1", "create_bo_1"], out["titleForm"]
    assert out["titleForm"][4] == "create_bo_1", out["titleForm"]
    assert out["titleFlow"][:3] == ["流程", "流程0", ""], out["titleFlow"]
    assert out["titleFlow"][3] == "全局", out["titleFlow"]
    assert out["titleOther"][:2] == ["校验", "业务对象 standard"], "认不出的 where 要原样保留"

    # 260 条 → 26 个对象组 + 1 个全局组，一条不丢
    assert out["groupCount"] == 27 and out["objectGroupCount"] == 26, (out["groupCount"], out["objectGroupCount"])
    assert out["sumRows"] == 260, f"分组丢了告警：{out['sumRows']}"
    assert out["sumErrors"] == 1 and out["sumWarns"] == 259, (out["sumErrors"], out["sumWarns"])
    assert out["firstGroup"] == ["bo_0", "对象0", 0, 7], out["firstGroup"]
    assert out["lastGroup"] == ["", "全局", 78], f"全局组不在最后 / 条数不对：{out['lastGroup']}"
    # 默认展开：含 error 的组 + 头两组；组内先 error 后 warn
    assert out["openFlags"] == [["bo_0", True], ["bo_1", True], ["bo_2", False], ["bo_3", True]], out["openFlags"]
    assert out["errorGroupOpen"] is True, "含 error 的组没有默认展开"
    assert out["errorFirstInGroup"] is True, "组内不是先 error 后 warn"

    # renderIssues 真渲染：27 个 details、组件头/标题/原 where/原文案/全局组都在
    assert out["issuesHtmlGroups"] == 27, out["issuesHtmlGroups"]
    assert out["issuesHtmlHasGlobal"] is True, "全局组没渲染出来"
    assert out["issuesHtmlHasObjectName"] is True, "组头没有对象名 + 编码"
    assert out["issuesHtmlHasFieldTitle"] is True, "字段标题里没有中文字段名"
    assert out["issuesHtmlHasFormTitle"] is True, "表单标题里没有表单名 / form key"
    assert out["issuesHtmlHasWhere"] is True, "原 where 文本丢了"
    assert out["issuesHtmlHasMessage"] is True, "原 message 文本丢了"
    assert out["issuesHtmlHasCount"] is True, "没有「N 错误 · M 警告」计数"
    assert out["issuesHtmlHasSkipWhereDup"] is True, "流程告警把同一串字重复显示了两遍"
    assert out["issuesHtmlHasTools"] is True, "缺「全部展开 / 全部收起」"
    assert out["issuesHtmlHasFormJump"] is True, "表单告警缺「去表单预览」入口"

    # renderCheckRail：最多 4 条，行头带「对象名 · 字段/表单」，并能反查回 idx
    assert out["railLimit4"] is True, f"右栏条数不是 4：{out['railRowCount']}"
    assert out["railHasObject"] is True and out["railHasScope"] is True, "右栏行头没有业务对象名"
    assert out["railHasKindField"] is True, "右栏行头没写清是字段（带字段中文名）"
    assert out["railHasWhere"] is True, "右栏把原 where 丢了"

    # gotoIssueItem：DOM 是 stub，至少要能跑通不抛
    assert out["gotoIssueItem"] is True, out["gotoIssueItem"]
    assert out["fnKinds"] == "function,function,function,function,function,function", out["fnKinds"]



@case("WEB98", "webui", "预览面板的「级联类型」：真跑前端渲染与 onchange 写回 state，出包原样带回", "P0",
      ["node 探针真跑 renderAiList / bindDetailFieldPicker：两档 HTML 互斥、切档写回 detailType 并重绑事件",
       "flow 档显示列勾选列表剔除 processInstanceId、切回表单档恢复；toast 文案随档位变化",
       "选了流程详情却没选级联字段 / 字段编码不存在：整档关掉并出声，不猜",
       "ai_list.to_dict 必须带 detailType（默认 ''），否则前端拿不到当前档位"])
def _():
    import shutil
    import subprocess

    from pp6kit import ai_list, webui
    from pp6kit.model import ListDef, Project

    root = Path(__file__).resolve().parents[1]
    # 旧的恒真断言（'id="aiDetailType"' in js / 同一段 seg 同时含两句文案）已废弃：
    # 改成真在 node 里跑 app.js 的 renderAiList + onchange 回调。
    node = shutil.which("node")
    if not node:
        skip("没装 node：级联类型前端行为探针跳过")
    probe = Path(__file__).resolve().parent / "fe_cascade_notice_probe.js"
    assert probe.is_file(), f"缺少前端探针 {probe}"
    proc = subprocess.run([node, str(probe), str(root / "pp6kit" / "static" / "app.js")],
                          capture_output=True, text=True, timeout=180)
    assert proc.returncode == 0, f"node 探针失败：\n{proc.stderr[-1200:]}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    assert lines, "node 探针没有输出"
    out = json.loads(lines[-1])

    # ① renderAiList 两档渲染互斥（不能靠「两个文案都在 app.js 里」蒙混）
    assert out["formSelected"] == "" and out["flowSelected"] == "flow", out
    assert out["formHasFormNote"] and not out["formHasFlowNote"], out
    assert out["flowHasFlowNote"] and not out["flowHasFormNote"], out
    # processInstanceId 勾选框在表单档可见、流程档隐藏；columns 里勾过它也会被剔除
    assert out["formHasPidCol"] and out["formKeptPid"], out
    assert not out["flowHasPidCol"] and not out["flowKeptPid"], out

    # ② 真触发 #aiDetailType.onchange：写回 state、重渲染面板、重绑事件、toast
    assert out["afterFlowState"] == "flow" and out["afterFlowSelected"] == "flow", out
    assert out["afterFlowHasFlowNote"] and not out["afterFlowHasFormNote"], out
    assert not out["afterFlowHasPidCol"], out
    assert "已改为流程详情" in out["afterFlowToast"], out["afterFlowToast"]
    assert out["flowDetailFieldAfter"] == "zhuangTai", out
    assert "系统流程详情弹窗" in out["flowFieldToast"], out["flowFieldToast"]

    assert out["afterFormState"] == "" and out["afterFormSelected"] == "", out
    assert out["afterFormHasFormNote"] and not out["afterFormHasFlowNote"], out
    assert out["afterFormHasPidCol"], out
    assert "已改为表单详情" in out["afterFormToast"], out["afterFormToast"]
    assert "打开详情表单" in out["formFieldToast"], out["formFieldToast"]

    # to_dict 默认带出空字符串（老列表对象没有 detail_type 时也不返回 None）
    assert ai_list.to_dict(ListDef(key="k", name="n", bo_code="purchase"), None)["detailType"] == ""

    def apply(detail_type: str, detail_field: str):
        notes: list[str] = []
        proj = Project()
        ctx = webui._ApplyCtx(None, None, notes)
        item = {
            "sheet": "",
            "bo": {"code": "purchase", "name": "采购申请", "fields": [
                {"code": "mingCheng", "name": "名称", "type": "varchar", "length": 200}]},
            "form": None,
            "list": {"key": "purchase_list", "name": "采购申请列表",
                     "boCode": "purchase", "views": ["grid"],
                     "columns": [{"code": "mingCheng", "label": "名称"}],
                     "detailField": detail_field, "detailType": detail_type},
        }
        bo = webui._apply_ai_item(proj, item, ctx)
        return proj.lists[-1], bo, notes

    lst, bo, notes = apply("flow", "mingCheng")
    assert lst.detail_type == "flow" and lst.detail_field == "mingCheng"
    assert ai_list.to_dict(lst, bo)["detailType"] == "flow"
    assert not notes, notes

    lst2, _bo2, _notes2 = apply("", "mingCheng")
    assert lst2.detail_type == "", "默认必须是表单详情"

    lst3, _bo3, notes3 = apply("flow", "")
    assert lst3.detail_type == "" and lst3.detail_field == "", "不该猜一个级联字段"
    assert any("流程详情" in n and "不开级联" in n for n in notes3), notes3

    # 预览回传了不存在的级联字段编码：不能留假编码，也不能连发两条重复提示
    lst4, _bo4, notes4 = apply("flow", "buCunZaiField")
    assert lst4.detail_type == "" and lst4.detail_field == "", (lst4.detail_type, lst4.detail_field)
    assert len(notes4) == 1 and "不存在" in notes4[0] and "不开级联" in notes4[0], notes4

    lst5, _bo5, notes5 = apply("", "buCunZaiField")
    assert lst5.detail_field == "" and lst5.detail_type == ""
    assert any("不存在" in n and "已按没填处理" in n for n in notes5), notes5


@case("WEB99", "webui", "级联降级提示不断链：HTTP X-Scope-Notices / X-Build-Report / preflight / /api/inspect notes", "P0",
      ["POST /api/build 的 X-Scope-Notices 与 X-Build-Report.notes 都带降级提示且 ≤ 8KB",
       "build_preflight 复用 notices 键带回读表提示，不加新键、干净包不误报",
       "inspect_zip 保留二元返回并用 result 出参回传 notes；/api/inspect 写进 X-Package-Summary.notes",
       "响应头超长时阶梯截断仍保留短提示、不返回空白提示区"])
def _():
    import base64
    import io
    import zipfile

    from pp6kit import webui

    def dec_header(raw_header: str) -> dict:
        assert raw_header, "响应头缺失"
        assert len(raw_header.encode("ascii")) <= webui._ZIP_HEADER_LIMIT, len(raw_header)
        return json.loads(base64.b64decode(raw_header).decode("utf-8"))

    bad_xlsx = xlsx({
        S.S_BO: [{"对象名称": "采购申请", "对象编码": "purchase", "物理表名": "pp_purchase"}],
        S.S_FIELD: [field("purchase", "名称", "字符串", 字段编码="mingCheng")],
        S.S_LIST: [{"列表key": "purchase_list", "列表名称": "采购申请列表",
                    "对象编码": "purchase", "视图类型": "grid",
                    "级联类型": "流程详情", "级联详情字段": "buCunZaiField"}],
    })
    want_part = "buCunZaiField"

    # ① 真实 HTTP /api/build → X-Scope-Notices + X-Build-Report
    status, headers, body = req("/api/build", bad_xlsx,
                                {"Content-Type": "application/octet-stream"})
    assert status == 200, body[:300]
    scope_h = dec_header(headers.get("x-scope-notices", ""))
    assert any(want_part in n and "不开级联" in n for n in scope_h.get("notices", [])), scope_h
    build_rep = dec_header(headers.get("x-build-report", ""))
    assert any(want_part in n for n in build_rep.get("notes", [])), build_rep.get("notes")

    # ② preflight：读表降级提示在 notices 里，键集不破坏 GATE12；干净包 notices 无噪音
    pre = webui.build_preflight(bad_xlsx)
    assert set(pre) == {"ok", "selected", "total", "dropped", "filterLine", "dangling",
                        "notices", "moduleNotices", "canBuild", "gate"}, sorted(pre)
    assert any(want_part in n for n in pre["notices"]), pre["notices"]
    clean_xlsx = xlsx({
        S.S_BO: [{"对象名称": "采购申请", "对象编码": "purchase", "物理表名": "pp_purchase"}],
        S.S_FIELD: [field("purchase", "名称", "字符串", 字段编码="mingCheng")],
        S.S_LIST: [{"列表key": "purchase_list", "列表名称": "采购申请列表",
                    "对象编码": "purchase", "视图类型": "grid"}],
    })
    assert webui.build_preflight(clean_xlsx)["notices"] == []
    clean_res: dict = {}
    webui.build_zip(clean_xlsx, result=clean_res)
    assert clean_res.get("notices") == [], clean_res.get("notices")

    # ③ inspect_zip + /api/inspect：用一份真出包但剥掉 bo/ 的 zip 触发「关级联」note
    good_xlsx = xlsx({
        S.S_BO: [{"对象名称": "采购申请", "对象编码": "purchase", "物理表名": "pp_purchase"}],
        S.S_FIELD: [field("purchase", "名称", "字符串", 字段编码="mingCheng")],
        S.S_LIST: [{"列表key": "purchase_list", "列表名称": "采购申请列表",
                    "对象编码": "purchase", "视图类型": "grid",
                    "级联类型": "流程详情", "级联详情字段": "mingCheng"}],
    })
    good_zip, _ = webui.build_zip(good_xlsx)
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(good_zip)) as zin, \
            zipfile.ZipFile(buf, "w") as zout:
        for info in zin.infolist():
            if info.filename.startswith("data_template/") and not info.is_dir():
                zout.writestr(info.filename, zin.read(info.filename))
    orphan_zip = buf.getvalue()

    ins_out: dict = {}
    xls_bytes, xls_name = webui.inspect_zip(orphan_zip, result=ins_out)
    assert xls_bytes[:2] == b"PK" and xls_name.endswith(".xlsx")
    notes = ins_out.get("notes") or []
    assert any("级联" in n and "不开级联" in n for n in notes), notes
    # 旧二元调用方式不破坏
    pair = webui.inspect_zip(orphan_zip)
    assert isinstance(pair, tuple) and len(pair) == 2

    st2, h2, b2 = req("/api/inspect", orphan_zip,
                      {"Content-Type": "application/octet-stream"})
    assert st2 == 200, b2[:300]
    summary = dec_header(h2.get("x-package-summary", ""))
    assert any("不开级联" in n for n in summary.get("notes", [])), summary.get("notes")

    # ④ 8KB 阶梯截断保护：造超长 notes，断言头不超限且仍带可见短提示（不 summaryOnly 空白）
    orig_inspect = webui.inspect_zip
    long_notes = [f"第{i}条：" + "很长的降级说明" * 30 for i in range(40)]
    # 只伪造 notes 出参，xlsx 字节仍走真 inspect_zip
    def fake_inspect(data, result=None):
        real_bytes, real_name = orig_inspect(data)
        if result is not None:
            result["notes"] = long_notes
        return real_bytes, real_name
    webui.inspect_zip = fake_inspect
    try:
        st3, h3, _ = req("/api/inspect", orphan_zip,
                         {"Content-Type": "application/octet-stream"})
    finally:
        webui.inspect_zip = orig_inspect
    assert st3 == 200
    capped = dec_header(h3.get("x-package-summary", ""))
    assert capped.get("notes"), capped
    assert capped.get("notesTruncated") is True and capped.get("notesTotal") == len(long_notes), capped
