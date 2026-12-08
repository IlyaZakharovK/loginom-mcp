"""Typed operations for Loginom tabular filter, join and sort engines."""
import math
import re
import uuid
from typing import Annotated, Literal
from xml.etree import ElementTree as ET

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, StrictStr


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")


Scalar = StrictStr | StrictInt | StrictFloat
Operator = Literal["eq", "ne", "gt", "ge", "lt", "le", "is_null", "not_null"]


class Condition(Options):
    operator: Operator
    value: Scalar | None = None
    combine: Literal["and", "or"] = "and"


class FilterAdd(Options):
    node: str
    field: Literal["filter_add"]
    name: str = Field(min_length=1, description="Имя входного столбца")
    value: Condition


class FilterValue(Options):
    node: str
    field: Literal["filter_value"]
    name: str = Field(min_length=1, description="GUID условия из filter_conditions")
    value: Scalar


class JoinMode(Options):
    node: str
    field: Literal["join_type"]
    value: Literal["left", "inner", "right", "full", "difference"]


class Pair(Options):
    left: str = Field(min_length=1)
    right: str = Field(min_length=1)


class JoinKeys(Options):
    node: str
    field: Literal["join_keys"]
    value: Annotated[list[Pair], Field(min_length=1, max_length=128)]


class SortKey(Options):
    name: str = Field(min_length=1)
    direction: Literal["asc", "desc"] = "asc"


class SortOrder(Options):
    node: str
    field: Literal["sort_order"]
    value: Annotated[list[SortKey], Field(min_length=1, max_length=128)]


ENGINES = {"filter_conditions":"TBGFilterDataEngine", "join":"TBGJoinDataEngine", "sort_order":"TBGSortingEngine"}
RELATIONS = dict(eq="frtEqual", ne="frtNotEqual", gt="frtGreater", ge="frtGreaterOrEqual",
                 lt="frtLess", le="frtLessOrEqual", is_null="frtIsNull", not_null="frtIsNotNull")
