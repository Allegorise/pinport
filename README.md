# PinPort — Pinterest board exporter (local, Windows)

A small local tool that exports images and metadata from a **public** Pinterest
board using a **visible** browser (Playwright). It downloads the highest
available image resolution, avoids duplicates, builds a CSV catalog and an HTML
gallery, supports incremental updates, and can bundle everything into a ZIP.

Everything stays **on your machine**. Nothing is uploaded anywhere. The tool
does **not** use the Pinterest API and does **not** need API credentials.

There are two ways to use it: a **desktop app** (a window — easiest) and a
**command line** (for scripting).

---

## The app (PinPort.exe)

Double-click **`PinPort.exe`** (no Python needed — build it once, see below). A
window opens:

1. **Paste the link to your Pinterest profile** (e.g.
   `https://cz.pinterest.com/novotnapajush/`) and click **Načíst nástěnky**
   (Load boards). The app lists every board on that profile with its pin count.
2. **Tick the boards** you want (or “Vybrat vše” / “Zrušit výběr”).
3. Pick **what to download**:
   - **Jen fotky do složky** — just the images, each board into its own
     subfolder. No extra files.
   - **Fotky + HTML galerie a katalog** — images plus `catalog.csv` and a
     browsable `gallery.html`.
4. Choose the output folder (and optionally “Na konci vytvořit ZIP”), then click
   **Stáhnout vybrané** (Download selected).

If Pinterest asks you to sign in, a browser window opens — sign in there
yourself (the app never sees your password) and your session is remembered for
next time. The app keeps that session in a `browser-profile/` folder next to the
`.exe`.

---

## Important: how Pinterest access works here

The board is public, but when you are **logged out** Pinterest shows a **login
overlay** that:

- hides each pin's ID, original pin URL, and description, and
- freezes scrolling, so only a subset of pins (about 13 of 23 for this board)
  and only their thumbnail images are available.

This tool **respects that restriction**. It will **not** bypass the login wall,
CAPTCHAs, or anti-bot protections. You have two honest options:

1. **Public-only (no sign-in):** export just the publicly visible thumbnails.
   Pin IDs / URLs / descriptions will be blank. Run with `--no-login`.
2. **Your own signed-in session (recommended for full data):** the tool opens a
   visible browser and **pauses** so **you** can sign in to Pinterest yourself.
   The tool never sees or stores your password. Your session is saved in a local
   `browser-profile/` folder and reused on later runs, so you only sign in once.
   Signed in, it collects **all** pins with IDs, URLs, descriptions, and hi-res
   images.

If automated access is ever fully blocked, the tool reports the limitation and
stops rather than trying to get around it.

---

## One-time setup (Windows)

You need **Python 3.10+** and **Google Chrome** or **Microsoft Edge** (Edge is
pre-installed on Windows 11). Open **PowerShell** in this folder
(`pinterest-exporter`) and run:

```powershell
python -m pip install playwright
```

The tool prefers your installed Chrome/Edge, so you normally do **not** need to
download Playwright's bundled browser. (If you ever want it anyway:
`python -m playwright install chromium`.)

---

## Usage

From this folder, in PowerShell:

```powershell
python export.py
```

What happens:

1. A browser window opens on the board.
2. If the board is gated, the tool pauses and prints instructions. Either sign
   in to Pinterest in that window and press **Enter**, or just press **Enter**
   to continue with public thumbnails only.
3. It scrolls the whole board, downloads new images, and writes the catalog,
   gallery, and manifest.

### Common options

```powershell
python export.py --url "https://www.pinterest.com/<user>/<board>/"  # another public board
python export.py --no-login     # never pause for login; public content only
python export.py --zip          # also create a ZIP bundle at the end
python export.py --delay 0.8    # slow down downloads (seconds between images)
python export.py --headless     # no visible window (manual login NOT possible)
python export.py --help         # full list of options
```

### Incremental updates

Just run `python export.py` again any time. The tool remembers what it already
downloaded (in `manifest.json`) and fetches **only newly discovered pins**.

---

## Standalone `.exe` (no Python needed)

You can build a single `PinPort.exe` that runs without a Python install. You
still need Chrome or Edge on the machine (the `.exe` drives your system
browser; it does not bundle one).

Build it (needs Python + the steps above, once):

```powershell
python -m pip install pyinstaller
python icon_gen.py
python -m PyInstaller --onefile --windowed --name PinPort --icon app.ico --collect-all playwright pinport_app.py
```

`--windowed` builds the **app** (the window — no console pops up); `--icon
app.ico` gives it the PinPort icon. The result is `dist\PinPort.exe` (~50 MB).
**The `.exe` keeps its login session (`browser-profile\`) in the folder it sits
in**, so put it wherever you like and run it from there. Double-click it to open
the app.

If you prefer the command line instead of the app, you can also build the CLI
from `export.py` with `--console` and run it with flags (`--url`, `--no-login`,
`--zip`, `--help`, ...). The `.exe` is a build artifact and is git-ignored;
share it via a GitHub Release rather than committing it.

## Output

All created in this folder:

| Item               | Description                                             |
|--------------------|---------------------------------------------------------|
| `images/`          | Downloaded images (highest available resolution).       |
| `catalog.csv`      | `pin_id, description, image_filename, image_url, pin_url, downloaded_at` |
| `gallery.html`     | Simple thumbnail gallery — open it in your browser.      |
| `manifest.json`    | Tracks downloaded pins for incremental runs.             |
| `browser-profile/` | Your saved browser session (if you signed in).          |
| `pinterest-export-<timestamp>.zip` | Created only when you pass `--zip`.     |

Open the gallery by double-clicking `gallery.html` (relative image paths resolve
when opened directly in a real browser).

---

## Troubleshooting

- **"Could not launch Chrome, Edge, or bundled Chromium"** — install Google
  Chrome, or run `python -m playwright install chromium`.
- **Bundled Chromium fails with "side-by-side configuration is incorrect"** —
  that bundled build needs the Microsoft Visual C++ runtime. Easiest fix: just
  use your system Chrome/Edge (the default), which this tool already prefers.
- **Only ~13 of 23 pins, with blank IDs/URLs** — you're running gated (logged
  out). Sign in during the pause for the complete set.
- **No pins collected** — the board may be private/empty, the URL may be wrong,
  or Pinterest changed its layout. The tool exits without downloading.
- **Re-run anytime** — it's safe; already-downloaded images are skipped.

---

## Scope & limits (by design)

- Works only on publicly accessible content or your own authorized session.
- Does not bypass login walls, CAPTCHAs, or anti-bot protections.
- Does not use the Pinterest API or store credentials.
- Keeps all data local.

---

## License

MIT — Copyright (c) 2026 Pavla Novotná (Allegorise). See [LICENSE](LICENSE).
