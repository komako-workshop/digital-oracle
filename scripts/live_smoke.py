#!/usr/bin/env python3
"""Live smoke test: call every provider method against the real upstream.

    python3 scripts/live_smoke.py                 # run everything
    python3 scripts/live_smoke.py --only kalshi   # one provider (repeatable)
    python3 scripts/live_smoke.py --list          # provider names
    python3 scripts/live_smoke.py --json          # machine-readable
    python3 scripts/live_smoke.py --strict        # exit 1 on any non-PASS

Statuses: PASS / STALE / SCHEMA-DRIFT / RATE-LIMITED / GEO-BLOCKED / FAIL /
SKIPPED. The checks themselves live in ``digital_oracle/smoke.py`` so that an
installed package can run them too (``digital-oracle smoke``); this file only
makes them runnable from a checkout without installing anything.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from digital_oracle.smoke import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
