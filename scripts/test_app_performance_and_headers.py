#!/usr/bin/env python3
"""Testes de performance, cache, compressão Gzip, headers e observabilidade do app."""

from __future__ import annotations

import gzip
import os
import sys
import tempfile
from unittest.mock import patch

# Isola banco em tempdir antes de importar app/database
_tmp = tempfile.mkdtemp(prefix="setsync_perf_test_")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_tmp, 'test.db')}"
os.environ.setdefault("FLASK_ENV", "development")
os.environ.setdefault("SECRET_KEY", "test-secret-key-perf")
os.environ.setdefault("SETSYNC_CANONICAL_URL", "http://localhost")
os.environ.setdefault("SETSYNC_ALLOWED_HOSTS", "localhost")
os.environ.setdefault("WTF_CSRF_ENABLED", "false")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import app as app_module  # noqa: E402
from database import get_db  # noqa: E402


def test_health_endpoints():
    client = app_module.app.test_client()

    r = client.get("/health")
    assert r.status_code == 200
    assert r.get_data(as_text=True) == "ok"
    assert "X-Response-Time" in r.headers
    assert r.headers.get("X-Permitted-Cross-Domain-Policies") == "none"

    r_detail = client.get("/health?detail=1")
    assert r_detail.status_code == 200
    data = r_detail.get_json()
    assert data == {"ok": True, "db": "ok"}

    with (
        patch("database.get_db", side_effect=RuntimeError("db down")),
        patch.object(app_module.app.logger, "exception"),
    ):
        r_fail = client.get("/health?detail=1")
        assert r_fail.status_code == 503
        assert r_fail.get_json() == {"ok": False, "db": "error"}


def test_gzip_compression():
    client = app_module.app.test_client()

    # Resposta grande (>=512 bytes) com Accept-Encoding: gzip deve ser comprimida
    r_gz = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert r_gz.status_code == 200
    assert r_gz.headers.get("Content-Encoding") == "gzip"
    assert "Accept-Encoding" in (r_gz.headers.get("Vary") or "")
    decompressed = gzip.decompress(r_gz.get_data()).decode("utf-8")
    assert "<html" in decompressed.lower()

    # Sem Accept-Encoding: gzip não deve comprimir
    r_plain = client.get("/", headers={"Accept-Encoding": "identity"})
    assert r_plain.status_code == 200
    assert "Content-Encoding" not in r_plain.headers

    # Resposta pequena (<512 bytes) não deve ser comprimida
    r_small = client.get("/health", headers={"Accept-Encoding": "gzip"})
    assert r_small.status_code == 200
    assert "Content-Encoding" not in r_small.headers

    # Accept-Encoding: gzip;q=0 não deve comprimir (RFC 9110)
    r_q0 = client.get("/", headers={"Accept-Encoding": "gzip;q=0, identity"})
    assert r_q0.status_code == 200
    assert "Content-Encoding" not in r_q0.headers

    # Resposta streamed não deve ser comprimida pelo after_request
    from flask import Response

    with app_module.app.test_request_context("/", headers={"Accept-Encoding": "gzip"}):
        streamed = Response((b"x" * 1024 for _ in range(2)), mimetype="text/plain")
        assert streamed.is_streamed
        out = app_module.security_headers(streamed)
        assert "Content-Encoding" not in out.headers
        assert out.is_streamed


def test_static_cache_for_authenticated_user():
    client = app_module.app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = "user-test-123"
        sess["username"] = "tester"

    r_static = client.get("/static/css/design-tokens.css")
    assert r_static.status_code == 200
    cc = r_static.headers.get("Cache-Control", "")
    assert "no-store" not in cc, f"Static asset não deveria ter no-store: {cc}"
    assert "must-revalidate" in cc, f"Static sem ?v= deveria ter must-revalidate: {cc}"

    r_versioned = client.get("/static/css/design-tokens.css?v=1")
    assert r_versioned.status_code == 200
    cc_v = r_versioned.headers.get("Cache-Control", "")
    assert "max-age=86400" in cc_v, f"Static com ?v= deveria ter max-age=86400: {cc_v}"


