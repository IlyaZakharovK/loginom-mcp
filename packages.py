"""Compact views and copy-on-edit operations for Loginom Desktop 7.x packages."""
from __future__ import annotations

import os
import copy
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from node_settings import edit_expression, edit_group_field, settings_rows
from transforms import ENGINES, edit_filter, edit_join, edit_sort, transform_rows

XSI = "http://www.w3.org/2001/XMLSchema-instance"
TYPE = "{" + XSI + "}type"
ET.register_namespace("xsi", XSI)


def package_path(value: str, *, existing=True) -> Path:
    path = Path(value)
    if not path.is_absolute() or path.suffix.lower() != ".lgp":
        raise ValueError("Укажите абсолютный путь к файлу .lgp.")
    path = path.resolve()
    if existing and not path.is_file():
        raise ValueError(f"Файл не найден: {path}")
    return path


def xml(archive, name):
    if archive.getinfo(name).file_size > 96 * 1024 * 1024:
        raise ValueError(f"XML превышает 96 МиБ: {name}")
    return ET.fromstring(archive.read(name))


class Package:
    def __init__(self, archive):
        names = archive.namelist()
        if "PackageInfo.xml" not in names or any(i.flag_bits & 1 for i in archive.infolist()):
            raise ValueError("Нужен незашифрованный пакет Loginom с XML-представлением.")
        if len(set(names)) != len(names):
            raise ValueError("В архиве несколько записей с одним именем.")
        self.meta = xml(archive, "PackageInfo.xml").attrib
        self.units = {}
        self.nodes = []
        self.edges = []
        for name in names:
            if not re.fullmatch(r"[^/]+/Unit\.xml", name, re.I):
                continue
            self.units[name] = xml(archive, name)
            self.walk(self.units[name], name, "")
        if not self.units:
            raise ValueError("Модули с XML-сценариями отсутствуют.")

    def walk(self, model, unit, parent):
        for group, kind in (("WorkFlow", "node"), ("ModelViews", "view")):
            for item in model.findall(f"{group}/Nodes/Item"):
                guid = item.get("Guid", "")
                engine = item.find("Component/Engine")
                if engine is None:
                    engine = item.find("View")
                entry = dict(id=guid, title=item.get("DisplayName") or item.get("Name") or "",
                             type=engine.get(TYPE, "") if engine is not None else "",
                             kind=kind, unit=unit, parent=parent, item=item, engine=engine)
                self.nodes.append(entry)
                for sub in item.findall("Component/Engine/ModelUnit"):
                    self.walk(sub, unit, "/".join(filter(None, (parent, guid))))
            for item in model.findall(f"{group}/Links/Item"):
                source, target = item.find("SourcePort"), item.find("TargetPort")
                if source is not None and target is not None:
                    self.edges.append((unit, parent, source.attrib, target.attrib))

    def select(self, guid):
        matches = [n for n in self.nodes if n["id"].lower() == guid.lower()]
        if len(matches) != 1:
            raise ValueError(f"GUID должен указывать на один узел. Совпадений: {len(matches)}")
        return matches[0]

    @staticmethod
    def brief(n):
        return {key: n[key] for key in ("id", "title", "type", "kind", "unit", "parent") if n[key]}

    def describe(self, guid, offset, limit):
        n = self.select(guid)
        row = self.brief(n)
        element, engine = n["item"], n["engine"]
        row["description"] = element.get("Description", "")[:600]
        if engine is not None:
            if "FileName" in engine.attrib:
                row["file"] = engine.get("FileName")
            if "Code" in engine.attrib:
                row["code_chars"] = len(engine.get("Code"))
        row["ports"] = {}
        for direction in ("InputPorts", "OutputPorts"):
            ports = element.findall(direction + "/Item")
            row["ports"][direction] = [dict(id=p.get("Guid"), name=p.get("Name"), label=p.get("DisplayName")) for p in ports[offset:offset+limit]]
            row["ports"][direction + "Total"] = len(ports)
        edges = [dict(source=s, target=t) for unit, parent, s, t in self.edges
                 if unit == n["unit"] and parent == n["parent"] and n["id"] in (s.get("NodeGuid"), t.get("NodeGuid"))]
        row.update(links=edges[offset:offset+limit], link_count=len(edges))
        return row


