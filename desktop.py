"""Drive the UI of a specifically launched local Loginom Desktop process."""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

import psutil
import pythoncom
import websocket
import win32com.client
import win32api
import win32con
import win32event
import win32gui
import win32process

from packages import package_path

EXE = Path(os.environ.get("LOGINOM_EXE") or Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Loginom/Community/loginom.exe").resolve()
MARK = "--loginom-mcp-session"
UI = Path(__file__).with_name("ui.js").read_text(encoding="utf-8")


@contextlib.contextmanager
def locked(key):
    mutex = win32event.CreateMutex(None, False, "Local\\LoginomMCP-" + str(key))
    try:
        if win32event.WaitForSingleObject(mutex, 30000) not in (0, 0x80):
            raise RuntimeError("Окно занято другой командой MCP.")
        try:
            yield
        finally:
            win32event.ReleaseMutex(mutex)
    finally:
        win32api.CloseHandle(mutex)


def managed(process):
    try:
        if process.name().lower() != "loginom.exe" or Path(process.exe()) != EXE:
            return None
        args = process.cmdline()[1:]
        if MARK not in args:
            return None
        port = next(int(a.split("=")[1]) for a in args if a.startswith("--remote-debugging-port="))
        startup = next((a for a in args if not a.startswith("--")), "")
        return dict(session=process.pid, startup_path=startup, port=port)
    except (psutil.Error, ValueError, StopIteration):
        return None


def sessions():
    return [s for p in psutil.process_iter() if (s := managed(p))]


def target(s):
    process = psutil.Process(s["session"])
    listeners = [c.laddr.ip for c in process.net_connections(kind="tcp")
                 if c.status == psutil.CONN_LISTEN and c.laddr.port == s["port"]]
    if listeners != ["127.0.0.1"]:
        raise RuntimeError("Ожидается локальный порт, принадлежащий выбранному Loginom.")
    conn = http.client.HTTPConnection("127.0.0.1", s["port"], timeout=2)
    try:
        conn.request("GET", "/json/list")
        res = conn.getresponse()
        if res.status != 200:
            raise RuntimeError("Интерфейс Loginom ещё не готов.")
        pages = json.loads(res.read(256 * 1024))
    finally:
        conn.close()
    pages = [p for p in pages if p.get("type") == "page" and urlsplit(p.get("url","")).hostname == "localhost"
             and urlsplit(p.get("url","")).path == "/index.html"]
    if len(pages) != 1:
        raise RuntimeError("Основная страница Loginom Desktop ещё не доступна.")
    ws = urlsplit(pages[0]["webSocketDebuggerUrl"])
    if ws.scheme != "ws" or ws.hostname != "127.0.0.1" or ws.port != s["port"]:
        raise RuntimeError("Неожиданный адрес интерфейса Desktop.")
    return ws.geturl()


def native_dialogs(pid):
    found = []
    def visit(hwnd, _):
        if (win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == "#32770"
                and win32process.GetWindowThreadProcessId(hwnd)[1] == pid):
            found.append((hwnd, win32gui.GetWindowText(hwnd)))
        return True
    win32gui.EnumWindows(visit, None)
    return found


class Desktop:
    def __init__(self, s):
        self.pid = s["session"]
        self.session = s
        self.ws = None
        self.serial = 0

    def call(self, method, **params):
        if self.ws is None:
            self.ws = websocket.create_connection(target(self.session), timeout=5, suppress_origin=True,
                                                  http_no_proxy=["127.0.0.1"])
        if method.startswith("Input.") and native_dialogs(self.pid):
            return {}
        self.serial += 1
        self.ws.send(json.dumps(dict(id=self.serial, method=method, params=params)))
        self.ws.settimeout(.25)
        deadline = time.monotonic() + 6
        while True:
            try:
                msg = json.loads(self.ws.recv())
            except websocket.WebSocketTimeoutException:
                if method.startswith("Input.") and native_dialogs(self.pid):
                    return {}
                if time.monotonic() > deadline:
                    raise TimeoutError("Нет ответа от интерфейса Loginom.")
                continue
            if msg.get("id") == self.serial:
                if "error" in msg:
                    raise RuntimeError(msg["error"]["message"])
                return msg.get("result", {})

    def ui(self, method, **args):
        windows = native_dialogs(self.pid)
        if windows:
            if method in ("status", "view"):
                return {"ready":False, "dialog":windows[-1][1], "windows_dialogs":[s for _,s in windows]}
            raise ValueError("Открыт системный диалог Windows.")
        expr = "(" + UI + ")(" + json.dumps(method) + "," + json.dumps(args) + ")"
        result = self.call("Runtime.evaluate", expression=expr, returnByValue=True)
        if "exceptionDetails" in result:
            description = result["exceptionDetails"].get("exception", {}).get("description", "Ошибка интерфейса")
            raise ValueError(description.split("\n")[0])
        return result["result"].get("value")

    def mouse(self, kind, point, button="left", count=1, buttons=0):
        self.call("Input.dispatchMouseEvent", type=kind, x=point["x"], y=point["y"],
                  button=button, clickCount=count, buttons=buttons)

    def click(self, ref, button="left", count=1):
        point = self.ui("point", ref=ref)
        self.mouse("mouseMoved", point, "none", 0)
        for i in range(1, count+1):
            self.mouse("mousePressed", point, button, i, 1 if button == "left" else 2)
            self.mouse("mouseReleased", point, button, i)

    def key(self, combo):
        keys = {"Enter":13,"Escape":27,"Tab":9,"Backspace":8,"Delete":46,"Space":32,
                "ArrowDown":40,"ArrowUp":38,"ArrowLeft":37,"ArrowRight":39,"F9":120}
        parts = combo.split("+")
        if len(set(parts)) != len(parts) or any(p not in ("Ctrl","Shift") for p in parts[:-1]):
            raise ValueError("Модификаторы: Ctrl, Shift.")
        key = parts[-1]
        vk = keys.get(key)
        if vk is None and len(key)==1 and key.upper() in "ASCFVZX":
            vk = ord(key.upper())
        if not vk:
            raise ValueError("Неизвестная клавиша.")
        mods = (2 if "Ctrl" in parts[:-1] else 0) | (8 if "Shift" in parts[:-1] else 0)
        code = ("Key"+key.upper()) if len(key)==1 else key
        for kind in ("rawKeyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", type=kind, key=key.lower() if len(key)==1 else key,
                      code=code, modifiers=mods, windowsVirtualKeyCode=vk)

    def drag(self, start, end):
        # Both endpoints must be visible simultaneously after scrolling.
        self.ui("point", ref=start)
        finish = self.ui("point", **end)
        begin = self.ui("point", ref=start, scroll=False)
        self.mouse("mouseMoved", begin, "none", 0)
        self.mouse("mousePressed", begin, buttons=1)
        try:
            for step in range(1, 13):
                p = {k: begin[k] + (finish[k]-begin[k])*step/12 for k in ("x","y")}
                self.mouse("mouseMoved", p, "left", 0, 1)
                time.sleep(.015)
        finally:
            self.mouse("mouseReleased", finish)


@contextlib.contextmanager
def connection(pid):
    with locked(pid):
        try:
            s = managed(psutil.Process(pid))
        except psutil.NoSuchProcess:
            s = None
        if not s:
            raise ValueError("Сеанс закрыт. Вызовите desktop_open.")
        d = Desktop(s)
        try:
            yield d
        finally:
            if d.ws is not None:
                d.ws.close()


def launch_window(args):
    # Release the WMI COM objects before leaving this thread's COM apartment.
    def create_process():
        wmi = win32com.client.GetObject(r"winmgmts:\\.\root\cimv2")
        params = wmi.Get("Win32_Process").Methods_("Create").InParameters.SpawnInstance_()
        params.Properties_("CommandLine").Value = subprocess.list2cmdline(args)
        params.Properties_("CurrentDirectory").Value = str(EXE.parent)
        result = wmi.ExecMethod("Win32_Process", "Create", params)
        if result.ReturnValue:
            raise RuntimeError(f"Windows не смогла открыть Loginom (код {result.ReturnValue}).")
        return int(result.ProcessId)
    # Keep unsaved Desktop windows alive when the stdio client exits.
    pythoncom.CoInitialize()
    try:
        return create_process()
    finally:
        pythoncom.CoUninitialize()


def open_app(path, fresh=False):
    file = package_path(path) if path else None
    if not EXE.is_file():
        raise ValueError("loginom.exe не найден. Задайте LOGINOM_EXE.")
    with locked("launch"):
        previous = None if fresh else next((s for s in sessions() if (Path(s["startup_path"]) if s["startup_path"] else None) == file), None)
        if previous is None:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0))
                port = sock.getsockname()[1]
            args = [str(EXE)] + ([str(file)] if file else []) + [MARK, "--remote-debugging-address=127.0.0.1", f"--remote-debugging-port={port}"]
            s = dict(session=launch_window(args), startup_path=str(file or ""), port=port)
        else:
            s = previous
        deadline = time.monotonic() + 16
        last = ""
        while time.monotonic() < deadline:
            try:
                with connection(s["session"]) as d:
                    state = d.ui("status")
                    home_ready = (not file and not state["dialog"] and state["ready"]
                                  and bool(d.ui("view",section="controls",query="Создать пакет",limit=1)["items"]))
                opened_file = False
                if file and state.get("graph_ready"):
                    lock = Path(str(file)+".lck")
                    opened_file = any(Path(f.path)==lock for f in psutil.Process(s["session"]).open_files())
                if state["dialog"] or (state["ready"] and (previous or home_ready or opened_file)):
                    break
                last = state["title"]
            except (OSError, ValueError, RuntimeError, psutil.Error, websocket.WebSocketException) as exc:
                last = str(exc)
            time.sleep(.2)
        else:
            raise RuntimeError(f"Сеанс {s['session']}: не удалось подтвердить открытие. {last}")
    return dict(session=s["session"], startup_path=s["startup_path"], reused=bool(previous), **state)


