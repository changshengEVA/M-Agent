"""Standalone desktop chat window runner hosting M-Agent in a background asyncio thread."""
from __future__ import annotations

import asyncio
from pathlib import Path
import threading
from typing import Any

from m_agent.adapters import LabConfig
from m_agent.chat.bridge import DesktopChatBridge
from m_agent.lab import LabServer, LabSession
from m_agent.profiles import ProfileManager

_CHAT_HTML_PATH = Path(__file__).resolve().parent / "chat.html"


def load_chat_html() -> str:
    """Read the self-contained desktop chat HTML document."""
    return _CHAT_HTML_PATH.read_text(encoding="utf-8")


def resolve_chat_backend(requested: str, config: LabConfig) -> str:
    """Resolve 'auto' backend choice: prefer real LLM when configured in .env."""
    if requested == "auto":
        return "llm" if config.llm is not None else "template"
    return requested


class BackgroundChatRuntime:
    """Runs LabSession (+ optional LabServer) on a dedicated asyncio background thread."""

    def __init__(
        self,
        config: LabConfig,
        *,
        backend: str = "auto",
        memory: str | None = None,
        data_dir: str | Path = "data",
        host: str = "127.0.0.1",
        enable_lab: bool = True,
        lab_port: int = 8765,
        random_env: bool = False,
        profile_manager: ProfileManager | None = None,
        profile_name: str | None = None,
        shared_gmail_dir: str | Path | None = None,
        seed_default_drive: bool = False,
    ) -> None:
        self._config = config
        self._backend = resolve_chat_backend(backend, config)
        self._memory = memory
        self._data_dir = Path(data_dir)
        self._host = host
        self._enable_lab = bool(enable_lab)
        self._lab_port = int(lab_port)
        self._random_env = bool(random_env)
        self._profile_manager = profile_manager
        self._profile_name = profile_name
        self._shared_gmail_dir = Path(shared_gmail_dir) if shared_gmail_dir is not None else None
        self._seed_default_drive = bool(seed_default_drive)

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop_event: asyncio.Event | None = None
        self._startup_error: BaseException | None = None

        self.session: LabSession | None = None
        self.server: LabServer | None = None
        self.lab_url: str | None = None
        self.bridge: DesktopChatBridge | None = None

    @property
    def backend(self) -> str:
        return self._backend

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            raise RuntimeError("BackgroundChatRuntime is not started")
        return self._loop

    def start(self, timeout: float = 15.0) -> DesktopChatBridge:
        if self._thread is not None:
            assert self.bridge is not None
            return self.bridge

        self._ready.clear()
        self._startup_error = None
        self._thread = threading.Thread(target=self._thread_main, name="m-agent-chat-runtime", daemon=True)
        self._thread.start()

        if not self._ready.wait(timeout=timeout):
            raise TimeoutError("Timed out starting M-Agent background runtime")
        if self._startup_error is not None:
            raise self._startup_error
        assert self.bridge is not None
        return self.bridge

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._run_async(loop))
        except BaseException as exc:
            self._startup_error = exc
            self._ready.set()
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            loop.close()

    async def _run_async(self, loop: asyncio.AbstractEventLoop) -> None:
        stop_event = asyncio.Event()
        self._stop_event = stop_event

        session = await LabSession.create(
            self._config,
            backend=self._backend,
            memory=self._memory,
            data_dir=self._data_dir,
            env_random=self._random_env,
            seed_default_drive=self._seed_default_drive,
            profile_name=self._profile_name,
            shared_gmail_dir=self._shared_gmail_dir,
            fallback_persona_root=(self._profile_manager.root_dir if self._profile_manager is not None else None),
        )
        self.session = session

        if self._enable_lab:
            server = LabServer(session, host=self._host, port=self._lab_port)
            try:
                await server.start()
            except OSError:
                server = LabServer(session, host=self._host, port=0)
                await server.start()
            self.server = server
            self.lab_url = f"http://{self._host}:{server.bound_port}"

        self.bridge = DesktopChatBridge(
            session,
            loop,
            lab_url=self.lab_url,
            profile_manager=self._profile_manager,
        )
        self._ready.set()

        try:
            await stop_event.wait()
        finally:
            if self.server is not None:
                await self.server.close()
                self.server = None
            elif self.session is not None:
                self.session.close()

    def stop(self, timeout: float = 5.0) -> None:
        loop = self._loop
        stop_event = self._stop_event
        if loop is not None and stop_event is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(stop_event.set)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None


