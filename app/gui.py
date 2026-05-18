from __future__ import annotations

import tkinter as tk
from contextlib import suppress
import platform
from pathlib import Path
from tempfile import NamedTemporaryFile
import threading
from tkinter import messagebox
import webbrowser

from app import __version__
from app.config import ROOT_DIR
from app.server_control import PortInUseError, ProxyRuntime, ProxyService, ProxyStartTimeoutError
from app.version_check import VersionCheckResult, check_github_version


BG = "#f8fafc"
PANEL = "#ffffff"
LINE = "#d7dde5"
TEXT = "#111827"
MUTED = "#6b7280"
BLUE = "#2563eb"
GREEN = "#16a34a"
RED = "#dc2626"
GITHUB_URL = "https://github.com/doggy008/olala-proxy"


class ProxyControlApp:
    def __init__(self) -> None:
        _set_windows_app_user_model_id()
        self.root = tk.Tk()
        self.root.title(f"Olala Proxy v{__version__}")
        self.root.geometry("720x520")
        self.root.minsize(640, 500)
        self.root.configure(bg=BG)
        self._window_icon: tk.PhotoImage | None = None
        self._github_icon: tk.PhotoImage | None = None
        self._temp_icon_file: NamedTemporaryFile | None = None
        self._set_window_icon()

        self.status_var = tk.StringVar(value="Starting...")
        self.version_notice_var = tk.StringVar(value="")
        self.proxy_status_var = tk.StringVar(value="Proxy")
        self.ollama_status_var = tk.StringVar(value="Ollama")
        self.listen_var = tk.StringVar(value="-")
        self.upstream_var = tk.StringVar(value="-")
        self.config_var = tk.StringVar(value="-")
        self.monitor_var = tk.StringVar(value="-")
        self.auth_enabled_var = tk.BooleanVar(value=True)
        self.proxy_dot: tk.Canvas | None = None
        self.ollama_dot: tk.Canvas | None = None
        self.proxy_toggle_button: tk.Button | None = None
        self._status_refresh_job: str | None = None

        self.service = ProxyService(on_status=self._set_status_threadsafe)
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(200, self._auto_start)
        self.root.after(600, self._check_version_async)
        self._status_refresh_job = self.root.after(800, self._refresh_service_status)

    def run(self) -> None:
        self.root.mainloop()

    def _set_window_icon(self) -> None:
        ico_path = ROOT_DIR / "res" / "proxy.ico"
        if ico_path.exists():
            if platform.system() == "Windows":
                with suppress(tk.TclError):
                    self.root.iconbitmap(default=str(ico_path))
            png_bytes = _extract_png_from_ico(ico_path)
            if png_bytes is not None:
                with suppress(tk.TclError, OSError):
                    self._temp_icon_file = NamedTemporaryFile(suffix=".png", delete=False)
                    self._temp_icon_file.write(png_bytes)
                    self._temp_icon_file.close()
                    self._window_icon = tk.PhotoImage(file=self._temp_icon_file.name)
                    self.root.iconphoto(True, self._window_icon)
                    return

        png_path = ROOT_DIR / "res" / "proxy.png"
        if png_path.exists():
            with suppress(tk.TclError):
                self._window_icon = tk.PhotoImage(file=str(png_path))
                self.root.iconphoto(True, self._window_icon)

    def _build_ui(self) -> None:
        outer = tk.Frame(self.root, padx=20, pady=18, bg=BG)
        outer.pack(fill=tk.BOTH, expand=True)
        outer.grid_rowconfigure(2, weight=1)
        outer.grid_columnconfigure(0, weight=1)

        header = tk.Frame(outer, bg=BG)
        header.grid(row=0, column=0, sticky="ew")
        tk.Label(header, text="Olala Proxy", font=("Arial", 20, "bold"), fg=TEXT, bg=BG).pack(side=tk.LEFT)
        tk.Label(header, text=f"v{__version__}", fg=MUTED, bg=BG).pack(side=tk.LEFT, padx=(10, 0), pady=(6, 0))
        tk.Label(header, textvariable=self.status_var, fg=BLUE, bg=BG).pack(side=tk.RIGHT)
        tk.Label(header, textvariable=self.version_notice_var, fg=RED, bg=BG).pack(side=tk.RIGHT, padx=(0, 14))

        status_panel = self._panel(outer)
        status_panel.grid(row=1, column=0, sticky="ew", pady=(16, 12))
        self.proxy_dot = self._status_item(status_panel, "Proxy 服务", self.proxy_status_var, 0)
        self.ollama_dot = self._status_item(status_panel, "Ollama 服务", self.ollama_status_var, 1)

        details = self._panel(outer)
        details.grid(row=2, column=0, sticky="nsew")
        self._detail_row(details, "Listen", self.listen_var, 0)
        self._detail_row(details, "Upstream", self.upstream_var, 1)
        self._detail_row(details, "Monitor", self.monitor_var, 2)
        tk.Label(details, text="Auth", width=10, anchor="w", fg=MUTED, bg=PANEL).grid(row=3, column=0, sticky="w", pady=6)
        tk.Checkbutton(
            details,
            text="Enable authentication",
            variable=self.auth_enabled_var,
            command=self._toggle_auth,
            bg=PANEL,
            activebackground=PANEL,
        ).grid(row=3, column=1, sticky="w", pady=6)
        self._detail_row(details, "Config", self.config_var, 4)

        actions = tk.Frame(outer, bg=BG)
        actions.grid(row=3, column=0, sticky="ew", pady=(18, 0))

        self.proxy_toggle_button = tk.Button(actions, text="Start Proxy", command=self._toggle_proxy, width=15)
        self.proxy_toggle_button.pack(side=tk.LEFT)
        tk.Button(actions, text="Open Monitor", command=self._open_monitor, width=15).pack(side=tk.LEFT, padx=(10, 0))
        github_link = tk.Frame(actions, bg=BG)
        github_link.pack(side=tk.RIGHT)
        github_icon = self._load_github_icon()
        if github_icon is not None:
            icon_label = tk.Label(github_link, image=github_icon, bg=BG, cursor="hand2")
            icon_label.pack(side=tk.LEFT, padx=(0, 6))
            icon_label.bind("<Button-1>", lambda _event: self._open_github())
        tk.Button(github_link, text="GitHub", command=self._open_github, width=10).pack(side=tk.LEFT)

    def _panel(self, parent: tk.Widget) -> tk.Frame:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=LINE, highlightthickness=1, padx=14, pady=12)
        return panel

    def _status_item(self, parent: tk.Frame, label: str, variable: tk.StringVar, column: int) -> tk.Canvas:
        cell = tk.Frame(parent, bg=PANEL)
        cell.grid(row=0, column=column, sticky="we", padx=(0, 18 if column == 0 else 0))
        parent.grid_columnconfigure(column, weight=1)
        dot = tk.Canvas(cell, width=14, height=14, bg=PANEL, highlightthickness=0)
        dot.pack(side=tk.LEFT, padx=(0, 8))
        dot.create_oval(2, 2, 12, 12, fill=RED, outline=RED, tags=("dot",))
        text = tk.Frame(cell, bg=PANEL)
        text.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tk.Label(text, text=label, fg=TEXT, bg=PANEL, font=("Arial", 11, "bold")).pack(anchor="w")
        tk.Label(text, textvariable=variable, fg=MUTED, bg=PANEL).pack(anchor="w")
        return dot

    def _detail_row(self, parent: tk.Frame, label: str, variable: tk.StringVar, row: int) -> None:
        tk.Label(parent, text=label, width=10, anchor="w", fg=MUTED, bg=PANEL).grid(row=row, column=0, sticky="w", pady=6)
        tk.Label(parent, textvariable=variable, anchor="w", wraplength=510, fg=TEXT, bg=PANEL).grid(
            row=row, column=1, sticky="we", pady=6
        )
        parent.grid_columnconfigure(1, weight=1)

    def _auto_start(self) -> None:
        self._start_proxy()

    def _start_proxy(self) -> bool:
        try:
            runtime = self.service.start()
            self._render_runtime(runtime)
            return True
        except PortInUseError as exc:
            self.status_var.set(f"Port in use: {exc.host}:{exc.port}")
            messagebox.showwarning(
                "Olala Proxy",
                f"{exc.host}:{exc.port} is already in use.\n\n"
                "Proxy was not started.\n\n"
                "Risk note: this is the LAN-facing port. If another process is listening there, "
                "it may already be exposed to devices on your local network.",
            )
            return False
        except ProxyStartTimeoutError as exc:
            self.status_var.set(f"Start timeout: {exc.host}:{exc.port}")
            messagebox.showerror(
                "Olala Proxy",
                f"Proxy started but {exc.host}:{exc.port} did not become reachable.\n\n"
                "Check Windows Firewall, security software, or whether the selected LAN IP is still valid.",
            )
            return False
        except Exception as exc:
            self.status_var.set(f"Start failed: {exc}")
            messagebox.showerror("Olala Proxy", str(exc))
            return False

    def _stop_proxy(self) -> None:
        self.service.stop()
        self.status_var.set("Stopped")
        self._refresh_service_status(schedule_next=False)

    def _toggle_proxy(self) -> None:
        if self.service.proxy_reachable():
            self._stop_proxy()
            return
        self._start_proxy()

    def _open_monitor(self) -> None:
        if not self.service.is_running():
            if not self._start_proxy():
                return
        self.service.open_monitor()

    def _open_github(self) -> None:
        webbrowser.open(GITHUB_URL)

    def _check_version_async(self) -> None:
        def worker() -> None:
            result = check_github_version()
            with suppress(tk.TclError):
                self.root.after(0, self._render_version_result, result)

        threading.Thread(target=worker, daemon=True).start()

    def _render_version_result(self, result: VersionCheckResult) -> None:
        if result.needs_upgrade and result.remote_version is not None:
            self.version_notice_var.set(f"GitHub v{result.remote_version} available")
        else:
            self.version_notice_var.set("")

    def _load_github_icon(self) -> tk.PhotoImage | None:
        icon_path = ROOT_DIR / "res" / "github.png"
        if not icon_path.exists():
            return None
        try:
            self._github_icon = tk.PhotoImage(file=str(icon_path)).subsample(9, 9)
            return self._github_icon
        except tk.TclError:
            return None

    def _render_runtime(self, runtime: ProxyRuntime) -> None:
        self.listen_var.set(f"{runtime.host}:{runtime.port}")
        self.upstream_var.set(runtime.upstream_url)
        self.monitor_var.set(runtime.monitor_url)
        self.config_var.set(runtime.config_path)
        self.auth_enabled_var.set(runtime.auth_enabled)
        self.status_var.set("Running")
        self._refresh_service_status(schedule_next=False)

    def _toggle_auth(self) -> None:
        try:
            enabled = self.service.set_auth_enabled(self.auth_enabled_var.get())
            self.auth_enabled_var.set(enabled)
        except Exception as exc:
            self.auth_enabled_var.set(not self.auth_enabled_var.get())
            self.status_var.set(f"Auth update failed: {exc}")
            messagebox.showerror("Olala Proxy", str(exc))

    def _set_status_threadsafe(self, message: str) -> None:
        self.root.after(0, self.status_var.set, message)

    def _refresh_service_status(self, *, schedule_next: bool = True) -> None:
        proxy_ok = self.service.proxy_reachable()
        ollama_ok = self.service.upstream_reachable()
        self.proxy_status_var.set("Running" if proxy_ok else "Stopped")
        self.ollama_status_var.set("Reachable" if ollama_ok else "Not reachable")
        self._set_dot(self.proxy_dot, GREEN if proxy_ok else RED)
        self._set_dot(self.ollama_dot, GREEN if ollama_ok else RED)
        if self.proxy_toggle_button is not None:
            self.proxy_toggle_button.config(text="Stop Proxy" if proxy_ok else "Start Proxy")
        if schedule_next:
            self._status_refresh_job = self.root.after(2000, self._refresh_service_status)

    def _set_dot(self, dot: tk.Canvas | None, color: str) -> None:
        if dot is not None:
            dot.itemconfig("dot", fill=color, outline=color)

    def _on_close(self) -> None:
        if self._status_refresh_job is not None:
            with suppress(tk.TclError):
                self.root.after_cancel(self._status_refresh_job)
            self._status_refresh_job = None
        self.service.stop()
        if self._temp_icon_file is not None:
            with suppress(OSError):
                Path(self._temp_icon_file.name).unlink()
        self.root.destroy()


def _set_windows_app_user_model_id() -> None:
    if platform.system() != "Windows":
        return
    with suppress(Exception):
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Olala.Proxy.Desktop")


def _extract_png_from_ico(path: Path) -> bytes | None:
    payload = path.read_bytes()
    if len(payload) < 22 or payload[:4] != b"\x00\x00\x01\x00":
        return None
    image_count = int.from_bytes(payload[4:6], "little")
    if image_count < 1:
        return None
    best_image: bytes | None = None
    best_area = -1
    for index in range(image_count):
        entry_offset = 6 + index * 16
        if len(payload) < entry_offset + 16:
            continue
        width = payload[entry_offset] or 256
        height = payload[entry_offset + 1] or 256
        size = int.from_bytes(payload[entry_offset + 8 : entry_offset + 12], "little")
        offset = int.from_bytes(payload[entry_offset + 12 : entry_offset + 16], "little")
        image = payload[offset : offset + size]
        area = width * height
        if image.startswith(b"\x89PNG\r\n\x1a\n") and area > best_area:
            best_image = image
            best_area = area
    return best_image


def main() -> None:
    ProxyControlApp().run()