def close_app(pid, save_changes):
    with connection(pid) as d:
        process = psutil.Process(pid)
        windows = []
        def find(hwnd, _):
            if (win32gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
                    and win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_0"
                    and "Loginom" in win32gui.GetWindowText(hwnd)):
                windows.append(hwnd)
            return True
        win32gui.EnumWindows(find, None)
        if len(windows) != 1:
            raise RuntimeError("Главное окно Loginom не определено однозначно.")
        initial = d.ui("status")
        if not initial["dialog"]:
            win32gui.PostMessage(windows[0], win32con.WM_CLOSE, 0, 0)
        deadline = time.monotonic()+5
        attempted_save = False
        while time.monotonic()<deadline:
            if not process.is_running():
                return {"closed":True}
            try:
                state=d.ui("status")
                if state["dialog"]:
                    if save_changes and not attempted_save and "Сохранить все несохранённые пакеты?" in state["dialog"]:
                        items=d.ui("view",section="controls",query="Сохранить и выйти",limit=3)["items"]
                        if len(items)==1:
                            attempted_save=True
                            d.click(items[0]["ref"])
                            continue
                    if not attempted_save or native_dialogs(pid):
                        return {"closed":False,**state}
            except (OSError, websocket.WebSocketException, psutil.NoSuchProcess, RuntimeError):
                pass  # The editor may destroy its CEF window just before exiting.
            time.sleep(.1)
        return {"closed":not process.is_running()}


