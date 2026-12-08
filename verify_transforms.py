"""Verify filter, join and sort settings through stdio MCP and Loginom exports."""
import asyncio
import csv
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent
ORDERS = "product\tqty\tprice\nA\t3\t5\nA\t2\t4\nB\t5\t8\nC\t1\t4\nZ\t0\t9\nD\t\t3\nM\t4\t5\nN\t2\t5\n"
LOOKUP = "sku\tbatch\ttier\nA\t5\tGold\nA\t5\tGold2\nA\t4\tSilver\nB\t8\tBlue\nZ\t0\tZed\nX\t1\tOther\nN\t5\tAmber\n"


async def verify(client, folder):
    async def call(tool, **kw):
        response = await client.call_tool(tool, kw)
        if response.isError:
            raise RuntimeError(response.content[0].text)
        return json.loads(response.content[0].text)

    def stage(name):
        d = folder / name
        d.mkdir()
        (d / "orders.tsv").write_text(ORDERS, encoding="utf-8-sig")
        (d / "lookup.tsv").write_text(LOOKUP, encoding="utf-8-sig")
        return d / "Test.lgp"

    async def inspect(p, **kw):
        return await call("package_inspect", path=str(p), **kw)

    async def edit(src, name, changes):
        dst = stage(name)
        await call("package_edit_copy", source=str(src), destination=str(dst), changes=changes)
        return dst

    async def run(p, check_rejected=False):
        output = p.parent / "result.tsv"
        assert not output.exists()
        session = (await call("desktop_open", path=str(p)))["session"]
        try:
            status = await call("node_run", session=session, node="Выгрузка результата", wait_seconds=15)
            assert status["status"] == "active", status
            if check_rejected:
                rejected = p.parent / "rejected.tsv"
                assert not rejected.exists()
                status = await call("node_run", session=session, node="Отброшенные строки", wait_seconds=15)
                assert status["status"] == "active", status
                with rejected.open(encoding="utf-8-sig", newline="") as stream:
                    assert sorted(r["product"] for r in csv.DictReader(stream, delimiter="\t")) == ["B", "C", "D"]
            with output.open(encoding="utf-8-sig", newline="") as stream:
                return list(csv.DictReader(stream, delimiter="\t"))
        finally:
            for attempt in range(35):
                close = await call("desktop_close", session=session, save_changes=True)
                if close["closed"]:
                    break
                await call("desktop_actions",session=session,steps=[dict(op="key",value="Escape")])
                await asyncio.sleep(1)
            else:
                raise RuntimeError(f"Осталось открыто тестовое окно {session}: {close}")

    tool_names = {t.name for t in (await client.list_tools()).tools}
    assert {"package_inspect","package_edit_copy","node_run"} <= tool_names
    assert "loginom://guide/agent" in {str(r.uri) for r in (await client.list_resources()).resources}
    guide = await client.read_resource("loginom://guide/agent")
    assert guide.contents[0].text == (ROOT / "AGENTS.md").read_text("utf-8")
    src = ROOT / "tests" / "fixtures" / "transforms.lgp"
    original = hashlib.sha256(src.read_bytes()).digest()
    nodes = (await inspect(src))["items"]
    def node_id(t):
        return next(n["id"] for n in nodes if n["type"] == t)

    filt, join, sort = [node_id(t) for t in ("TBGFilterDataEngine","TBGJoinDataEngine","TBGSortingEngine")]
    for guid, view in [(filt,"filter_conditions"),(join,"join"),(sort,"sort_order")]:
        assert (await inspect(src,node=guid,view="capabilities"))["settings_view"] == view
    imp_caps = await inspect(src, node=node_id("TBGImportTextFile"), view="capabilities")
    assert not imp_caps["specialized_edits"] and "file" in imp_caps["common_edits"] and "code" not in imp_caps["common_edits"]
    assert {"engine","output:DataSet"} <= set(imp_caps["column_scopes"])
    join_caps = await inspect(src, node=join, view="capabilities", limit=1)
    assert len(join_caps["column_scopes"]) == 1 and join_caps["column_scope_count"] >= 2
    def add(name, operator, value=None, combine="and"):
        opts = dict(operator=operator, combine=combine)
        if value is not None:
            opts["value"] = value
        return dict(node=filt, field="filter_add", name=name, value=opts)

    pairs = dict(node=join, field="join_keys", value=[dict(left="product", right="sku"),dict(left="price",right="batch")])
    order = dict(node=sort, field="sort_order", value=[dict(name="product"),dict(name="tier", direction="desc")])
    mode = dict(node=join,field="join_type",value="left")
    p = await edit(src, "left", [add("qty","ge",2),add("price","lt",7),add("product","eq","Z","or"),pairs,mode,order])
    conditions = (await inspect(p, node=filt, view="filter_conditions"))["items"]
    keys = (await inspect(p, node=join, view="join"))["items"]
    assert [c["combine"] for c in conditions] == ["and","and","or"]
    assert [k["direction"] for k in (await inspect(p, node=sort, view="sort_order"))["items"]] == ["asc","desc"]

    def simplify(rows):
        return [(r["product"], r["qty"], r["tier"]) for r in rows]

    expected = [("A","2","Silver"),("A","3","Gold2"),("A","3","Gold"),("M","4","?"),("N","2","Amber"),("Z","0","?")]
    left = simplify(await run(p, check_rejected=True))
    assert left == expected, left
    replay = stage("replay")
    shutil.copyfile(p,replay)
    assert simplify(await run(replay, check_rejected=True)) == expected
    assert (await inspect(replay,node=join,view="join"))["join_type"] == "left"
    change = dict(node=filt, field="filter_value", name=conditions[0]["id"], value=3)
    inner = await edit(replay, "inner", [change,dict(mode,value="inner")])
    assert simplify(await run(inner)) == [("A","3","Gold2"),("A","3","Gold")]
    assert (await inspect(inner,node=join,view="join"))["join_type"] == "inner"
    after = (await inspect(inner,node=filt,view="filter_conditions"))["items"]
    assert after[1:] == conditions[1:] and after[0]["value"] == "3"
    assert (await inspect(inner,node=join,view="join"))["items"] == keys

    single = await edit(p, "single-key", [dict(pairs,value=pairs["value"][:1])])
    single_rows = simplify(await run(single))
    assert len(single_rows) == 9 and ("Z","0","Zed") in single_rows, single_rows
    assert (await inspect(single,node=join,view="join"))["items"] == keys[:1]
    for kind in ("inner","right","full"):
        path = await edit(p, "mode-" + kind, [dict(mode,value=kind)])
        rows = await run(path)
        assert (await inspect(path,node=join,view="join"))["join_type"] == kind
        assert sorted(r["tier"] for r in rows if r["qty"]=="?") == ([] if kind=="inner" else ["Blue","Other","Zed"]), rows
        assert len(rows) == {"inner":4,"right":7,"full":9}[kind], rows
    difference = await edit(p, "difference", [dict(mode,value="difference"),dict(order,value=[dict(name="product")])])
    diff_rows = await run(difference)
    assert [r["product"] for r in diff_rows] == ["M","Z"] and set(diff_rows[0]) == {"product","qty","price"}, diff_rows
    assert (await inspect(difference,node=join,view="join"))["join_type"] == "difference"
    nulls = await edit(src,"nulls",[add("qty","is_null"),pairs,mode,order])
    assert simplify(await run(nulls)) == [("D","?","?")]

    orders_id = next(n["id"] for n in nodes if n["title"]=="Продажи")
    float_columns = [dict(name="product",type="dtString"),dict(name="qty",type="dtInteger"),dict(name="price",type="dtFloat")]
    schemas = [dict(node=n, field="columns", name=scope, value=float_columns) for n,scope in
               [(orders_id,"engine"),(orders_id,"output:DataSet"),(filt,"input:DataSource"),(join,"input:MainDataSource")]]
    floats = await edit(src, "decimal", [*schemas,add("price","gt",4.5),add("qty","not_null"),
                        add("product","ne","Z"),add("qty","le",4),dict(pairs,value=pairs["value"][:1]),mode,order])
    assert [r["product"] for r in await run(floats)] == ["A","A","A","M","N"]

    for bad in [add("missing","eq",2),add("qty","eq","2"),add("qty","is_null",2),add("qty","gt",1,"or"),
                dict(change,name="missing"),dict(pairs,value=[dict(left="qty",right="sku")]),
                dict(pairs,value=[pairs["value"][0]]*2),dict(mode,node=sort),dict(order,value=[dict(name="tier")]*2)]:
        target = folder / "rejected.lgp"
        res = await client.call_tool("package_edit_copy", dict(source=str(src),destination=str(target),changes=[mode,bad]))
        assert res.isError and not target.exists(), bad
    assert hashlib.sha256(src.read_bytes()).digest() == original
    return dict(left=left, inner=4, right=7, full=9, difference=2, inner_after_edit=2, single_key=len(single_rows), replay=True)


async def main():
    folder = Path(tempfile.mkdtemp(prefix="loginom-transforms-"))
    print(folder, flush=True)
    params = StdioServerParameters(command=sys.executable,args=["-B","-X","utf8",str(ROOT / "server.py")])
    async with stdio_client(params) as io, ClientSession(*io) as client:
        await client.initialize()
        print(json.dumps(await verify(client,folder),ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
