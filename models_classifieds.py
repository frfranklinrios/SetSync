"""Classificados de GIGs — músicos e bandas se encontrando."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from config import app_now_str, app_today_str
from db import get_db

EXPIRA_DIAS = 60


def _expiry_date() -> str:
    return (date.fromisoformat(app_today_str()) + timedelta(days=EXPIRA_DIAS)).isoformat()


_NOT_EXPIRED = " AND (g.expires_at IS NULL OR g.expires_at >= ?)"

# Anúncios-modelo aparecem só enquanto houver poucos anúncios reais.
EXEMPLOS_ATE_N_REAIS = 6

TIPO_BANDA_PROCURA = "banda_procura_musico"
TIPO_MUSICO_PROCURA = "musico_procura_banda"
TIPO_GIG_FREELA = "gig_freela"
TIPO_MUSICO_FREELA = "musico_freela"

TIPOS = {
    TIPO_BANDA_PROCURA: {
        "label": "Banda procura músico",
        "short": "Procura músico",
        "icon": "fa-users",
        "color": "#2ab5a0",
    },
    TIPO_MUSICO_PROCURA: {
        "label": "Músico procura banda",
        "short": "Procura banda",
        "icon": "fa-guitar",
        "color": "#7c5cff",
    },
    TIPO_GIG_FREELA: {
        "label": "GIG / substituição (freela)",
        "short": "GIG freela",
        "icon": "fa-bolt",
        "color": "#ff8a3d",
    },
    TIPO_MUSICO_FREELA: {
        "label": "Músico disponível para freela",
        "short": "Disponível",
        "icon": "fa-hand-paper",
        "color": "#e0457b",
    },
}

INSTRUMENTOS_SUGERIDOS = [
    "Vocal", "Backing vocal", "Guitarra", "Violão", "Baixo", "Bateria",
    "Teclado", "Piano", "Percussão", "Sax", "Trompete", "Trombone",
    "Violino", "Cavaquinho", "Sanfona", "Ukulele", "DJ", "Técnico de som",
]

UFS = [
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS",
    "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC",
    "SP", "SE", "TO",
]

EDITABLE_FIELDS = (
    "tipo", "titulo", "descricao", "instrumentos", "estilos", "cidade", "uf",
    "data_gig", "cache", "contato_whatsapp", "contato_email", "band_id",
)


def _rows(rows) -> list[dict]:
    return [dict(r) for r in rows]


def split_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [t.strip() for t in raw.split(",") if t.strip()]


def normalize_tags(raw: str | None) -> str:
    seen: list[str] = []
    for t in split_tags(raw):
        if t.lower() not in [s.lower() for s in seen]:
            seen.append(t[:40])
    return ", ".join(seen[:12])


def _enrich(row: dict) -> dict:
    row["tipo_info"] = TIPOS.get(row.get("tipo"), TIPOS[TIPO_BANDA_PROCURA])
    row["instrumentos_list"] = split_tags(row.get("instrumentos"))
    row["estilos_list"] = split_tags(row.get("estilos"))
    exp = row.get("expires_at")
    row["expirado"] = bool(exp and exp < app_today_str())
    row["visivel"] = bool(row.get("ativo")) and not row["expirado"]
    return row


def create_classified(user_id: str, data: dict) -> str:
    cid = str(uuid.uuid4())
    now = app_now_str()
    values = {f: data.get(f) for f in EDITABLE_FIELDS}
    db = get_db()
    c = db.cursor()
    cols = ", ".join(EDITABLE_FIELDS)
    marks = ", ".join("?" for _ in EDITABLE_FIELDS)
    c.execute(
        f"""INSERT INTO gig_classifieds (id, user_id, {cols}, ativo, views, created_at, updated_at, expires_at)
            VALUES (?, ?, {marks}, 1, 0, ?, ?, ?)""",
        (cid, user_id, *values.values(), now, now, _expiry_date()),
    )
    db.commit()
    db.close()
    return cid


def update_classified(cid: str, data: dict) -> None:
    sets = ", ".join(f"{f} = ?" for f in EDITABLE_FIELDS)
    db = get_db()
    c = db.cursor()
    c.execute(
        f"UPDATE gig_classifieds SET {sets}, updated_at = ? WHERE id = ?",
        (*[data.get(f) for f in EDITABLE_FIELDS], app_now_str(), cid),
    )
    db.commit()
    db.close()


def set_classified_active(cid: str, ativo: bool) -> None:
    db = get_db()
    c = db.cursor()
    if ativo:  # reabrir também renova o prazo
        c.execute(
            "UPDATE gig_classifieds SET ativo = 1, expires_at = ?, updated_at = ? WHERE id = ?",
            (_expiry_date(), app_now_str(), cid),
        )
    else:
        c.execute(
            "UPDATE gig_classifieds SET ativo = 0, updated_at = ? WHERE id = ?",
            (app_now_str(), cid),
        )
    db.commit()
    db.close()


def renew_classified(cid: str) -> None:
    set_classified_active(cid, True)


def list_public_for_sitemap(limit: int = 500) -> list[dict]:
    db = get_db()
    c = db.cursor()
    c.execute(
        "SELECT g.id, g.updated_at FROM gig_classifieds g WHERE g.ativo = 1 AND COALESCE(g.exemplo, 0) = 0"
        + _NOT_EXPIRED + " ORDER BY g.created_at DESC LIMIT ?",
        (app_today_str(), int(limit)),
    )
    rows = _rows(c.fetchall())
    db.close()
    return rows


def delete_classified(cid: str) -> None:
    db = get_db()
    c = db.cursor()
    c.execute("DELETE FROM gig_classified_replies WHERE classified_id = ?", (cid,))
    c.execute("DELETE FROM gig_classifieds WHERE id = ?", (cid,))
    db.commit()
    db.close()


def increment_views(cid: str) -> None:
    db = get_db()
    c = db.cursor()
    c.execute("UPDATE gig_classifieds SET views = views + 1 WHERE id = ?", (cid,))
    db.commit()
    db.close()


_SELECT = """
    SELECT g.*,
           COALESCE(NULLIF(u.display_name, ''), u.username) AS autor_nome,
           b.name AS band_name,
           (SELECT COUNT(*) FROM gig_classified_replies r WHERE r.classified_id = g.id) AS replies_count
      FROM gig_classifieds g
      LEFT JOIN users u ON u.id = g.user_id
      LEFT JOIN bands b ON b.id = g.band_id
