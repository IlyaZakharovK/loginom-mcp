"""Place the components advertised by the palette and verify their saved nodes."""
import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def check_palette(client, directory):
    async def call(name, **arguments):
        response = await client.call_tool(name, arguments)
        if response.isError:
            raise RuntimeError(response.content[0].text)
        return json.loads(response.content[0].text)

    async def view(session, section, query="", offset=0):
        return await call("desktop_view", session=session, section=section,
                          query=query, offset=offset, limit=50)

    async def wait_view(session, section, predicate):
        for _ in range(50):
            state = await view(session, section)
            if predicate(state):
                return state
            await asyncio.sleep(.2)
        raise RuntimeError(f"Timed out waiting for {section}; last state: {state}")

    async def act(session, op, **args):
        return await call("desktop_actions", session=session, steps=[dict(op=op, **args)])

    async def catalog(session):
        page = await view(session, "palette")
        rows = page["items"]
        for offset in range(50, page["total"], 50):
            rows.extend((await view(session, "palette", offset=offset))["items"])
        items = {}
        group = ""
        for row in rows:
            component = row["component"]
            if component:
                items.setdefault(component, dict(component=component, label=row["label"], group=group))
            else:
                group = row["label"]
        if not items:
            raise RuntimeError("The component palette is empty.")
        return list(items.values())

    inventory = None
    results = []
    while inventory is None or len(results) < len(inventory):
        batch_number = len(results) // 8 + 1
        package = directory / f"Palette-{batch_number}.lgp"
        session = (await call("desktop_open", fresh=True))["session"]
        try:
            create = (await view(session, "controls", "Создать пакет"))["items"][0]
            await act(session, "click", ref=create["ref"])
            await wait_view(session, "controls", lambda s: s.get("windows_dialogs"))
            await act(session, "file_dialog", value=str(package))
            await wait_view(session, "graph", lambda s: s.get("canvas"))
            if inventory is None:
                inventory = await catalog(session)
            batch = inventory[len(results):len(results) + 8]
            for position, item in enumerate(batch):
                key = item["component"]
                rows = (await view(session, "palette", key))["items"]
                entry = next(row for row in rows if row["component"] == key)
                graph = await view(session, "graph")
                await act(session, "drag", ref=entry["ref"], to=graph["canvas"]["ref"],
                          x=115 + (position % 4) * 190, y=105 + (position // 4) * 220)
                graph = await wait_view(session, "graph", lambda s: s.get("dialog") or
                                        any(n["component"] == key for n in s.get("items", [])))
                if graph.get("dialog"):
                    raise RuntimeError(f"{key}: {graph['dialog']}")
                node = next(n for n in graph["items"] if n["component"] == key)
                item["desktop_title"] = node["title"]
            await act(session, "key", value="Ctrl+S")
        finally:
            closed = await call("desktop_close", session=session, save_changes=True)
            if not closed.get("closed"):
                raise RuntimeError(f"Could not close the test window: {closed}")

        page = await call("package_inspect", path=str(package), limit=60)
        rows = page["items"]
        for offset in range(60, page["matches"], 60):
            extra = await call("package_inspect", path=str(package), offset=offset, limit=60)
            rows.extend(extra["items"])
        saved = [n for n in rows if n["kind"] == "node" and not n.get("parent")]
        if len(saved) != len(batch):
            raise RuntimeError(f"{package.name}: expected {len(batch)} top-level nodes, got {len(saved)}")
        for item in batch:
            # Desktop wraps long captions and may insert whitespace even inside a word.
            title = "".join(item["desktop_title"].split())
            node = next((n for n in saved if "".join(n.get("title", "").split()) == title), None)
            if node is None:
                raise RuntimeError(f"{package.name}: missing {item['component']}")
            saved.remove(node)
            results.append(dict(**item, package=package.name, node_type=node.get("type"), guid=node["id"]))
        (directory / "palette.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{len(results)}/{len(inventory)} verified", flush=True)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", help="New output directory; defaults to a temporary directory.")
    args = parser.parse_args()
    if args.directory:
        directory = Path(args.directory).resolve()
        directory.mkdir(parents=True, exist_ok=False)
    else:
        directory = Path(tempfile.mkdtemp(prefix="loginom-palette-"))
    print(directory, flush=True)
    params = StdioServerParameters(command=sys.executable,
                                   args=["-B", "-X", "utf8", str(Path(__file__).with_name("server.py").resolve())])
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        await check_palette(client, directory)


if __name__ == "__main__":
    asyncio.run(main())
