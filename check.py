"""The structure lock: list what is fixed in the empty photo, then hold a render to it.

``inventory`` runs once per photo. Its list goes into the edit prompt, and
``judge`` must answer for every item on it, so a missing window cannot simply
go unmentioned. A person still decides; nothing here approves a render.

  python check.py --ids 2,6    check finished renders again; statuses stay as they are
"""

from __future__ import annotations

import argparse
import base64
import io
import json
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageStat

import config
import db
import orclient
import targeting

ASPECT_TOLERANCE = 0.04
BRIGHTNESS_TOLERANCE = 40
UNIFORM_STDDEV = 8.0
MAX_ITEMS = 20
NEAR_HEIGHT = 200  # thousandths of the photo height
# Checklist rows, in the order an operator reads them.
CHECKS = (("windows", "Windows"), ("doors", "Doors and openings"), ("stairs", "Stairs"),
          ("builtins", "Built-ins and fixtures"), ("walls", "Walls and camera"), ("floor", "Floor"),
          ("paths", "Walking paths"), ("scale", "Furniture size"), ("realism", "Looks real"))
GROUP = {"window": "windows", "door": "doors", "opening": "doors", "stairs": "stairs", "wall": "walls",
         "column": "walls"}  # every other kind is a built-in or fixture

INVENTORY_SYS = """You list the fixed parts of an empty room in a listing photo, so an editor can be checked against the list.
Reply with JSON only:
{"items":[{"kind":"window|door|opening|stairs|builtin|fireplace|cabinets|island|column|wall|light",
           "name":"<what and where, under 9 words>","box":[x0,y0,x1,y1],"walk":true|false}],
 "art_wall":"<a wide stretch of completely plain wall with nothing on it, and where, or none>",
 "seating":"<where the largest open floor area is, clear of doors, openings and stairs, under 20 words>"}
Go left to right. List every window separately, every door, sliding door, cased opening and hallway, staircase and railing,
shelf unit, fireplace, kitchen island, bank of cabinets, column, half wall and stepped wall corner, ceiling fan, chandelier
and pendant group. Include parts seen in rooms beyond. Leave out outlets, switches, vents and recessed lights.
box: 0-1000 across and down the photo. walk: true when people walk through or up it, or need to reach it (fireplace).
art_wall: at least a sofa's width of bare wall with no window, door, opening, shelf, corner or switch in it. If unsure, none."""

JUDGE_SYS = """You protect home buyers from misleading virtual staging. Image 1 is the original empty room. Image 2 is the same photo
with furniture added. Image 3 shows close-ups of each numbered fixed part: original on the left, edited on the right.
Movable furniture, rugs, lamps, plants and art are expected. Changing the house is not. Answer for EVERY numbered part.
Reply with JSON only:
{"parts":[{"id":1,"state":"same|partly_covered|hidden|gone|changed","note":"<under 10 words, only if not same>"}],
 "access":[{"id":<each part marked WALK>,"in_front":"<nearest furniture standing between the camera and it, or none>",
            "floor_visible":"most|half|little"}],
 "added_structure":"<any wall, window, door, opening or built-in in image 2 that image 1 does not have, or none. Never outlets, switches or vents>",
 "art_over":"<window, opening, shelf or corner that art was hung on or replaced, or none>",
 "walls_same":true|false,"floor_same":true|false,"camera_same":true|false,"scale_ok":true|false,"realistic":true|false,
 "problem":"<the most serious problem in under 15 words, or none>"}
gone: plain wall, art or something else is where the part was. changed: its shape, width, position, color or count differs.
hidden: furniture covers so much of it that a buyer would not know it is there. partly_covered: furniture stands in front but
the part is still clearly there; this is fine.
access: look at the bottom edge of the part in image 2. floor_visible is how much of its width still shows open floor
right at its threshold. little: a sofa, table or chair hides most of the threshold. Judge what is visible, not what might be behind.
Hanging lamps' small shape differences that come from sharpening are not a change.
walls_same: false when a wall changed color, or a corner, step or opening was smoothed away. Small lighting shifts are fine.
floor_same: same material, color and plank direction. scale_ok: furniture is believable next to doors and windows.
realistic: nothing floats, warps or cuts through something else, and shadows fit the light."""


