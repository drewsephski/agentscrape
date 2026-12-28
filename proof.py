"""Real before/after pairs for the landing page.

The local page previews approved packets. The public copy (npm run build:site)
gets only pairs the agent and photo owner agreed to show, which is recorded per
lead in the app. Addresses and names are never included.

  python proof.py            copy permitted pairs into web/dist-site/proof
"""

from __future__ import annotations

import json
import pathlib
import shutil
import sqlite3
from typing import Any

from PIL import Image

import check
import config
import db
import packet
import targeting

LIMIT = 4
SITE = config.ROOT / "web" / "dist-site"


def pairs(c: sqlite3.Connection, permitted_only: bool) -> list[sqlite3.Row]:
    """Return approved renders that passed the check, permitted ones and varied looks first."""
    rows = c.execute(
        """SELECT * FROM targets WHERE status IN ('approved','sent','replied','won') AND staged_path IS NOT NULL
           AND source_path IS NOT NULL ORDER BY proof_ok_at IS NULL, score DESC""").fetchall()
    out, seen = [], []
    for row in rows:
        if permitted_only and not row["proof_ok_at"]:
            continue
        if check.failures(targeting.loads(row["qc_json"], [])) or not all(
                pathlib.Path(row[k]).exists() for k in ("staged_path", "source_path")):
            continue
        out.append(row)
    repeats = {}
    for row in out:
        kind = (row["room"], row["look"])
        repeats[row["id"]] = seen.count(kind)
        seen.append(kind)
    out.sort(key=lambda r: (r["proof_ok_at"] is None, repeats[r["id"]]))
    return out[:LIMIT]


def write(row: sqlite3.Row, folder: pathlib.Path, number: int) -> dict[str, Any]:
    """Write one web-sized pair. The staged image carries its label."""
    folder.mkdir(parents=True, exist_ok=True)
    before, after = folder / f"{number}-before.jpg", folder / f"{number}-virtually-staged.jpg"
    image = Image.open(row["source_path"]).convert("RGB")
    image.thumbnail((1600, 1600), Image.LANCZOS)
    image.save(before, quality=86, optimize=True)
    packet.labeled_after(row["staged_path"], after)
    return {"room": packet.room_name(row["room"]), "before": before.name, "after": after.name,
            "ratio": round(image.width / image.height, 4)}


def preview(c: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return local pairs. Files are rebuilt only when a render is newer."""
    folder = pathlib.Path(config.OUT) / "proof"
    out = []
    for row in pairs(c, permitted_only=False):
        name = folder / f"{row['id']}"
        after = name / "1-virtually-staged.jpg"
        if after.exists() and after.stat().st_mtime > pathlib.Path(row["staged_path"]).stat().st_mtime:
            with Image.open(name / "1-before.jpg") as image:
                item = {"room": packet.room_name(row["room"]), "before": "1-before.jpg", "after": after.name,
                        "ratio": round(image.width / image.height, 4)}
        else:
            item = write(row, name, 1)
        stamp = int(after.stat().st_mtime)
        out.append({**item, "before": f"/files/proof/{row['id']}/{item['before']}?v={stamp}",
                    "after": f"/files/proof/{row['id']}/{item['after']}?v={stamp}",
                    "permitted": bool(row["proof_ok_at"])})
    return out


def main() -> None:
    if not SITE.exists():
        raise SystemExit("Run npm run build:site in web/ first.")
    folder = SITE / "proof"
    shutil.rmtree(folder, ignore_errors=True)
    c = db.conn()
    items = []
    for number, row in enumerate(pairs(c, permitted_only=True), start=1):
        item = write(row, folder, number)
        items.append({**item, "before": f"/proof/{item['before']}", "after": f"/proof/{item['after']}", "permitted": True})
    c.close()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "proof.json").write_text(json.dumps(items), encoding="utf-8")
    print(f"{len(items)} permitted before/after pairs in the public page"
          + ("" if items else "; it shows the drawn room until you record permission for one"))


if __name__ == "__main__":
    main()
