"""Insert the six Fayetteville pilot listings used to bootstrap the pipeline.

  python seed.py

Rows are INSERT OR IGNORE on url, status='new', source='seed'. They have no
photos_json; run harvest.py before vision so those fields are filled.
"""

from __future__ import annotations

import db

SEED_ROWS: tuple[tuple[str, str, int, int, str, str, str], ...] = (
    (
        "https://www.redfin.com/AR/Fayetteville/489-S-Calico-Ave-72704/home/205247455",
        "489 S Calico Ave",
        412670,
        102,
        "Shawn Giddens",
        "Schuber Mitchell Realty",
        "417-815-4637",
    ),
    (
        "https://www.redfin.com/AR/Fayetteville/4265-W-Barhem-Dr-72704/home/206620843",
        "4265 W Barhem Dr",
        368950,
        68,
        "Riverwood Homes Team",
        "Riverwood Home Real Estate",
        "479-879-2991",
    ),
    (
        "https://www.redfin.com/AR/Fayetteville/2807-N-Gulley-Rd-Unknown/home/204660090",
        "2807 N Gulley Rd",
        875000,
        66,
        "Bleaux Barnes",
        "Mathias Real Estate",
        "479-251-9400",
    ),
    (
        "https://www.redfin.com/AR/Fayetteville/1429-W-Deane-St-72703/unit-3/home/207084488",
        "1429 W Deane St #3",
        550000,
        37,
        "Blake Smith",
        "JB Realty",
        "479-233-8740",
    ),
    (
        "https://www.redfin.com/AR/Fayetteville/1011-S-Washington-Ave-72701/home/126767861",
        "1011 S Washington Ave",
        209900,
        23,
        "Mekenna Taylor",
        "Coldwell Banker Harris McHaney & Faucette",
        "479-696-0600",
    ),
    (
        "https://www.redfin.com/AR/Fayetteville/2986-N-Old-Wire-Rd-72703/home/197766937",
        "2986 N Old Wire Rd",
        514900,
        24,
        "Milton Lamar",
        "Brittenum Residential Realty",
        "479-251-9400",
    ),
)


def seed() -> int:
    """Insert the seed rows and return how many were newly added."""
    conn = db.conn()
    inserted = 0
    try:
        for url, address, price, dom, agent, broker, phone in SEED_ROWS:
            cursor = conn.execute(
                """INSERT OR IGNORE INTO targets
                   (url, address, price, dom, agent, broker, phone, source, status, contact_source)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (url, address, price, dom, agent, broker, phone, "seed", "new", "seed"),
            )
            inserted += cursor.rowcount
        conn.commit()
    finally:
        conn.close()
    return inserted


def main() -> None:
    """Insert seed rows and print how many were added."""
    inserted = seed()
    print(f"{inserted} seed rows inserted")


if __name__ == "__main__":
    main()
