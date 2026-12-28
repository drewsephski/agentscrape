"""Furniture looks. Each one furnishes every room type in a single style.

``choose`` picks a look that suits the price tier and the light, and avoids what
recent packets already used, so two agents never get the same living room.
"""

from __future__ import annotations

import sqlite3
from typing import Any, NamedTuple

RECENT = 16      # how many recent listings count as "already used"
BRIGHT = 150     # mean brightness (0-255) of a well-lit photo


class Look(NamedTuple):
    name: str
    tiers: tuple[str, ...]
    light: str  # "bright", "dim" or "any": where this look reads best
    wood: str
    rug: str
    art: str
    rooms: dict[str, str]


LOOKS: dict[str, Look] = {
    "oak-linen": Look("Light oak and linen", ("budget", "mid"), "any", "pale natural oak",
        "a flat-woven oatmeal rug with a thin border", "a pair of small botanical line drawings in oak frames", {
        "living": "a slim oatmeal linen sofa on tapered oak legs, two armless slipper chairs in soft white, a round pale oak coffee table, a paper-shade floor lamp",
        "bedroom": "a queen bed with a simple pale oak frame, white linen bedding with an oatmeal throw, two small oak nightstands with ceramic lamps",
        "dining": "a pale oak table with rounded corners, light oak wishbone-style chairs with woven seats",
        "office": "a pale oak desk with slim legs, a white task chair, a low open oak shelf"}),
    "walnut-olive": Look("Walnut and olive", ("mid", "luxury"), "bright", "medium-dark walnut",
        "a low-pile rug in cream with a faint tonal grid", "one wide abstract in olive and ivory with a thin walnut frame", {
        "living": "a low olive-green velvet sofa, one tan leather sling chair with a walnut frame, an oval walnut coffee table, a brass arc floor lamp",
        "bedroom": "a queen bed with a channel-tufted olive headboard, ivory bedding, walnut nightstands with brass lamps",
        "dining": "an oval walnut table with olive upholstered dining chairs",
        "office": "a walnut writing desk, an olive upholstered desk chair, a walnut bookcase at sitting height"}),
    "black-sand": Look("Black and sand", ("budget", "mid"), "bright", "black-stained ash",
        "a sand and black striped flat-weave rug", "one black and white landscape photograph with a wide white mat and black frame", {
        "living": "a boxy sand-colored track-arm sofa, one black metal-frame lounge chair with a canvas seat, a square black-stained coffee table, a slim black tripod lamp",
        "bedroom": "a queen bed with a thin black metal frame, white bedding with a sand-colored quilt, black nightstands with small white lamps",
        "dining": "a rectangular black-stained table with sand-colored upholstered chairs",
        "office": "a black-stained desk with metal legs, a sand-colored desk chair, a low black shelf"}),
    "soft-blue": Look("Soft blue and white oak", ("budget", "mid"), "any", "washed white oak",
        "a faded blue and ivory vintage-style rug", "one framed watercolor seascape in pale blues", {
        "living": "a dusty-blue slipcovered sofa with rolled arms, one white wing chair, a rectangular washed-oak coffee table with a lower shelf, a white ceramic table lamp on a small side table",
        "bedroom": "a queen bed with a pale blue upholstered headboard, white bedding with a blue stripe, washed-oak nightstands with white lamps",
        "dining": "a washed-oak farmhouse table with white spindle-back chairs",
        "office": "a washed-oak desk with drawers, a pale blue desk chair, a white low bookshelf"}),
    "cognac": Look("Cognac leather", ("mid", "luxury"), "any", "warm mid-tone oak",
        "a deep rust and cream hand-knotted-style rug", "one large charcoal figure-free abstract drawing in a black frame", {
        "living": "a cognac leather sofa with a thin bench seat, one cream shearling-style accent chair, a round coffee table with a stone top, a black dome floor lamp",
        "bedroom": "a queen bed with a cognac leather headboard, cream bedding with a charcoal throw, oak nightstands with black lamps",
        "dining": "a mid-tone oak trestle table with cognac leather dining chairs",
        "office": "a mid-tone oak desk, a cognac leather desk chair, a low black metal shelf"}),
    "ivory-curve": Look("Curved ivory", ("mid", "luxury"), "bright", "bleached ash",
        "a thick ivory rug with a softly rounded edge", "one large textured plaster-white relief panel in a thin frame", {
        "living": "a curved ivory boucle sofa, one rounded swivel chair in pale taupe, two nesting drum coffee tables in travertine and bleached ash, a sculptural white floor lamp",
        "bedroom": "a queen bed with a rounded ivory boucle headboard, layered white and taupe bedding, round bleached-ash nightstands with alabaster lamps",
        "dining": "a round pedestal table in bleached ash with curved ivory dining chairs",
        "office": "a bleached-ash desk with a curved edge, an ivory rounded desk chair, a low travertine-topped cabinet"}),
    "charcoal": Look("Charcoal and ash", ("budget", "mid", "luxury"), "bright", "cool grey-brown ash",
        "a pale grey rug with a loose hand-drawn line pattern", "one tall abstract in charcoal, white and ochre with a natural frame", {
        "living": "a charcoal wool-blend sectional sized to the room, one ochre accent chair, a rectangular ash coffee table with a black base, a slim brushed-steel floor lamp",
        "bedroom": "a queen bed with a charcoal fabric headboard, white bedding with an ochre pillow, ash nightstands with steel lamps",
        "dining": "an ash table with a black metal base and charcoal upholstered chairs",
        "office": "an ash desk with a black frame, a charcoal desk chair, a low ash shelf"}),
    "clay": Look("Warm clay and rattan", ("budget", "mid"), "dim", "honey-toned oak",
        "a cream shag rug with a simple diamond pattern", "one framed textile in clay and cream tones", {
        "living": "a warm white sofa with clay and mustard pillows, one rattan lounge chair with a cream cushion, a honey-oak coffee table with rounded legs, a woven-shade floor lamp",
        "bedroom": "a queen bed with a rattan headboard, white bedding with a clay-colored throw, honey-oak nightstands with terracotta lamps",
        "dining": "a honey-oak table with rattan-back dining chairs",
        "office": "a honey-oak desk, a rattan-back desk chair with a cream cushion, a low honey-oak shelf"}),
}


