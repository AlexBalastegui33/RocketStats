"""Standalone dark-themed Windows GUI Installer & Updater for RocketStats."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from installer.updater_core import (
    DEFAULT_GITHUB_OWNER,
    DEFAULT_GITHUB_REPO,
    ReleaseInfo,
    UpdaterError,
    apply_zip_update,
    choose_update_plan,
    default_portable_install_dir,
    download_release_asset,
    ensure_start_menu_shortcut,
    fetch_latest_release,
    read_installed_info,
    resolve_install_dir,
    stop_running_rocketstats,
)

BG_ROOT = "#0D1117"
BG_CARD = "#161B22"
BG_INPUT = "#0B0F14"
BORDER = "#30363D"
TEXT_PRIMARY = "#F8FAFC"
TEXT_SECONDARY = "#94A3B8"
TEXT_MUTED = "#64748B"
ACCENT = "#38BDF8"
GREEN = "#10B981"
GREEN_HOVER = "#34D399"
AMBER = "#F59E0B"
RED = "#F43F5E"


def _format_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "—"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


class RocketStatsInstallerApp:
    """Portable Installer + Updater GUI (100% self-contained inside chosen folder)."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        initial_install_dir: str | None = None,
        auto_update: bool = False,
    ) -> None:
        self.root = root
        self._release: ReleaseInfo | None = None
        self._busy = False
        self._cancel_event = threading.Event()
        self._show_token_row = False
        self._auto_update = bool(auto_update)
        self._auto_update_triggered = False

        if self._auto_update:
            self.root.title("RocketStats — Actualizando...")
        else:
            self.root.title("RocketStats — Instalador / Actualizador Portátil")
        self.root.resizable(False, False)
        self.root.configure(bg=BG_ROOT)

        default_dir = (
            initial_install_dir.strip()
            if initial_install_dir and initial_install_dir.strip()
            else str(default_portable_install_dir())
        )
        if not self._auto_update:
            default_dir = str(resolve_install_dir(default_dir))
        self._install_dir_var = tk.StringVar(value=default_dir)
        self._token_var = tk.StringVar(value="")
        self._launch_after_var = tk.BooleanVar(value=True)
        self._force_full_var = tk.BooleanVar(value=False)

        self._path_entry: tk.Entry | None = None
        self._browse_btn: tk.Button | None = None
        self._local_status_lbl: tk.Label | None = None
        self._remote_status_lbl: tk.Label | None = None
        self._refresh_btn: tk.Button | None = None
        self._action_btn: tk.Button | None = None
        self._cancel_btn: tk.Button | None = None

        self._setup_styles()
        if self._auto_update:
            self._build_auto_update_ui()
        else:
            self._build_ui()
        self._refresh_local_status()
        self._fit_window_geometry()
        self._start_release_check()

    def _fit_window_geometry(self) -> None:
        """Size window dynamically from widget requirements so high-DPI never clips buttons."""
        self.root.update_idletasks()
        if self._auto_update:
            w = max(480, self.root.winfo_reqwidth() + 12)
            h = max(185, self.root.winfo_reqheight() + 12)
        else:
            w = max(580, self.root.winfo_reqwidth() + 16)
            h = max(475, self.root.winfo_reqheight() + 16)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _build_auto_update_ui(self) -> None:
        """Compact progress-only updater window (skips folder selection & install options)."""
        outer = tk.Frame(self.root, bg=BG_ROOT, padx=24, pady=20)
        outer.pack(fill="both", expand=True)

        tk.Label(
            outer,
            text="Actualizando RocketStats",
            bg=BG_ROOT,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 14, "bold"),
            anchor="w",
        ).pack(fill="x")

        self._remote_status_lbl = tk.Label(
            outer,
            text=f"Carpeta: {self._install_dir_var.get()}",
            bg=BG_ROOT,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            anchor="w",
            justify="left",
            wraplength=430,
        )
        self._remote_status_lbl.pack(fill="x", pady=(2, 14))

        self._progress_lbl = tk.Label(
            outer,
            text="Buscando última versión en GitHub...",
            bg=BG_ROOT,
            fg=TEXT_SECONDARY,
            font=("Segoe UI", 9),
            anchor="w",
        )
        self._progress_lbl.pack(fill="x", pady=(0, 6))

        self._progress = ttk.Progressbar(
            outer,
            style="RS.Horizontal.TProgressbar",
            orient="horizontal",
            mode="determinate",
            maximum=100,
        )
        self._progress.pack(fill="x")

        btn_row = tk.Frame(outer, bg=BG_ROOT)
        btn_row.pack(side="bottom", fill="x", pady=(16, 0))

        self._cancel_btn = tk.Button(
            btn_row,
            text="Cancelar",
            command=self._cancel_auto_update,
            bg="#21262D",
            fg=TEXT_PRIMARY,
            activebackground="#30363D",
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            width=12,
            padx=12,
            pady=6,
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        self._cancel_btn.pack(side="right")

    def _cancel_auto_update(self) -> None:
        self._cancel_event.set()
        self.root.destroy()

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "RS.Horizontal.TProgressbar",
            troughcolor=BG_INPUT,
            background=GREEN,
            bordercolor=BORDER,
            lightcolor=GREEN,
            darkcolor=GREEN,
            thickness=10,
        )

    def _build_ui(self) -> None:
        outer = tk.Frame(self.root, bg=BG_ROOT, padx=22, pady=18)
        outer.pack(fill="both", expand=True)

        # Header
        tk.Label(
            outer,
            text="RocketStats Overlay",
            bg=BG_ROOT,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 16, "bold"),
            anchor="w",
        ).pack(fill="x")

        tk.Label(
            outer,
            text="Instalador y actualizador portátil • 100 % EAC-Safe • Tus datos nunca se borran",
            bg=BG_ROOT,
            fg=TEXT_SECONDARY,
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(fill="x", pady=(2, 14))

        # Folder Card
        card = tk.Frame(
            outer,
            bg=BG_CARD,
            highlightbackground=BORDER,
            highlightthickness=1,
            padx=14,
            pady=12,
        )
        card.pack(fill="x")

        tk.Label(
            card,
            text="Carpeta portátil de destino (todo se guarda aquí dentro):",
            bg=BG_CARD,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(fill="x")

        path_row = tk.Frame(card, bg=BG_CARD)
        path_row.pack(fill="x", pady=(6, 8))

        self._path_entry = tk.Entry(
            path_row,
            textvariable=self._install_dir_var,
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            highlightbackground=BORDER,
            highlightthickness=1,
            font=("Segoe UI", 9),
        )
        self._path_entry.pack(side="left", fill="x", expand=True, ipady=5)
        self._path_entry.bind("<FocusOut>", lambda _e: self._refresh_local_status())
        self._path_entry.bind("<Return>", lambda _e: self._refresh_local_status())

        self._browse_btn = tk.Button(
            path_row,
            text="Examinar...",
            command=self._choose_folder,
            bg="#21262D",
            fg=TEXT_PRIMARY,
            activebackground="#30363D",
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            padx=12,
            pady=4,
            font=("Segoe UI", 9),
            cursor="hand2",
        )
        self._browse_btn.pack(side="left", padx=(8, 0))

        self._local_status_lbl = tk.Label(
            card,
            text="",
            bg=BG_CARD,
            fg=ACCENT,
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
            wraplength=460,
        )
        self._local_status_lbl.pack(fill="x")

        self._remote_status_lbl = tk.Label(
            card,
            text=f"Consultando última versión en GitHub ({DEFAULT_GITHUB_OWNER}/{DEFAULT_GITHUB_REPO})...",
            bg=BG_CARD,
            fg=TEXT_SECONDARY,
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
            wraplength=460,
        )
        self._remote_status_lbl.pack(fill="x", pady=(4, 0))

        # Options
        opts = tk.Frame(outer, bg=BG_ROOT)
        opts.pack(fill="x", pady=(12, 6))

        tk.Checkbutton(
            opts,
            text="Abrir RocketStats al terminar",
            variable=self._launch_after_var,
            bg=BG_ROOT,
            fg=TEXT_PRIMARY,
            selectcolor=BG_CARD,
            activebackground=BG_ROOT,
            activeforeground=TEXT_PRIMARY,
            font=("Segoe UI", 9),
        ).pack(anchor="w")

        tk.Checkbutton(
            opts,
            text="Forzar reinstalación completa (no borra data/ ni config.json)",
            variable=self._force_full_var,
            bg=BG_ROOT,
            fg=TEXT_SECONDARY,
            selectcolor=BG_CARD,
            activebackground=BG_ROOT,
            activeforeground=TEXT_PRIMARY,
            font=("Segoe UI", 9),
        ).pack(anchor="w")

        # Optional token toggle (only needed if repo is private)
        token_toggle = tk.Label(
            outer,
            text="▸ ¿Repositorio privado? Introducir token de GitHub (opcional)",
            bg=BG_ROOT,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
            cursor="hand2",
            anchor="w",
        )
        token_toggle.pack(fill="x", pady=(4, 2))
        token_toggle.bind("<Button-1>", lambda _e: self._toggle_token_row(token_toggle))

        self._token_frame = tk.Frame(outer, bg=BG_ROOT)
        self._token_entry = tk.Entry(
            self._token_frame,
            textvariable=self._token_var,
            show="•",
            bg=BG_INPUT,
            fg=TEXT_PRIMARY,
            insertbackground=TEXT_PRIMARY,
            relief="flat",
            highlightbackground=BORDER,
            highlightthickness=1,
            font=("Segoe UI", 9),
        )
        self._token_entry.pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(
            self._token_frame,
            text="Reintentar",
            command=self._start_release_check,
            bg="#21262D",
            fg=TEXT_PRIMARY,
            activebackground="#30363D",
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            padx=10,
            pady=3,
            font=("Segoe UI", 8),
            cursor="hand2",
        ).pack(side="left", padx=(6, 0))

        # Action buttons packed at bottom first so high-DPI scaling NEVER squishes them.
        btn_row = tk.Frame(outer, bg=BG_ROOT)
        btn_row.pack(side="bottom", fill="x", pady=(16, 0))

        self._refresh_btn = tk.Button(
            btn_row,
            text="Comprobar",
            command=self._start_release_check,
            bg="#21262D",
            fg=TEXT_PRIMARY,
            activebackground="#30363D",
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            width=14,
            padx=14,
            pady=8,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        )
        self._refresh_btn.pack(side="left")

        self._action_btn = tk.Button(
            btn_row,
            text="Instalar / Actualizar",
            command=self._start_install_or_update,
            bg=GREEN,
            fg="#052E16",
            activebackground=GREEN_HOVER,
            activeforeground="#052E16",
            disabledforeground="#1E293B",
            relief="flat",
            width=22,
            padx=18,
            pady=8,
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        )
        self._action_btn.pack(side="right")

        # Progress section
        self._progress_lbl = tk.Label(
            outer,
            text="Listo para instalar o actualizar.",
            bg=BG_ROOT,
            fg=TEXT_SECONDARY,
            font=("Segoe UI", 9),
            anchor="w",
        )
        self._progress_lbl.pack(fill="x", pady=(10, 4))

        self._progress = ttk.Progressbar(
            outer,
            style="RS.Horizontal.TProgressbar",
            orient="horizontal",
            mode="determinate",
            maximum=100,
        )
        self._progress.pack(fill="x")

    def _toggle_token_row(self, label: tk.Label) -> None:
        self._show_token_row = not self._show_token_row
        if self._show_token_row:
            label.configure(text="▾ Token de GitHub (solo necesario si el repo es privado):")
            self._token_frame.pack(fill="x", pady=(2, 4), after=label)
        else:
            label.configure(text="▸ ¿Repositorio privado? Introducir token de GitHub (opcional)")
            self._token_frame.pack_forget()
        self._fit_window_geometry()

    def _choose_folder(self) -> None:
        if self._busy:
            return
        selected = filedialog.askdirectory(
            title="Elige la carpeta donde instalar RocketStats",
            initialdir=self._install_dir_var.get() or str(Path.home()),
        )
        if selected:
            resolved = resolve_install_dir(selected)
            self._install_dir_var.set(str(resolved))
            self._refresh_local_status()

    def _refresh_local_status(self) -> None:
        if self._local_status_lbl is None or self._action_btn is None:
            return
        raw_dir = self._install_dir_var.get().strip()
        install_dir = resolve_install_dir(raw_dir) if raw_dir else default_portable_install_dir()
        installed = read_installed_info(install_dir)
        if installed is None:
            self._local_status_lbl.configure(
                text=f"Estado local: Carpeta limpia → Instalación nueva en {install_dir.name}\\ (100 % portátil).",
                fg=ACCENT,
            )
            self._action_btn.configure(text="Instalar ahora")
        else:
            self._local_status_lbl.configure(
                text=(
                    f"Estado local: RocketStats detectado ({installed.version}) → "
                    "Modo Actualizar (data/tracker.db y config.json intactos)."
                ),
                fg=GREEN,
            )
            if self._release and installed.version == self._release.tag_name:
                self._action_btn.configure(text="Reinstalar / Reparar")
            else:
                self._action_btn.configure(text="Actualizar ahora")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        for widget in (
            self._action_btn,
            self._browse_btn,
            self._refresh_btn,
            self._path_entry,
        ):
            if widget is not None:
                widget.configure(state=state)

    def _start_release_check(self) -> None:
        if self._busy:
            return
        if self._auto_update:
            self._progress_lbl.configure(
                text="Consultando última versión en GitHub...",
                fg=TEXT_SECONDARY,
            )
        elif self._remote_status_lbl is not None:
            self._remote_status_lbl.configure(
                text=f"Consultando última release en {DEFAULT_GITHUB_OWNER}/{DEFAULT_GITHUB_REPO}...",
                fg=TEXT_SECONDARY,
            )
        token = self._token_var.get().strip() or None

        def _worker() -> None:
            try:
                release = fetch_latest_release(
                    DEFAULT_GITHUB_OWNER,
                    DEFAULT_GITHUB_REPO,
                    token=token,
                )
                self.root.after(0, lambda r=release: self._on_release_loaded(r))
            except UpdaterError as exc:
                self.root.after(0, lambda msg=str(exc): self._on_release_error(msg))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_release_loaded(self, release: ReleaseInfo) -> None:
        self._release = release
        raw_dir = self._install_dir_var.get().strip()
        install_dir = Path(raw_dir) if self._auto_update else resolve_install_dir(raw_dir)
        installed = read_installed_info(install_dir)
        try:
            plan = choose_update_plan(installed, release, force_full=self._force_full_var.get())
            mode_desc = (
                f"actualización rápida ({_format_size(plan.asset.size)})"
                if plan.mode == "src_only"
                else f"descarga completa ({_format_size(plan.asset.size)})"
            )
        except UpdaterError:
            mode_desc = "sin paquete compatible"

        if self._auto_update:
            self._progress_lbl.configure(
                text=f"Descargando {release.tag_name} ({mode_desc})...",
                fg=TEXT_PRIMARY,
            )
        elif self._remote_status_lbl is not None:
            if installed is not None and installed.version == release.tag_name:
                self._remote_status_lbl.configure(
                    text=f"Última versión en GitHub: {release.tag_name} — ¡Ya estás al día!",
                    fg=GREEN,
                )
            else:
                self._remote_status_lbl.configure(
                    text=f"Última versión en GitHub: {release.tag_name} • {mode_desc}",
                    fg=TEXT_PRIMARY,
                )
        self._refresh_local_status()
        if self._auto_update and not self._auto_update_triggered:
            self._auto_update_triggered = True
            self.root.after(120, self._start_install_or_update)

    def _on_release_error(self, message: str) -> None:
        self._release = None
        if self._auto_update:
            self._progress_lbl.configure(text=message.splitlines()[0], fg=RED)
            messagebox.showerror("Error actualizando RocketStats", message)
            self.root.destroy()
            return
        if self._remote_status_lbl is not None:
            self._remote_status_lbl.configure(text=message.splitlines()[0], fg=AMBER)

    def _start_install_or_update(self) -> None:
        if self._busy:
            return
        raw_dir = self._install_dir_var.get().strip()
        if not raw_dir:
            messagebox.showwarning("Carpeta requerida", "Elige una carpeta de destino válida.")
            return

        if self._auto_update:
            install_dir = Path(raw_dir)
        else:
            install_dir = resolve_install_dir(raw_dir)
            self._install_dir_var.set(str(install_dir))
            self._refresh_local_status()
        token = self._token_var.get().strip() or None
        force_full = self._force_full_var.get()

        self._cancel_event.clear()
        self._set_busy(True)
        self._progress.configure(value=0)
        self._progress_lbl.configure(text="Preparando descarga desde GitHub...", fg=TEXT_SECONDARY)

        def _worker() -> None:
            tmp_zip: Path | None = None
            try:
                release = self._release or fetch_latest_release(
                    DEFAULT_GITHUB_OWNER,
                    DEFAULT_GITHUB_REPO,
                    token=token,
                )
                installed = read_installed_info(install_dir)
                plan = choose_update_plan(installed, release, force_full=force_full)

                self.root.after(
                    0,
                    lambda: self._progress_lbl.configure(
                        text="Cerrando RocketStats.exe si estaba abierto...",
                        fg=TEXT_SECONDARY,
                    ),
                )
                stop_running_rocketstats()

                fd, tmp_name = tempfile.mkstemp(prefix="rocketstats_dl_", suffix=".zip")
                os.close(fd)
                tmp_zip = Path(tmp_name)

                def _on_progress(done: int, total: int) -> None:
                    pct = (done / total * 100.0) if total > 0 else 0.0
                    label = (
                        f"Descargando {plan.asset.name}: "
                        f"{_format_size(done)} / {_format_size(total)} ({pct:.0f}%)"
                        if total > 0
                        else f"Descargando {plan.asset.name}: {_format_size(done)}"
                    )
                    self.root.after(0, lambda p=pct, txt=label: self._update_progress(p, txt))

                download_release_asset(
                    plan.asset,
                    tmp_zip,
                    token=token,
                    progress_cb=_on_progress,
                    cancel_event=self._cancel_event,
                )

                self.root.after(
                    0,
                    lambda: self._update_progress(
                        98.0,
                        "Aplicando archivos (protegiendo data/, logs/ y config.json)...",
                    ),
                )
                apply_zip_update(
                    tmp_zip,
                    install_dir,
                    mode=plan.mode,
                    release_tag=release.tag_name,
                    runtime_version=release.runtime_version,
                )
                ensure_start_menu_shortcut(install_dir / "RocketStats.exe")
                # Keep a local copy of this installer inside the portable folder so future
                # one-click auto-updates from RocketStats.exe always find it locally.
                if getattr(sys, "frozen", False):
                    try:
                        running_exe = Path(sys.executable).resolve()
                        target_installer = (install_dir / "RocketStatsInstaller.exe").resolve()
                        if (
                            running_exe.name.lower() == "rocketstatsinstaller.exe"
                            and running_exe != target_installer
                        ):
                            shutil.copy2(running_exe, target_installer)
                    except OSError:
                        pass
                self.root.after(
                    0,
                    lambda r=release, p=plan, d=install_dir: self._on_install_success(r, p, d),
                )
            except UpdaterError as exc:
                self.root.after(0, lambda msg=str(exc): self._on_install_error(msg))
            except Exception as exc:
                self.root.after(0, lambda msg=str(exc): self._on_install_error(msg))
            finally:
                if tmp_zip is not None:
                    tmp_zip.unlink(missing_ok=True)

        threading.Thread(target=_worker, daemon=True).start()

    def _update_progress(self, pct: float, text: str) -> None:
        self._progress.configure(value=min(100.0, max(0.0, pct)))
        self._progress_lbl.configure(text=text, fg=TEXT_SECONDARY)

    def _on_install_success(self, release: ReleaseInfo, plan: object, install_dir: Path) -> None:
        del plan
        self._release = release
        self._set_busy(False)
        self._progress.configure(value=100.0)
        self._progress_lbl.configure(
            text=f"¡Listo! RocketStats {release.tag_name} instalado en {install_dir}",
            fg=GREEN,
        )
        self._refresh_local_status()

        exe_path = install_dir / "RocketStats.exe"
        if self._launch_after_var.get() and exe_path.exists():
            try:
                subprocess.Popen([str(exe_path)], cwd=str(install_dir))
            except OSError as exc:
                messagebox.showwarning(
                    "RocketStats instalado",
                    f"Instalado correctamente en {install_dir}, pero no se pudo abrir automáticamente:\n{exc}",
                )
                return
            self.root.after(400, self.root.destroy)
        else:
            messagebox.showinfo(
                "RocketStats listo",
                f"RocketStats {release.tag_name} está listo en:\n{install_dir}\n\n"
                "Tus datos (data/, logs/, config.json) se mantienen intactos dentro de esa carpeta.",
            )

    def _on_install_error(self, message: str) -> None:
        self._set_busy(False)
        self._progress.configure(value=0)
        self._progress_lbl.configure(text="Error durante la instalación/actualización.", fg=RED)
        messagebox.showerror("Error — RocketStats", message)
        if self._auto_update:
            self.root.destroy()


def parse_installer_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="RocketStats Portable Installer / Auto-Updater",
    )
    parser.add_argument(
        "--install-dir",
        type=str,
        default=None,
        help="Target RocketStats portable folder path.",
    )
    parser.add_argument(
        "--auto-update",
        action="store_true",
        help="Start updating immediately once the latest GitHub release is fetched.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_installer_args(argv)
    root = tk.Tk()
    RocketStatsInstallerApp(
        root,
        initial_install_dir=args.install_dir,
        auto_update=args.auto_update,
    )
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
