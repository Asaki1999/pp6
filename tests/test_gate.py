"""出包体检（pp6kit/gate.py）：目标系统 8112 约束的单一来源 + 黑盒体检。

守三件事：
  1. 每条约束都**真的会响**：拿一份合法小包 → 手动改坏一处 → check_zip 必须报对应
     cid 且级别正确（error 拦 / warn 提示 / info 只记录）；
  2. 真实产物不误报：26 对象存档走「预览回传 → 出包」，体检零 error；
  3. 体检是只读的：同一个 zip 跑 check_zip 前后字节一致（也不往 comment 里加东西）。
"""
from __future__ import annotations

import io
import re
import zipfile

from pp6kit import gate
from tests._harness import case, skip, simple_package


# ---------------------------------------------------------------- 造/改 zip 的工具
def _built() -> bytes:
    """用最小样本出一份合法包（build_zip 已经内置体检，能出来说明它是干净的）。"""
    from pp6kit import webui
    from tests.test_projlink import using

    with using():
        body, _name = webui.build_zip(simple_package())
    return body


def _parts(body: bytes) -> tuple[list[tuple[str, bytes]], bytes]:
    """zip → ([(name, 字节)], comment)，保持 namelist 原序。"""
    zf = zipfile.ZipFile(io.BytesIO(body))
    return [(i.filename, zf.read(i.filename)) for i in zf.infolist()], zf.comment


