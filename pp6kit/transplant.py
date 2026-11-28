"""transplant：从别的业务对象「照搬字段」到当前对象（v8 · 2026-11-28）。

为什么单开一个模块
------------------
``patch.py`` 是**写入侧**（在原包上打最小补丁）；这里是挪动之前的一次
**只读预检**：来源对象有哪些字段、目标对象已经有哪些、关联字段能不能复用。
界面拿到这份结果才画得出「勾什么、放哪里」。

三条硬口径（与克隆 v7 同源）
--------------------------
1. **字段定义一律取自来源对象的解析结果**：包里的 bo XML，或目标库的
   ``iform_bo_attr``。不让大模型转写——模型给不出长度/精度/全局字典 typeKey，
   少一项就是搬了个残缺字段。
2. **只读**：目标库只走 SELECT（``objects.db_object_info``），包只解析不落盘。
3. **系统内置字段不可移植**：``patch._RESERVED_CODES`` 在前后端各判一次。
"""
from __future__ import annotations

import io
import re
import zipfile

from . import objects as _objects
from . import patch as _patch


# ---------------------------------------------------------------- 包 → 对象 / 字段


def package_objects(data: bytes) -> list[dict]:
    """上传的 zip 里有哪些业务对象（同一编码的多份副本合并成一条）。"""
    snap = _patch.inspect_package(data)
    out: list[dict] = []
    seen: dict[str, dict] = {}
    for o in snap.get("objects") or []:
        code = str(o.get("code") or "")
        if not code:
            continue
        hit = seen.get(code)
        if hit is not None:
            hit["copies"] += 1
            continue
        item = {"code": code, "name": o.get("name") or code,
                "fieldCount": o.get("fieldCount") or 0, "copies": 1}
        seen[code] = item
        out.append(item)
    return out


def _pick_object(snap: dict, code: str) -> dict:
    for o in snap.get("objects") or []:
        if o.get("code") == code:
            return o
    names = "、".join(f"{o.get('name')}（{o.get('code')}）"
                     for o in (snap.get("objects") or [])[:8])
    raise ValueError(f"这份包里没有编码为 {code} 的对象"
                     + (f"；包内对象：{names}" if names else ""))


def _pick_target(snap: dict, target_file: str) -> dict:
    objs = snap.get("objects") or []
    if target_file:
        for o in objs:
            if o.get("file") == target_file:
                return o
        raise ValueError("当前包里找不到要移植到的对象，请重新上传 zip")
    if len(objs) == 1:
        return objs[0]
    raise ValueError("请先在「选择对象」里勾选一个对象，再移植字段")


def _has_form(data: bytes, target: dict) -> bool:
    """目标包里有这个对象的表单吗？没有表单，联动就写不进 Excel。"""
    names = {str(target.get("tbl") or ""), str(target.get("code") or "")}
    names.discard("")
    if not names:
        return False
    try:
        zin = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return False
    with zin:
        for item in zin.infolist():
            name = item.filename
            if not (name.startswith("form/") and name.endswith(".xml")):
                continue
            if name.startswith("__MACOSX") or "/." in name:
                continue
            try:
                text = zin.read(name).decode("utf-8")
            except UnicodeDecodeError:
                continue
            m = re.search(r'<[\w:.-]*formBo\b[^>]*\bboCode="([^"]+)"', text)
            if m and m.group(1) in names:
                return True
    return False


# ---------------------------------------------------------------- 目标库 → 字段