def _run_tk_fallback(bridge: DesktopChatBridge) -> int:
    """Minimal stdlib tkinter fallback when pywebview is not installed."""
    import tkinter as tk
    from tkinter import messagebox, simpledialog

    root = tk.Tk()
    root.title("M-Agent")
    root.geometry("460x700")
    root.minsize(360, 480)
    root.configure(bg="#0b0f17")

    init_info = bridge.get_init()
    show_inner = tk.BooleanVar(value=False)
    items: list[dict[str, Any]] = []
    state = {"session_id": "", "last_seq": 0, "profile_name": str(init_info.get("profile_name") or "")}

    bar = tk.Frame(root, bg="#0f1522", height=40)
    bar.pack(fill=tk.X)

    info_lbl = tk.Label(bar, text="", bg="#0f1522", fg="#e5ecf6", font=("Segoe UI", 9))
    info_lbl.pack(side=tk.LEFT, padx=10, pady=8)

    log = tk.Text(
        root,
        bg="#0b0f17",
        fg="#e5ecf6",
        insertbackground="#e5ecf6",
        relief=tk.FLAT,
        wrap=tk.WORD,
        font=("Microsoft YaHei UI", 10),
        state=tk.DISABLED,
    )
    log.tag_configure("user", foreground="#93c5fd")
    log.tag_configure("agent", foreground="#e5ecf6")
    log.tag_configure("inner", foreground="#8492a6")
    log.tag_configure("error", foreground="#fda4af")
    log.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)

    def _rerender() -> None:
        log.configure(state=tk.NORMAL)
        log.delete("1.0", tk.END)
        for ev in items:
            role = ev.get("role")
            if role == "inner" and not show_inner.get():
                continue
            if role == "user":
                log.insert(tk.END, f"{ev.get('text', '')}\n\n", "user")
            elif role == "agent":
                log.insert(tk.END, f"{ev.get('text', '')}\n\n", "agent")
            elif role == "inner":
                log.insert(tk.END, f"[{ev.get('tag', '')}] {ev.get('text', '')}\n", "inner")
            elif role == "error":
                log.insert(tk.END, f"{ev.get('text', '')}\n", "error")
        log.configure(state=tk.DISABLED)
        log.see(tk.END)

    def _toggle_inner() -> None:
        show_inner.set(not show_inner.get())
        _rerender()

    def _open_profiles_dialog() -> None:
        dlg = tk.Toplevel(root)
        dlg.title("存档环境（档位）管理")
        dlg.geometry("360x320")
        dlg.configure(bg="#0f1522")
        dlg.transient(root)
        dlg.grab_set()

        listbox = tk.Listbox(
            dlg,
            bg="#0b0f17",
            fg="#e5ecf6",
            selectbackground="#1d4ed8",
            relief=tk.FLAT,
            font=("Microsoft YaHei UI", 10),
        )
        listbox.pack(fill=tk.BOTH, expand=True, padx=12, pady=(12, 8))
        names_cache: list[str] = []
        cur_cache = {"name": ""}

        def _refresh() -> None:
            res = bridge.list_profiles()
            listbox.delete(0, tk.END)
            names_cache.clear()
            if not res.get("ok"):
                return
            cur_cache["name"] = str(res.get("current") or "")
            for p in res.get("profiles") or []:
                nm = str(p["name"])
                mark = "* " if nm == cur_cache["name"] else "  "
                names_cache.append(nm)
                listbox.insert(
                    tk.END,
                    f"{mark}{nm}  (记忆 {p['memory_count']} · 归档 {p['archive_count']})",
                )
            if cur_cache["name"] in names_cache:
                idx = names_cache.index(cur_cache["name"])
                listbox.selection_set(idx)
                listbox.activate(idx)

        def _selected_name() -> str | None:
            sel = listbox.curselection()
            if not sel:
                return None
            idx = int(sel[0])
            return names_cache[idx] if 0 <= idx < len(names_cache) else None

        def _do_switch(_event: Any = None) -> None:
            nm = _selected_name()
            if not nm:
                return
            res = bridge.switch_profile(nm)
            if not res.get("ok"):
                messagebox.showerror("切换失败", str(res.get("error") or ""), parent=dlg)
                return
            items.clear()
            state["last_seq"] = 0
            _rerender()
            dlg.destroy()

        def _do_create() -> None:
            new_name = simpledialog.askstring("新建空白档", "输入新档名称（如 work、日常）：", parent=dlg)
            if not new_name:
                return
            res = bridge.create_profile(new_name)
            if not res.get("ok"):
                messagebox.showerror("创建失败", str(res.get("error") or ""), parent=dlg)
                return
            items.clear()
            state["last_seq"] = 0
            _rerender()
            dlg.destroy()

        def _do_clone() -> None:
            cur = cur_cache["name"] or "main"
            new_name = simpledialog.askstring("克隆当前档", f"基于当前档 [{cur}] 另存为新档：", parent=dlg)
            if not new_name:
                return
            res = bridge.create_profile(new_name, clone_from=cur)
            if not res.get("ok"):
                messagebox.showerror("克隆失败", str(res.get("error") or ""), parent=dlg)
                return
            items.clear()
            state["last_seq"] = 0
            _rerender()
            dlg.destroy()

        def _do_remove() -> None:
            nm = _selected_name()
            if not nm:
                return
            if not messagebox.askyesno("删除档位", f"确认删除存档 '{nm}' 及其全部记忆与记录？", parent=dlg):
                return
            res = bridge.remove_profile(nm)
            if not res.get("ok"):
                messagebox.showerror("删除失败", str(res.get("error") or ""), parent=dlg)
                return
            _refresh()

        listbox.bind("<Double-Button-1>", _do_switch)

        btn_row = tk.Frame(dlg, bg="#0f1522")
        btn_row.pack(fill=tk.X, padx=12, pady=(0, 12))
        for label, cmd in (
            ("切换至此档", _do_switch),
            ("新建空白档", _do_create),
            ("克隆当前档", _do_clone),
            ("删除选中档", _do_remove),
        ):
            tk.Button(
                btn_row,
                text=label,
                command=cmd,
                relief=tk.FLAT,
                bg="#151c2c",
                fg="#e5ecf6",
                font=("Microsoft YaHei UI", 9),
                padx=6,
                pady=4,
            ).pack(side=tk.LEFT, padx=3, expand=True, fill=tk.X)

        _refresh()

    tk.Button(bar, text="清空", command=lambda: (bridge.reset_session(), items.clear(), _rerender()), relief=tk.FLAT, bg="#151c2c", fg="#94a3b8").pack(side=tk.RIGHT, padx=4, pady=6)
    tk.Button(bar, text="内心", command=_toggle_inner, relief=tk.FLAT, bg="#151c2c", fg="#94a3b8").pack(side=tk.RIGHT, padx=4, pady=6)
    if init_info.get("profiles_enabled"):
        tk.Button(bar, text="档位", command=_open_profiles_dialog, relief=tk.FLAT, bg="#151c2c", fg="#94a3b8").pack(side=tk.RIGHT, padx=4, pady=6)

    entry = tk.Entry(root, bg="#111827", fg="#e5ecf6", insertbackground="#e5ecf6", relief=tk.FLAT, font=("Microsoft YaHei UI", 10))
    entry.pack(fill=tk.X, padx=10, pady=(0, 10), ipady=6)
    entry.focus_set()

    def _send(_event: Any = None) -> str:
        text = entry.get().strip()
        if text:
            entry.delete(0, tk.END)
            bridge.send_message(text)
        return "break"

    entry.bind("<Return>", _send)

    def _poll() -> None:
        try:
            res = bridge.poll_events(state["last_seq"], state["session_id"])
            bname = str(res.get("backend_name", ""))
            pname = str(res.get("profile_name") or "")
            if pname:
                info_lbl.configure(text=f"{bname}  [{pname}]")
                if state["profile_name"] != pname:
                    state["profile_name"] = pname
                    root.title(f"M-Agent [{pname}]")
            else:
                info_lbl.configure(text=bname)
            if res.get("reset"):
                items.clear()
                state["last_seq"] = 0
                _rerender()
            state["session_id"] = str(res.get("session_id", ""))
            new_evs = res.get("events") or []
            if new_evs:
                items.extend(new_evs)
                _rerender()
            state["last_seq"] = int(res.get("last_seq", state["last_seq"]))
        except Exception:
            pass
        root.after(150, _poll)

    _poll()
    root.mainloop()
    return 0


