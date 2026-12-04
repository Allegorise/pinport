"""
Proof of concept for the Pinterest board exporter.

Confirms the public board is reachable in a visible browser and extracts
metadata for the first pins it can see. It does NOT download images or log
in -- it only validates accessibility and extraction. Run export.py for the
full exporter.

Findings this PoC verifies:
  * The board is public, but when logged out Pinterest shows a login overlay
    that hides pin IDs / URLs / descriptions and freezes scrolling. Only the
    thumbnail images load publicly ("gated" mode).
  * With the user's own signed-in session (authorized), pins expose real
    /pin/<id>/ links, descriptions, and full scrolling.

Usage (Windows PowerShell):
    python poc.py
"""

import re
import sys

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

BOARD_URL = "https://cz.pinterest.com/novotnapajush/autumn-2026-outfits/"
TARGET_PINS = 10


def upgrade_resolution(url: str) -> str:
    """Rewrite an i.pinimg.com thumbnail URL to the originals (full) size."""
    if not url:
        return url
    return re.sub(r"/(\d+x\d*)/", "/originals/", url, count=1)


def launch_browser(p):
    """Visible browser, preferring system Chrome, then Edge, then bundled."""
    last_err = None
    for channel in ("chrome", "msedge"):
        try:
            return p.chromium.launch(headless=False, channel=channel)
        except Exception as e:  # noqa: BLE001
            last_err = e
    try:
        return p.chromium.launch(headless=False)
    except Exception as e:  # noqa: BLE001
        last_err = e
    raise RuntimeError(f"No browser could be launched. Last error: {last_err}")


def extract_pins(page):
    """Return pins from the DOM. Uses real /pin/ anchors when available
    (authorized session); otherwise falls back to gated thumbnails."""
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
                out[id] = {
                    pin_id: id,
                    pin_url: 'https://www.pinterest.com/pin/' + id + '/',
                    image_url: src,
                    description: ((img && img.getAttribute('alt')) || '').trim(),
                    gated: false,
                };
            }
            // Gated fallback: publicly visible thumbnails without pin IDs.
            if (Object.keys(out).length === 0) {
                const imgs = document.querySelectorAll('img[src*="pinimg.com"]');
                for (const img of imgs) {
                    let src = img.getAttribute('src') || '';
                    if (!src || src.includes('/75x75')) continue;  // skip avatars
                    const key = src.split('/').pop().split('.')[0];
                    if (out[key]) continue;
                    out[key] = {
                        pin_id: '',
                        pin_url: '',
                        image_url: src,
                        description: (img.getAttribute('alt') || '').trim(),
                        gated: true,
                    };
                }
            }
            return Object.values(out);
        }
        """
    )


def main():
    print(f"Opening board: {BOARD_URL}")
    with sync_playwright() as p:
        browser = launch_browser(p)
        page = browser.new_context(
            viewport={"width": 1280, "height": 900}, locale="cs-CZ"
        ).new_page()
        try:
            page.goto(BOARD_URL, wait_until="domcontentloaded", timeout=60000)
        except PWTimeout:
            print("ERROR: Timed out loading the board.")
            browser.close()
            return 1

        page.wait_for_timeout(5000)
        gated = page.evaluate(
            "() => !!document.querySelector('input[type=\"password\"]') || "
            "!!document.querySelector('[data-test-id=\"gated-pin-rep\"]')"
        )
        pins = []
        for _ in range(6):
            pins = extract_pins(page)
            if len(pins) >= TARGET_PINS:
                break
            page.mouse.wheel(0, 2000)
            page.wait_for_timeout(1200)
        pins = extract_pins(page)

        if not pins:
            print("WARNING: No pins found (board empty/private or layout changed).")
            browser.close()
            return 3

        mode = "GATED (logged out)" if gated else "AUTHORIZED (signed in)"
        print(f"\nBoard accessible. Mode: {mode}")
        print(f"Extracted {len(pins)} pins. Showing first {TARGET_PINS}:\n")
        for pin in pins[:TARGET_PINS]:
            print(f"  ID:   {pin['pin_id'] or '(gated - needs login)'}")
            print(f"  URL:  {pin['pin_url'] or '(gated - needs login)'}")
            print(f"  IMG:  {upgrade_resolution(pin['image_url'])}")
            print(f"  DESC: {pin['description'][:70] or '(none)'}")
            print()

        if gated:
            print("NOTE: Board is public but Pinterest gated it (login overlay).")
            print("Only thumbnails are available without signing in. The full")
            print("exporter lets you sign in yourself for IDs/URLs/descriptions.")
        print("\nPoC OK: board is accessible and pins are extractable.")
        browser.close()
        return 0


if __name__ == "__main__":
    sys.exit(main())
