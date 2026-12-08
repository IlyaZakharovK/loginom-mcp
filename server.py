"""MCP stdio server for the Russian Windows edition of Loginom Community."""
import json
import time
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field

from desktop import close_app, connection, enter_filename, native_dialogs, open_app, sessions
from packages import edit_copy, inspect_package
from transforms import FilterAdd, FilterValue, JoinKeys, JoinMode, SortOrder

mcp = FastMCP("Loginom Community Desktop", instructions=(
    "Для сохранённого пакета начните с package_inspect. Для работы в Desktop используйте "
    "desktop_open и session из ответа. Запрашивайте нужный раздел desktop_view и объединяйте "
    "действия в desktop_actions. view=capabilities с GUID показывает специализированные правки. "
    "Руководство агента доступно ресурсом loginom://guide/agent. Статус active подтверждает активацию."))


@mcp.resource("loginom://guide/agent", mime_type="text/markdown")
def agent_guide() -> str:
    """Руководство по возможностям, адресации и ошибкам Loginom MCP."""
    return Path(__file__).with_name("AGENTS.md").read_text(encoding="utf-8")


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


DataType = Literal["dtString", "dtInteger", "dtFloat", "dtBoolean", "dtDateTime"]


class Column(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1)
    type: DataType
    active: bool = True


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node: str
    field: Literal["title", "description", "file", "code", "setting", "columns", "sort_keys"]
    name: str = ""
    value: str | list[Column] | list[str]


class NamedEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node: str = Field(min_length=1)
    name: str = Field(min_length=1)


class ExpressionEdit(NamedEdit):
    field: Literal["expression"]
    value: str = Field(min_length=1)


class NewExpression(BaseModel):
    model_config = ConfigDict(extra="forbid")
    formula: str = Field(min_length=1)
    type: DataType
    label: str | None = None


class AddExpression(NamedEdit):
    field: Literal["add_expression"]
    value: NewExpression


class GroupOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["key", "measure", "unused"] | None = None
    aggregates: Annotated[list[Literal["sum", "min", "max", "count", "avg"]], Field(min_length=1)] | None = None


class GroupEdit(NamedEdit):
    field: Literal["group_field"]
    value: GroupOptions


Change = Annotated[Edit | ExpressionEdit | AddExpression | GroupEdit | FilterAdd | FilterValue
                   | JoinKeys | JoinMode | SortOrder, Field(discriminator="field")]


@mcp.tool(structured_output=False)
def package_inspect(path: str, query: str = "", node: str = "",
                    view: Literal["nodes", "code", "settings", "capabilities", "expressions", "group_fields",
                                  "filter_conditions", "join", "sort_order"] = "nodes",
                    offset: int = 0, limit: int = 15) -> str:
    """Прочитать сохранённый .lgp. nodes ищет узлы, node=GUID даёт порты и связи. capabilities перечисляет специальные правки узла. Специализированные представления: expressions, group_fields, filter_conditions, join, sort_order. settings — атрибуты и схемы, code — фрагмент кода. Нужен абсолютный путь."""
    maximum = 6000 if view == "code" else 60
    if offset < 0 or not 1 <= limit <= maximum:
        raise ValueError(f"offset >= 0, limit от 1 до {maximum}.")
    return compact(inspect_package(path, query, node, view, offset, limit))


@mcp.tool(structured_output=False)
def package_edit_copy(source: str, destination: str, changes: Annotated[list[Change], Field(min_length=1,max_length=200)]) -> str:
    """Создать копию .lgp с пакетом правок по GUID узла. Выберите field через view=capabilities. filter_add адресует поле, filter_value — GUID условия. join_keys и sort_order задают полные списки. columns целиком заменяет схему engine, input:порт или output:порт. Общие операции описаны в loginom://guide/agent."""
    return compact(edit_copy(source, destination, changes))


@mcp.tool(structured_output=False)
def desktop_open(path: str = "", fresh: bool = False) -> str:
    """Открыть абсолютный путь .lgp в Loginom Desktop. Пустой путь открывает стартовое окно. Возвращает session, заголовок и текст возможного диалога."""
    return compact(open_app(path, fresh))


@mcp.tool(structured_output=False)
def desktop_close(session: int, save_changes: bool = False) -> str:
    """Запросить закрытие окна. save_changes=true подтверждает «Сохранить и выйти». По умолчанию возвращает запрос Loginom о сохранении."""
    return compact(close_app(session, save_changes))


