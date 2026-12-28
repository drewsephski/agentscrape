"""Compare image models on rooms we already have, without touching any lead.

  python bakeoff.py --ids 3,37 --models black-forest-labs/flux-3-1-image,meta/muse-image-2
  python bakeoff.py --verdict 3:meta/muse-image-2=fail:"window covered by art"
  python bakeoff.py --report

Renders and scores go to OUT/bakeoff. Each model sees the same source photo and
the same prompt. A person's verdict decides; the automatic check is only shown
next to it. Spending goes through the normal run budget and 24-hour cap.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import check
import config
import db
import looks
import orclient
import stage

FOLDER = pathlib.Path(config.OUT) / "bakeoff"
RESULTS = FOLDER / "results.json"


def load() -> dict[str, dict[str, Any]]:
    return json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}


def save(results: dict[str, dict[str, Any]]) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(json.dumps(results, indent=2, sort_keys=True), encoding="utf-8")


def render(row: Any, model: str) -> dict[str, Any]:
    """Stage one lead's photo with one model and return what happened."""
    began = time.time()
    out: dict[str, Any] = {"lead": row["id"], "model": model, "cost": 0.0}
    try:
        source = stage.fetch_source(row["stage_photo"])
        structure = check.inventory(source)
        look = row["look"] or looks.choose(row["tier"], looks.BRIGHT, [], row["id"])
        data = stage.generate_staged(
            stage.prompt(stage.load_vision(row), row["tier"], look, structure), row["stage_photo"], source, model, 7)
        out["cost"] = orclient.last_cost()
        image = stage.decode_image(data)
        path = FOLDER / f"{row['id']}_{model.split('/')[-1]}.jpg"
        image.save(path, quality=95)
        out.update(path=str(path), size=list(image.size))
    except Exception as exc:  # One model failing must not hide the others.
        out.update(cost=orclient.last_cost(), error=str(exc)[:300])
    out["seconds"] = round(time.time() - began)
    return out


def report(results: dict[str, dict[str, Any]]) -> None:
    models: dict[str, list[dict[str, Any]]] = {}
    for item in results.values():
        models.setdefault(item["model"], []).append(item)
    print(f"{'model':38}{'renders':>8}{'accepted':>9}{'avg cost':>10}{'per accepted':>14}{'seconds':>9}")
    for model, items in sorted(models.items()):
        good = sum(i.get("verdict") == "pass" for i in items)
        spent = sum(i["cost"] for i in items)
        each = f"${spent / good:.3f}" if good else "none"
        print(f"{model:38}{len(items):>8}{good:>9}{spent / len(items):>10.4f}{each:>14}"
              f"{sum(i['seconds'] for i in items) / len(items):>9.0f}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare image models on existing rooms.")
    parser.add_argument("--ids", default="")
    parser.add_argument("--models", default=config.STAGE_MODEL)
    parser.add_argument("--verdict", action="append", default=[], metavar="ID:MODEL=pass|fail:why")
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args()
    results = load()
    for item in args.verdict:
        key, _, value = item.partition("=")
        verdict, _, why = value.partition(":")
        if key not in results or verdict not in ("pass", "fail"):
            raise SystemExit(f"cannot record {item!r}")
        results[key].update(verdict=verdict, why=why)
    ids = stage.parse_ids(args.ids) or []
    if ids:
        config.verify_startup()
        FOLDER.mkdir(parents=True, exist_ok=True)
        conn = db.conn()
        rows = conn.execute(f"SELECT * FROM targets WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
        conn.close()
        todo = [(row, model) for model in args.models.split(",") for row in rows]
        with ThreadPoolExecutor(max_workers=config.CONCURRENCY) as pool:
            for item in pool.map(lambda pair: render(*pair), todo):
                results[f"{item['lead']}:{item['model']}"] = item
                save(results)
                print(item["lead"], item["model"], item.get("size"), f"${item['cost']:.4f}", item.get("error", ""))
    save(results)
    report(results)


if __name__ == "__main__":
    main()
