"""Review staged renders side by side and record approve / reject decisions.

  python review.py
  python review.py --all
  python review.py --requeue

Rejecting asks for a reason. The reason steers the next render, and "wrong
photo" moves on to the listing's next-best empty room.
"""

from __future__ import annotations

import argparse
import io
import pathlib
import sqlite3
import subprocess
import sys

import requests
from PIL import Image, ImageDraw

import actions
import config
import db

H, BAR = 800, 64
PLACEHOLDER = (48, 48, 48)
REJECT_KEYS = {"s": "scale", "t": "structure", "y": "style", "p": "photo", "o": "other"}


def parse_args() -> argparse.Namespace:
    """Parse review CLI flags."""
    parser = argparse.ArgumentParser(description="Review staged listing renders.")
    parser.add_argument("--requeue", action="store_true", help="push rejected back to 'ready'")
    parser.add_argument("--all", action="store_true", help="include already-approved")
    return parser.parse_args()


def open_it(path: str) -> None:
    """Open ``path`` with the platform file opener."""
    if sys.platform == "darwin":
        subprocess.run(["open", path], check=False)
    elif sys.platform.startswith("win"):
        subprocess.run(["cmd", "/c", "start", "", path], shell=True, check=False)
    else:
        subprocess.run(["xdg-open", path], check=False)


def fit(image: Image.Image) -> Image.Image:
    """Scale ``image`` to the review sheet height."""
    if image.height <= 0:
        return Image.new("RGB", (H, H), PLACEHOLDER)
    width = max(1, int(image.width * H / image.height))
    return image.resize((width, H))


def placeholder_panel(label: str) -> Image.Image:
    """Return a labeled placeholder when a photo cannot be loaded."""
    panel = Image.new("RGB", (H, H), PLACEHOLDER)
    draw = ImageDraw.Draw(panel)
    draw.text((24, H // 2 - 8), label, fill="white")
    return panel


def load_original(row: sqlite3.Row) -> Image.Image:
    """Download the original listing photo, or a placeholder on failure."""
    url = row["stage_photo"]
    try:
        if row["source_path"] and pathlib.Path(row["source_path"]).exists():
            return Image.open(row["source_path"]).convert("RGB")
        if not url:
            return placeholder_panel("missing original")
        response = requests.get(url, timeout=60)
        response.raise_for_status()
        image = Image.open(io.BytesIO(response.content))
        image.load()
        return image.convert("RGB")
    except Exception:
        return placeholder_panel("unreadable original")


def load_render(row: sqlite3.Row) -> Image.Image:
    """Open the staged render, or a placeholder when the file is missing."""
    path = row["staged_path"] if "staged_path" in row.keys() else None
    if not path:
        return placeholder_panel("missing staged file")
    try:
        image = Image.open(path)
        image.load()
        return image.convert("RGB")
    except Exception:
        return placeholder_panel("unreadable staged file")


def sheet(row: sqlite3.Row) -> str:
    """Build a side-by-side review JPEG and return its path."""
    left = fit(load_original(row))
    right = fit(load_render(row))
    canvas = Image.new("RGB", (left.width + right.width + 4, H + BAR), "white")
    canvas.paste(left, (0, BAR))
    canvas.paste(right, (left.width + 4, BAR))
    draw = ImageDraw.Draw(canvas)
    price = row["price"] or 0
    qc_flag = row["qc_flag"] if "qc_flag" in row.keys() else None
    draw.text(
        (10, 8),
        f"#{row['id']}  {row['address']}  ${price:,}  {row['agent']}  "
        f"tier={row['tier']}  qc_flag={qc_flag or '-'}",
        fill="black",
    )
    draw.text((10, 30), "LEFT = original    RIGHT = render", fill="black")
    path = pathlib.Path(config.OUT) / "review" / f"{row['id']}.jpg"
    canvas.save(path, quality=88)
    return str(path)


def read_key() -> str:
    """Read a single keypress, falling back to line input when stdin is not a tty."""
    if not sys.stdin.isatty():
        raw = sys.stdin.readline()
        return (raw.strip().lower()[:1] if raw else "q")
    if sys.platform.startswith("win"):
        import msvcrt

        char = msvcrt.getwch()
        return char.lower()
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        char = sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return char.lower()


def select_rows(conn: sqlite3.Connection, include_approved: bool) -> list[sqlite3.Row]:
    """Return renders to judge: clean ones first, then best score."""
    statuses = "('staged','approved')" if include_approved else "('staged')"
    return conn.execute(
        f"""SELECT * FROM targets WHERE status IN {statuses} AND gone_at IS NULL
            ORDER BY status DESC, qc_flag IS NOT NULL, score DESC"""
    ).fetchall()


def choose(prompt: str, keys: str) -> str:
    """Prompt until one of ``keys`` is pressed."""
    while True:
        print(prompt, end="", flush=True)
        key = read_key()
        print(key)
        # Raw mode delivers Ctrl-C and Ctrl-D as characters; an empty read is EOF.
        if key in ("\x03", "\x04", ""):
            return "q"
        if key in keys:
            return key


def review_loop(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> tuple[int, int, int]:
    """Show each sheet and write approve/reject immediately."""
    approved = rejected = skipped = 0
    for number, row in enumerate(rows, start=1):
        try:
            open_it(sheet(row))
        except Exception as exc:
            print(f"{row['id']} sheet failed: {exc}")
        print(f"\n[{number}/{len(rows)}] #{row['id']} {row['address']} | {row['agent'] or 'agent unknown'} | "
              f"score {row['score']} | {row['room']}")
        if row["qc_flag"]:
            print(f"  CHECK: {row['qc_flag']}")
        key = choose("[a]pprove  [r]eject  [s]kip  [q]uit ", "arsq")
        if key == "q":
            break
        if key == "s":
            skipped += 1
            continue
        if key == "a":
            try:
                if row["status"] == "staged":
                    actions.approve(conn, row["id"], anyway=True)
                approved += 1
            except actions.ActionError as exc:
                print(f"  {exc}")
        else:
            why = choose("  why? [s]cale  s[t]ructure  st[y]le  wrong [p]hoto  [o]ther  [q] cancel ", "stypoq")
            if why == "q":
                skipped += 1
                continue
            actions.reject(conn, row["id"], REJECT_KEYS[why])
            rejected += 1
    return approved, rejected, skipped


def requeue(conn: sqlite3.Connection) -> None:
    """Send every reject back for a new render."""
    rows = conn.execute("SELECT id FROM targets WHERE status='rejected'").fetchall()
    for row in rows:
        print(f"{row['id']} {actions.requeue(conn, row['id'])}")
    print(f"{len(rows)} handled; run stage.py next")


def main() -> None:
    """Run the interactive reviewer or the --requeue shortcut."""
    args = parse_args()
    conn = db.conn()
    try:
        if args.requeue:
            requeue(conn)
            return

        pathlib.Path(config.OUT, "review").mkdir(parents=True, exist_ok=True)
        rows = select_rows(conn, args.all)
        if not rows:
            print("nothing to review")
            return
        approved, rejected, skipped = review_loop(conn, rows)
        print(f"\napproved {approved} / rejected {rejected} / skipped {skipped}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