"""


def get_classified(cid: str) -> dict | None:
    db = get_db()
    c = db.cursor()
    c.execute(_SELECT + " WHERE g.id = ?", (cid,))
    row = c.fetchone()
    db.close()
    return _enrich(dict(row)) if row else None


def search_classifieds(
    *,
    q: str | None = None,
    tipo: str | None = None,
    instrumento: str | None = None,
    cidade: str | None = None,
    uf: str | None = None,
    limit: int = 120,
) -> list[dict]:
    sql = _SELECT + " WHERE g.ativo = 1" + _NOT_EXPIRED
    params: list = [app_today_str()]
    if count_real_active() >= EXEMPLOS_ATE_N_REAIS:
        sql += " AND COALESCE(g.exemplo, 0) = 0"
    if tipo and tipo in TIPOS:
        sql += " AND g.tipo = ?"
        params.append(tipo)
    if instrumento:
        sql += " AND LOWER(COALESCE(g.instrumentos, '')) LIKE ?"
        params.append(f"%{instrumento.strip().lower()}%")
    if cidade:
        sql += " AND LOWER(COALESCE(g.cidade, '')) LIKE ?"
        params.append(f"%{cidade.strip().lower()}%")
    if uf:
        sql += " AND UPPER(COALESCE(g.uf, '')) = ?"
        params.append(uf.strip().upper())
    if q:
        like = f"%{q.strip().lower()}%"
        sql += """ AND (LOWER(g.titulo) LIKE ? OR LOWER(COALESCE(g.descricao, '')) LIKE ?
                   OR LOWER(COALESCE(g.estilos, '')) LIKE ? OR LOWER(COALESCE(g.instrumentos, '')) LIKE ?)"""
        params.extend([like, like, like, like])
    sql += " ORDER BY COALESCE(g.exemplo, 0) ASC, g.created_at DESC LIMIT ?"
    params.append(int(limit))
    db = get_db()
    c = db.cursor()
    c.execute(sql, params)
    rows = [_enrich(r) for r in _rows(c.fetchall())]
    db.close()
    return rows


def list_classifieds_by_user(user_id: str) -> list[dict]:
    db = get_db()
    c = db.cursor()
    c.execute(_SELECT + " WHERE g.user_id = ? ORDER BY g.ativo DESC, g.created_at DESC", (user_id,))
    rows = [_enrich(r) for r in _rows(c.fetchall())]
    db.close()
    return rows


def count_real_active() -> int:
    db = get_db()
    c = db.cursor()
    c.execute(
        "SELECT COUNT(*) AS n FROM gig_classifieds g WHERE ativo = 1 AND COALESCE(exemplo, 0) = 0"
        + _NOT_EXPIRED,
        (app_today_str(),),
    )
    row = c.fetchone()
    db.close()
    return int(dict(row)["n"]) if row else 0


def count_by_tipo() -> dict[str, int]:
    excl = " AND COALESCE(exemplo, 0) = 0" if count_real_active() >= EXEMPLOS_ATE_N_REAIS else ""
    db = get_db()
    c = db.cursor()
    c.execute(
        "SELECT tipo, COUNT(*) AS n FROM gig_classifieds g WHERE ativo = 1" + excl + _NOT_EXPIRED + " GROUP BY tipo",
        (app_today_str(),),
    )
    out = {r["tipo"]: r["n"] for r in _rows(c.fetchall())}
    db.close()
    return out


# ── Respostas / interesse ─────────────────────────────────────────────────


def add_reply(classified_id: str, user_id: str, mensagem: str) -> str:
    rid = str(uuid.uuid4())
    db = get_db()
    c = db.cursor()
    c.execute(
        """INSERT INTO gig_classified_replies (id, classified_id, user_id, mensagem, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (rid, classified_id, user_id, mensagem, app_now_str()),
    )
    db.commit()
    db.close()
    return rid


def user_has_replied(classified_id: str, user_id: str) -> bool:
    db = get_db()
    c = db.cursor()
    c.execute(
        "SELECT 1 FROM gig_classified_replies WHERE classified_id = ? AND user_id = ? LIMIT 1",
        (classified_id, user_id),
    )
    row = c.fetchone()
    db.close()
    return bool(row)


def list_replies(classified_id: str) -> list[dict]:
    db = get_db()
    c = db.cursor()
    c.execute(
        """SELECT r.*, COALESCE(NULLIF(u.display_name, ''), u.username) AS autor_nome,
                  u.email AS autor_email, u.phone AS autor_phone
             FROM gig_classified_replies r
             LEFT JOIN users u ON u.id = r.user_id
            WHERE r.classified_id = ?
            ORDER BY r.created_at DESC""",
        (classified_id,),
    )
    rows = _rows(c.fetchall())
    db.close()
    return rows