MODES = dict(left="jtLeftJoin", inner="jtJoin", right="jtRightJoin", full="jtFullJoin", difference="jtDifference")
VAR_TYPES = dict(dtString="vrtString", dtInteger="vrtInt64", dtFloat="vrtDouble")
INVALID_XML = re.compile(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")


def public_name(mapping, native):
    return next((k for k, v in mapping.items() if v == native), native)


def engine(node, view):
    if node["type"] != ENGINES[view]:
        raise ValueError(f"{view} требует узел {ENGINES[view]}, выбран {node['type']}.")
    return node["engine"]


def child(parent, tag):
    found = parent.find(tag)
    return found if found is not None else ET.SubElement(parent, tag)


def column(node, port, name):
    path = f"Component/InputSockets/Item[@Name='{port}']/Socket/DataSource/ColumnDefs/Item"
    hits = [c for c in node["item"].findall(path) if c.get("Name", "").casefold() == name.casefold()]
    if len(hits) != 1:
        raise ValueError(f"В сохранённой схеме {port} ожидается одно поле {name!r}, найдено {len(hits)}.")
    return hits[0]


def editable_literal(item):
    val = item.find("CompareValue")
    return (item.get("RelationType") in [RELATIONS[k] for k in ("eq", "ne", "gt", "ge", "lt", "le")]
            and val is not None and len(item) == 1 and len(val) == 0
            and set(val.attrib) == {"VarType"} and val.get("VarType") == VAR_TYPES.get(item.get("DataType"))
            and set(item.attrib) <= {"Guid", "Name", "DisplayName", "ConcatenationType", "DataType",
                                     "RelationType", "CaseSensitive"})


def transform_rows(node, view, query, offset, limit):
    eng = engine(node, view)
    result = {"id":node["id"], "offset":offset}
    rows = []
    if view == "join":
        result["join_type"] = public_name(MODES, eng.get("JoinType", "jtLeftJoin"))
        for item in eng.findall("Links/Item"):
            left, right = item.find("Left"), item.find("Right")
            rows.append(dict(id=item.get("Guid"), left=left.get("Name") if left is not None else None,
                             right=right.get("Name") if right is not None else None))
    elif view == "sort_order":
        for pos, k in enumerate(eng.findall("SortingColumns/Item")):
            direction = k.get("SortDirection", "sdAsc")
            rows.append(dict(position=pos, name=k.get("Name"), direction={"sdAsc":"asc","sdDesc":"desc"}.get(direction, direction)))
    else:
        for pos, cond in enumerate(eng.findall("Filter/Item")):
            join = cond.get("ConcatenationType", "ctAnd")
            val = cond.find("CompareValue")
            value = (val.text or "") if val is not None else None
            rows.append(dict(position=pos, id=cond.get("Guid"), name=cond.get("Name"), type=cond.get("DataType"),
                             combine={"ctAnd":"and","ctOr":"or"}.get(join,join),
                             operator=public_name(RELATIONS, cond.get("RelationType")),
                             value=value[:240] if value is not None else None,
                             truncated=value is not None and len(value)>240, editable_value=editable_literal(cond)))
    matches = [r for r in rows if query.casefold() in " ".join(str(v) for v in r.values()).casefold()]
    return dict(result, matches=len(matches), items=matches[offset:offset+limit])


def literal(dtype, value):
    if dtype == "dtString" and isinstance(value, str):
        if INVALID_XML.search(value):
            raise ValueError("Строка содержит недопустимый для XML символ.")
        return value
    if dtype == "dtInteger" and type(value) is int and -(2**63) <= value < 2**63:
        return str(value)
    if dtype == "dtFloat" and type(value) in (int, float):
        try:
            if math.isfinite(value):
                return str(value)
        except OverflowError:
            pass
    raise ValueError(f"Укажите значение типа {dtype}. Поддержаны строка, целое Int64 и конечное число.")


def edit_filter(node, change):
    eng = engine(node, "filter_conditions")
    group = child(eng, "Filter")
    if change.field == "filter_value":
        matches = [c for c in group.findall("Item") if c.get("Guid","").casefold() == change.name.casefold()]
        if len(matches) != 1 or not editable_literal(matches[0]):
            raise ValueError("Нужен GUID одного условия с editable_value=true.")
        cond = matches[0]
        cond.find("CompareValue").text = literal(cond.get("DataType"), change.value)
        return
    opt = change.value
    col = column(node, "DataSource", change.name)
    dtype = col.get("DataType")
    if not dtype:
        raise ValueError(f"В сохранённой схеме отсутствует тип поля {change.name!r}.")
    unary = opt.operator in ("is_null", "not_null")
    if unary != (opt.value is None):
        raise ValueError("Для сравнения нужно значение, для проверки NULL значение опускается.")
    if opt.combine == "or" and group.find("Item") is None:
        raise ValueError("Первое условие должно иметь combine=and.")
    text = None if unary else literal(dtype, opt.value)
    cond = ET.SubElement(group, "Item", Guid=str(uuid.uuid4()), Name=col.get("Name"), DataType=dtype,
                         ConcatenationType="ctAnd" if opt.combine=="and" else "ctOr", RelationType=RELATIONS[opt.operator])
    if text is not None:
        ET.SubElement(cond, "CompareValue", VarType=VAR_TYPES[dtype]).text = text
    col.set("UsageType","utActive")


def key_usage(node, port, old, selected):
    """Release previously selected keys and retain unrelated input metadata."""
    for c in node["item"].findall(f"Component/InputSockets/Item[@Name='{port}']/Socket/DataSource/ColumnDefs/Item"):
        name = c.get("Name", "").casefold()
        if name in selected:
            c.set("UsageType","utActive")
        elif name in old and c.get("UsageType") == "utActive":
            c.attrib.pop("UsageType")


def edit_join(node, change):
    eng = engine(node, "join")
    if change.field == "join_type":
        eng.set("JoinType", MODES[change.value])
        return
    links = child(eng, "Links")
    previous = {}
    for link in links:
        left, right = link.find("Left"), link.find("Right")
        if link.tag != "Item" or left is None or right is None or not left.get("Name") or not right.get("Name"):
            raise ValueError("Слияние содержит связь неподдерживаемой формы.")
        key = (left.get("Name").casefold(), right.get("Name").casefold())
        if key in previous:
            raise ValueError("В исходном слиянии повторяется пара ключей.")
        previous[key] = link
    new_links, left_names, right_names = [], set(), set()
    for pair in change.value:
        left = column(node, "MainDataSource", pair.left)
        right = column(node, "JoinedDataSource", pair.right)
        a, b = left.get("Name"), right.get("Name")
        key = (a.casefold(), b.casefold())
        if key[0] in left_names or key[1] in right_names or left.get("DataType") != right.get("DataType"):
            raise ValueError("Нужны уникальные поля каждой стороны и совпадающие типы пары ключей.")
        link = previous.get(key)
        if link is None:
            link = ET.Element("Item", Guid=str(uuid.uuid4()))
            ET.SubElement(link, "Left", Name=a)
            ET.SubElement(link, "Right", Name=b)
        new_links.append(link)
        left_names.add(key[0])
        right_names.add(key[1])
    key_usage(node, "MainDataSource", {a for a,b in previous}, left_names)
    key_usage(node, "JoinedDataSource", {b for a,b in previous}, right_names)
    links[:] = new_links


def edit_sort(node, change):
    group = child(engine(node, "sort_order"), "SortingColumns")
    previous = {k.get("Name","").casefold():k for k in group if k.tag=="Item" and k.get("Name")}
    if len(previous) != len(group):
        raise ValueError("Неоднозначные или неизвестные элементы исходной сортировки.")
    keys, used = [], set()
    for spec in change.value:
        col = column(node, "DataSource", spec.name)
        name = col.get("Name")
        key = name.casefold()
        if key in used:
            raise ValueError(f"Повторный ключ сортировки {name!r}.")
        item = previous.get(key)
        if item is None:
            item = ET.Element("Item", Name=name)
        if spec.direction == "desc":
            item.set("SortDirection", "sdDesc")
        else:
            item.attrib.pop("SortDirection", None)
        keys.append(item)
        used.add(key)
    key_usage(node, "DataSource", previous, used)
    group[:] = keys
