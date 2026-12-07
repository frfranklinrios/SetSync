"""Posições do banco tombatossals/chords-db (chords_db_shapes.json)."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

_DATA = Path(__file__).resolve().parent / "data" / "chords_db_shapes.json"
_JS_FALLBACK = (
    Path(__file__).resolve().parents[1]
    / "static"
    / "js"
    / "chord-diagram"
    / "chords-db-shapes.js"
)

_INSTRUMENT_ALIAS = {
    "guitarra": "violao",
    "guitar": "violao",
    "viola": "violao",
}


def _load_bank_from_js(js_path: Path) -> dict:
    """Fallback: extrai posições de chords-db-shapes.js quando o JSON não foi gerado."""
    p_call = re.compile(
        r"P\(\s*'([^']*)'\s*,\s*\[([^\]]+)\]\s*(?:,\s*\[([^\]]+)\])?(?:,\s*'([^']*)')?(?:,\s*(\[[^\]]*\]))?\s*\)",
    )

    def _extract_positions(chunk: str) -> list[dict]:
        out = []
        for m in p_call.finditer(chunk):
            frets = []
            for p in m.group(2).split(","):
                p = p.strip().strip("'\"")
                frets.append("x" if p.lower() == "x" else int(p))
            fingers = None
            if m.group(3):
                vals = [
                    int(x.strip())
                    for x in m.group(3).split(",")
                    if x.strip().lstrip("-").isdigit()
                ]
                fingers = vals or None
            barres = []
            if m.group(5):
                try:
                    raw = json.loads(m.group(5))
                    barres = [
                        {"fret": b.get("fret"), "from": b.get("from"), "to": b.get("to")}
                        for b in raw
                        if isinstance(b, dict)
                    ]
                except json.JSONDecodeError:
                    barres = []
            out.append(
                {
                    "label": m.group(1),
                    "frets": frets,
                    "fingers": fingers,
                    "source": m.group(4) or "chords-db",
                    "barres": barres,
                }
            )
        return out

    bank: dict = {}
    inst = None
    pending_chord = None
    pending_chunk: list[str] = []

    def flush_chord():
        nonlocal pending_chord, pending_chunk
        if inst and pending_chord is not None:
            positions = _extract_positions("\n".join(pending_chunk))
            if positions:
                bank.setdefault(inst, {})[pending_chord] = positions
        pending_chord = None
        pending_chunk = []

    for raw in js_path.read_text(encoding="utf-8").splitlines():
        line = raw.rstrip()
        m_inst = re.match(r"\s+(violao|ukulele):\s*\{", line)
        if m_inst:
            flush_chord()
            inst = m_inst.group(1)
            bank.setdefault(inst, {})
            continue
        if re.match(r"\s+\},?\s*$", line) and pending_chord is None:
            if line.strip().startswith("}"):
                flush_chord()
                inst = None
            continue
        m_inline = re.match(r"\s+('?[#\w/]+'?):\s*\[(.*)\],?\s*$", line)
        if m_inline and inst and "P(" in line:
            flush_chord()
            chord = m_inline.group(1).strip("'")
            positions = _extract_positions(m_inline.group(2))
            if positions:
                bank[inst][chord] = positions
            continue
        m_open = re.match(r"\s+('?[#\w/]+'?):\s*\[", line)
        if m_open and inst:
            flush_chord()
            pending_chord = m_open.group(1).strip("'")
            pending_chunk = [line[m_open.end() :]]
            if re.match(r"\s*\],?\s*$", line):
                flush_chord()
            continue
        if pending_chord is not None:
            pending_chunk.append(line)
            if re.match(r"\s*\],?\s*$", line):
                flush_chord()

    flush_chord()
    return bank


@lru_cache(maxsize=1)
def _load_bank() -> dict:
    if _DATA.is_file():
        return json.loads(_DATA.read_text(encoding="utf-8"))
    if _JS_FALLBACK.is_file():
        return _load_bank_from_js(_JS_FALLBACK)
    return {}


def _chord_keys(display: str) -> list[str]:
    text = re.sub(r"\s+", "", (display or ""))
    text = text.replace("(", "").replace(")", "")
    slash = text.split("/")[0]
    keys = [slash]
    m = re.match(r"^([A-G])([#b]?)(.*)$", slash)
    if not m:
        return keys
    letter, acc, rest = m.group(1), m.group(2), m.group(3)
    keys.append(letter + acc + rest)
    if acc == "b":
        sharp_map = {"Db": "C#", "Eb": "D#", "Gb": "F#", "Ab": "G#", "Bb": "A#"}
        alt = sharp_map.get(letter + acc)
        if alt:
            keys.append(alt + rest)
    return keys


def get_chords_db_positions(instrument_id: str, chord_display: str) -> list[dict]:
    inst = _INSTRUMENT_ALIAS.get(
        (instrument_id or "").lower(), (instrument_id or "").lower()
    )
    bank = _load_bank().get(inst) or {}
    for key in _chord_keys(chord_display):
        if key in bank:
            return [dict(p) for p in bank[key]]
    return []


def barre_span(frets: list, barre_fret: int) -> dict | None:
    """Uma pestana no traste indicado."""
    if not barre_fret:
        return None
    from_i: int | None = None
    to_i: int | None = None
    for i, f in enumerate(frets):
        if f in ("x", "X"):
            continue
        if isinstance(f, int) and f >= barre_fret:
            if from_i is None:
                from_i = i
            to_i = i
    if from_i is None or to_i is None or to_i <= from_i:
        return None
    return {"fret": barre_fret, "from": from_i, "to": to_i}


def barres_from_position(frets: list, barre) -> list[dict]:
    """Campo barres do chords-db: número ou lista de trastes."""
    if not barre:
        return []
    frets_list = list(frets)
    if isinstance(barre, list):
        out: list[dict] = []
        for bf in barre:
            span = barre_span(frets_list, int(bf))
            if span:
                out.append(span)
        return out
    span = barre_span(frets_list, int(barre))
    return [span] if span else []


def barres_to_api(barres: list[dict]) -> list[dict]:
    return [
        {
            "fret": b["fret"],
            "startString": b["from"] + 1,
            "endString": b["to"] + 1,
        }
        for b in barres
    ]


def chords_db_to_voicing(pos: dict) -> dict:
    frets = pos.get("frets") or []
    barres = pos.get("barres") or []
    return {
        "frets": list(frets),
        "fingers": pos.get("fingers"),
        "label": pos.get("label") or "Padrão",
        "source": pos.get("source") or "chords-db",
        "barres": list(barres),
        "fromChordsDb": True,
    }
