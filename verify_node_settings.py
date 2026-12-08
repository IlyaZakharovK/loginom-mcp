"""Verify named edits through public MCP calls and native Loginom TSV exports."""
import asyncio
import csv
import hashlib
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent
ORDERS = "product\tqty\tprice\nA\t2\t3\nA\t3\t3\nA\t4\t5\nB\t1\t4\nB\t2\t4\n"


def stage(folder, name, source=None):
    dest = folder / name
    dest.mkdir()
    (dest / "orders.tsv").write_text(ORDERS, encoding="utf-8")
    package = dest / "Settings.lgp"
    if source:
        shutil.copyfile(source, package)
    return package


def check_preserved(before, after, calc, group):
    """Mask only the edited settings, then compare the entire serialized module."""
    def stable_xml(archive):
        root = ET.fromstring(archive.read("Unit_0/Unit.xml"))
        nodes = root.find("WorkFlow/Nodes")
        exprs = nodes.find(f"Item[@Guid='{calc}']/Component/Engine/Expressions")
        exprs.find("Item[@Name='line_total']").attrib.pop("Expression")
        added = exprs.find("Item[@Name='check_double']")
        if added is not None:
            exprs.remove(added)
        cols = nodes.find(f"Item[@Guid='{group}']/Component/InputSockets/Item[@Name='DataSource']/Socket/DataSource/ColumnDefs")
        price = cols.find("Item[@Name='price']")
        price.attrib.pop("UsageType", None)
        price.find("Extensions/Item/Extension").attrib.pop("Order", None)
        cols.find("Item[@Name='line_total']/Extensions/Item/Extension").attrib.pop("GroupFunctions")
        return ET.tostring(root)

    with zipfile.ZipFile(before) as a, zipfile.ZipFile(after) as b:
        assert set(b.namelist()) == set(a.namelist()) - {"Unit_0/Unit.bin"}
        for key in b.namelist():
            if key != "Unit_0/Unit.xml":
                assert a.read(key) == b.read(key), key
        assert stable_xml(a) == stable_xml(b)


