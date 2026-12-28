"""Pipeline configuration, loaded from the environment and a local ``.env``.

Importing this module never touches the network and never requires the API
key, so ``outreach.py`` and ``harvest.py`` work offline. The paid stages call
:func:`verify_startup` before they spend anything.
"""

from __future__ import annotations

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent


def _load_dotenv(path: pathlib.Path) -> None:
    """Load KEY=VALUE lines without overriding variables that are already set."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ").strip()
        os.environ.setdefault(key, value.strip().strip("'\""))


_load_dotenv(ROOT / ".env")

# --- key, spend, logging, workers ---------------------------------------------
OR_API_KEY: str = os.environ.get("OR_API_KEY", "").strip()

# Requests per second to OpenRouter.
OR_MAX_RPS: float = float(os.getenv("OR_MAX_RPS", "2"))

# Budget for one run. run.sh shares one OR_RUN_ID across vision and stage, so
# the two stages draw on the same budget. Must be positive.
OR_RUN_BUDGET: float = float(os.getenv("OR_RUN_BUDGET", "3"))

# Hard cap over any rolling 24 hours, across all runs. Must be positive.
OR_SPEND_CAP: float = float(os.getenv("OR_SPEND_CAP", "10"))

LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
CONCURRENCY: int = int(os.getenv("CONCURRENCY", "4"))

# --- models -------------------------------------------------------------------
VISION_MODEL: str = os.getenv("VISION_MODEL", "qwen/qwen3-vl-30b-a3b-instruct")
# Lists the fixed parts of a room and checks each render against the list (check.py).
# About 2 cents a render. Smaller models missed removed stairs and built-ins.
QC_MODEL: str = os.getenv("QC_MODEL", "anthropic/claude-sonnet-5.6")
# Chosen with bakeoff.py on 7 rooms (Dec 2026). Kept the house intact: Nano Banana 3 6/7,
# Muse 2 5/7, GPT Image 2.6 3/7, FLUX 3.1 1/7. Cost per accepted render: $0.08 against $0.32 for FLUX.
STAGE_MODEL: str = os.getenv("STAGE_MODEL", "google/gemini-nano-banana-3")
# Used only when STAGE_MODEL does not answer. Set it empty to turn the fallback off.
STAGE_FALLBACK: str = os.getenv("STAGE_FALLBACK", "black-forest-labs/flux-3-1-image")
STAGE_RESOLUTION: str = os.getenv("STAGE_RESOLUTION", "2K")

# --- targeting ----------------------------------------------------------------
MIN_PRICE: int = int(os.getenv("MIN_PRICE", "250000"))
MAX_PRICE: int = int(os.getenv("MAX_PRICE", "900000"))

# --- offer and sender, used in message drafts ---------------------------------
PRICE_IMAGE: int = int(os.getenv("PRICE_IMAGE", "25"))
PRICE_PACKAGE: int = int(os.getenv("PRICE_PACKAGE", "99"))
PACKAGE_IMAGES: int = int(os.getenv("PACKAGE_IMAGES", "5"))
SENDER_NAME: str = os.getenv("SENDER_NAME", "").strip()
# Commercial email in the US must carry a postal address.
SENDER_ADDRESS: str = os.getenv("SENDER_ADDRESS", "").strip()

# --- outbound email. Unset SMTP_HOST keeps the manual log-as-sent path. --------
SMTP_HOST: str = os.getenv("SMTP_HOST", "").strip()
SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER: str = os.getenv("SMTP_USER", "").strip()
SMTP_PASS: str = os.getenv("SMTP_PASS", "").strip()
SMTP_FROM: str = os.getenv("SMTP_FROM", "").strip()
SEND_MAX_PER_RUN: int = int(os.getenv("SEND_MAX_PER_RUN", "40"))
SEND_DELAY_S: float = float(os.getenv("SEND_DELAY_S", "20"))

# --- paths --------------------------------------------------------------------
DB: str = os.getenv("DB", "outreach.db")
OUT: str = os.getenv("OUT", "out")


def verify_startup(*, stage: bool = False) -> None:
    """Confirm the key and models are usable, or exit with a clear message."""
    import orclient

    if not OR_API_KEY:
        sys.exit("OR_API_KEY is required for vision and staging. Add it to .env.")
    if OR_RUN_BUDGET <= 0 or OR_SPEND_CAP <= 0:
        sys.exit("OR_RUN_BUDGET and OR_SPEND_CAP must both be greater than 0.")
    try:
        for model in {VISION_MODEL, QC_MODEL}:
            if not orclient.model_exists(model):
                sys.exit(f"STARTUP: model {model!r} is not in the OpenRouter catalog.")
        if stage and not orclient.supports_edit(STAGE_MODEL):
            sys.exit(f"STARTUP: STAGE_MODEL {STAGE_MODEL!r} cannot edit photos.")
    except orclient.OpenRouterError as exc:
        sys.exit(f"STARTUP: could not check OpenRouter models: {exc}")