def run_desktop_chat(
    config: LabConfig,
    *,
    backend: str = "auto",
    memory: str | None = None,
    data_dir: str | Path = "data",
    host: str = "127.0.0.1",
    enable_lab: bool = True,
    lab_port: int = 8765,
    random_env: bool = False,
    profile_manager: ProfileManager | None = None,
    profile_name: str | None = None,
    shared_gmail_dir: str | Path | None = None,
    seed_default_drive: bool = False,
) -> int:
    """Launch the standalone desktop chat window with an optional background LabServer."""
    runtime = BackgroundChatRuntime(
        config,
        backend=backend,
        memory=memory,
        data_dir=data_dir,
        host=host,
        enable_lab=enable_lab,
        lab_port=lab_port,
        random_env=random_env,
        profile_manager=profile_manager,
        profile_name=profile_name,
        shared_gmail_dir=shared_gmail_dir,
        seed_default_drive=seed_default_drive,
    )
    bridge = runtime.start()
    try:
        info = bridge.get_init()
        line = f"M-Agent chat: backend={info['backend_name']}"
        if info.get("profile_name"):
            line += f"  env={info['profile_name']}"
        if runtime.lab_url:
            line += f"  lab={runtime.lab_url}"
        print(line, flush=True)

        try:
            import webview  # type: ignore[import-untyped]
        except ImportError:
            return _run_tk_fallback(bridge)

        webview.create_window(
            "M-Agent",
            html=load_chat_html(),
            js_api=bridge,
            width=460,
            height=700,
            min_size=(360, 480),
            background_color="#0B0F17",
            text_select=True,
        )
        webview.start()
        return 0
    finally:
        runtime.stop()
