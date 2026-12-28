"""Build the files and message drafts for one pitch.

Every image that leaves this folder says "Virtually staged" on the image.
"""

from __future__ import annotations

import pathlib
import re
import sqlite3

from PIL import Image, ImageDraw, ImageFont

import config

PANEL_W = 1000
BAR_H = 64
LABEL = "Virtually staged"
TEAM_WORDS = re.compile(r"\b(team|group|realty|homes?|properties|real estate|llc|inc|associates|sales)\b", re.I)
ROOM_NAMES = {"living": "living room", "dining": "dining room"}


def room_name(room: str | None) -> str:
    """Return the room as an agent would say it."""
    return ROOM_NAMES.get(room or "", room or "room")


def first_name(agent: str | None) -> str:
    """Return a first name for the greeting, or "there" for teams and unknowns."""
    parts = (agent or "").split()
    if not parts or TEAM_WORDS.search(agent or "") or len(parts[0].strip(".")) < 2:
        return "there"
    return parts[0]


def _bar(draw: ImageDraw.ImageDraw, x: int, width: int, text: str) -> None:
    font = ImageFont.load_default(size=32)
    draw.rectangle((x, 0, x + width, BAR_H), fill="#1c1c1c")
    draw.text((x + width / 2, BAR_H / 2), text, fill="white", font=font, anchor="mm")


def before_after(row: sqlite3.Row, path: pathlib.Path) -> None:
    """Write the labeled side-by-side image, small enough to text."""
    before = Image.open(row["source_path"]).convert("RGB")
    after = Image.open(row["staged_path"]).convert("RGB")
    height = round(PANEL_W * before.height / before.width)
    canvas = Image.new("RGB", (PANEL_W * 2 + 8, height + BAR_H), "white")
    canvas.paste(before.resize((PANEL_W, height), Image.LANCZOS), (0, BAR_H))
    canvas.paste(after.resize((PANEL_W, height), Image.LANCZOS), (PANEL_W + 8, BAR_H))
    draw = ImageDraw.Draw(canvas)
    _bar(draw, 0, PANEL_W, "Current photo")
    _bar(draw, PANEL_W + 8, PANEL_W, LABEL)
    canvas.save(path, quality=85, optimize=True)


def labeled_after(source: str, path: pathlib.Path, max_side: int | None = 1600) -> None:
    """Write a staged image with its label in the corner. No limit means full size."""
    image = Image.open(source).convert("RGB")
    if max_side:
        image.thumbnail((max_side, max_side), Image.LANCZOS)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=max(24, round(image.width * 0.0175)))
    box = draw.textbbox((0, 0), LABEL, font=font)
    width, height = box[2] + 28, box[3] + 20
    x, y = image.width - width - 16, image.height - height - 16
    draw.rectangle((x, y, x + width, y + height), fill="#1c1c1c")
    draw.text((x + 14, y + 8), LABEL, fill="white", font=font)
    image.save(path, quality=88 if max_side else 95, optimize=True)


def offer() -> str:
    """Return the one-line price."""
    return (f"${config.PRICE_IMAGE} a photo, or ${config.PRICE_PACKAGE} for up to "
            f"{config.PACKAGE_IMAGES} photos of one listing")


def drafts(row: sqlite3.Row, others: list[str], sender: dict[str, str]) -> dict[str, str]:
    """Return the email, text and follow-up drafts. ``others`` are street addresses."""
    hi = first_name(row["agent"])
    room, street = room_name(row["room"]), row["address"]
    name = sender["name"] or "[YOUR NAME]"
    address = sender["address"] or "[YOUR MAILING ADDRESS]"
    more = ""
    if others:
        listed = others[0] if len(others) == 1 else f"{others[0]} and {others[1]}"
        more = f"I noticed empty rooms at {listed} too, and can do the same there.\n\n"
    email = (
        f"Subject: {street}: the empty {room}, furnished\n\n"
        f"Hi {hi},\n\n"
        f"The {room} at {street} is empty in the listing photos, so I virtually staged it to show "
        f"buyers how it could look. The before and after is attached. I made it just for you and "
        f"haven't posted it anywhere.\n\n"
        f"If you'd like to use it, I can send the full-size version. It's {offer()}. "
        f"Staged photos come labeled as virtually staged.\n\n"
        f"{more}"
        f"Want me to send it over?\n\n"
        f"{name}\n{address}\n\n"
        f"If you'd rather not hear from me, reply \"no thanks\" and I won't write again.\n"
    )
    text = (
        f"Hi {hi}, this is {name}. I virtually staged the empty {room} at {street} so buyers can "
        f"picture it furnished. Before/after attached, made just for you. Want the full-size version? "
        f"Reply STOP and I won't text again."
    )
    follow = (
        f"Hi {hi}, {name} again. Did you get a chance to look at the staged {room} for {street}? "
        f"Happy to send the full-size version, or try a different style. If it's not useful, just say so."
    )
    return {"email": email, "text": text, "follow_up": follow}


def slug(row: sqlite3.Row) -> str:
    """Return a readable, filesystem-safe name for a lead."""
    street = re.sub(r"[^a-z0-9]+", "-", (row["address"] or "").lower()).strip("-")
    return f"{row['id']}-{street}"


def folder(row: sqlite3.Row) -> pathlib.Path:
    """Return this lead's packet folder."""
    return pathlib.Path(config.OUT) / "packets" / slug(row)


def build_order(row: sqlite3.Row, extras: list[sqlite3.Row], sender: dict[str, str]) -> pathlib.Path:
    """Write the full-size labeled files plus a delivery note."""
    path = pathlib.Path(config.OUT) / "orders" / slug(row)
    path.mkdir(parents=True, exist_ok=True)
    for old in path.glob("*.jpg"):
        old.unlink()  # A photo removed from the order must not be delivered.
    names: list[str] = []
    for number, (room, source) in enumerate(
        [(row["room"], row["staged_path"]), *((e["room"], e["staged_path"]) for e in extras)], start=1
    ):
        name = f"{number}-{room or 'room'}-virtually-staged.jpg"
        labeled_after(source, path / name, max_side=None)
        names.append(name)
    many = len(names) > 1
    (path / "delivery.txt").write_text(
        f"Subject: Staged photo{'s' if many else ''} for {row['address']}\n\n"
        f"Hi {first_name(row['agent'])},\n\n"
        f"Attached {'are' if many else 'is'} the full-size staged photo{'s' if many else ''} for "
        f"{row['address']}. {'Each one is' if many else 'It is'} labeled as virtually staged. Please keep the "
        f"original photo{'s' if many else ''} in the listing too, and check your MLS rules for how staged "
        f"photos should be marked.\n\n"
        f"If you'd like a different style, tell me and I'll redo it.\n\n"
        f"{sender['name'] or '[YOUR NAME]'}\n", encoding="utf-8")
    return path


def build(row: sqlite3.Row, others: list[str], sender: dict[str, str]) -> tuple[pathlib.Path, dict[str, str]]:
    """Write the packet folder and return it with the drafts."""
    path = folder(row)
    path.mkdir(parents=True, exist_ok=True)
    before_after(row, path / "before-after.jpg")
    labeled_after(row["staged_path"], path / "virtually-staged.jpg")
    messages = drafts(row, others, sender)
    for name, body in messages.items():
        (path / f"{name}.txt").write_text(body, encoding="utf-8")
    return path, messages