def _pack(entries: list[tuple[str, bytes]], comment: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
        zf.comment = comment
    return out.getvalue()


def _name(entries, prefix: str) -> str:
    return next(n for n, _ in entries if n.startswith(prefix))


def _edit(body: bytes, name: str, fn) -> bytes:
    """把某个条目的文本按 fn 改一下，其余条目（含 comment）原样。"""
    entries, comment = _parts(body)
    rows = [(n, fn(d.decode("utf-8")).encode("utf-8") if n == name else d)
            for n, d in entries]
    return _pack(rows, comment)


def _hits(body: bytes, cid: str) -> list:
    return [i for i in gate.check_zip(body) if i.cid == cid]


def _must(body: bytes, cid: str, level: str) -> str:
    """断言 body 里必须报出 cid（且级别对），返回命中的文本。"""
    hits = _hits(body, cid)
    assert hits, f"没报出 {cid}：{[(i.cid, i.level, i.message[:60]) for i in gate.check_zip(body)]}"
    assert any(i.level == level for i in hits), \
        f"{cid} 的级别不是 {level}：{[(i.level, i.message[:60]) for i in hits]}"
    return str(hits[0])


# ---------------------------------------------------------------- C01 number length
@case("GATE01", "gate", "C01：number 的 length 超 38 必报 error；一条 number 都没有要报 warn（防空扫）", "P0",
      ["用户 2026-12-18：province_ DECIMAL(200,0) → bad SQL grammar",
       "count=0 说明扫描口径失效（dataTypeNew 判断或包结构变了），必须出声而不是静默通过"])
def _():
    body = _built()
    entries, comment = _parts(body)
    bo = _name(entries, "bo/")

    # 合法包：一条 C01 都不报
    assert not _hits(body, "C01"), [i.message for i in _hits(body, "C01")]

    # 改一个 number 的 length=200 → error
    def to_200(text: str) -> str:
        def fix(m):
            return re.sub(r'length="\d+"', 'length="200"', m.group(0), count=1)
        out = re.sub(r'<[^>]*dataTypeNew="number"[^>]*>', fix, text, count=1)
        assert out != text, "样本里没找到 number 属性"
        return out

    bad = _edit(body, bo, to_200)
    msg = _must(bad, "C01", gate.LEVEL_ERROR)
    assert "200" in msg and "38" in msg, msg

    # 把 number 全改成 varchar → 扫不到任何 number 属性 → warn（不是不吭声）
    none = _edit(body, bo, lambda t: t.replace('dataTypeNew="number"', 'dataTypeNew="varchar"'))
    hits = _hits(none, "C01")
    assert hits and hits[0].level == gate.LEVEL_WARN, hits
    assert "未扫到 number 属性" in hits[0].message, hits[0].message


# ---------------------------------------------------------------- C04 formBo 三键
@case("GATE02", "gate", "C04：formBo 的 boId / formId 错、缺 formBo 都报 error；只导表单（bo 不在本包）只记 info", "P0",
      ["表单挂不上对象是 8112 导入后最常见的「静默失败」",
       "只导表单是合法用法：boCode 找不到 → info 不拦"])
def _():
    body = _built()
    entries, comment = _parts(body)
    form = _name(entries, "form/")

    # 顶层校验：默认包里 formBo 是对的
    assert not [i for i in _hits(body, "C04") if i.level != gate.LEVEL_INFO]

    bad_bo = _edit(body, form, lambda t: re.sub(r'(<formBo[^>]*?boId=")[^"]*"',
                                                r'\g<1>1111111111111111111"', t, count=1))
    assert "boId" in _must(bad_bo, "C04", gate.LEVEL_ERROR)

    bad_form = _edit(body, form, lambda t: re.sub(r'(<formBo[^>]*?formId=")[^"]*"',
                                                   r'\g<1>1111111111111111111"', t, count=1))
    assert "formId" in _must(bad_form, "C04", gate.LEVEL_ERROR)

    # 整个 formBo 删掉 → 恰好 1 个都保证不了
    gone = _edit(body, form, lambda t: re.sub(r'<formBo[^>]*/>', '', t))
    assert "<formBo> 应恰好 1 个" in _must(gone, "C04", gate.LEVEL_ERROR)

    # 只导表单：boCode 改成包外的对象 → 只记 info，体检整体仍然通过
    only_form = _edit(body, form, lambda t: re.sub(r'(<formBo[^>]*?boCode=")[^"]*"',
                                                    r'\g<1>not_in_pack"', t, count=1))
    hits = _hits(only_form, "C04")
    assert hits and all(i.level == gate.LEVEL_INFO for i in hits), hits
    assert gate.run(zip_bytes=only_form).ok, "只导表单被拦下了"


# ---------------------------------------------------------------- C05 id 唯一 / 雪花
@case("GATE03", "gate", "C05：@id 重复、不是雪花 id 都报 warn（不拦）", "P1",
      ["导入端按 id 做更新/新增：重复 id 会互相覆盖",
       "雪花 id = 纯数字且 ≥15 位（ids.is_snowflake），线上真实包全是 19 位"])
def _():
    body = _built()
    entries, comment = _parts(body)
    form = _name(entries, "form/")

    assert not _hits(body, "C05"), [i.message for i in _hits(body, "C05")]

    def dup_id(t: str) -> str:
        got = re.findall(r'<formField[^>]*\bid="(\d+)"', t)
        assert len(got) >= 2, got
        return re.sub(r'(<formField[^>]*\bid=")' + got[0] + '"',
                      r'\g<1>' + got[1] + '"', t, count=1)

    m = _must(_edit(body, form, dup_id), "C05", gate.LEVEL_WARN)
    assert "出现 2 次" in m, m

    m = _must(_edit(body, form, lambda t: re.sub(r'(<formField[^>]*\bid=")[^"]*"',
                                                 r'\g<1>abc123defghij"', t, count=1)),
              "C05", gate.LEVEL_WARN)
    assert "不是雪花 id" in m, m


# ---------------------------------------------------------------- C06 bo 必须最先
@case("GATE04", "gate", "C06：bo/ 条目排到别的目录后面必报 error", "P1",
      ["导入端按条目顺序处理：先建表才挂得上表单/列表"])
def _():
    body = _built()
    entries, comment = _parts(body)
    bos = [e for e in entries if e[0].startswith("bo/")]
    rest = [e for e in entries if not e[0].startswith("bo/")]
    assert bos and rest

    assert not _hits(body, "C06"), "正常包（bo 最先）不该报 C06"
    late = _pack(rest + bos, comment)          # 把 bo 挪到最后
    assert "bo/" in _must(late, "C06", gate.LEVEL_ERROR)


# ---------------------------------------------------------------- C07 zip 结构
@case("GATE05", "gate", "C07：套层 / 多余条目 / 命名不合规 / 序号断号 / XML 解不开 都报 error", "P0",
      ["导入端报「不支持的同步对象类型」「缺少业务类型目录」的那几种包，要在出包前拦住",
       "序号跨目录连续：bo/001、form/002 … 一个号只能用一次"])
def _():
    body = _built()
    entries, comment = _parts(body)
    bo = _name(entries, "bo/")
    assert not _hits(body, "C07"), [i.message for i in _hits(body, "C07")]

    # 套层：外层多套了一层目录
    nested = _pack([("wrap/" + n, d) for n, d in entries], comment)
    assert "套了多层目录" in _must(nested, "C07", gate.LEVEL_ERROR)

    # 多余条目：根目录平铺一个 txt
    extra = _pack(entries + [("manifest.txt", b"x")], comment)
    assert "根目录" in _must(extra, "C07", gate.LEVEL_ERROR)

    # 顶层目录不在白名单
    outside = _pack(entries + [("other/099-x.xml", b"<a/>")], comment)
    assert "白名单" in _must(outside, "C07", gate.LEVEL_ERROR)

    # 命名不合规（序号不是三位）
    bad_name = _pack([("bo/1-project.xml" if n == bo else n, d) for n, d in entries], comment)
    assert "不匹配" in _must(bad_name, "C07", gate.LEVEL_ERROR)

    # 序号断号（删掉中间一条）
    gap = _pack([(n, d) for n, d in entries if n != _name(entries, "data_template/")], comment)
    assert "序号" in _must(gap, "C07", gate.LEVEL_ERROR)

    # XML 解不开
    broken = _edit(body, bo, lambda t: t[: len(t) // 2])
    assert "XML 解不开" in _must(broken, "C07", gate.LEVEL_ERROR)

    # 连 zip 都不是
    hits = _hits(b"not a zip at all", "C07")
    assert hits and hits[0].level == gate.LEVEL_ERROR, hits


# ---------------------------------------------------------------- C08 comment
@case("GATE06", "gate", "C08：comment 缺前缀 / 超 500 字 / 有换行报 error；空 comment 只记 warn", "P0",
      ["2026-12-18：32KB comment 让导入端 zip4j 报「压缩文件不合法,可能被损坏」",
       "系统原生包 comment 是 CONFIG_SYNC_NOTE:<发布说明>，≤500 字",
       "空 comment：单模块包（builder 产物）本就不挂，导入端不校验它 → 只记 warn"])
def _():
    body = _built()
    entries, comment = _parts(body)
    assert comment.startswith(gate.NOTE_PREFIX.encode()), comment[:40]
    assert not _hits(body, "C08"), [i.message for i in _hits(body, "C08")]

    too_long = _pack(entries, gate.NOTE_PREFIX.encode() + b"x" * gate.NOTE_LIMIT)
    assert "超过上限" in _must(too_long, "C08", gate.LEVEL_ERROR)

    no_prefix = _pack(entries, b"hello world")
    assert "必须以" in _must(no_prefix, "C08", gate.LEVEL_ERROR)

    multiline = _pack(entries, gate.NOTE_PREFIX.encode() + b"line1\nline2")
    assert "单行" in _must(multiline, "C08", gate.LEVEL_ERROR)

    empty = _pack(entries, b"")
    hits = _hits(empty, "C08")
    assert hits and all(i.level == gate.LEVEL_WARN for i in hits), hits
    assert gate.run(zip_bytes=empty).ok, "空 comment 不该拦出包"


# ---------------------------------------------------------------- C09 值来源悬空
@case("GATE07", "gate", "C09：控件值来源 / 子表模板 key 在包内找不到 → warn（只导表单不拦）", "P1",
      ["值来源指向不存在的数据集 → 导入后是个点不开的空下拉；子表 bind_template_key 悬空 → 整块空白",
       "dictionary 是全局字典 typeKey，包内没有字典定义可比，不参与比对"])
def _():
    opt = ('{&quot;value_source&quot;:&quot;cat_value&quot;}')

    def form_xml(ctrl_opt: str) -> bytes:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<formDefs><formDef id="1234567890123456789" key="create_t"/>'
            '<formField id="1234567890123456790" formId="1234567890123456789" '
            'name="cat" fieldType="select" fieldOptions="' + ctrl_opt + '"/>'
            '</formDefs>').encode("utf-8")

    tpl = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<dataTemplate><dataTemplateDefs>'
           '<dataTemplateDef id="1234567890123456791" key="cat_value" type="valueSource"/>'
           '</dataTemplateDefs></dataTemplate>').encode("utf-8")

    # 数据集在包里 → 不报
    ok = _pack([("form/001-create_t.xml", form_xml(opt)),
                ("data_template/002-cat_value.xml", tpl)], b"")
    assert not _hits(ok, "C09"), [i.message for i in _hits(ok, "C09")]

    # 值来源 key 不在包里（只导表单）→ warn
    miss = _pack([("form/001-create_t.xml", form_xml(opt))], b"")
    m = _must(miss, "C09", gate.LEVEL_WARN)
    assert "cat_value" in m, m

    # 子表 bind_template_key 同理
    sub = ('{&quot;bind_template_key&quot;:&quot;no_such_tpl&quot;}')
    hits = _hits(_pack([("form/001-create_t.xml", form_xml(sub))], b""), "C09")
    assert hits and "bind_template_key" in hits[0].message, hits

    # dictionary 是全局字典 typeKey：不比 data_template，不误报
    dic = '{&quot;dictionary&quot;:&quot;project_zhuangTai&quot;}'
    assert not _hits(_pack([("form/001-create_t.xml", form_xml(dic))], b""), "C09")


# ---------------------------------------------------------------- C02m 模型层
@case("GATE08", "gate", "C02m：地区/文本语义字段是 number → error（词表用 ai_bo 那一份，不另写）", "P0",
      ["用户 2026-12-18：「所在地区(省份)」被判成 number/200 → province_ DECIMAL(200,0) 建表失败",
       "判据必须调 ai_bo._looks_text_field，词表只留 BO96 那一份"])
def _():
    from pp6kit import ai_bo
    from pp6kit.model import Bo, BoField, Project

    def proj_with(name: str, type_new: str) -> Project:
        return Project(bos=[Bo(code="p", name="项目", tbl_name="pp_p", fields=[
            BoField(bo_code="p", code="province", name=name, type_new=type_new, length=200),
        ])])

    bad = proj_with("所在地区(省份)", "number")
    hits = [i for i in gate.check_project(bad) if i.cid == "C02m"]
    assert hits and hits[0].level == gate.LEVEL_ERROR, hits
    assert ai_bo._looks_text_field("所在地区(省份)") in hits[0].message

    # 数字语义在前：占地区词也得留在 number（词表口径来自 ai_bo，这里只是钉住不误报）
    for name in ("区域企业数量", "申请金额", "数量"):
        assert not [i for i in gate.check_project(proj_with(name, "number")) if i.cid == "C02m"], name
    # 类型本来就是字符串 → 不归这条管
    assert not [i for i in gate.check_project(proj_with("所在地区(省份)", "varchar"))
                if i.cid == "C02m"]


# ---------------------------------------------------------------- C03m 模型层
@case("GATE09", "gate", "C03m：表单控件类型与字段类型不符 → warn（select/dictionary/linkdata 等跳过）", "P1",
      ["用户 2026-12-18：字段已是 varchar，表单里还是 number「请输入数字」",
       "口径与 webui 的控件同步那段一致：只查 7 个基础控件，其余 6 种属于另一套语义"])
def _():
    from pp6kit.model import Bo, BoField, Form, FormField, Project

    def proj(ctrl: str, type_new: str = "number") -> Project:
        p = Project(bos=[Bo(code="p", name="项目", tbl_name="pp_p", fields=[
            BoField(bo_code="p", code="shenQingJinE", name="申请金额", type_new=type_new),
            BoField(bo_code="p", code="fuZeRen", name="负责人", type_new="user"),
        ])])
        p.forms.append(Form(key="create_p", name="新建项目", bo_code="p", fields=[
            FormField(form_key="create_p", name="shenQingJinE", label="申请金额",
                      field_type=ctrl),
        ]))
        return p

    hits = [i for i in gate.check_project(proj("text")) if i.cid == "C03m"]
    assert hits and hits[0].level == gate.LEVEL_WARN, hits
    assert "number" in hits[0].message and "text" in hits[0].message, hits[0].message

    # 对齐的控件不报；对齐后就是 number ←→ number
    assert not [i for i in gate.check_project(proj("number")) if i.cid == "C03m"]
    # 跳过的类型（select / dictionary / linkdata / selectObject / tableField / dataTemplate）
    for ctrl in ("select", "dictionary", "linkdata", "selectObject", "tableField",
                 "dataTemplate", "date"):
        assert not [i for i in gate.check_project(proj(ctrl)) if i.cid == "C03m"], ctrl


# ---------------------------------------------------------------- 真实产物不误报
@case("GATE10", "gate", "真实 26 对象存档走预览回传 → 出包：gate.check_zip 零 error（也不该有 warn）", "P0",
      ["存档就是用户真实数据（18 个 ok 对象 / 36 张表单 / 37 个 data_template）",
       "这条是「约束写错还是产物真有问题」的分水岭：真实产物上报就必须查清楚，不许悄悄放过"])
def _():
    import json
    from pathlib import Path

    from pp6kit import webui
    from tests.test_projlink import pl_header, using

    fixture = Path(__file__).resolve().parent / "fixtures" / "aiBatch_user_26.json"
    if not fixture.is_file():
        skip("缺少真实用户存档 fixtures/aiBatch_user_26.json")
    saved = json.loads(fixture.read_text(encoding="utf-8"))
    ok = [it for it in saved["items"] if it.get("status") == "ok" and it.get("data")]
    assert len(ok) >= 18, len(ok)
    items = [{"sheet": it["sheet"], "bo": it["data"]["bo"],
              "form": it["data"].get("form"), "list": it["data"].get("list")} for it in ok]
    notes: list[str] = []
    raw, _name = webui.ai_apply_bo({"items": items}, None, notes, pl_header({}))
    with using():
        body, _pkg = webui.build_zip(raw, projlink_header=pl_header({}))

    rep = gate.run(zip_bytes=body, scope=gate.SCOPE_ZIP)
    assert rep.ok, [str(i) for i in rep.errors]
    assert not rep.errors, [str(i) for i in rep.errors]
    assert not rep.warns, [str(i) for i in rep.warns]   # 真实产物连 warn 都不该有
    assert rep.checked == list(gate.ZIP_CIDS), rep.checked
    # 包本身的结构事实（与 WEB94 同一个口径的旁证）
    names = zipfile.ZipFile(io.BytesIO(body)).namelist()
    assert sum(1 for n in names if n.startswith("bo/")) >= 18, len(names)


# ---------------------------------------------------------------- 只读性
@case("GATE11", "gate", "体检只读：同一个 zip 跑 check_zip 前后字节一致，也不往 comment 里加东西", "P0",
      ["gate 只读不改字节：它要是会写 zip，「出包体检」就变成第二个生成器了"])
def _():
    body = _built()
    before = bytes(body)
    entries_before, comment_before = _parts(body)

    first = gate.check_zip(body)
    second = gate.check_zip(body)
    assert bytes(body) == before, "check_zip 改了传入的字节"
    assert [str(i) for i in first] == [str(i) for i in second], "两次体检结果不一致（有状态）"

    entries_after, comment_after = _parts(body)
    assert entries_before == entries_after, "条目被改了"
    assert comment_before == comment_after, "comment 被改了"
    assert gate.run(zip_bytes=body).ok == (not any(i.level == gate.LEVEL_ERROR for i in first))


# ---------------------------------------------------------------- webui 接线
@case("GATE12", "gate", "接线：build_zip 把体检报告放进 result、preflight 只多一个 gate 键；error 真的拦下出包", "P0",
      ["build_zip：final 字节（comment 已挂）上跑 check_zip，error → ValueError，warn → notices",
       "build_preflight：只加 gate 这一个键，旧键一个不动（WEB88 钉着）",
       "import_module / patch_build 两条路以前不跑任何校验，出包后各接一次"])
def _():
    from pp6kit import webui
    from tests.test_projlink import using

    # ① build_zip：result 里有 gate 报告，且是 ok
    out: dict = {}
    with using():
        body, _n = webui.build_zip(simple_package(), result=out)
    assert out["gate"]["ok"] is True, out["gate"]
    assert out["gate"]["checked"] == list(gate.ZIP_CIDS)
    assert gate.run(zip_bytes=body).ok

    # ② build_preflight：键集 = 旧键 + gate
    pre = webui.build_preflight(simple_package())
    assert set(pre) == {"ok", "selected", "total", "dropped", "filterLine", "dangling",
                        "notices", "moduleNotices", "canBuild", "gate"}, sorted(pre)
    assert pre["gate"]["ok"] is True and pre["gate"]["checked"] == list(gate.MODEL_CIDS)

    # ③ error 真的拦下出包（把体检换成假造的一条 error）
    orig = gate.check_zip

    def _fake(data):
        return [gate.GateIssue("C01", gate.LEVEL_ERROR, "bo/x.xml", "假造的硬约束")]

    gate.check_zip = _fake
    try:
        with using():
            try:
                webui.build_zip(simple_package())
            except ValueError as exc:
                assert "出包体检未通过" in str(exc) and "假造的硬约束" in str(exc), str(exc)
            else:
                raise AssertionError("体检报 error 时 build_zip 没拦下来")
        # ④ 同一条路：_gate_guard（import_module / patch_build 用的那个）
        try:
            webui._gate_guard(b"anything", "测试")
        except ValueError as exc:
            assert "体检未通过" in str(exc), str(exc)
        else:
            raise AssertionError("_gate_guard 没拦下 error")
    finally:
        gate.check_zip = orig


# ---------------------------------------------------------------- 清单 / CLI
@case("GATE13", "gate", "约束清单单一来源：CONSTRAINTS 覆盖 9 条 cid，--list 文本与 --md 都能出（md 带未确认小节）", "P1",
      ["docs/目标系统约束清单.md 由 python -m pp6kit.gate --list --md 生成，不许手抄"])
def _():
    import contextlib

    cids = [c.cid for c in gate.CONSTRAINTS]
    assert cids == ["C01", "C02m", "C03m", "C04", "C05", "C06", "C07", "C08", "C09"], cids
    assert len(set(cids)) == len(cids)
    for c in gate.CONSTRAINTS:
        assert c.level in (gate.LEVEL_ERROR, gate.LEVEL_WARN, gate.LEVEL_INFO), c
        assert c.scope in (gate.SCOPE_ZIP, gate.SCOPE_MODEL), c
        assert c.title and c.spec and c.basis and c.effect and c.how, c
    assert set(gate.ZIP_CIDS) | set(gate.MODEL_CIDS) == set(cids)

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert gate.main(["--list"]) == 0
    text = buf.getvalue()
    for cid in cids:
        assert cid in text, cid
    assert "未确认" in text

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert gate.main(["--list", "--md"]) == 0
    md = buf.getvalue()
    assert md.startswith("# 目标系统（8112）约束清单"), md[:60]
    assert "pp6kit/gate.py" in md and "## 未确认 / 口径冲突" in md and "| C07 |" in md

    # 文本报告：通过时也要说清「查了几条」
    rep = gate.GateReport(issues=[], checked=list(gate.ZIP_CIDS))
    txt = gate.text_report(rep)
    assert "通过" in txt and "error 0" in txt, txt


# ---------------------------------------------------------------- validate 的死规则
@case("GATE14", "gate", "validate 的 number 长度 warn 是活的：文案说清「超 38，已按 20 生成」", "P1",
      ["旧代码 `if f.length > 38: warn(\"number 长度过大\")` 判的是收敛前的值、文案也没说清后果",
       "现在判的是 number_length() 之后的最终值，并把「已按 20 生成」写出来"])
def _():
    from pp6kit import validate
    from pp6kit.model import Bo, BoField, Project

    def warns(length):
        proj = Project(bos=[Bo(code="a", name="A", tbl_name="pp_a", fields=[
            BoField(bo_code="a", code="num1", name="数量", type_new="number", length=length),
        ])])
        return [i.message for i in validate.validate(proj)
                if i.level == "warn" and "number 长度" in i.message]

    msg = warns(200)
    assert msg, "number length=200 没出警告（死规则）"
    assert "200" in msg[0] and "38" in msg[0] and "已按 20 生成" in msg[0], msg[0]

    assert not warns(20), "合法长度不该报"
    assert not warns(22), "1..38 的合法值要原样保留，不出声"
    assert not warns("20"), "Excel 来的字符串 \"20\" 归一化后是合法长度，不该报「不合法」"
    assert warns("200"), "字符串 \"200\" 越界也要报"
    # 非法小值（0）也要说清按默认值生成
    bad = warns(0)
    assert bad and "已按 20 生成" in bad[0], bad


# ---------------------------------------------------------------- 驼峰条目名
@case("GATE15", "gate", "驼峰对象编码的包：条目名合法（_zip_report.valid 为 True），体检也全过", "P1",
      ["第一版把 C07 的字符集写成 [a-z0-9_]+ → 驼峰包（bo/003-caiGou.xml、form/004-create_caiGou.xml）",
       "被我们自己判成非法，全量回归红了 30+ 条（LNK22…LNK26 / VAL24 / VAL26 / VAL27）",
       "字符集放宽到 [A-Za-z0-9_]+，webui._zip_report 与 gate 共用同一个正则 → 这条防回退"])
def _():
    from pp6kit import spec as S
    from pp6kit import webui
    from tests._harness import _bo, field, xlsx
    from tests.test_projlink import using

    sheets = {
        S.S_BO: [_bo(**{"对象名称": "采购申请", "对象编码": "caiGou",
                        "物理表名": "pp_cai_gou"})],
        S.S_FIELD: [field("caiGou", "申请单号", "字符串", 长度=64),
                    field("caiGou", "申请金额", "数字", 精度=2)],
        S.S_FORM: [{"表单key": "create_caiGou", "表单名称": "新建采购申请",
                    "对象编码": "caiGou", "表单类型": "标准全套",
                    "布局": "一行两列", "状态": "deploy"}],
        S.S_LIST: [{"列表key": "caigou_list", "列表名称": "采购清单",
                    "对象编码": "caiGou", "视图类型": "grid"}],
    }
    with using():
        body, _name = webui.build_zip(xlsx(sheets))
    names = zipfile.ZipFile(io.BytesIO(body)).namelist()
    assert any("caiGou" in n for n in names), names

    rep = webui._zip_report(body)
    assert rep["valid"] is True, (rep.get("problem"), names)
    assert rep["problem"] is None, rep.get("problem")

    out = gate.run(zip_bytes=body)
    assert out.ok and not out.errors, [str(i) for i in out.errors]
