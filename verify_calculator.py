"""Verify editing a native Loginom Calculator and replay the saved package."""
import asyncio
import csv
import json
import shutil
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent
START = {"A": 40, "B": 14, "C": 21, "X": 0}
EDITED = {product: amount + 2 for product, amount in START.items()}


async def verify(client, directory):
    async def call(tool, **arguments):
        response = await client.call_tool(tool, arguments)
        if response.isError:
            raise RuntimeError(response.content[0].text)
        return json.loads(response.content[0].text)

    async def view(session, section, query=""):
        return await call("desktop_view", session=session, section=section, query=query, limit=50)

    async def control(session, label):
        for _ in range(25):
            page = await view(session, "controls", label)
            enabled = [item for item in page.get("items", []) if not item.get("disabled")]
            exact = [item for item in enabled if item["label"].split(" (")[0] == label]
            matches = exact or enabled
            if len(matches) == 1:
                return matches[0]["ref"]
            await asyncio.sleep(.2)
        raise RuntimeError(f"Expected one available control: {label}; observed {page.get('items')}")

    async def act(session, **step):
        return await call("desktop_actions", session=session, steps=[step])

    async def export(path, expected):
        target = path.parent / "result.tsv"
        if target.exists():
            raise FileExistsError(target)
        session = (await call("desktop_open", path=str(path)))["session"]
        try:
            result = await call("node_run", session=session, node="Выгрузка результата", wait_seconds=15)
            if result["status"] != "active":
                raise RuntimeError(result)
            with target.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream, delimiter="\t"))
            amounts = {row["product"]: int(row["line_total"]) for row in rows}
            if len(rows) != len(expected) or amounts != expected:
                raise RuntimeError(f"Unexpected export: {rows}")
            return amounts
        finally:
            if not (await call("desktop_close", session=session, save_changes=True)).get("closed"):
                raise RuntimeError(f"Could not close the test window: {session}")

    def stage(name, source):
        folder = directory / name
        folder.mkdir()
        package = folder / "Calculator.lgp"
        shutil.copyfile(source, package)
        shutil.copyfile(ROOT / "example" / "orders.tsv", folder / "orders.tsv")
        return package

    baseline = stage("before", ROOT / "tests" / "fixtures" / "calculator.lgp")
    before = await export(baseline, START)
    edited = stage("edit", baseline)
    session = (await call("desktop_open", path=str(edited)))["session"]
    try:
        nodes = (await view(session, "graph", "Стоимость позиции"))["items"]
        await act(session, op="click", ref=nodes[0]["ref"])
        await act(session, op="click", ref=await control(session, "Настроить узел"))
        await act(session, op="wait_text", value="qty * price")
        editor = await control(session, "textarea")
        formula = "qty * price + 2"
        # The editor owns its selection. Focus it before replacing the entire buffer.
        await act(session, op="fill", ref=editor, value=formula)
        await act(session, op="key", value="Ctrl+A")
        await act(session, op="fill", ref=editor, value=formula)
        for label in ("Далее", "Готово"):
            await act(session, op="click", ref=await control(session, label))
        for _ in range(25):
            if (await view(session, "graph", "Стоимость позиции")).get("items"):
                break
            await asyncio.sleep(.2)
        else:
            raise RuntimeError("The wizard did not return to the workflow.")
        await act(session, op="key", value="Ctrl+S")
    finally:
        if not (await call("desktop_close", session=session, save_changes=True)).get("closed"):
            raise RuntimeError(f"Could not close the test window: {session}")
    after = await export(stage("replay", edited), EDITED)
    return {"before": before, "after_reopen": after}


async def main():
    directory = Path(tempfile.mkdtemp(prefix="loginom-calculator-"))
    print(directory, flush=True)
    params = StdioServerParameters(command=sys.executable, args=["-B", "-X", "utf8", str(ROOT / "server.py")])
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        print(json.dumps(await verify(client, directory), ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