def recent(conn: sqlite3.Connection, lead_id: int) -> list[str]:
    """Looks other live listings used, newest first."""
    return [r["look"] for r in conn.execute(
        """SELECT look FROM targets WHERE look IS NOT NULL AND id<>? AND gone_at IS NULL
           AND status IN ('ready','staged','approved','sent','replied','won')
           ORDER BY look_at DESC LIMIT ?""", (lead_id, RECENT))]


def choose(tier: str | None, brightness: float, used: list[str], lead_id: int, avoid: str | None = None) -> str:
    """Pick the best-suited look that recent listings have used least."""
    tier = tier if tier in ("budget", "mid", "luxury") else "mid"
    light = "bright" if brightness >= BRIGHT else "dim"
    names = [n for n, look in LOOKS.items() if tier in look.tiers and n != avoid]

    def cost(name: str) -> tuple[float, int]:
        repeat = 2.0 * used.count(name) + (3.0 if name in used[:2] else 0.0)
        clash = 0.0 if LOOKS[name].light in ("any", light) else 1.5
        # The lead id breaks ties, so the first picks also differ.
        return repeat + clash, (list(LOOKS).index(name) * 5 + lead_id) % len(LOOKS)

    return min(names, key=cost)


def describe(name: str, room: str, art_wall: str | None) -> dict[str, Any]:
    """Return the prompt parts for one look in one room."""
    look = LOOKS[name]
    return {
        "pieces": look.rooms.get(room, look.rooms["living"]),
        "rug": look.rug, "wood": look.wood,
        # Most lost windows came from art hung over them, so art needs a confirmed bare wall.
        "art": f"Hang {look.art} only here: {art_wall}." if art_wall else
               "Hang nothing on the walls: no art, mirrors, shelves or curtains.",
    }
