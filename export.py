"""
PinPort -- Pinterest board exporter (local, Windows-friendly).

Exports images and metadata from a PUBLIC Pinterest board using a visible
browser driven by Playwright. It works on publicly accessible content and,
optionally, your OWN authorized browser session (you sign in manually in the
window that opens -- the tool never asks for or stores your credentials).

What it does
  * Opens a visible Chrome/Edge window.
  * If the board is "gated" (Pinterest shows a login overlay when logged out),
    it pauses and lets you sign in yourself. If you skip signing in, it exports
    only the publicly visible thumbnails and reports the limitation.
  * Scrolls the whole board, collecting all accessible pins (incl. lazy-loaded).
  * Extracts: pin ID, original pin URL, image URL, description (when available).
  * Downloads the highest available image resolution, skipping duplicates.
  * Writes images/ , catalog.csv , gallery.html , and a manifest for
    incremental updates (later runs download only new pins).
  * Can bundle everything into a ZIP.

What it will NOT do
  * It does not bypass CAPTCHAs, login walls, or anti-bot protections.
  * It does not use the Pinterest API or require API credentials.
  * It keeps everything local; nothing is uploaded anywhere.
  * If automated access is blocked, it reports the limitation and stops.

Usage (Windows PowerShell), from this folder:
    python export.py                      # default board, interactive login if gated
    python export.py --url "<board url>"  # a different public board
    python export.py --no-login           # never pause for login (public only)
    python export.py --zip                # also create a ZIP bundle at the end
    python export.py --headless           # run without a visible window (not advised)

Run `python export.py --help` for all options.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import (
    sync_playwright,
    Error as PWError,
    TimeoutError as PWTimeout,
)

DEFAULT_BOARD = "https://cz.pinterest.com/novotnapajush/autumn-2026-outfits/"

# Files / folders live next to the program. When frozen by PyInstaller,
# __file__ points into a temp extraction dir, so use the .exe's own folder
# instead -- that way images/, catalog.csv, browser-profile/ etc. land
# beside the executable the user double-clicked.
if getattr(sys, "frozen", False):
    BASE = Path(sys.executable).resolve().parent
else:
    BASE = Path(__file__).resolve().parent
PROFILE_DIR = BASE / "browser-profile"   # persistent login session
IMAGES_DIR = BASE / "images"
CATALOG_CSV = BASE / "catalog.csv"
GALLERY_HTML = BASE / "gallery.html"
MANIFEST_JSON = BASE / "manifest.json"    # what we've already downloaded

# Ordered image sizes to try, largest first. Pinterest serves these variants.
SIZE_PREFERENCE = ["originals", "1200x", "736x", "564x", "474x", "236x"]
CATALOG_FIELDS = [
    "pin_id", "description", "image_filename", "image_url", "pin_url",
    "downloaded_at",
]


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def log(msg: str) -> None:
    print(msg, flush=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def size_variants(url: str) -> list[str]:
    """Given any i.pinimg.com image URL, return candidate URLs from highest
    to lowest resolution by swapping the size segment."""
    if "i.pinimg.com" not in url:
        return [url]
    # Replace the size segment (e.g. /236x/ or /originals/) with each variant.
    variants = []
    for size in SIZE_PREFERENCE:
        v = re.sub(r"/(originals|\d+x\d*)/", f"/{size}/", url, count=1)
        if v not in variants:
            variants.append(v)
    if url not in variants:
        variants.append(url)
    return variants


def safe_filename(pin_id: str, url: str) -> str:
    """Build a stable, unique filename. Prefer the pin ID; fall back to the
    image hash in the URL. Always keep the real image extension."""
    ext = os.path.splitext(url.split("?")[0])[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp"):
        ext = ".jpg"
    stem = pin_id or re.sub(r"[^a-f0-9]", "", url.split("/")[-1].split(".")[0])[:24]
    stem = stem or str(abs(hash(url)))
    return f"{stem}{ext}"


# --------------------------------------------------------------------------- #
# Persistence (manifest + catalog)
# --------------------------------------------------------------------------- #
def load_manifest() -> dict:
    if MANIFEST_JSON.exists():
        try:
            return json.loads(MANIFEST_JSON.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            log("WARN: manifest.json unreadable; starting a fresh manifest.")
    return {"keys": {}, "board_url": None, "updated_at": None}


def save_manifest(manifest: dict) -> None:
    manifest["updated_at"] = now_iso()
    MANIFEST_JSON.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def load_catalog_rows() -> dict:
    """Return existing catalog rows keyed by a dedupe key (pin_id or filename)."""
    rows = {}
    if CATALOG_CSV.exists():
        try:
            with CATALOG_CSV.open("r", encoding="utf-8", newline="") as fh:
                for row in csv.DictReader(fh):
                    key = row.get("pin_id") or row.get("image_filename")
                    if key:
                        rows[key] = row
        except OSError as e:
            log(f"WARN: could not read existing catalog.csv ({e}).")
    return rows


def write_catalog(rows: dict) -> None:
    ordered = sorted(rows.values(), key=lambda r: r.get("downloaded_at") or "")
    with CATALOG_CSV.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CATALOG_FIELDS)
        writer.writeheader()
        for row in ordered:
            writer.writerow({k: row.get(k, "") for k in CATALOG_FIELDS})


# --------------------------------------------------------------------------- #
# Browser
# --------------------------------------------------------------------------- #
def launch_context(p, headless: bool, hidden: bool = False):
    """Launch a persistent context (keeps any manual login between runs),
    preferring system Chrome, then Edge, then Playwright's bundled Chromium.

    headless=True is unreliable for Pinterest (gated rendering, failed
    downloads). Prefer headless=False with hidden=True: the browser runs
    for real but its window is parked far off-screen, so nothing is visible
    while the page still renders and downloads normally. Set hidden=False
    (and headless=False) only when the user must see the window to log in.
    """
    last_err = None
    attempts = [{"channel": "chrome"}, {"channel": "msedge"}, {}]
    hidden_args = ["--window-position=-32000,-32000", "--window-size=1366,920"]
    for opts in attempts:
        try:
            args = list(hidden_args) if (hidden and not headless) else []
            return p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                headless=headless,
                viewport={"width": 1366, "height": 920},
                locale="cs-CZ",
                args=args,
                **opts,
            )
        except PWError as e:
            last_err = e
    raise RuntimeError(
        "Could not launch Chrome, Edge, or bundled Chromium.\n"
        "Install Google Chrome or make sure Microsoft Edge is available.\n"
        f"Last error: {last_err}"
    )


def check_gated(context, url: str) -> bool:
    """Open `url` in a throwaway page and report whether Pinterest is gating
    it (login wall). Used as a pre-flight so we only show a visible browser
    window when the user actually needs to sign in."""
    page = context.new_page()
    try:
        safe_goto(page, url)
        try:
            page.wait_for_timeout(800)
        except PWError:
            pass
        return is_gated(page)
    finally:
        try:
            page.close()
        except PWError:
            pass


def is_gated(page) -> bool:
    """True if Pinterest is showing a login gate (logged-out restriction)."""
    try:
        return bool(page.evaluate(
            "() => !!document.querySelector('input[type=\"password\"]') || "
            "!!document.querySelector('[data-test-id=\"gated-pin-rep\"]')"
        ))
    except PWError:
        return False


def board_pin_count(page):
    """Best-effort read of the board's stated pin count (e.g. '23 pins')."""
    try:
        txt = page.evaluate(
            "() => { const e = document.querySelector('[data-test-id=\"pin-count\"]')"
            " || document.querySelector('[data-test-id=\"board-count-info\"]');"
            " return e ? e.innerText : ''; }"
        )
        m = re.search(r"(\d+)", txt or "")
        return int(m.group(1)) if m else None
    except PWError:
        return None