def capabilities(node, offset, limit):
    targets = {"TBGCalcData": ("expressions", ["expression", "add_expression"]),
               "TBGGroupDataEngine": ("group_fields", ["group_field"]),
               ENGINES["filter_conditions"]: ("filter_conditions", ["filter_add", "filter_value"]),
               ENGINES["join"]: ("join", ["join_type", "join_keys"]),
               ENGINES["sort_order"]: ("sort_order", ["sort_order"])}
    view, edits = targets.get(node["type"], (None, []))
    eng = node["engine"]
    common = ["title", "description"]
    scopes = []
    if eng is not None:
        common.append("setting")
        if "FileName" in eng.attrib:
            common.append("file")
        if "Code" in eng.attrib:
            common.append("code")
        if eng.find("ColumnDefs") is not None:
            scopes.append("engine")
        if view == "sort_order" and eng.find("SortingColumns") is not None:
            edits = [*edits, "sort_keys"]
    for tag, direction in (("InputSockets", "input"), ("OutputSockets", "output")):
        for port in node["item"].findall(f"Component/{tag}/Item"):
            if port.get("Name") and port.find("Socket/DataSource/ColumnDefs") is not None:
                scopes.append(f"{direction}:{port.get('Name')}")
    if scopes:
        common.append("columns")
    return dict(id=node["id"], type=node["type"], settings_view=view, specialized_edits=edits,
                common_edits=common, column_scopes=scopes[offset:offset+limit], column_scope_count=len(scopes))


def inspect_package(path, query, node, view, offset, limit):
    with zipfile.ZipFile(package_path(path)) as archive:
        pkg = Package(archive)
        if view == "capabilities":
            return capabilities(pkg.select(node), offset, limit)
        if view in ENGINES:
            return transform_rows(pkg.select(node), view, query, offset, limit)
        if view in ("expressions", "group_fields"):
            return settings_rows(pkg.select(node), view, query, offset, limit)
        if view == "settings":
            n = pkg.select(node)
            engine = n["engine"]
            if engine is None:
                raise ValueError("У этого элемента нет настроек Engine.")
            settings = [{"name":k,"value":v[:180]} for k,v in engine.attrib.items()
                        if k not in (TYPE,"Code") and not re.search("password|secret|token",k,re.I)]
            for scope,group in [("engine",engine.find("ColumnDefs")),
                                ("sort_keys",engine.find("SortingColumns"))]:
                if group is not None:
                    settings.extend({"scope":scope,**c.attrib} for c in group.findall("Item"))
            for direction,tag in (("input","InputSockets"),("output","OutputSockets")):
                for port in n["item"].findall(f"Component/{tag}/Item"):
                    scope=direction+":"+port.get("Name","")
                    settings.extend({"scope":scope,**c.attrib} for c in port.findall("Socket/DataSource/ColumnDefs/Item"))
            result = [s for s in settings if query.casefold() in " ".join(s.values()).casefold()]
            return dict(id=node,matches=len(result),items=[{k:v[:180] for k,v in s.items()} for s in result[offset:offset+limit]])
        if view == "code":
            engine = pkg.select(node)["engine"]
            if engine is None or "Code" not in engine.attrib:
                raise ValueError("У этого узла нет поля Code.")
            code = engine.get("Code")
            return dict(text=code[offset:offset+limit], total_chars=len(code), offset=offset)
        if node:
            return pkg.describe(node, offset, limit)
        rows = [n for n in pkg.nodes if query.casefold() in (n["title"]+" "+n["type"]).casefold()]
        return dict(name=pkg.meta.get("Name"), version=pkg.meta.get("ApplicationVersion"),
                    modules=len(pkg.units), nodes=sum(n["kind"] == "node" for n in pkg.nodes),
                    visualizers=sum(n["kind"] == "view" for n in pkg.nodes), links=len(pkg.edges),
                    matches=len(rows), offset=offset, items=[pkg.brief(n) for n in rows[offset:offset+limit]])


