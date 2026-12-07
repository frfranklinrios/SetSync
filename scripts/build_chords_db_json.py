#!/usr/bin/env python3
"""Extrai CD.CHORDS_DB_SHAPES de chords-db-shapes.js para JSON (uso no servidor)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chord_diagram.chords_db import _load_bank_from_js  # noqa: E402

JS = ROOT / "static/js/chord-diagram/chords-db-shapes.js"
OUT = ROOT / "chord_diagram/data/chords_db_shapes.json"


def main() -> int:
    if not JS.is_file():
        print(f"Arquivo não encontrado: {JS}", file=sys.stderr)
        return 1
    bank = _load_bank_from_js(JS)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(bank, ensure_ascii=False, indent=2), encoding="utf-8")
    total = sum(len(v) for i in bank.values() for v in i.values())
    print(f"Gerado {OUT} — {total} posições em {len(bank)} instrumentos")
    return 0


if __name__ == "__main__":
    sys.exit(main())