def extract_pins(page) -> list[dict]:
    """Read all currently-rendered pins from the DOM.

    Authorized sessions expose real /pin/<id>/ anchors with alt-text
    descriptions. Logged-out ("gated") pages expose only thumbnails, so we
    fall back to collecting pinimg images without IDs."""
    return page.evaluate(
        r"""
        () => {
            const out = {};
            const anchors = document.querySelectorAll('a[href*="/pin/"]');
            for (const a of anchors) {
                const m = a.getAttribute('href').match(/\/pin\/(\d+)/);
                if (!m) continue;
                const id = m[1];
                if (out[id]) continue;
                let img = a.querySelector('img');
                if (!img) {
                    const card = a.closest('[data-test-id="pin"]') || a.parentElement;
                    if (card) img = card.querySelector('img');
                }
                let src = '';
                if (img) {
                    const ss = img.getAttribute('srcset');
                    if (ss) {
                        const parts = ss.split(',').map(s => s.trim().split(' ')[0]);
                        src = parts[parts.length - 1] || '';
                    }
                    if (!src) src = img.getAttribute('src') || '';
                }
                let desc = (img && (img.getAttribute('alt') || '')) || '';
                if (desc.trim() === 'Pin') desc = '';
                out[id] = {
                    pin_id: id,
                    pin_url: 'https://www.pinterest.com/pin/' + id + '/',
                    image_url: src,
                    description: desc.trim(),
                };
            }
            if (Object.keys(out).length === 0) {
                const imgs = document.querySelectorAll('img[src*="pinimg.com"]');
                for (const img of imgs) {
                    let src = img.getAttribute('src') || '';
                    if (!src || src.includes('/75x75')) continue;  // skip avatars
                    const key = src.split('/').pop().split('.')[0];
                    if (out[key]) continue;
                    let desc = img.getAttribute('alt') || '';
                    if (desc.trim() === 'Pin') desc = '';
                    out[key] = {
                        pin_id: '',
                        pin_url: '',
                        image_url: src,
                        description: desc.trim(),
                    };
                }
            }
            return Object.values(out);
        }
        """
    )