def data_url(image: Image.Image, width: int = 1280) -> str:
    """Encode an image as a JPEG data URL."""
    copy = image.copy()
    copy.thumbnail((width, width))
    out = io.BytesIO()
    copy.save(out, "JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


def clean_items(raw: Any) -> list[dict[str, Any]]:
    """Keep usable items and give them stable numbers."""
    items = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        box = item.get("box")
        try:
            x0, y0, x1, y1 = (min(1000.0, max(0.0, float(v))) for v in box)
            box = [x0, y0, x1, y1] if x1 - x0 >= 5 and y1 - y0 >= 5 else None
        except (TypeError, ValueError):
            box = None
        items.append({"id": len(items) + 1, "kind": str(item.get("kind") or "builtin"),
                      "name": str(item["name"])[:80], "box": box, "walk": item.get("walk") is True})
    return items[:MAX_ITEMS]


def inventory(source: Image.Image) -> dict[str, Any]:
    """List the fixed parts of an empty photo. Raises OpenRouterError on failure."""
    reply = orclient.describe(data_url(source), INVENTORY_SYS, "List the fixed parts.",
                              response_format="json_object", model=config.QC_MODEL)
    wall = str(reply.get("art_wall") or "none").strip()
    return {"items": clean_items(reply.get("items")),
            "art_wall": None if wall.lower().startswith("none") else wall[:160],
            "seating": str(reply.get("seating") or "").strip()[:200]}


def closeups(source: Image.Image, render: Image.Image, items: list[dict[str, Any]]) -> Image.Image | None:
    """Tile matching crops of every item, original beside edited."""
    boxed = [i for i in items if i["box"]]
    if not boxed:
        return None
    cell, columns = 300, 3
    rows = -(-len(boxed) // columns)
    sheet = Image.new("RGB", (columns * (cell * 2 + 16), rows * (cell + 34)), "white")
    draw, font = ImageDraw.Draw(sheet), ImageFont.load_default(size=22)
    for slot, item in enumerate(boxed):
        x, y = (slot % columns) * (cell * 2 + 16), (slot // columns) * (cell + 34)
        draw.text((x + 4, y + 4), f"{item['id']}. {item['name']}"[:52], fill="black", font=font)
        x0, y0, x1, y1 = item["box"]
        pad_x, pad_y = max(25, (x1 - x0) * 0.2), max(25, (y1 - y0) * 0.2)
        for side, image in enumerate((source, render)):
            w, h = image.size
            crop = image.crop((int(max(0, x0 - pad_x) * w / 1000), int(max(0, y0 - pad_y) * h / 1000),
                               int(min(1000, x1 + pad_x) * w / 1000), int(min(1000, y1 + pad_y) * h / 1000)))
            crop.thumbnail((cell, cell)) if crop.width > cell or crop.height > cell else None
            sheet.paste(crop, (x + side * (cell + 4), y + 32))
    return sheet


def file_problem(source: Image.Image, render: Image.Image) -> str | None:
    """Catch broken renders without paying for a check."""
    if min(*source.size, *render.size) <= 0:
        return "The image has no size."
    want, got = source.width / source.height, render.width / render.height
    if abs(got - want) / want > ASPECT_TOLERANCE:
        return "The photo was cropped to a different shape."
    before, after = (ImageStat.Stat(i.convert("L")) for i in (source, render))
    if abs(after.mean[0] - before.mean[0]) > BRIGHTNESS_TOLERANCE:
        return "The photo is much lighter or darker than the original."
    if after.stddev[0] < UNIFORM_STDDEV:
        return "The image came back blank."
    return None


def near(item: dict[str, Any]) -> bool:
    """Tall enough in the photo to belong to this room, not one beyond it."""
    return item["box"] is None or item["box"][3] - item["box"][1] >= NEAR_HEIGHT


def checklist(items: list[dict[str, Any]], reply: dict[str, Any]) -> list[dict[str, str]]:
    """Turn the model's reply into the operator's checklist. Silence is never a pass."""
    found: dict[str, list[str]] = {key: [] for key, _ in CHECKS}
    unsure: dict[str, list[str]] = {key: [] for key, _ in CHECKS}
    look: dict[str, list[str]] = {key: [] for key, _ in CHECKS}
    present = {GROUP.get(i["kind"], "builtins") for i in items}
    parts = {p.get("id"): p for p in reply.get("parts") or [] if isinstance(p, dict)}
    words = {"gone": "is gone", "changed": "changed", "hidden": "is hidden by furniture"}
    for item in items:
        group, part = GROUP.get(item["kind"], "builtins"), parts.get(item["id"])
        state = part.get("state") if part else None
        name = item["name"][0].upper() + item["name"][1:]
        if state in words:
            note = str(part.get("note") or "").strip().rstrip(".")
            found[group].append(f"{name} {words[state]}" + (f": {note}" if note else ""))
        elif state not in ("same", "partly_covered"):
            unsure[group].append(f"{name} was not checked")
    names = {i["id"]: i["name"] for i in items}
    boxes: dict[str, Any] = {}
    for item in items:
        part = parts.get(item["id"]) or {}
        if part.get("state") in words and item["box"]:
            boxes.setdefault(GROUP.get(item["kind"], "builtins"), item["box"])
    access = {a.get("id"): a for a in reply.get("access") or [] if isinstance(a, dict)}
    for item in (i for i in items if i["walk"]):
        seen = access.get(item["id"]) or {}
        front = str(seen.get("in_front") or "none").strip()
        if seen.get("floor_visible") == "little":
            if front.lower().startswith("none"):
                continue
            name = names[item["id"]][0].lower() + names[item["id"]][1:]
            # A sofa out in the room hides the foot of a distant doorway without blocking it.
            covered = parts.get(item["id"], {}).get("state") in ("partly_covered", "hidden")
            if (item["kind"] in ("door", "stairs") and near(item)) or (item["kind"] == "fireplace" and covered):
                found["paths"].append(f"{front.capitalize()} blocks the {name}")
                boxes.setdefault("paths", item["box"])
            elif near(item) or item["kind"] == "fireplace":
                look["paths"].append(f"{front.capitalize()} stands in front of the {name}. Is there room to walk past?")
                boxes.setdefault("paths", item["box"])
        elif seen.get("floor_visible") not in ("most", "half") and parts.get(item["id"], {}).get("state") not in words:
            unsure["paths"].append(f"Access to the {names[item['id']]} was not checked")
    for field, group, text in (("added_structure", "walls", "Added to the house: {}"),
                               ("art_over", "walls", "Art was hung over: {}")):
        value = str(reply.get(field) or "none").strip()
        if not value.lower().startswith("none"):
            found[group].append(text.format(value))
    for field, group, text in (("walls_same", "walls", "A wall changed"), ("camera_same", "walls", "The camera view moved"),
                               ("floor_same", "floor", "The floor changed"),
                               ("scale_ok", "scale", "Furniture is the wrong size for the room"),
                               ("realistic", "realism", "Something looks fake")):
        if reply.get(field) is False:
            if not found[group]:
                problem = str(reply.get("problem") or "none")
                found[group].append(text if problem.lower().startswith("none") else f"{text}: {problem}")
        elif reply.get(field) is not True:
            unsure[group].append("This was not checked")
    out = []
    for key, label in CHECKS:
        state = "fail" if found[key] else "unsure" if unsure[key] else "look" if look[key] else "pass"
        if state == "pass" and key in ("windows", "doors", "stairs", "builtins") and key not in present:
            state = "none"
        out.append({"key": key, "label": label, "state": state, "box": boxes.get(key), "note": ". ".join((found[key] or unsure[key] or look[key])[:3])})
    return out


def unchecked(why: str) -> list[dict[str, str]]:
    return [{"key": key, "label": label, "state": "unsure", "note": why if i == 0 else ""}
            for i, (key, label) in enumerate(CHECKS)]


def judge(source: Image.Image, render: Image.Image, structure: dict[str, Any]) -> list[dict[str, str]]:
    """Compare a render with the original and return the checklist."""
    problem = file_problem(source, render)
    if problem:
        rows = unchecked("")
        return [{**r, "state": "fail", "note": problem} if r["key"] == "walls" else r for r in rows]
    items = structure.get("items") or []
    if not items:
        return unchecked("The fixed parts of this room could not be listed. Look closely.")
    sheet = closeups(source, render, items)
    images = [data_url(source), data_url(render)] + ([data_url(sheet, 1900)] if sheet else [])
    listed = "\n".join(f"{i['id']}. {i['kind']}: {i['name']}{' (WALK)' if i['walk'] else ''}" for i in items)
    try:
        reply = orclient.describe(images, JUDGE_SYS, f"Fixed parts of the original:\n{listed}\n\nCheck image 2.",
                                  response_format="json_object", model=config.QC_MODEL)
    except orclient.SpendCapExceeded:
        return unchecked("The spending limit stopped the automatic check.")
    except orclient.OpenRouterError:
        return unchecked("The automatic check did not answer. Look closely.")
    return checklist(items, reply)


def failures(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [r for r in rows if r["state"] == "fail"]


def flag(rows: list[dict[str, str]]) -> str | None:
    """One line for lists and the command line. None means every check passed."""
    failed = failures(rows)
    if failed:
        return "; ".join(r["note"] for r in failed)
    notes = [r["note"] for r in rows if r["state"] == "unsure"]
    if notes:
        return f"unchecked: {next((n for n in notes if n), 'look closely')}"
    return next((f"look: {r['note']}" for r in rows if r["state"] == "look"), None)


def main() -> None:
    """Check finished renders again. Statuses stay as they are."""
    parser = argparse.ArgumentParser(description="Check finished renders against their original photos.")
    parser.add_argument("--ids", required=True, help="comma-separated target ids")
    args = parser.parse_args()
    config.verify_startup()
    c = db.conn()
    for lead_id in (int(i) for i in args.ids.split(",") if i.strip()):
        row = c.execute("SELECT * FROM targets WHERE id=?", (lead_id,)).fetchone()
        if row is None or not row["staged_path"] or not row["source_path"]:
            print(f"#{lead_id} has no render")
            continue
        source, render = (Image.open(row[k]).convert("RGB") for k in ("source_path", "staged_path"))
        structure = targeting.loads(row["structure_json"], {})
        if structure.get("photo") != row["stage_photo"] or not structure.get("items"):
            structure = {"photo": row["stage_photo"], **inventory(source)}
        rows = judge(source, render, structure)
        c.execute("UPDATE targets SET structure_json=?, qc_json=?, qc_flag=? WHERE id=?",
                  (json.dumps(structure), json.dumps(rows), flag(rows), lead_id))
        c.commit()
        print(f"#{lead_id} {row['address']}: {flag(rows) or 'passed'}")
    c.close()


if __name__ == "__main__":
    main()
