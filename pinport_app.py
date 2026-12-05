"""
PinPort -- desktop app for exporting your Pinterest boards.

A small Tkinter window: paste a link to your Pinterest profile, click
"Load boards", pick the boards you want from the list, and download them.
It drives a visible Chrome/Edge via Playwright and reuses the signed-in
session logic from export.py (you sign in yourself once, in the browser
window -- the app never sees your password).

Run:  python pinport_app.py        (or double-click the built PinPort.exe)
"""

from __future__ import annotations

import os
import queue
import re
import threading
import tkinter as tk
import zipfile
from datetime import datetime
from pathlib import Path
from tkinter import ttk, filedialog, messagebox

import export
from playwright.sync_api import sync_playwright

APP_DIR = export.BASE  # where the login session (browser-profile/) lives
DEFAULT_PROFILE = "https://cz.pinterest.com/novotnapajush/"


def safe_dirname(name: str) -> str:
    """A folder name that is safe on Windows, derived from a board name."""
    s = re.sub(r'[<>:"/\\|?*\n\r\t]+', " ", name or "").strip().strip(".")
    s = re.sub(r"\s+", " ", s)
    return s[:80] or "board"


def zip_folders(out: Path, subdirs: list[Path]) -> Path:
    """Bundle the given subfolders of `out` into one ZIP (photos mode)."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    zip_path = out / f"PinPort-photos-{stamp}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for d in subdirs:
            if d.exists():
                for f in sorted(d.iterdir()):
                    if f.is_file():
                        zf.write(f, f"{d.name}/{f.name}")
    return zip_path


def normalize_profile_url(text: str) -> str:
    """Turn whatever the user pasted into a profile URL."""
    s = (text or "").strip()
    if not s:
        return ""
    if "pinterest." in s:
        if "://" not in s:
            s = "https://" + s
    else:
        s = "https://www.pinterest.com/" + s.strip("/")
    if not s.endswith("/"):
        s += "/"
    return s


class PinPortApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.boards: list[dict] = []
        self.board_vars: list[tuple[tk.BooleanVar, dict]] = []
        self._login_event: threading.Event | None = None

        root.title("PinPort — Pinterest board exporter")
        root.geometry("880x860")
        root.minsize(760, 720)
        root.configure(bg=self.BG)
        self._init_style()
        self._build_ui()
        self.root.after(80, self._pump)

    # palette -----------------------------------------------------------------
    RED = "#E60023"       # Pinterest red
    RED_DARK = "#AD081B"
    BG = "#FFFFFF"
    CARD = "#F7F7F8"
    LINE = "#E4E4E7"
    INK = "#1A1A1A"
    MUTE = "#6B6B70"

    def _init_style(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")  # recolourable, unlike the vista theme
        except tk.TclError:
            pass
        BG, CARD, INK, MUTE, LINE = self.BG, self.CARD, self.INK, self.MUTE, self.LINE
        base = ("Segoe UI", 10)
        style.configure(".", background=BG, foreground=INK, font=base)
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=CARD)
        style.configure("TLabel", background=BG, foreground=INK, font=base)
        style.configure("Card.TLabel", background=CARD, foreground=INK)
        style.configure("Muted.TLabel", background=BG, foreground=MUTE,
                        font=("Segoe UI", 9))
        style.configure("CardMuted.TLabel", background=CARD, foreground=MUTE,
                        font=("Segoe UI", 9))
        style.configure("Section.TLabel", background=BG, foreground=INK,
                        font=("Segoe UI", 11, "bold"))
        style.configure("TEntry", fieldbackground="#FFFFFF", bordercolor=LINE,
                        relief="flat", padding=6)
        style.configure("TCheckbutton", background=BG, foreground=INK)
        style.map("TCheckbutton", background=[("active", BG)])
        style.configure("Card.TCheckbutton", background=CARD, foreground=INK)
        style.map("Card.TCheckbutton", background=[("active", CARD)])
        style.configure("Card.TRadiobutton", background=CARD, foreground=INK)
        style.map("Card.TRadiobutton", background=[("active", CARD)])
        # Accent (primary) button — Pinterest red, flat
        style.configure("Accent.TButton", background=self.RED, foreground="#FFFFFF",
                        font=("Segoe UI", 10, "bold"), borderwidth=0,
                        focuscolor=self.RED, padding=(16, 9))
        style.map("Accent.TButton",
                  background=[("active", self.RED_DARK), ("disabled", "#E7A6AE")],
                  foreground=[("disabled", "#FFFFFF")])
        # Ghost (secondary) button
        style.configure("Ghost.TButton", background=CARD, foreground=INK,
                        borderwidth=1, bordercolor=LINE, padding=(12, 7),
                        font=base)
        style.map("Ghost.TButton", background=[("active", "#ECECEE")],
                  bordercolor=[("active", "#C9C9CE")])
        style.configure("Horizontal.TProgressbar", background=self.RED,
                        troughcolor=CARD, borderwidth=0, thickness=8)

    # ---------------------------------------------------------------- UI ---
    def _build_ui(self):
        # Header band (Pinterest red)
        head = tk.Frame(self.root, bg=self.RED, height=76)
        head.pack(fill="x")
        head.pack_propagate(False)
        hin = tk.Frame(head, bg=self.RED)
        hin.pack(side="left", padx=20, pady=12)
        badge = tk.Label(hin, text="P", bg="#FFFFFF", fg=self.RED,
                         font=("Segoe UI", 16, "bold"), width=2, height=1)
        badge.pack(side="left")
        tk.Label(hin, text="  PinPort", bg=self.RED, fg="#FFFFFF",
                 font=("Segoe UI", 18, "bold")).pack(side="left")
        tk.Label(head, text="Exportuj své Pinterest nástěnky   ",
                 bg=self.RED, fg="#FFE0E5",
                 font=("Segoe UI", 10)).pack(side="right", pady=24)

        body = ttk.Frame(self.root)
        body.pack(fill="both", expand=True, padx=20, pady=16)

        # 1) Account URL + Load
        ttk.Label(body, text="1 · Tvůj Pinterest účet",
                  style="Section.TLabel").pack(anchor="w")
        urlrow = ttk.Frame(body)
        urlrow.pack(fill="x", pady=(6, 16))
        self.url_var = tk.StringVar(value=DEFAULT_PROFILE)
        self.url_entry = ttk.Entry(urlrow, textvariable=self.url_var,
                                   font=("Segoe UI", 10))
        self.url_entry.pack(side="left", fill="x", expand=True, ipady=3)
        self.load_btn = ttk.Button(urlrow, text="Načíst nástěnky",
                                   style="Accent.TButton", command=self.on_load)
        self.load_btn.pack(side="left", padx=(10, 0))

        # 2) Boards list (scrollable checklist) in a card
        head2 = ttk.Frame(body)
        head2.pack(fill="x")
        ttk.Label(head2, text="2 · Vyber nástěnky",
                  style="Section.TLabel").pack(side="left")
        self.count_lbl = ttk.Label(head2, text="", style="Muted.TLabel")
        self.count_lbl.pack(side="right")

        card = tk.Frame(body, bg=self.CARD, highlightbackground=self.LINE,
                        highlightthickness=1)
        card.pack(fill="both", expand=True, pady=(6, 16))
        toolbar = ttk.Frame(card, style="Card.TFrame")
        toolbar.pack(fill="x", padx=10, pady=(10, 4))
        ttk.Button(toolbar, text="Vybrat vše", style="Ghost.TButton",
                   command=lambda: self._set_all(True)).pack(side="left")
        ttk.Button(toolbar, text="Zrušit výběr", style="Ghost.TButton",
                   command=lambda: self._set_all(False)).pack(side="left", padx=8)

        canvas_wrap = tk.Frame(card, bg=self.CARD)
        canvas_wrap.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.canvas = tk.Canvas(canvas_wrap, highlightthickness=0, height=220,
                                bg=self.CARD)
        sb = ttk.Scrollbar(canvas_wrap, orient="vertical",
                           command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.list_frame = tk.Frame(self.canvas, bg=self.CARD)
        self.list_win = self.canvas.create_window((0, 0), window=self.list_frame,
                                                   anchor="nw")
        self.list_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfigure(self.list_win, width=e.width))
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        self._placeholder = ttk.Label(
            self.list_frame,
            text="Zadej odkaz na účet a klikni „Načíst nástěnky“.",
            style="CardMuted.TLabel")
        self._placeholder.pack(anchor="w", padx=6, pady=10)

        # 3) Options
        ttk.Label(body, text="3 · Kam a co stáhnout",
                  style="Section.TLabel").pack(anchor="w")
        opt = ttk.Frame(body)
        opt.pack(fill="x", pady=(6, 10))
        ttk.Label(opt, text="Složka pro stažení:").grid(row=0, column=0, sticky="w")
        self.out_var = tk.StringVar(value=str(APP_DIR))
        ttk.Entry(opt, textvariable=self.out_var).grid(row=0, column=1, sticky="ew",
                                                       padx=8, ipady=2)
        ttk.Button(opt, text="Procházet…", style="Ghost.TButton",
                   command=self.on_browse).grid(row=0, column=2)
        self.mode_var = tk.StringVar(value="photos")
        modef = ttk.Frame(opt)
        modef.grid(row=1, column=1, columnspan=2, sticky="w", padx=8, pady=(10, 0))
        ttk.Radiobutton(modef, text="Jen fotky do složky (každá nástěnka zvlášť)",
                        value="photos", variable=self.mode_var).pack(anchor="w")
        ttk.Radiobutton(modef, text="Fotky + HTML galerie a katalog (catalog.csv)",
                        value="gallery", variable=self.mode_var).pack(anchor="w")
        self.zip_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(modef, text="Na konci vytvořit ZIP",
                        variable=self.zip_var).pack(anchor="w", pady=(2, 0))
        opt.columnconfigure(1, weight=1)

        # Download button + progress
        act = ttk.Frame(body)
        act.pack(fill="x", pady=(8, 10))
        self.dl_btn = ttk.Button(act, text="⬇  Stáhnout vybrané",
                                 style="Accent.TButton",
                                 command=self.on_download, state="disabled")
        self.dl_btn.pack(side="left")
        self.progress = ttk.Progressbar(act, mode="determinate",
                                        style="Horizontal.TProgressbar")
        self.progress.pack(side="left", fill="x", expand=True, padx=(14, 0))

        # Log
        ttk.Label(body, text="Průběh", style="Muted.TLabel").pack(anchor="w")
        logf = tk.Frame(body, bg=self.CARD, highlightbackground=self.LINE,
                        highlightthickness=1)
        logf.pack(fill="both", expand=False, pady=(4, 0))
        self.log = tk.Text(logf, height=7, wrap="word", state="disabled",
                           font=("Consolas", 9), bg=self.CARD, fg=self.INK,
                           relief="flat", borderwidth=0, padx=8, pady=6)
        logsb = ttk.Scrollbar(logf, command=self.log.yview)
        self.log.configure(yscrollcommand=logsb.set)
        logsb.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)

        self.status = tk.Label(self.root, text="Připraveno.", bg=self.CARD,
                               fg=self.MUTE, anchor="w", padx=20, pady=6,
                               font=("Segoe UI", 9))
        self.status.pack(fill="x", side="bottom")

    def _on_wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    # --------------------------------------------------------- UI helpers ---
    def _set_all(self, value: bool):
        for var, _ in self.board_vars:
            var.set(value)
        self._update_count()

    def _update_count(self):
        n = sum(1 for v, _ in self.board_vars if v.get())
        self.count_lbl.config(text=f"Vybráno {n} z {len(self.board_vars)}")

    def _render_boards(self, boards: list[dict]):
        for child in self.list_frame.winfo_children():
            child.destroy()
        self.board_vars = []
        if not boards:
            ttk.Label(self.list_frame, text="Žádné nástěnky nenalezeny.",
                      style="CardMuted.TLabel").pack(anchor="w", padx=6, pady=10)
            return
        for b in boards:
            var = tk.BooleanVar(value=False)
            pins = f"{b['pin_count']} pinů" if b.get("pin_count") else "? pinů"
            cb = ttk.Checkbutton(self.list_frame, variable=var,
                                 style="Card.TCheckbutton",
                                 text=f"{b['name']}  ({pins})",
                                 command=self._update_count)
            cb.pack(anchor="w", padx=6, pady=2)
            self.board_vars.append((var, b))
        self._update_count()

    def _set_busy(self, busy: bool, status: str = ""):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.load_btn.config(state=state)
        self.dl_btn.config(state="disabled" if busy or not self.board_vars
                           else "normal")
        if status:
            self.status.config(text=status)

    def _log(self, text: str):
        self.log.config(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    # ------------------------------------------------------------- events ---
    def on_browse(self):
        d = filedialog.askdirectory(initialdir=self.out_var.get() or str(APP_DIR))
        if d:
            self.out_var.set(d)

    def on_load(self):
        if self.busy:
            return
        url = normalize_profile_url(self.url_var.get())
        if not url:
            messagebox.showwarning("PinPort", "Zadej odkaz na svůj Pinterest účet.")
            return
        self.url_var.set(url)
        self._set_busy(True, "Načítám nástěnky…")
        self.progress.config(mode="indeterminate")
        self.progress.start(12)
        self._log(f"Načítám nástěnky z: {url}")
        threading.Thread(target=self._worker_load, args=(url,), daemon=True).start()

    def on_download(self):
        if self.busy:
            return
        selected = [b for v, b in self.board_vars if v.get()]
        if not selected:
            messagebox.showinfo("PinPort", "Zaškrtni aspoň jednu nástěnku.")
            return
        out = Path(self.out_var.get().strip() or str(APP_DIR))
        try:
            out.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("PinPort", f"Složku nelze vytvořit:\n{e}")
            return
        profile_url = normalize_profile_url(self.url_var.get())
        self._set_busy(True, f"Stahuji {len(selected)} nástěnek…")
        self.progress.config(mode="determinate", value=0)
        threading.Thread(target=self._worker_download,
                         args=(selected, out, self.zip_var.get(),
                               self.mode_var.get(), profile_url),
                         daemon=True).start()

    # ------------------------------------------------------------ workers ---
    def _worker_load(self, url: str):
        try:
            with sync_playwright() as p:
                # First try invisibly (window parked off-screen).
                ctx = export.launch_context(p, headless=False, hidden=True)
                boards, gated = export.list_boards(ctx, url, on_log=self._put_log)
                if gated and not boards:
                    # Login needed: reopen a VISIBLE window so the user can
                    # sign in, then list again.
                    ctx.close()
                    ctx = export.launch_context(p, headless=False, hidden=False)
                    self._ask_login_blocking()
                    boards, gated = export.list_boards(ctx, url,
                                                       on_log=self._put_log)
                ctx.close()
            self.q.put(("boards", boards))
        except Exception as e:  # noqa: BLE001
            self.q.put(("error", f"Načtení selhalo: {e}"))

    def _worker_download(self, selected, out: Path, make_zip: bool, mode: str,
                         profile_url: str = ""):
        try:
            gallery = (mode == "gallery")
            # The login session (browser-profile/) always stays in APP_DIR.
            catalog, manifest, already = {}, {"keys": {}}, set()
            if gallery:
                export.IMAGES_DIR = out / "images"
                export.CATALOG_CSV = out / "catalog.csv"
                export.GALLERY_HTML = out / "gallery.html"
                export.MANIFEST_JSON = out / "manifest.json"
                export.BASE = out
                manifest = export.load_manifest()
                catalog = export.load_catalog_rows()
                already = set(manifest.get("keys", {}).keys())
                self._put_log(f"Known pins from previous runs: {len(already)}")

            total_dl = total_fail = 0
            board_dirs = []
            with sync_playwright() as p:
                # Run invisibly (window off-screen). Only if Pinterest gates
                # us do we reopen a visible window for the user to sign in.
                ctx = export.launch_context(p, headless=False, hidden=True)
                probe_url = profile_url or (selected[0]["url"] if selected else "")
                if probe_url and export.check_gated(ctx, probe_url):
                    self._put_log("Pinterest požaduje přihlášení…")
                    ctx.close()
                    ctx = export.launch_context(p, headless=False, hidden=False)
                    self._ask_login_blocking()
                for idx, b in enumerate(selected, 1):
                    self.q.put(("status",
                                f"[{idx}/{len(selected)}] {b['name']}…"))
                    self._put_log(f"\n=== {b['name']} ({idx}/{len(selected)}) ===")
                    if not gallery:
                        # Photos-only: each board into its own subfolder,
                        # no catalog/gallery/manifest.
                        bdir = out / safe_dirname(b["name"])
                        export.IMAGES_DIR = bdir
                        board_dirs.append(bdir)
                        catalog, manifest, already = {}, {"keys": {}}, set()
                    dl, fail, coll, gated = export.export_board(
                        ctx, b["url"], catalog, manifest, already,
                        on_log=self._put_log, on_progress=self._put_progress,
                        request_login=self._request_login_cb,
                    )
                    total_dl += dl
                    total_fail += fail
                    if gallery:
                        export.save_manifest(manifest)
                        export.write_catalog(catalog)
                        export.write_gallery(catalog)
                ctx.close()

            zip_path = None
            if make_zip:
                zip_path = export.make_zip() if gallery else zip_folders(
                    out, board_dirs)

            self.q.put(("done", {
                "mode": mode,
                "downloaded": total_dl, "failed": total_fail,
                "catalog": len(catalog) if gallery else total_dl,
                "folder": str(out),
                "images": str(export.IMAGES_DIR) if gallery else str(out),
                "gallery": str(export.GALLERY_HTML) if gallery else None,
                "zip": str(zip_path) if zip_path else None,
            }))
        except Exception as e:  # noqa: BLE001
            self.q.put(("error", f"Stahování selhalo: {e}"))

    # login coordination (worker thread <-> GUI thread) -------------------
    def _request_login_cb(self, page, url):
        self._ask_login_blocking()

    def _ask_login_blocking(self):
        self._login_event = threading.Event()
        self.q.put(("need_login", self._login_event))
        self._login_event.wait()

    # thread-safe posters
    def _put_log(self, text):
        self.q.put(("log", text))

    def _put_progress(self, i, total):
        self.q.put(("progress", (i, total)))

    # --------------------------------------------------------- queue pump ---
    def _pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "status":
                    self.status.config(text=payload)
                elif kind == "progress":
                    i, total = payload
                    self.progress.config(mode="determinate",
                                         maximum=max(total, 1), value=i)
                elif kind == "boards":
                    self.progress.stop()
                    self.progress.config(mode="determinate", value=0)
                    self.boards = payload
                    self._render_boards(payload)
                    self._set_busy(False, f"Načteno {len(payload)} nástěnek.")
                elif kind == "need_login":
                    self._show_login_dialog(payload)
                elif kind == "done":
                    self.progress.stop()
                    self.progress.config(mode="determinate", value=0)
                    self._set_busy(False, "Hotovo.")
                    self._show_done(payload)
                elif kind == "error":
                    self.progress.stop()
                    self.progress.config(mode="determinate", value=0)
                    self._set_busy(False, "Chyba.")
                    self._log("CHYBA: " + payload)
                    messagebox.showerror("PinPort", payload)
        except queue.Empty:
            pass
        self.root.after(80, self._pump)

    def _show_login_dialog(self, event: threading.Event):
        messagebox.showinfo(
            "Přihlášení k Pinterestu",
            "Pinterest požaduje přihlášení.\n\n"
            "V okně prohlížeče, které se otevřelo, se přihlas ke svému účtu "
            "(aplikace tvoje heslo nikdy nevidí) a nech okno otevřené.\n\n"
            "Pak klikni OK pro pokračování.")
        event.set()

    def _show_done(self, s: dict):
        gallery = s.get("mode") == "gallery"
        self._log("\n" + "-" * 50)
        self._log(f"Staženo: {s['downloaded']}   Selhalo: {s['failed']}")
        self._log(f"Složka: {s['folder']}")
        if gallery:
            self._log(f"Katalog: {s['catalog']} položek")
        if s.get("zip"):
            self._log(f"ZIP: {s['zip']}")
        msg = (f"Staženo {s['downloaded']} obrázků (selhalo {s['failed']}).\n\n"
               f"Složka: {s['folder']}")
        if s.get("zip"):
            msg += f"\nZIP: {s['zip']}"
        question = "Otevřít galerii?" if gallery else "Otevřít složku?"
        if messagebox.askyesno("Hotovo", msg + "\n\n" + question):
            target = s["gallery"] if gallery else s["folder"]
            try:
                os.startfile(target)  # noqa: S606 (user's own file)
            except OSError:
                pass


def main():
    root = tk.Tk()
    PinPortApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
