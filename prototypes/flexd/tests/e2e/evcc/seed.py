"""Give evcc's database a flat synthetic home profile: 400 W over three past days.

evcc refuses to call the optimizer until every quarter hour of the day has a reading,
which takes a day on a fresh install. Usage: python seed.py /root/.evcc/evcc.db
"""

import sqlite3
import sys
import time

SLOT = 900
now = int(time.time()) // SLOT * SLOT
with sqlite3.connect(sys.argv[1]) as db:
    (home,) = db.execute(
        "SELECT id FROM entities WHERE \"group\" = 'home' AND name = 'home'"
    ).fetchone()
    db.executemany(
        "INSERT OR REPLACE INTO meters (meter, ts, energy, return_energy, recovered) "
        "VALUES (?, ?, 0.1, 0, 0)",
        [(home, now - i * SLOT) for i in range(1, 3 * 96 + 1)],
    )
print("seeded home profile")