def test_per_request_superadmin_cache():
    with app_module.app.test_request_context("/"):
        assert app_module._get_request_is_superadmin(None) is False
        assert app_module._get_request_is_superadmin("") is False

        with patch("db.is_superadmin", return_value=True) as mock_sa:
            assert app_module._get_request_is_superadmin("u-1") is True
            assert app_module._get_request_is_superadmin("u-1") is True
            assert app_module._get_request_is_superadmin("u-1") is True
            assert mock_sa.call_count == 1, f"Esperado 1 call, obtido {mock_sa.call_count}"


def test_home_stats_ttl_cache():
    app_module._home_stats_cache["ts"] = 0.0
    app_module._home_stats_cache["data"] = None

    with (
        patch("db.count_bands", return_value=10) as m_bands,
        patch("db.count_cifras", return_value=50) as m_cifras,
        patch("db.count_setlists", return_value=5) as m_setlists,
        patch(
            "cifras_tool.api_cifras_client.get_api_cifras_public_stats",
            return_value={"available": False},
        ),
    ):
        s1 = app_module._get_cached_home_stats()
        s2 = app_module._get_cached_home_stats()
        assert s1 == {"bandas": 10, "musicas": 50, "setlists": 5}
        assert s2 == s1
        assert m_bands.call_count == 1
        assert m_cifras.call_count == 1
        assert m_setlists.call_count == 1


def test_sqlite_pragmas():
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode")
        jm = list(cur.fetchone().values())[0]
        assert str(jm).lower() == "wal", f"Esperado WAL, obtido {jm}"

        cur.execute("PRAGMA temp_store")
        ts = list(cur.fetchone().values())[0]
        assert int(ts) == 2, f"Esperado temp_store=2 (MEMORY), obtido {ts}"


def test_request_id_header():
    client = app_module.app.test_client()

    r = client.get("/health")
    rid = r.headers.get("X-Request-Id")
    assert rid and len(rid) == 12, f"X-Request-Id inválido: {rid}"

    r_prop = client.get("/health", headers={"X-Request-Id": "req-abc-1234"})
    assert r_prop.headers.get("X-Request-Id") == "req-abc-1234"

    # Header inválido deve ser ignorado e substituído por novo ID
    r_bad = client.get("/health", headers={"X-Request-Id": "bad id with spaces!"})
    bad_rid = r_bad.headers.get("X-Request-Id")
    assert bad_rid and bad_rid != "bad id with spaces!" and len(bad_rid) == 12


def test_automatic_static_cache_busting():
    from flask import url_for

    with app_module.app.test_request_context("/"):
        u = url_for("static", filename="css/design-tokens.css")
        assert "?v=" in u, f"Esperado ?v= automático em static URL: {u}"

        u_explicit = url_for("static", filename="css/design-tokens.css", v="custom99")
        assert "v=custom99" in u_explicit

    # Exercita branch de cache em memória em produção (env != "development")
    with app_module._static_ver_lock:
        app_module._static_ver_cache.clear()
    with patch.object(app_module, "env", "production"):
        with patch("os.path.getmtime", return_value=1700000000.0) as mock_mtime:
            v1 = app_module._get_static_file_version("css/design-tokens.css")
            v2 = app_module._get_static_file_version("css/design-tokens.css")
            assert v1 == "1700000000" and v2 == "1700000000"
            assert mock_mtime.call_count == 1, f"Esperado 1 stat em produção, obteve {mock_mtime.call_count}"
    with app_module._static_ver_lock:
        app_module._static_ver_cache.clear()