def enter_filename(pid, path):
    if not Path(path).is_absolute():
        raise ValueError("Нужен абсолютный путь.")
    dialogs = native_dialogs(pid)
    if len(dialogs) != 1:
        raise ValueError("Ожидается одно открытое системное окно выбора файла.")
    hwnd, title = dialogs[0]
    # Explorer-style common file dialog. Identify the File name combo by control ID.
    edits = []
    def visit(child, _):
        if win32gui.GetClassName(child) == "Edit" and win32gui.IsWindowVisible(child):
            parent = win32gui.GetParent(child)
            if win32gui.GetDlgCtrlID(child) == 1001 and win32gui.GetClassName(parent) == "ComboBox":
                edits.append(child)
                return True
            while parent and parent != hwnd:
                if win32gui.GetDlgCtrlID(parent) in (0x47c, 0x480, 0x47d, 1148):
                    edits.append(child)
                    break
                parent = win32gui.GetParent(parent)
        return True
    win32gui.EnumChildWindows(hwnd, visit, None)
    if len(edits) != 1 or not win32gui.GetDlgItem(hwnd, 1):
        raise ValueError("Системный диалог не распознан как выбор файла.")
    win32gui.SendMessage(edits[0], win32con.EM_SETSEL, 0, -1)
    win32gui.SendMessage(edits[0], win32con.EM_REPLACESEL, 1, path)
    win32gui.PostMessage(win32gui.GetDlgItem(hwnd, 1), win32con.BM_CLICK, 0, 0)
    deadline = time.monotonic()+2
    while win32gui.IsWindowVisible(hwnd) and time.monotonic()<deadline:
        time.sleep(.05)
    return {"submitted": path, "dialog": title}
