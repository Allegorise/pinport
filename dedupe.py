"""
De-duplicate the export by actual image content.

Early (logged-out) runs saved pins keyed by image hash with no pin ID,
URL, or description. Later signed-in runs saved the SAME photos again,
keyed by pin ID and WITH full metadata. Because images are always fetched
at the 'originals' size, the two copies are byte-identical.

This utility groups catalog rows by the MD5 of their image file and, in any
group with more than one copy, keeps the richest row (one that has a pin_id,
then the longest description, then the largest file) and removes the others:
their image files, their catalog rows, and their manifest keys. Rows whose
image is unique are left untouched. Catalog and gallery are rewritten.

Usage:
    python dedupe.py            # apply de-duplication
    python dedupe.py --dry-run  # show what would change, change nothing
"""

from __future__ import annotations

import argparse
import hashlib
import sys

import export  # reuse paths + writers from the main tool


def md5(path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def richness(row: dict) -> tuple:
    """Higher is better: prefer rows with a pin_id, then longer description."""
    return (
        1 if row.get("pin_id") else 0,
        len(row.get("description") or ""),
        1 if row.get("pin_url") else 0,
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="De-duplicate the Pinterest export.")
    ap.add_argument("--dry-run", action="store_true",
                    help="Report what would change without changing anything.")
    args = ap.parse_args(argv if argv is not None else sys.argv[1:])

    rows = export.load_catalog_rows()           # key -> row
    manifest = export.load_manifest()

    # Map each catalog key to the MD5 of its (existing) image file.
    key_to_hash: dict[str, str] = {}
    groups: dict[str, list[str]] = {}
    missing = []
    for key, row in rows.items():
        img = export.IMAGES_DIR / row.get("image_filename", "")
        if not img.exists():
            missing.append(key)
            continue
        digest = md5(img)
        key_to_hash[key] = digest
        groups.setdefault(digest, []).append(key)

    removed_keys = []
    removed_files = []
    for digest, keys in groups.items():
        if len(keys) < 2:
            continue
        # Keep the richest row; remove the rest.
        keys_sorted = sorted(keys, key=lambda k: richness(rows[k]), reverse=True)
        keep, drop = keys_sorted[0], keys_sorted[1:]
        for k in drop:
            removed_keys.append(k)
            fname = rows[k].get("image_filename", "")
            if fname and fname != rows[keep].get("image_filename"):
                removed_files.append(fname)

    dup_groups = sum(1 for keys in groups.values() if len(keys) > 1)
    print(f"Catalog rows            : {len(rows)}")
    print(f"Unique images (by MD5)  : {len(groups)}")
    print(f"Duplicate groups        : {dup_groups}")
    print(f"Rows to remove          : {len(removed_keys)}")
    print(f"Files to delete         : {len(set(removed_files))}")
    if missing:
        print(f"Rows with missing file  : {len(missing)} (left as-is)")

    if args.dry_run:
        print("\nDry run -- nothing changed.")
        return 0
    if not removed_keys:
        print("\nNothing to de-duplicate.")
        return 0

    # Apply: drop rows, delete files, prune manifest keys.
    for k in removed_keys:
        rows.pop(k, None)
        manifest.get("keys", {}).pop(k, None)
    deleted = 0
    for fname in set(removed_files):
        f = export.IMAGES_DIR / fname
        try:
            if f.exists():
                f.unlink()
                deleted += 1
        except OSError as e:
            print(f"WARN: could not delete {fname}: {e}")

    export.write_catalog(rows)
    export.write_gallery(rows)
    export.save_manifest(manifest)

    print(f"\nDone. Removed {len(removed_keys)} rows, deleted {deleted} files.")
    print(f"Catalog now holds {len(rows)} unique images.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