@mcp.tool(structured_output=False)
def desktop_sessions() -> str:
    """Найти открытые этим MCP экземпляры Desktop, в том числе из предыдущего чата."""
    return compact([{k:s[k] for k in ("session","startup_path")} for s in sessions()])


@mcp.tool(structured_output=False)
def desktop_view(session: int, section: Literal["graph","controls","palette","text","table"] = "graph",
                 query: str = "", offset: int = 0, limit: int = 15) -> str:
    """Краткий срез живого окна. graph показывает узлы, порты и ref холста. controls — кнопки и поля, palette — компоненты, table — видимые строки грида. query фильтрует до пагинации."""
    if offset < 0 or not 1 <= limit <= 50:
        raise ValueError("offset >= 0, limit от 1 до 50.")
    with connection(session) as d:
        result = d.ui("view", section=section, query=query, offset=offset, limit=limit)
        dialogs = native_dialogs(session)
        if dialogs:
            result["windows_dialogs"] = [s for _,s in dialogs]
        return compact(result)


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["click","double_click","right_click","fill","key","drag","file_dialog","wait_text"]
    ref: str = ""
    to: str = ""
    value: str = ""
    x: int | None = None
    y: int | None = None


def perform(d, step):
    op = step.op
    if op == "file_dialog":
        return enter_filename(d.pid, step.value)
    if native_dialogs(d.pid):
        raise ValueError("Открыт системный диалог. Для выбора пути используйте file_dialog.")
    if op in ("click","right_click","double_click"):
        d.click(step.ref, "right" if op=="right_click" else "left", 2 if op=="double_click" else 1)
    elif op == "drag":
        if (step.x is None) != (step.y is None):
            raise ValueError("Координаты x и y указываются вместе.")
        to = {"ref":step.to}
        if step.x is not None:
            to.update(x=step.x,y=step.y)
        d.drag(step.ref, to)
    elif op == "fill":
        d.ui("field", ref=step.ref)
        if step.value:
            d.call("Input.insertText", text=step.value)
        else:
            d.key("Backspace")
    elif op == "key":
        d.key(step.value)
    else:
        if not step.value.strip():
            raise ValueError("Укажите текст ожидания.")
        until = time.monotonic() + 5
        while not d.ui("view", section="text", query=step.value, limit=1)["total"]:
            if time.monotonic() >= until:
                raise TimeoutError("Ожидаемый текст не появился за 5 секунд.")
            time.sleep(.15)


@mcp.tool(structured_output=False)
def desktop_actions(session: int, steps: Annotated[list[Action], Field(min_length=1,max_length=24)]) -> str:
    """Действия по ref из desktop_view. fill/key/wait_text/file_dialog используют value. drag ведёт от ref к to (порт или холст с x,y от его угла). При ошибке учитывайте completed перед повтором."""
    with connection(session) as d:
        for i, step in enumerate(steps):
            try:
                perform(d, step)
                time.sleep(.09)
            except Exception as exc:
                raise ValueError(f"completed={i}; шаг {i+1} ({step.op}): {exc}") from exc
        return compact({"completed":len(steps), **d.ui("status"), "windows_dialogs":[s for _,s in native_dialogs(session)]})


@mcp.tool(structured_output=False)
def node_run(session: int, node: str, wait_seconds: Annotated[int, Field(ge=0,le=30)] = 8) -> str:
    """Выполнить один узел текущей схемы по точной видимой метке или ref. Возвращает active, already_active, dialog либо unconfirmed. Для долгого расчёта проверьте graph/Процессы."""
    with connection(session) as d:
        if native_dialogs(session):
            raise ValueError("В Loginom открыт системный диалог.")
        item = d.ui("node", node=node)
        d.click(item["ref"])
        time.sleep(.16)
        action = d.ui("runButton")
        if not action or action["disabled"]:
            raise ValueError("Команда выполнения недоступна для выбранного узла.")
        if action["label"] == "Деактивировать узел":
            return compact(dict(status="already_active", node=item["title"]))
        d.click(action["ref"])
        deadline = time.monotonic()+wait_seconds
        while True:
            state = d.ui("status")
            if state["dialog"]:
                return compact(dict(status="dialog", node=item["title"], message=state["dialog"]))
            action = d.ui("runButton")
            if action and action["label"] == "Деактивировать узел" and not action["disabled"]:
                return compact(dict(status="active", node=item["title"]))
            if time.monotonic() >= deadline:
                return compact(dict(status="unconfirmed", node=item["title"]))
            time.sleep(.15)


if __name__ == "__main__":
    mcp.run(transport="stdio")