def test_chord_parser_case_sensitivity_and_js_fallback():
    from pathlib import Path

    from chord_diagram.chords_db import _load_bank_from_js
    from chord_diagram.theory.chord_parser import parse_chord_symbol

    p_am = parse_chord_symbol("Am")
    assert p_am and p_am.quality == "min", f"Am deveria ser min, obtido {p_am}"

    p_amaj = parse_chord_symbol("AM")
    assert p_amaj and p_amaj.quality == "maj", f"AM deveria ser maj, obtido {p_amaj}"

    p_am7 = parse_chord_symbol("Am7")
    assert p_am7 and p_am7.quality == "m7", f"Am7 deveria ser m7, obtido {p_am7}"

    p_amaj7 = parse_chord_symbol("AM7")
    assert p_amaj7 and p_amaj7.quality == "maj7", f"AM7 deveria ser maj7, obtido {p_amaj7}"

    js_path = Path(app_module.app.root_path) / "static/js/chord-diagram/chords-db-shapes.js"
    bank = _load_bank_from_js(js_path)
    assert "violao" in bank and "Am" in bank["violao"] and len(bank["violao"]["Am"]) > 0


def test_security_hardening():
    import security

    assert security.safe_redirect_path("/dashboard") == "/dashboard"
    assert security.safe_redirect_path("//evil.com") is None
    assert security.safe_redirect_path("/\\evil.com") is None
    assert security.safe_redirect_path("/ok\r\nInjected: 1") is None

    # Rate limit pruning quando excede _RATE_BUCKET_MAX_KEYS (chaves expiradas)
    with security._rate_lock:
        security._rate_buckets.clear()
        security._rate_buckets["stale-key"] = [0.0]
    with patch.object(security, "_RATE_BUCKET_MAX_KEYS", 1):
        assert security.check_rate_limit("fresh-key", max_attempts=2, window_sec=60) is True
        with security._rate_lock:
            assert "stale-key" not in security._rate_buckets
            assert "fresh-key" in security._rate_buckets
            security._rate_buckets.clear()

    # Evicção FIFO sob flood ativo (todas as chaves recentes, nenhuma expirada)
    with security._rate_lock:
        security._rate_buckets.clear()
    with patch.object(security, "_RATE_BUCKET_MAX_KEYS", 5):
        for i in range(12):
            security.check_rate_limit(f"flood-{i}", max_attempts=2, window_sec=300)
        with security._rate_lock:
            assert len(security._rate_buckets) <= 5, (
                f"Esperado <= 5 chaves sob flood, obtido {len(security._rate_buckets)}"
            )
            security._rate_buckets.clear()


def test_hot_path_db_indexes():
    """Garante existência dos índices de hot-path não-redundantes no SQLite."""
    expected = {
        "idx_notifications_user_unread",
        "idx_setlist_cifras_cifra",
        "idx_bands_owner",
    }
    # Índices já cobertos por PRIMARY KEY / UNIQUE nas tabelas não devem ser duplicados.
    redundant = {
        "idx_band_members_band_user",
        "idx_cifra_user_drafts_cifra_user",
        "idx_cifra_play_drawings_cifra_user",
    }
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='index'")
        present = {list(row.values())[0] for row in cur.fetchall()}
    missing = expected - present
    assert not missing, f"Índices de hot-path ausentes: {missing}"
    duplicated = redundant & present
    assert not duplicated, f"Índices redundantes com PK/UNIQUE detectados: {duplicated}"


def test_html_head_hygiene_and_preconnect():
    """Verifica charset, ausência de meta csrf-token duplicado e preconnects CDN."""
    client = app_module.app.test_client()
    r = client.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert '<meta charset="utf-8">' in html.lower()
    assert html.count('name="csrf-token"') == 1, (
        f"Esperado exatamente 1 meta csrf-token, encontrado {html.count('name=\"csrf-token\"')}"
    )
    assert 'rel="preconnect" href="https://cdn.jsdelivr.net"' in html
    assert 'rel="preconnect" href="https://cdnjs.cloudflare.com"' in html


if __name__ == "__main__":
    test_health_endpoints()
    test_gzip_compression()
    test_static_cache_for_authenticated_user()
    test_per_request_superadmin_cache()
    test_home_stats_ttl_cache()
    test_sqlite_pragmas()
    test_request_id_header()
    test_automatic_static_cache_busting()
    test_chord_parser_case_sensitivity_and_js_fallback()
    test_security_hardening()
    test_hot_path_db_indexes()
    test_html_head_hygiene_and_preconnect()
    print("OK: todos os testes de performance, cache, segurança e headers passaram.")