def apply_edit(node, change):
    value, field = change.value, change.field
    engine, item = node["engine"], node["item"]
    if field in ("filter_add", "filter_value"):
        return edit_filter(node, change)
    if field in ("join_type", "join_keys"):
        return edit_join(node, change)
    if field == "sort_order":
        return edit_sort(node, change)
    if field in ("expression", "add_expression"):
        return edit_expression(node, change)
    if field == "group_field":
        return edit_group_field(node, change)
    if field in ("columns","sort_keys"):
        if not isinstance(value, list) or not value:
            raise ValueError(f"{field}: нужен непустой список.")
        if field == "sort_keys":
            group = engine.find("SortingColumns") if engine is not None else None
            if group is None or any(not isinstance(v,str) or not v for v in value):
                raise ValueError("sort_keys требует узел сортировки и имена полей.")
            group[:] = [ET.Element("Item", Name=v) for v in value]
            return
        if any(isinstance(v,str) for v in value) or len({v.name for v in value}) != len(value):
            raise ValueError("Укажите уникальные столбцы с name и type.")
        input_port = False
        if change.name == "engine":
            group = engine.find("ColumnDefs") if engine is not None else None
        else:
            direction, _, port = change.name.partition(":")
            if direction not in ("input","output"):
                raise ValueError("Область columns: engine, input:имя или output:имя.")
            input_port = direction == "input"
            sockets = item.findall("Component/"+("InputSockets" if input_port else "OutputSockets")+"/Item")
            socket = next((p.find("Socket") for p in sockets if p.get("Name")==port),None)
            group = socket.find("DataSource/ColumnDefs") if socket is not None else None
            if group is not None:
                socket.attrib.pop("Virgin", None)
        if group is None:
            raise ValueError(f"Отсутствует табличная схема {change.name}.")
        group[:] = []
        for col in value:
            attrs = dict(Name=col.name, DataType=col.type, DataKind="dkDiscrete" if col.type in ("dtString","dtBoolean") else "dkContinuous")
            if input_port:
                attrs["InputColumnInfoName"] = col.name
            if (input_port or change.name=="engine") and col.active:
                attrs["UsageType"] = "utActive"
            ET.SubElement(group,"Item",attrs)
        return
    if not isinstance(value,str):
        raise ValueError(f"{field}: нужна строка.")
    if field in ("title", "description"):
        item.set("DisplayName" if field == "title" else "Description", value)
        if field == "title":
            item.set("GenerateNodeTitle", "false")
        return
    if engine is None:
        raise ValueError("У выбранного элемента отсутствует Engine.")
    if field == "setting":
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*",change.name):
            raise ValueError("Укажите имя атрибута движка.")
        engine.set(change.name,value)
    else:
        key = {"file":"FileName","code":"Code"}[field]
        if key not in engine.attrib:
            raise ValueError(f"Узел {change.node} не содержит поля {key}.")
        engine.set(key,value)


def edit_copy(source, destination, changes):
    src, dest = package_path(source), package_path(destination, existing=False)
    if dest.exists() or Path(str(dest) + ".lck").exists():
        raise ValueError("Укажите новое имя для выходного пакета.")
    changed = set()
    staged = None
    try:
        with zipfile.ZipFile(src) as original:
            pkg = Package(original)
            for c in changes:
                n = pkg.select(c.node)
                apply_edit(n, c)
                changed.add(n["unit"])
            # Desktop can restore a unit from XML when its binary cache is absent.
            obsolete = {name[:-4] + ".bin" for name in changed}
            with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False, suffix=".tmp") as tmp:
                staged = Path(tmp.name)
            with zipfile.ZipFile(staged, "w") as out:
                out.comment = original.comment
                for info in original.infolist():
                    if info.filename in obsolete:
                        continue
                    if info.filename in changed:
                        out.writestr(copy.copy(info), ET.tostring(pkg.units[info.filename], encoding="utf-8", xml_declaration=True))
                    else:
                        with original.open(info) as r, out.open(copy.copy(info), "w") as w:
                            shutil.copyfileobj(r, w)
        # On Windows rename fails atomically if another writer already published dest.
        os.rename(staged, dest)
        return dict(path=str(dest), edits=len(changes), modules=len(changed))
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