def _db_source(code: str) -> dict:
    """目标库里某个对象的字段定义（只读）。

    ``objects.db_object_info`` 给长度（iform_bo_attr.attr_length_），
    ``links.LinkPlan`` 给关联对象与系统字段标记——两边合起来才够「原样照搬」。
    """
    from . import links as _links

    info = _objects.db_object_info(code)
    if not info:
        raise ValueError(f"目标库里没有对象「{code}」，或数据库没有连接")
    target = _links.LinkPlan(None).target(code)
    meta_by = (info or {}).get("fields") or {}
    order = [f.code for f in (target.fields if target else [])] or list(meta_by)

    fields: list[dict] = []
    seen: set[str] = set()
    for fc in list(order) + list(meta_by):
        fc = str(fc or "")
        if not fc or fc in seen:
            continue
        seen.add(fc)
        meta = meta_by.get(fc) or {}
        tf = target.field(fc) if target else None
        typ = str(meta.get("type_new") or (tf.type_new if tf else "") or "varchar")
        if typ == "table":          # 子表不是物理列，搬过去也没有值
            continue
        object_type = str(meta.get("object_type")
                          or (tf.object_type if tf else "") or "")
        dic = (_objects.dics().get(object_type) or {}) if typ == "dic" else {}
        fields.append({
            "code": fc,
            "name": str(meta.get("name") or (tf.label if tf else "") or fc),
            "type": typ,
            "column": str((tf.column if tf else "") or ""),
            "objectType": object_type,
            "length": str(meta.get("length") or ""),
            "precision": "",
            "required": False,
            "default": "",
            "system": fc in _patch._RESERVED_CODES,
            # 库里的 dic 字段都指向系统字典（iform_cat_type.type_key_）：
            # 只带 typeKey 引用，不在目标对象里重造一份同名字典。
            "choices": [],
            "dictRef": object_type if typ == "dic" else "",
            "dictName": str(dic.get("name") or "") if typ == "dic" else "",
            "dictStru": "1" if typ == "dic" and object_type else "",
            "dictItems": [],
        })
    return {"code": code,
            "name": (target.label if target else "") or code,
            "fields": fields}


# ---------------------------------------------------------------- 预检


def preview(target_data: bytes, target_file: str, kind: str, code: str,
            source_data: bytes | None = None) -> dict:
    """给界面一份「能搬什么、放哪里」的清单。

    kind:
      · ``pack``   来源在当前包里（不重新解压第二遍以外的包）
      · ``upload`` 来源是用户临时上传的 zip（``source_data``）
      · ``db``     来源是目标库（需要连库，只读）
    """
    # 目标包只解析一次：来源也在同一个包里时，直接复用这份快照（不重新解压）
    snap = _patch.inspect_package(target_data)
    target = _pick_target(snap, target_file)
    target_fields = target.get("fields") or []
    target_by_code = {f.get("code"): f for f in target_fields if f.get("code")}
    target_names = {f.get("name") for f in target_fields if f.get("name")}

    kind = str(kind or "pack")
    if kind == "upload" and not code:
        return {"ok": True, "objects": package_objects(source_data or b"")}

    if kind == "upload":
        if not source_data:
            raise ValueError("没有收到来源对象 zip")
        src_obj = _pick_object(_patch.inspect_package(source_data), code)
        src = {"code": src_obj.get("code") or code,
               "name": src_obj.get("name") or code,
               "fields": list(src_obj.get("fields") or [])}
    elif kind == "db":
        src = _db_source(code)
    else:
        src_obj = _pick_object(snap, code)
        src = {"code": src_obj.get("code") or code,
               "name": src_obj.get("name") or code,
               "fields": list(src_obj.get("fields") or [])}

    if src["code"] == target.get("code"):
        raise ValueError("来源对象和目标对象是同一个，换一个对象再移植")

    fields = []
    for f in src["fields"]:
        item = dict(f)
        item["exists"] = item.get("code") in target_by_code
        item["sameName"] = bool(
            item.get("name") and item.get("name") in target_names
            and not item["exists"])
        fields.append(item)

    # 目标里已经指向来源对象的关联字段 → 复用，不再新建一个同名「对象」字段
    reuse = None
    for f in target_fields:
        if (f.get("type") == "object"
                and str(f.get("objectType") or "") == src["code"]):
            reuse = {"code": f.get("code"), "name": f.get("name"),
                     "column": f.get("column") or ""}
            break

    return {
        "ok": True,
        "target": {"code": target.get("code"), "name": target.get("name"),
                   "file": target.get("file"), "tbl": target.get("tbl") or ""},
        "source": {"code": src["code"], "name": src["name"], "kind": kind},
        "fields": fields,
        "linkReuse": reuse,
        # 联动属于表单：目标包里没有表单时，导出的规格 Excel 也带不上它
        "hasForm": _has_form(target_data, target),
    }
