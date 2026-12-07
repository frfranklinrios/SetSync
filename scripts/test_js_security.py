"""Auditoria automatizada de segurança e robustez em static/js/.

Verifica que os principais sinks de XSS (innerHTML com dados não escapados,
URLs javascript:, seletores querySelector com hash não sanitizado, e
escaping quebrado) permanecem endurecidos.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS_DIR = ROOT / "static" / "js"


def _read(name: str) -> str:
    return (JS_DIR / name).read_text(encoding="utf-8")


def test_cifra_search_modal_no_raw_innerhtml_for_results():
    src = _read("cifra-search-modal.js")
    assert "btn.innerHTML =" not in src, "renderResults não deve usar btn.innerHTML com dados da API"
    assert "titleEl.textContent =" in src
    assert "artistEl.textContent =" in src


def test_play_mode_boot_no_broken_unicode_escape():
    src = _read("play-mode-boot.js")
    assert r"\u003c" not in src, "Escaping quebrado com \\u003c não deve existir"
    assert "box.textContent = String(msg || '')" in src


def test_offline_manager_dom_and_promise_catches():
    src = _read("offline-manager.js")
    assert "listEl.innerHTML = packs.map" not in src
    assert "title.textContent =" in src
    assert ".catch(function () {})" in src


def test_notifications_escapes_data_attributes():
    src = _read("notifications.js")
    assert 'data-id="\' + escapeHtml(n.id)' in src
    assert 'data-url="\' + escapeHtml(n.url || \'\')' in src


def test_band_agenda_calendar_safe_urls():
    src = _read("band-agenda-calendar.js")
    assert "function safeUrl(" in src
    assert 'href="\' + ev.url' not in src
    assert "escapeAttr(safeUrl(ev.url))" in src


def test_play_pedal_config_escapes_input_values():
    src = _read("play-pedal-config.js")
    assert "function escAttr(" in src
    assert "escAttr((map[action] || []).map(keyLabel).join(', '))" in src


def test_play_song_jumper_escapes_key_and_uses_fragment():
    src = _read("play-song-jumper.js")
    assert "escapeHtml(key)" in src
    assert "createDocumentFragment()" in src


def test_grade_visual_escapes_header_title():
    src = _read("grade-visual.js")
    assert 'var header = escHtml(opts.title || "Chord sheet");' in src


def test_modal_upgrade_no_raw_preco_innerhtml_and_safe_url():
    src = _read("modal-upgrade.js")
    assert "precoEl.innerHTML =" not in src
    assert "strong.textContent =" in src
    assert "/^https?:\\/\\//i.test(rawUrl)" in src


def test_help_chatbot_safe_urls():
    src = _read("help-chatbot.js")
    assert "function safeUrl(" in src
    assert "esc(safeUrl(l.url))" in src
    assert "esc(safeUrl(c.url))" in src


def test_public_letras_live_safe_hash_and_escaped_index():
    src = _read("public-letras-live.js")
    assert "document.querySelector(hash)" not in src
    assert "document.getElementById(decodeURIComponent(hash.slice(1)))" in src
    assert "var idx = esc(song.index);" in src


def test_play_share_prompt_safe_dest_url():
    src = _read("play-share-prompt.js")
    assert "function safeUrl(" in src
    assert "escAttr(safeUrl(boot.realSongUrl, '/cifras/comecar'))" in src


def test_global_command_palette_safe_urls_and_event_delegation():
    src = _read("global-command-palette.js")
    assert "function safeUrl(" in src
    assert "listEl.addEventListener('click'" in src
    assert "list.querySelectorAll('.cmd-item').forEach" not in src


def main() -> None:
    tests = [
        fn
        for name, fn in globals().items()
        if name.startswith("test_") and callable(fn)
    ]
    for fn in tests:
        fn()
    print(f"OK: {len(tests)} testes de segurança JS passaram.")


if __name__ == "__main__":
    main()