def scroll_and_collect(page, max_idle_rounds: int = 4,
                       hard_cap_rounds: int = 120) -> list[dict]:
    """Scroll to the bottom, collecting pins until no new ones appear for
    `max_idle_rounds` consecutive scrolls (or `hard_cap_rounds` is hit)."""
    collected: dict[str, dict] = {}
    idle = 0
    expected = board_pin_count(page)
    if expected:
        log(f"Board reports {expected} pins.")

    for round_no in range(1, hard_cap_rounds + 1):
        for pin in extract_pins(page):
            key = pin["pin_id"] or pin["image_url"]
            if key and key not in collected:
                collected[key] = pin
        log(f"  scroll {round_no:>3}: {len(collected)} pins collected")

        if expected and len(collected) >= expected:
            break

        before = len(collected)
        page.mouse.wheel(0, 2600)
        page.wait_for_timeout(1400)
        # Re-collect to see if the scroll revealed anything new.
        for pin in extract_pins(page):
            key = pin["pin_id"] or pin["image_url"]
            if key and key not in collected:
                collected[key] = pin
        if len(collected) == before:
            idle += 1
            if idle >= max_idle_rounds:
                break
        else:
            idle = 0

    return list(collected.values())


# --------------------------------------------------------------------------- #
# Downloading
# --------------------------------------------------------------------------- #
def download_image(request, image_url: str, dest: Path) -> bool:
    """Download the highest-resolution variant that returns a valid image.
    Uses the browser's request context (same session/cookies)."""
    for candidate in size_variants(image_url):
        try:
            resp = request.get(candidate, timeout=30000)
        except PWError:
            continue
        if not resp.ok:
            continue
        ctype = (resp.headers or {}).get("content-type", "")
        if "image" not in ctype:
            continue
        body = resp.body()
        if len(body) < 1024:  # guard against 1px placeholders / errors
            continue
        dest.write_bytes(body)
        return True
    return False


