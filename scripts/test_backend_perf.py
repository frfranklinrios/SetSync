"""Testes de otimização de queries (batching / N+1) e robustez nos blueprints core."""

from __future__ import annotations

import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="setsync_backend_perf_")
os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(_TMP, 'test.db')}"
os.environ.setdefault("FLASK_ENV", "development")
os.environ["SECRET_KEY"] = "test-backend-perf-key"
os.environ["WTF_CSRF_ENABLED"] = "false"
os.environ["SETSYNC_CANONICAL_URL"] = "http://localhost"
os.environ["SETSYNC_ALLOWED_HOSTS"] = "localhost"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import app as app_mod  # noqa: E402
import db  # noqa: E402
import models_agenda  # noqa: E402
import models_band_team  # noqa: E402
from blueprints.cifras import _parse_extra_fields  # noqa: E402

app_mod.app.config["TESTING"] = True
app_mod.app.config["WTF_CSRF_ENABLED"] = False
app_mod.app.config["SESSION_COOKIE_SECURE"] = False


def _login(client, user_id: str) -> None:
    with client.session_transaction() as sess:
        sess["user_id"] = user_id


def test_parse_extra_fields_invalid_numbers():
    with app_mod.app.test_request_context("/"):
        cj, gj, bpm, dur = _parse_extra_fields(
            {"bpm": "not-a-number", "duracao_seg": "3:30"}
        )
        assert cj is None and gj is None
        assert bpm is None and dur is None


def test_cifras_batch_and_validation():
    user_id = db.create_user(
        "perf_owner", "perf_owner@example.com", "secret123", display_name="Perf Owner"
    )
    band_id = db.create_band("Banda Perf", "Teste", user_id)
    vid = db.add_band_vocalist(band_id, "Ana")

    cifra_ids = []
    for i in range(6):
        cid = db.create_cifra(
            f"Musica {i}",
            "Artista",
            "C",
            "[C]Verso [G]Refrao",
            band_id,
        )
        db.set_cifra_transpose_semitones(cid, 2, vocalist_id=vid)
        cifra_ids.append(cid)

    db.upsert_cifra_user_draft(
        cifra_ids[0],
        user_id,
        {
            "titulo": "Musica 0 Draft",
            "artista": "Artista",
            "tom_original": "D",
            "conteudo": "[D]Draft [A]Refrao",
        },
    )

    client = app_mod.app.test_client()
    _login(client, user_id)

    # 1. api_quick_nav returns transposed key D (C + 2 semitones) for all band cifras
    r_nav = client.get("/cifras/api/quick-nav")
    assert r_nav.status_code == 200, r_nav.data
    nav_data = r_nav.get_json()
    assert nav_data["ok"] is True
    assert len(nav_data["cifras"]) == 6
    assert all(c["tom"] == "D" for c in nav_data["cifras"]), nav_data["cifras"]

    # 2. tocar_band renders cleanly with batch-enriched cifras
    r_play = client.get(f"/cifras/band/{band_id}/tocar")
    assert r_play.status_code == 200

    # 3. save_transpose rejects invalid semitones with 400 instead of 500
    r_bad = client.post(
        f"/cifras/{cifra_ids[0]}/transpose",
        json={"semitones": "abc"},
    )
    assert r_bad.status_code == 400
    assert r_bad.get_json()["ok"] is False

    # 4. save_transpose accepts valid semitones
    r_ok = client.post(
        f"/cifras/{cifra_ids[0]}/transpose",
        json={"semitones": 4, "vocalist_id": vid},
    )
    assert r_ok.status_code == 200
    assert r_ok.get_json()["display_key"] == "E"


def test_agenda_minha_and_remove_guest_ownership():
    user_id = db.create_user(
        "agenda_owner",
        "agenda_owner@example.com",
        "secret123",
        display_name="Agenda Owner",
    )
    band_id = db.create_band("Banda Agenda", "Teste", user_id)

    ev1 = models_agenda.create_band_event(
        band_id,
        created_by=user_id,
        title="Show 1",
        event_type="show",
        starts_at="2027-05-01 20:00:00",
    )
    ev2 = models_agenda.create_band_event(
        band_id,
        created_by=user_id,
        title="Show 2",
        event_type="show",
        starts_at="2027-05-02 20:00:00",
    )
    guest_ev2 = models_band_team.add_event_guest(
        ev2, name="Freela Bateria", invited_by=user_id
    )

    client = app_mod.app.test_client()
    _login(client, user_id)

    # minha_agenda works with multiple events in same band
    r_minha = client.get("/agenda/minha")
    assert r_minha.status_code == 200
    assert b"Show 1" in r_minha.data and b"Show 2" in r_minha.data

    # Attempting to remove ev2's guest via ev1's URL must NOT delete guest_ev2
    r_cross = client.post(f"/agenda/{ev1}/convidado/{guest_ev2}/remover")
    assert r_cross.status_code == 302
    assert models_band_team.get_event_guest(guest_ev2) is not None

    # Removing via the owning event ev2 succeeds
    r_own = client.post(f"/agenda/{ev2}/convidado/{guest_ev2}/remover")
    assert r_own.status_code == 302
    assert models_band_team.get_event_guest(guest_ev2) is None


def test_bands_equipe_batch_lineups():
    user_id = db.create_user(
        "equipe_owner",
        "equipe_owner@example.com",
        "secret123",
        display_name="Equipe Owner",
    )
    band_id = db.create_band("Banda Equipe", "Teste", user_id)
    models_band_team.create_lineup(
        band_id, "Formacao A", [{"user_id": user_id, "role_label": "Vocal"}]
    )
    models_band_team.create_lineup(
        band_id, "Formacao B", [{"user_id": user_id, "role_label": "Guitarra"}]
    )

    client = app_mod.app.test_client()
    _login(client, user_id)

    r_eq = client.get(f"/bands/{band_id}/equipe")
    assert r_eq.status_code == 200
    assert b"Formacao A" in r_eq.data and b"Formacao B" in r_eq.data


if __name__ == "__main__":
    test_parse_extra_fields_invalid_numbers()
    test_cifras_batch_and_validation()
    test_agenda_minha_and_remove_guest_ownership()
    test_bands_equipe_batch_lineups()
    print("OK: test_backend_perf passed")