async def verify(client, folder):
    async def call(tool, **kw):
        res = await client.call_tool(tool, kw)
        if res.isError:
            raise RuntimeError(res.content[0].text)
        return json.loads(res.content[0].text)

    async def inspect(p, **kw):
        return await call("package_inspect", path=str(p), **kw)

    async def edit(src, dst, changes):
        return await call("package_edit_copy", source=str(src), destination=str(dst), changes=changes)

    async def run(p, invalid=False):
        dest = p.parent / "result.tsv"
        assert not dest.exists()
        session = (await call("desktop_open", path=str(p)))["session"]
        try:
            result = await call("node_run", session=session, node="Выгрузка результата", wait_seconds=15)
            if invalid:
                assert result["status"] == "dialog" and not dest.exists(), result
                assert "missing_input" in str(result).lower(), result
                await call("desktop_actions", session=session, steps=[{"op":"key", "value":"Escape"}])
                if (await call("desktop_view", session=session, section="text", limit=1))["dialog"]:
                    await call("desktop_actions", session=session, steps=[{"op":"key", "value":"Enter"}])
                return result
            assert result["status"] == "active", result
            with dest.open(encoding="utf-8-sig", newline="") as stream:
                return list(csv.DictReader(stream, delimiter="\t"))
        finally:
            for attempt in range(35):
                if (await call("desktop_close", session=session, save_changes=True))["closed"]:
                    break
                await call("desktop_actions", session=session, steps=[{"op": "key", "value": "Escape"}])
                await asyncio.sleep(1)
            else:
                raise RuntimeError(f"Осталось открыто тестовое окно {session}")

    src = ROOT / "tests" / "fixtures" / "grouping.lgp"
    original_hash = hashlib.sha256(src.read_bytes()).digest()
    nodes = (await inspect(src))["items"]
    calc = next(n["id"] for n in nodes if n["type"] == "TBGCalcData")
    group = next(n["id"] for n in nodes if n["type"] == "TBGGroupDataEngine")
    expressions = await inspect(src, node=calc, view="expressions", query="line", offset=1, limit=1)
    assert expressions["matches"] == 2 and expressions["items"][0]["formula"] == "line_total + 1"
    fields = await inspect(src, node=group, view="group_fields", query="measure")
    assert [r["name"] for r in fields["items"]] == ["qty", "line_total", "line_check"]

    before = await run(stage(folder, "before", src))
    expected_before = [("A", "3", "5", "15", "17"), ("A", "5", "4", "20", "21"), ("B", "4", "3", "12", "14")]
    assert sorted((r["product"], r["price"], r["qty|Сумма"], r["line_total|Сумма"], r["line_check|Сумма"]) for r in before) == expected_before, before
    formula = dict(node=calc, field="expression", name="line_total", value="qty * price + 2")
    append = dict(node=calc, field="add_expression", name="check_double",
                  value=dict(formula="line_check * 2", type="dtInteger", label="Проверка"))
    disable_price = dict(node=group, field="group_field", name="price", value=dict(role="unused"))
    measures = dict(node=group, field="group_field", name="line_total",
                    value=dict(aggregates=["sum", "min", "max", "count", "avg"]))
    changes = [formula, append, disable_price, measures]
    edited = stage(folder, "edit")
    await edit(src, edited, changes)
    check_preserved(src, edited, calc, group)
    sub = (await inspect(edited, node=calc, view="expressions"))["items"]
    assert [(r["name"], r["position"]) for r in sub] == [("line_total", 0), ("line_check", 1), ("check_double", 2)]
    assert sub[-1]["label"] == "Проверка" and sub[-1]["type"] == "dtInteger"

    # Apply one valid edit first. A rejected second edit must not publish the copy.
    for bad in [dict(formula, node=group), dict(formula, name="missing"), dict(formula, value="  "),
                dict(append, name="LINE_TOTAL"), dict(measures, name="product"),
                dict(measures, value={"aggregates":["sum", "sum"]}), dict(disable_price, value={"role":"measure"}),
                dict(measures, name="missing"), dict(measures, value={"bad_option": True})]:
        target = folder / "rejected.lgp"
        response = await client.call_tool("package_edit_copy", dict(source=str(src), destination=str(target), changes=[formula, bad]))
        assert response.isError and not target.exists(), bad

    def compare(rows):
        columns = ["qty|Сумма", "line_total|Сумма", "line_total|Минимум", "line_total|Максимум",
                   "line_total|Количество", "line_total|Среднее", "line_check|Сумма"]
        values = {r["product"]: [float(r[c].replace(",", ".")) for c in columns] for r in rows}
        assert len(rows) == 2 and set(rows[0]) == {"product", *columns}, rows
        assert values["B"] == [3, 16, 6, 10, 2, 8, 18], values
        a = values["A"]
        assert a[:5] == [9, 41, 8, 22, 3] and abs(a[5]-41/3) < 1e-5 and a[6] == 44, values
        return values

    actual = compare(await run(edited))
    replay = stage(folder, "reopen", edited)
    assert compare(await run(replay)) == actual
    saved = {r["name"]:r for r in (await inspect(replay, node=group, view="group_fields"))["items"]}
    assert saved["price"]["role"] == "unused" and set(saved["line_total"]["aggregates"]) == set(measures["value"]["aggregates"])
    # Assign the disabled field to each active role and check the new output.
    as_measure = stage(folder, "price-measure")
    await edit(edited, as_measure, [dict(disable_price, value=dict(role="measure", aggregates=["max"]))])
    assert sorted((r["product"], r["price|Максимум"]) for r in await run(as_measure)) == [("A","5"), ("B","4")]
    as_key = stage(folder, "price-key")
    await edit(as_measure, as_key, [dict(disable_price, value=dict(role="key"))])
    assert sorted((r["product"], r["price"]) for r in await run(as_key)) == [("A","3"), ("A","5"), ("B","4")]

    standalone = ROOT / "tests" / "fixtures" / "calculator.lgp"
    calc_only = stage(folder, "new-formula")
    only_id = (await inspect(standalone, query="TBGCalcData"))["items"][0]["id"]
    await edit(standalone, calc_only, [dict(append, node=only_id, value=dict(formula="line_total * 2", type="dtInteger"))])
    assert sorted(int(r["check_double"]) for r in await run(calc_only)) == [8, 12, 16, 18, 40]

    # Configure the input schema explicitly as for a freshly connected grouping.
    initial = stage(folder, "fresh-schema")
    schema = dict(node=group, field="columns", name="input:DataSource", value=[
        dict(name="product", type="dtString", active=False), dict(name="qty", type="dtInteger", active=False)])
    await edit(src, initial, [schema, dict(disable_price, name="product", value=dict(role="key")),
                              dict(disable_price, name="qty", value=dict(role="measure", aggregates=["sum"]))])
    assert sorted((r["product"], r["qty|Сумма"]) for r in await run(initial)) == [("A","9"), ("B","3")]

    broken = stage(folder, "invalid")
    await edit(src, broken, [dict(formula, value="missing_input * price")])
    error = await run(broken, invalid=True)
    assert hashlib.sha256(src.read_bytes()).digest() == original_hash
    return dict(grouped=actual, repeated=True, invalid_formula=error["status"], rejected_edits=9)


async def main():
    folder = Path(tempfile.mkdtemp(prefix="loginom-node-settings-"))
    print(folder, flush=True)
    params = StdioServerParameters(command=sys.executable, args=["-B", "-X", "utf8", str(ROOT / "server.py")])
    async with stdio_client(params) as io, ClientSession(*io) as client:
        await client.initialize()
        print(json.dumps(await verify(client, folder), ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
