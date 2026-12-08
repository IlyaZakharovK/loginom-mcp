"""Named settings of tabular Calculator and Grouping nodes in Loginom 7.4."""
from xml.etree import ElementTree as ET

TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
GROUP_EXTENSION = "TBGGroupDataColumnDefExtension"
GROUP_GUID = "4e016f37-9d38-4f5f-a107-5590464316e2"
ROLES = {"utGroup": "key", "utValue": "measure", None: "unused"}
FUNCTIONS = {"gdSum": "sum", "gdMin": "min", "gdMax": "max", "gdCount": "count", "gdAvg": "avg"}
NATIVE_FUNCTION = {name: native for native, name in FUNCTIONS.items()}


def collection(node, view):
    if view == "expressions":
        if node["type"] != "TBGCalcData":
            raise ValueError("Нужен узел «Калькулятор» для таблицы.")
        return node["engine"].find("Expressions")
    if node["type"] != "TBGGroupDataEngine":
        raise ValueError("Нужен узел «Группировка» для таблицы.")
    return node["item"].find("Component/InputSockets/Item[@Name='DataSource']/Socket/DataSource/ColumnDefs")


def extension(column):
    found = [e for e in column.findall("Extensions/Item/Extension") if e.get(TYPE) == GROUP_EXTENSION]
    if len(found) > 1:
        raise ValueError("У поля несколько расширений группировки.")
    return next(iter(found), None)


def role_of(column):
    native = column.get("UsageType")
    return ROLES.get(native, native)


def settings_rows(node, view, query, offset, limit):
    group = collection(node, view)
    items = [] if group is None else group.findall("Item")
    rows = []
    for pos, entry in enumerate(items):
        name = entry.get("Name", "")
        row = dict(name=name, label=entry.get("DisplayName", name), type=entry.get("DataType"))
        if view == "expressions":
            row.update(position=pos, formula=entry.get("Expression", ""))
        else:
            ext = extension(entry)
            functions = ext.get("GroupFunctions", "").split() if ext is not None else []
            order = ext.get("Order") if ext is not None else None
            row.update(role=role_of(entry), order=int(order) if order is not None else None,
                       aggregates=[FUNCTIONS.get(f, f) for f in functions])
        if query.casefold() in " ".join(str(v) for v in row.values()).casefold():
            rows.append(row)
    return dict(id=node["id"], matches=len(rows), offset=offset, items=rows[offset:offset+limit])


def named_items(group, name):
    if group is None:
        return []
    return [e for e in group.findall("Item") if e.get("Name", "").casefold() == name.casefold()]


def edit_expression(node, change):
    group = collection(node, "expressions")
    found = named_items(group, change.name)
    adding = change.field == "add_expression"
    formula = change.value.formula if adding else change.value
    if not formula.strip() or not change.name.strip():
        raise ValueError("Имя и формула выражения должны содержать текст.")
    if adding:
        if found:
            raise ValueError(f"Выражение {change.name!r} уже существует.")
        if group is None:
            group = ET.SubElement(node["engine"], "Expressions")
        expr = ET.SubElement(group, "Item", Name=change.name, DataType=change.value.type)
        if change.value.label is not None:
            expr.set("DisplayName", change.value.label)
    else:
        if len(found) != 1:
            raise ValueError(f"Ожидалось одно выражение {change.name!r}, найдено {len(found)}.")
        expr = found[0]
    expr.set("Expression", formula)


def edit_group_field(node, change):
    group = collection(node, "group_fields")
    found = named_items(group, change.name)
    if len(found) != 1:
        raise ValueError(f"Ожидалось одно входное поле {change.name!r}, найдено {len(found)}.")
    col = found[0]
    opts = change.value
    old_role = role_of(col)
    role = opts.role or old_role
    functions = opts.aggregates
    if opts.role is None and functions is None:
        raise ValueError("Укажите role или aggregates для поля группировки.")
    if role not in ROLES.values() or old_role not in ROLES.values():
        raise ValueError(f"Неизвестная роль поля: {old_role}.")
    if functions is not None:
        if role != "measure" or len(functions) != len(set(functions)):
            raise ValueError("Агрегаты должны быть уникальны и относятся только к показателю (measure).")
        if {"sum", "avg"}.intersection(functions) and col.get("DataType") not in ("dtInteger", "dtFloat"):
            raise ValueError("Для sum и avg нужно числовое поле.")
    if role == "measure" and old_role != role and functions is None:
        raise ValueError("При назначении показателя укажите aggregates.")
    ext = extension(col)
    if old_role == role and functions is None:
        return
    if ext is None and role != "unused":
        extensions = col.find("Extensions")
        if extensions is None:
            extensions = ET.SubElement(col, "Extensions")
        holder = extensions.find(f"Item[@Guid='{GROUP_GUID}']")
        if holder is not None:
            raise ValueError("Неизвестный формат расширения группировки.")
        holder = ET.SubElement(extensions, "Item", Guid=GROUP_GUID)
        ext = ET.SubElement(holder, "Extension", {TYPE: GROUP_EXTENSION})
    if old_role != role:
        if role == "unused":
            col.attrib.pop("UsageType", None)
            if ext is not None:
                ext.attrib.pop("Order", None)
        else:
            peers = [c for c in group.findall("Item") if role_of(c) == role]
            orders = []
            for peer in peers:
                details = extension(peer)
                if details is not None and "Order" in details.attrib:
                    orders.append(int(details.get("Order")))
            ext.set("Order", str(max(len(peers), max(orders, default=-1) + 1)))
            col.set("UsageType", "utGroup" if role == "key" else "utValue")
        if role != "measure" and ext is not None:
            ext.attrib.pop("GroupFunctions", None)
    if functions is not None:
        ext.set("GroupFunctions", " ".join(NATIVE_FUNCTION[f] for f in functions))
