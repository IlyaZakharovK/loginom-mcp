"""Reproduce the four-node end-to-end check using only public MCP tools."""
import argparse
import asyncio
import csv
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

JAVASCRIPT = '''import { InputTable, OutputTable, DataType, DataKind } from "builtIn/Data";
OutputTable.AssignColumns([
  {Name: "revenue", DataType: DataType.Integer, DataKind: DataKind.Continuous},
  {Name: "product", DataType: DataType.String, DataKind: DataKind.Discrete}
]);
for (let i = 0; i < InputTable.RowCount; i++) {
  const qty = InputTable.Get(i, "qty");
  if (qty <= 0) continue;
  OutputTable.Append();
  OutputTable.Set("product", InputTable.Get(i, "product"));
  OutputTable.Set("revenue", qty * InputTable.Get(i, "price"));
}'''
EXPECTED = [["revenue","product"], ["14","B"], ["21","C"], ["40","A"]]
REPLAY = [["revenue","product"], ["10","A"], ["14","B"], ["21","C"]]


async def verify(client, folder):
    async def call(name, **args):
        response = await client.call_tool(name, args)
        if response.isError:
            raise RuntimeError(response.content[0].text)
        return json.loads(response.content[0].text)

    async def wait_for(check, label):
        until = time.monotonic() + 15
        while time.monotonic() < until:
            result = await check()
            if result:
                return result
            await asyncio.sleep(.2)
        raise RuntimeError("Не удалось подтвердить " + label)

    layout = folder / "Схема.lgp"
    final = folder / "Расчёт выручки.lgp"
    s = (await call("desktop_open", fresh=True))["session"]
    async def view(section, query=""):
        return await call("desktop_view", session=s, section=section, query=query, limit=30)
    async def act(**step):
        return await call("desktop_actions", session=s, steps=[step])
    async def graph():
        state = await view("graph")
        return state if state.get("canvas") else None
    async def file_dialog():
        return (await view("controls")).get("windows_dialogs")

    start = await view("controls","Создать пакет")
    await act(op="click", ref=start["items"][0]["ref"])
    await wait_for(file_dialog, "диалог создания пакета")
    await act(op="file_dialog", value=str(layout))
    await wait_for(graph, "пустую схему")
    if not layout.is_file():
        raise RuntimeError("Loginom не создал запрошенный файл.")
    components = [("importtextfile",135,90), ("javascript",365,90),
                  ("sorting",135,305), ("exporttextfile",365,305)]
    for component,x,y in components:
        palette = await view("palette",component)
        source = next(n for n in palette["items"] if n["component"]==component)
        canvas = (await graph())["canvas"]
        await act(op="drag",ref=source["ref"],to=canvas["ref"],x=x,y=y)
        async def added():
            return any(n["component"]==component for n in (await view("graph"))["items"])
        await wait_for(added, "создание " + component)

    for (upstream,*_), (downstream,*_) in zip(components,components[1:]):
        nodes = {n["component"]:n for n in (await view("graph"))["items"]}
        output = next(p for p in nodes[upstream]["ports"] if "output_table" in p["port"])
        target = next(p for p in nodes[downstream]["ports"] if "input_table" in p["port"])
        await act(op="drag",ref=output["ref"],to=target["ref"])
    await act(op="key",value="Ctrl+S")
    if not (await call("desktop_close",session=s,save_changes=True))["closed"]:
        raise RuntimeError("Редактор не подтвердил закрытие сохранённой схемы.")
    summary = await call("package_inspect",path=str(layout))
    ids = {n["type"]:n["id"] for n in summary["items"]}
    if summary["nodes"]!=4:
        raise RuntimeError(f"В сохранённой схеме {summary['nodes']} узлов вместо четырёх.")
    imp, js, sort, export = [ids[name] for name in (
        "TBGImportTextFile","TBGJavaScriptEngine","TBGSortingEngine","TBGExportTextFile")]
    edges = set()
    for node in ids.values():
        detail = await call("package_inspect",path=str(layout),node=node)
        edges.update((e["source"]["NodeGuid"],e["target"]["NodeGuid"]) for e in detail["links"])
    if not {(imp,js),(js,sort),(sort,export)}.issubset(edges):
        raise RuntimeError("В сохранённом сценарии отсутствует связь между узлами.")

    (folder/"orders.tsv").write_text("product\tqty\tprice\nA\t4\t10\nX\t0\t50\nC\t3\t7\nB\t7\t2\n",encoding="utf-8-sig")
    changes = []
    def edit(node,field,value,name=""):
        changes.append(dict(node=node,field=field,value=value,name=name))
    inp = [dict(name="product",type="dtString"),dict(name="qty",type="dtInteger"),dict(name="price",type="dtInteger")]
    out = [dict(name="revenue",type="dtInteger"),inp[0]]
    for node,title in [(imp,"Продажи"),(js,"Расчёт выручки"),(sort,"По возрастанию выручки"),(export,"Выгрузка результата")]:
        edit(node,"title",title)
    edit(imp,"file","orders.tsv")
    edit(imp,"columns",inp,"engine")
    edit(imp,"columns",inp,"output:DataSet")
    edit(js,"code",JAVASCRIPT)
    edit(js,"setting","true","CodeConfigurableColumns")
    edit(js,"columns",inp,"input:DataSource")
    edit(js,"columns",out,"output:DataSet")
    edit(sort,"sort_keys",["revenue"])
    edit(sort,"columns",[out[0],out[1]|{"active":False}],"input:DataSource")
    edit(sort,"columns",out,"output:DataSource")
    edit(export,"file","result.tsv")
    await call("package_edit_copy",source=str(layout),destination=str(final),changes=changes)

    async def calculate(package,expected):
        target = package.parent/"result.tsv"
        if target.exists():
            raise FileExistsError(target)
        state = await call("desktop_open",path=str(package))
        execution = await call("node_run",session=state["session"],node="Выгрузка результата",wait_seconds=20)
        if execution["status"]!="active":
            raise RuntimeError(str(execution))
        with target.open(encoding="utf-8-sig",newline="") as stream:
            rows = list(csv.reader(stream,delimiter="\t"))
        if rows!=expected:
            raise RuntimeError(f"Неожиданный результат экспорта: {rows!r}")
        if not (await call("desktop_close",session=state["session"],save_changes=True))["closed"]:
            raise RuntimeError("Не удалось закрыть рассчитанный пакет.")
        return rows
    first = await calculate(final,EXPECTED)
    repeat = folder/"Повтор"
    repeat.mkdir()
    shutil.copyfile(final,repeat/final.name)
    original = (folder/"orders.tsv").read_text(encoding="utf-8-sig")
    (repeat/"orders.tsv").write_text(original.replace("A\t4\t10","A\t1\t10"),encoding="utf-8-sig")
    second = await calculate(repeat/final.name,REPLAY)
    return {"package":str(final),"nodes":4,"data_links":3,"runs":2,"first":first,"replay":second}


async def main():
    parser = argparse.ArgumentParser(description="Сквозная проверка MCP в установленном Loginom Desktop")
    parser.add_argument("directory",nargs="?",help="Новая папка для результатов. По умолчанию используется временная.")
    args = parser.parse_args()
    if args.directory:
        folder = Path(args.directory).resolve()
        folder.mkdir(parents=True,exist_ok=False)
    else:
        folder = Path(tempfile.mkdtemp(prefix="loginom-mcp-"))
    started = time.monotonic()
    params = StdioServerParameters(command=sys.executable,args=["-B","-X","utf8",str(Path(__file__).with_name("server.py").resolve())])
    async with stdio_client(params) as (read,write):
        async with ClientSession(read,write) as client:
            await client.initialize()
            result = await verify(client,folder)
    result["seconds"] = round(time.monotonic()-started,1)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    asyncio.run(main())