# --------------------------------------------------------------------------- #
# Gallery
# --------------------------------------------------------------------------- #
def write_gallery(rows: dict) -> None:
    items = sorted(rows.values(), key=lambda r: r.get("downloaded_at") or "")
    cards = []
    for r in items:
        fname = r.get("image_filename", "")
        desc = (r.get("description") or "").replace("<", "&lt;").replace(">", "&gt;")
        pin_url = r.get("pin_url") or ""
        img_tag = f'<img loading="lazy" src="images/{fname}" alt="{desc}">'
        inner = f'<a href="{pin_url}" target="_blank" rel="noopener">{img_tag}</a>' \
            if pin_url else img_tag
        cap = f'<div class="cap">{desc}</div>' if desc else ""
        cards.append(f'<figure class="card">{inner}{cap}</figure>')

    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PinPort gallery</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font-family: system-ui, Segoe UI, Arial, sans-serif; margin: 0;
         padding: 24px; background: #fafafa; color: #1a1a1a; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #121212; color: #eee; }}
    .card {{ background: #1e1e1e; }}
  }}
  h1 {{ font-size: 20px; margin: 0 0 4px; }}
  p.meta {{ color: #888; margin: 0 0 20px; font-size: 13px; }}
  .grid {{ column-width: 240px; column-gap: 16px; }}
  .card {{ break-inside: avoid; margin: 0 0 16px; background: #fff;
          border-radius: 12px; overflow: hidden; box-shadow: 0 1px 4px rgba(0,0,0,.12); }}
  .card img {{ width: 100%; display: block; }}
  .cap {{ padding: 8px 10px; font-size: 13px; line-height: 1.3; }}
</style>
</head>
<body>
  <h1>PinPort &mdash; Pinterest board gallery</h1>
  <p class="meta">{len(items)} images &middot; generated {now_iso()}</p>
  <div class="grid">
    {"".join(cards)}
  </div>
</body>
</html>
"""
    GALLERY_HTML.write_text(html, encoding="utf-8")


# --------------------------------------------------------------------------- #
# ZIP
# --------------------------------------------------------------------------- #
def make_zip() -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    zip_path = BASE / f"pinterest-export-{stamp}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in (CATALOG_CSV, GALLERY_HTML, MANIFEST_JSON):
            if f.exists():
                zf.write(f, f.name)
        if IMAGES_DIR.exists():
            for img in sorted(IMAGES_DIR.iterdir()):
                if img.is_file():
                    zf.write(img, f"images/{img.name}")
    return zip_path


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def safe_goto(page, url: str, tries: int = 2) -> bool:
    """Navigate to a URL, tolerating transient aborts. Pinterest sometimes
    aborts the first navigation (net::ERR_ABORTED) or times out; retry once
    before giving up. Returns True on success, False otherwise."""
    for attempt in range(1, tries + 1):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            return True
        except (PWTimeout, PWError) as e:
            if attempt < tries:
                log(f"  load attempt {attempt} failed ({str(e).splitlines()[0][:60]}); retrying...")
                try:
                    page.wait_for_timeout(2500)
                except PWError:
                    return False
            else:
                log(f"ERROR: Could not load the board after {tries} attempts.")
                log("Check your connection and that the board URL is public.")
    return False


JS_BOARDS = r"""
() => {
  const me = location.pathname.split('/').filter(Boolean)[0];
  const reserved = ['pins','saved','created','boards','followers','following','more'];
  const out = {};
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.getAttribute('href') || '';
    const m = href.match(new RegExp('^/' + me + '/([^/]+)/$'));
    if (!m) continue;
    const slug = m[1];
    if (slug.startsWith('_') || reserved.includes(slug)) continue;
    if (out[slug]) continue;
    const card = a.closest('[data-test-id="profile-board-card"]') || a;
    const txt = (a.innerText || '').replace(/\s+/g, ' ').trim();
    let name = '';
    const t = card.querySelector('[data-test-id="board-card-title"]');
    if (t) name = (t.innerText || '').trim();
    if (!name) name = txt.split(',')[0];
    name = name.replace(/\s+/g, ' ').replace(/[\s,]+$/, '').trim();
    let pin = null;
    const pm = txt.match(/(\d+)\s*pin/);
    if (pm) pin = parseInt(pm[1], 10);
    const img = card.querySelector('img');
    out[slug] = {
      slug, name: name || slug, url: location.origin + href,
      pin_count: pin, cover: img ? (img.getAttribute('src') || '') : '',
    };
  }
  return Object.values(out);
}
"""


def list_boards(context, profile_url, *, on_log=log, max_idle_rounds=4,
                hard_cap_rounds=80):
    """Open a Pinterest profile and return its public boards, scrolling until
    no new ones appear. Each board is {slug, name, url, pin_count, cover}.
    Returns (boards, gated): gated is True if a login wall was shown."""
    page = context.pages[0] if context.pages else context.new_page()
    on_log(f"Opening profile: {profile_url}")
    if not safe_goto(page, profile_url):
        return [], False
    page.wait_for_timeout(4000)
    gated = is_gated(page)
    boards: dict[str, dict] = {}
    idle = 0
    for _ in range(hard_cap_rounds):
        before = len(boards)
        try:
            for b in page.evaluate(JS_BOARDS):
                boards.setdefault(b["slug"], b)
        except PWError:
            break
        on_log(f"  {len(boards)} boards found...")
        if len(boards) == before:
            idle += 1
            if idle >= max_idle_rounds:
                break
        else:
            idle = 0
        page.mouse.wheel(0, 2200)
        page.wait_for_timeout(1100)
    return sorted(boards.values(), key=lambda b: (b["name"] or "").lower()), gated


def _console_login_prompt(page, url):
    """Default (CLI) login handler: explain and wait for Enter."""
    log("\n" + "=" * 68)
    log("Pinterest is showing a LOGIN GATE for this board.")
    log("The board is public, but to collect ALL pins with their IDs,")
    log("URLs and descriptions you need YOUR OWN signed-in session.")
    log("")
    log("  -> In the browser window that just opened, sign in to")
    log("     Pinterest yourself (this tool never sees your password),")
    log("     then come back here.")
    log("  -> Or just press Enter to continue WITHOUT signing in and")
    log("     export only the public thumbnails.")
    log("=" * 68)
    try:
        input("Press Enter when you're ready to continue... ")
    except EOFError:
        log("(no interactive input available; continuing gated)")


def export_board(context, url, catalog_rows, manifest, already, *,
                 no_login=False, delay=0.4, on_log=log, on_progress=None,
                 request_login=None):
    """Export one board into the current IMAGES_DIR / catalog / manifest.

    catalog_rows, manifest and already are mutated in place (so several boards
    can share one catalog). request_login(page, url), if given, is called when
    a login gate appears instead of the console prompt -- the GUI uses this to
    let the user sign in. Returns (downloaded, failed, collected, gated)."""
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    page = context.pages[0] if context.pages else context.new_page()
    on_log(f"Opening board: {url}")
    if not safe_goto(page, url):
        return (0, 0, 0, False)
    page.wait_for_timeout(4000)

    if is_gated(page) and not no_login:
        (request_login or _console_login_prompt)(page, url)
        if safe_goto(page, url):
            page.wait_for_timeout(3500)
        on_log("Still gated -> public thumbnails only." if is_gated(page)
               else "Signed-in session detected -> full extraction.")
    gated_now = is_gated(page)

    on_log("Scrolling the board to collect pins...")
    pins = scroll_and_collect(page)
    if not pins:
        on_log("No pins collected (board empty/private or layout changed).")
        return (0, 0, 0, gated_now)
    on_log(f"Collected {len(pins)} pins.")

    new_pins = []
    for pin in pins:
        key = pin["pin_id"] or safe_filename("", pin["image_url"])
        if key not in already:
            new_pins.append((key, pin))
    on_log(f"{len(new_pins)} new pin(s) to download "
           f"({len(pins) - len(new_pins)} already have).")

    request = context.request
    downloaded = failed = 0
    total = len(new_pins)
    for i, (key, pin) in enumerate(new_pins, 1):
        fname = safe_filename(pin["pin_id"], pin["image_url"])
        dest = IMAGES_DIR / fname
        if dest.exists():
            on_log(f"  [{i}/{total}] exists, skipping {fname}")
        else:
            if not download_image(request, pin["image_url"], dest):
                failed += 1
                on_log(f"  [{i}/{total}] FAILED {pin['image_url'][:55]}")
                if on_progress:
                    on_progress(i, total)
                continue
            downloaded += 1
            on_log(f"  [{i}/{total}] saved {fname}")
        catalog_rows[key] = {
            "pin_id": pin["pin_id"],
            "description": pin["description"],
            "image_filename": fname,
            "image_url": pin["image_url"],
            "pin_url": pin["pin_url"],
            "downloaded_at": now_iso(),
        }
        manifest.setdefault("keys", {})[key] = {
            "filename": fname, "pin_id": pin["pin_id"],
        }
        already.add(key)
        if on_progress:
            on_progress(i, total)
        time.sleep(delay)

    manifest["board_url"] = url
    return (downloaded, failed, len(pins), gated_now)


def run(args) -> int:
    IMAGES_DIR.mkdir(exist_ok=True)
    manifest = load_manifest()
    catalog_rows = load_catalog_rows()
    already = set(manifest.get("keys", {}).keys())
    log(f"Known pins from previous runs: {len(already)}")

    with sync_playwright() as p:
        try:
            context = launch_context(p, headless=args.headless)
        except RuntimeError as e:
            log(f"ERROR: {e}")
            return 1
        if args.no_login:
            log("Running in --no-login mode: public content only.")
        downloaded, failed, collected, gated_now = export_board(
            context, args.url, catalog_rows, manifest, already,
            no_login=args.no_login, delay=args.delay,
        )
        if collected == 0 and downloaded == 0 and failed == 0:
            context.close()
            return 2

        save_manifest(manifest)
        write_catalog(catalog_rows)
        if not getattr(args, "no_gallery", False):
            write_gallery(catalog_rows)

        log("\n" + "-" * 60)
        log(f"Downloaded this run : {downloaded}")
        log(f"Failed this run     : {failed}")
        log(f"Total in catalog    : {len(catalog_rows)}")
        log(f"Images folder       : {IMAGES_DIR}")
        log(f"Catalog             : {CATALOG_CSV}")
        log(f"Gallery             : {GALLERY_HTML}")
        if gated_now:
            log("\nNOTE: This run was GATED (not signed in). Pin IDs, original")
            log("pin URLs and descriptions are blank, and only the publicly")
            log("visible thumbnails were available. Sign in on the next run.")

        if args.zip:
            log(f"\nZIP bundle created  : {make_zip()}")

        context.close()
    return 0


def parse_args(argv):
    ap = argparse.ArgumentParser(
        description="Export images + metadata from a public Pinterest board.")
    ap.add_argument("--url", default=DEFAULT_BOARD,
                    help="Public board URL (default: the preconfigured board).")
    ap.add_argument("--no-login", action="store_true",
                    help="Never pause for manual login; export public content only.")
    ap.add_argument("--no-gallery", action="store_true",
                    help="Skip gallery.html (still writes images + catalog.csv).")
    ap.add_argument("--zip", action="store_true",
                    help="Also create a ZIP bundle of images + catalog at the end.")
    ap.add_argument("--headless", action="store_true",
                    help="Run without a visible window (not recommended; "
                         "manual login won't be possible).")
    ap.add_argument("--delay", type=float, default=0.4,
                    help="Seconds to pause between image downloads (default 0.4).")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    try:
        return run(args)
    except KeyboardInterrupt:
        log("\nInterrupted by user. Progress so far has been saved.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
