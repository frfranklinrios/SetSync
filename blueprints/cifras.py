import copy
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from flask import (
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import band_notifications as bn
from blueprints.auth import login_required
from config import app_now_naive
from db import (
    cifra_is_personal,
    copy_cifra_to_band,
    count_band_cifras,
    create_cifra,
    create_personal_cifra,
    delete_cifra,
    delete_cifra_user_draft,
    get_band,
    get_band_cifras,
    get_band_vocalist,
    get_band_vocalists,
    get_cifra,
    get_cifra_transpose_by_vocalists,
    get_cifra_user_draft,
    get_cifra_vocalist_transpose,
    get_owned_bands,
    get_user_bands,
    get_user_by_login,
    get_user_personal_cifras,
    is_band_admin,
    is_band_editor,
    is_band_member,
    list_cifra_shares,
    list_cifras_shared_with_user,
    publish_cifra_user_draft,
    restore_cifra_from_referencia,
    set_cifra_transpose_semitones,
    share_cifra_with_user,
    unshare_cifra_with_user,
    update_cifra,
    update_cifra_referencia,
    upsert_cifra_user_draft,
    user_can_access_cifra,
    user_can_edit_cifra,
    user_display_name,
    user_owns_personal_cifra,
    vocalist_entry_display_name,
    vocalists_summary_label,
)
from leadsheet.audio import ALLOWED_AUDIO_EXTENSIONS, analyze_audio_for_leadsheet
from leadsheet.build import build_payload
from leadsheet.converter import (
    is_leadsheet_document,
    leadsheet_to_grade_flat,
    resolve_leadsheet_document,
    resolve_to_grade_flat,
)
from util import (
    build_transpose_map,
    content_has_tablatura,
    format_text_chords_br,
    get_transposition_options,
    highlight_chords_play_html,
    key_at_transpose,
    normalize_tom_label,
    normalize_transpose_semitones,
    parse_tom_root,
    pychord_transpose_text,
    render_grouped_cifra_html,
    sanitize_tab_html_artifacts,
)


def _notify_band_realtime(band_id, event: str, **data) -> None:
    try:
        from blueprints.realtime import notify_band

        notify_band(str(band_id), event, dict(data))
    except Exception:
        pass


cifras_bp = Blueprint("cifras", __name__, url_prefix="/cifras")

PLAY_TARGET_KEY_SESSION = "play_target_key"
VOCALIST_SESSION_PREFIX = "band_vocalist:"


def _vocalist_session_key(band_id: str) -> str:
    return f"{VOCALIST_SESSION_PREFIX}{band_id}"


def get_active_vocalist_id(
    band_id: str,
    vocalist_id: str | None = None,
    setlist_id=None,
    *,
    vocalists: list[dict] | None = None,
) -> str | None:
    """Cantor ativo: parâmetro, setlist, sessão ou primeiro da lista."""
    if not band_id:
        return None
    if vocalists is None:
        vocalists = get_band_vocalists(band_id)
    if not vocalists:
        return None
    ids = {v["id"] for v in vocalists}

    def _store(vid: str) -> str:
        session[_vocalist_session_key(band_id)] = vid
        session.modified = True
        return vid

    if vocalist_id and vocalist_id in ids:
        return _store(vocalist_id)
    q = request.args.get("vocalist", "").strip() if request else ""
    if q and q in ids:
        return _store(q)
    if setlist_id:
        from models_setlist import get_setlist

        sl = get_setlist(setlist_id)
        if sl:
            sv = sl.get("vocalist_id")
            if sv and sv in ids:
                return sv
    stored = session.get(_vocalist_session_key(band_id))
    if stored and stored in ids:
        return stored
    return vocalists[0]["id"]


def active_vocalist_label(
    band_id: str,
    vocalist_id: str | None = None,
    setlist_id=None,
) -> str | None:
    vid = get_active_vocalist_id(band_id, vocalist_id, setlist_id=setlist_id)
    if not vid:
        return None
    v = get_band_vocalist(vid)
    name = vocalist_entry_display_name(v) if v else None
    return name or None


def vocalist_label_for_band(band_id: str) -> str | None:
    return vocalists_summary_label(band_id)


def cifra_transpose_semitones(cifra, vocalist_id: str | None = None) -> int:
    """Semitons de transposição do cantor ativo ou legado na cifra."""
    if not cifra:
        return 0
    band_id = cifra.get("band_id")
    cid = cifra.get("id")
    if band_id and cid:
        vid = get_active_vocalist_id(band_id, vocalist_id)
        if vid:
            return get_cifra_vocalist_transpose(cid, vid)
    try:
        return int(cifra.get("transpose_semitones") or 0)
    except (TypeError, ValueError):
        return 0


def get_stored_transpose_semitones(cifra_id, vocalist_id: str | None = None):
    cifra = get_cifra(cifra_id)
    return cifra_transpose_semitones(cifra, vocalist_id) if cifra else 0


def cifra_display_key(cifra, vocalist_id: str | None = None, setlist_id=None):
    """Tom para exibir em listas: transposição do cantor ou cadastro."""
    if not cifra:
        return ""
    tom = (cifra.get("tom_original") or "").strip()
    if vocalist_id is None and setlist_id:
        vocalist_id = get_active_vocalist_id(
            cifra.get("band_id"), setlist_id=setlist_id
        )
    semi = normalize_transpose_semitones(cifra_transpose_semitones(cifra, vocalist_id))
    if semi:
        return key_at_transpose(tom, semi)
    return normalize_tom_label(tom)


def resolve_cifra_transpose(
    cifra_id,
    tom_original,
    *,
    cifra: dict | None = None,
    vocalist_id: str | None = None,
):
    """Transposição: ?transpose= grava para o cantor ativo; senão lê do banco."""
    if cifra is None:
        cifra = get_cifra(cifra_id)
    band_id = cifra.get("band_id") if cifra else None
    vid = (
        vocalist_id
        if vocalist_id is not None
        else (get_active_vocalist_id(band_id) if band_id else None)
    )
    if "transpose" in request.args:
        semitones = normalize_transpose_semitones(
            request.args.get("transpose", 0, type=int)
        )
        set_cifra_transpose_semitones(cifra_id, semitones, vocalist_id=vid)
    else:
        semitones = normalize_transpose_semitones(
            cifra_transpose_semitones(cifra, vid) if cifra else 0
        )

    if semitones:
        session[PLAY_TARGET_KEY_SESSION] = key_at_transpose(tom_original, semitones)
    elif "transpose" in request.args:
        session.pop(PLAY_TARGET_KEY_SESSION, None)
    session.modified = True
    return semitones


def _parse_extra_fields(form):
    """Extrai e valida cifra_json, grade_json, bpm e duracao_seg do FormData.
    Retorna (cifra_json, grade_json, bpm, duracao_seg).
    Em caso de JSON inválido, faz flash de erro e retorna False no campo inválido.
    """
    cifra_json_raw = form.get("cifra_json", "").strip()
    grade_json_raw = form.get("grade_json", "").strip()
    bpm_raw = form.get("bpm", "").strip()
    duracao_seg_raw = form.get("duracao_seg", "").strip()

    cifra_json = None
    if cifra_json_raw:
        try:
            json.loads(cifra_json_raw)
            cifra_json = cifra_json_raw
        except ValueError:
            flash("JSON da cifra inválido — verifique o formato", "danger")
            return False, None, None, None

    grade_json = None
    if grade_json_raw:
        try:
            json.loads(grade_json_raw)
            grade_json = grade_json_raw
        except ValueError:
            flash("JSON do chord sheet inválido — verifique o formato", "danger")
            return None, False, None, None

    try:
        bpm = float(bpm_raw) if bpm_raw else None
    except (ValueError, TypeError):
        bpm = None
    try:
        duracao_seg = int(float(duracao_seg_raw)) if duracao_seg_raw else None
    except (ValueError, TypeError):
        duracao_seg = None

    return cifra_json, grade_json, bpm, duracao_seg


def _finalize_referencia_json(form, *, titulo, artista, tom_original):
    """Normaliza snapshot da biblioteca enviado pelo formulário (import api-cifras)."""
    raw = (form.get("referencia_json") or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        flash(
            "Referência da biblioteca inválida — importe a cifra novamente.", "warning"
        )
        return None
    if not isinstance(data, dict):
        return None

    from cifra_referencia import build_referencia_snapshot

    ref_titulo = (data.get("titulo") or titulo or "").strip()
    ref_artista = (data.get("artista") or artista or "").strip()
    ref_tom = (data.get("tom_original") or tom_original or "C").strip()
    cifra_json_raw = data.get("cifra_json")
    if isinstance(cifra_json_raw, (list, dict)):
        cifra_json_raw = json.dumps(cifra_json_raw, ensure_ascii=False)

    conteudo_ref, cifra_json_ref = _prepare_conteudo_for_save(
        data.get("conteudo") or "",
        titulo=ref_titulo,
        artista=ref_artista,
        tom_original=ref_tom,
        cifra_json_raw=cifra_json_raw,
    )
    grade_json = data.get("grade_json")
    if isinstance(grade_json, (list, dict)):
        grade_json = json.dumps(grade_json, ensure_ascii=False)

    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    source = (data.get("source") or "api-cifras").strip() or "api-cifras"
    return build_referencia_snapshot(
        source=source,
        titulo=ref_titulo,
        artista=ref_artista,
        tom_original=ref_tom,
        conteudo=conteudo_ref,
        cifra_json=cifra_json_ref,
        grade_json=grade_json,
        meta=meta,
    )


def _referencia_context(cifra: dict | None) -> dict:
    from cifra_referencia import parse_referencia, referencia_diverged, referencia_label

    ref = parse_referencia(cifra)
    return {
        "cifra_referencia": ref,
        "cifra_referencia_label": referencia_label(cifra),
        "cifra_referencia_diverged": referencia_diverged(cifra) if ref else False,
    }


def _group_cifra_data(data):
    """Agrupa entradas do cifra_json pelo campo 'group' para exibir acorde acima da sílaba.
    Entradas sem campo 'group' (formato setsync_cifra.json) ficam em um único grupo."""
    if not data:
        return []
    if "group" not in data[0]:
        groups = [data]
    else:
        groups = []
        current_g = None
        current_items = []
        for item in data:
            g = item.get("group", 0)
            if g != current_g:
                if current_items:
                    groups.append(current_items)
                current_g = g
                current_items = [item]
            else:
                current_items.append(item)
        if current_items:
            groups.append(current_items)
    return _normalize_grouped_sections(groups)


def _is_stored_comment_item(item: dict) -> bool:
    from chordpro import is_comment_line

    raw = (item.get("texto_letra") or "").strip()
    if (item.get("acorde") or "").strip():
        return False
    if is_comment_line(raw):
        return True
    if raw.lower().startswith("{comment"):
        return True
    return False


def _normalize_grouped_sections(groups):
    """Remove itens {comment: ...} da exibição (dados legados no cifra_json)."""
    if not groups:
        return groups

    flat: list[dict] = []
    for group in groups:
        for item in group:
            if _is_stored_comment_item(item):
                continue
            flat.append(dict(item))

    if not flat:
        return []

    if "group" not in flat[0]:
        return [flat]

    rebuilt: list[list[dict]] = []
    current_g = None
    bucket: list[dict] = []
    for item in flat:
        g = item.get("group", 0)
        if g != current_g:
            if bucket:
                rebuilt.append(bucket)
            current_g = g
            bucket = [item]
        else:
            bucket.append(item)
    if bucket:
        rebuilt.append(bucket)
    return rebuilt


def _parse_conteudo_to_cifra_data(conteudo):
    """Parse ChordPro ou colchetes [Am] → estrutura cifra_json."""
    from chordpro import parse_conteudo_to_cifra_data

    return parse_conteudo_to_cifra_data(conteudo)


def _cifra_for_display(cifra: dict) -> dict:
    """Remove {comment: ...} do texto exibido no editor/visualização."""
    from chordpro import strip_comment_lines_from_text

    out = dict(cifra)
    raw = (out.get("conteudo") or "").strip()
    if raw:
        out["conteudo"] = strip_comment_lines_from_text(raw)
    return out


def _prepare_conteudo_for_save(
    conteudo, *, titulo, artista, tom_original, cifra_json_raw=None
):
    """Converte para ChordPro no disco e alinha cifra_json ao corpo salvo."""
    from chordpro import (
        cifra_json_from_conteudo,
        conteudo_to_chordpro,
        strip_comment_lines_from_text,
    )

    conteudo_limpo = strip_comment_lines_from_text(conteudo or "")
    chordpro_body = conteudo_to_chordpro(
        conteudo_limpo,
        titulo=titulo or "",
        artista=artista or "",
        key=(tom_original or "").strip(),
    )
    parsed = cifra_json_from_conteudo(chordpro_body)
    cifra_json = json.dumps(parsed, ensure_ascii=False) if parsed else cifra_json_raw
    return chordpro_body, cifra_json


def _space_count(cifra_data):
    if not cifra_data:
        return 0
    total = 0
    for item in cifra_data:
        total += str(item.get("texto_letra") or "").count(" ")
    return total


def _load_best_structured_cifra(cifra, semitones=0):
    """Carrega cifra estruturada preferindo conteudo quando detecta JSON legado colado."""
    parsed = None
    raw_structured = cifra.get("cifra_json")
    if raw_structured:
        try:
            parsed = json.loads(raw_structured)
        except (ValueError, TypeError):
            parsed = None

    fallback = _parse_conteudo_to_cifra_data(cifra.get("conteudo") or "")

    use_fallback = parsed is None
    if parsed is not None and fallback:
        parsed_spaces = _space_count(parsed)
        fallback_spaces = _space_count(fallback)
        # Heuristica para detectar legado onde espacos foram "colados".
        if fallback_spaces >= parsed_spaces + 3:
            use_fallback = True

    data = fallback if use_fallback else parsed
    if not data:
        return []

    from util import normalize_tom_label, transpose_chord_display

    tom_orig = normalize_tom_label(cifra.get("tom_original") or "")
    for item in data:
        if item.get("acorde"):
            item["acorde"] = transpose_chord_display(
                item["acorde"],
                semitones,
                tom_orig or "C",
            )

    return data


def _transpose_grade_data(grade_list, semitones=0, tom_origem=None):
    """Transpõe acordes da grade harmônica, preservando '%' (repeat)."""
    from util import normalize_tom_label, transpose_chord_display

    tom = normalize_tom_label(tom_origem or "C")
    result = []
    for comp in grade_list:
        comp = dict(comp)
        acordes = []
        for token in comp.get("acordes", []):
            if token == "%":
                acordes.append("%")
            else:
                acordes.append(transpose_chord_display(token, semitones, tom))
        comp["acordes"] = acordes
        result.append(comp)
    return result


def _load_display_grade_data(cifra, semitones=0):
    """LeadSheet (ou grade legada) convertida para exibição no modo tocar/visualização."""
    flat = resolve_to_grade_flat(cifra)
    if not flat:
        return None
    return _transpose_grade_data(flat, semitones, cifra.get("tom_original"))


def _transpose_leadsheet(
    doc: dict, semitones: int, tom_fallback: str | None = None
) -> dict:
    """Transpõe acordes do documento LeadSheet."""
    if not semitones:
        return doc
    out = copy.deepcopy(doc)
    from util import normalize_tom_label, transpose_chord_display

    song = out.setdefault("song", {})
    tom_origem = normalize_tom_label(
        (song.get("key") or "").strip() or tom_fallback or "C"
    )
    for evt in out.get("events") or []:
        if isinstance(evt, dict) and evt.get("type") == "chord" and evt.get("value"):
            evt["value"] = transpose_chord_display(
                str(evt["value"]), semitones, tom_origem
            )
    if song.get("key"):
        song["key"] = key_at_transpose(tom_origem, semitones)
    return out


def _load_display_leadsheet(cifra, semitones=0):
    """Documento LeadSheet para o modo tocar (com transposição opcional)."""
    doc = resolve_leadsheet_document(cifra)
    if not doc:
        return None
    if semitones:
        return _transpose_leadsheet(doc, semitones, cifra.get("tom_original"))
    return doc


def _lyrics_at_semitones(cifra, semitones=0):
    """Letra sem acordes, transposta conforme semitones."""
    from setlist_public import clean_lyrics_for_public, conteudo_to_lyrics_plain

    data = _load_best_structured_cifra(cifra, semitones)
    if data:
        blocks: list[str] = []
        for group in _group_cifra_data(data):
            parts = [
                str(item.get("texto_letra") or "")
                for item in group
                if item.get("texto_letra")
            ]
            line = "".join(parts).strip()
            if line:
                blocks.append(line)
        if blocks:
            return clean_lyrics_for_public("\n\n".join(blocks))

    raw = sanitize_tab_html_artifacts(cifra.get("conteudo") or "")
    if semitones:
        raw = pychord_transpose_text(raw, semitones, cifra.get("tom_original"))
    raw = format_text_chords_br(
        raw, key_at_transpose(cifra.get("tom_original"), semitones)
    )
    return conteudo_to_lyrics_plain(raw)


def _grade_flat_to_print_html(grade_list):
    """HTML simples da grade para impressão quando não há cifra linha a linha."""
    if not grade_list:
        return ""
    from markupsafe import escape

    parts = []
    bloco = []

    def flush_bloco():
        if not bloco:
            return
        bars = []
        for comp in bloco:
            cells = []
            for token in comp.get("acordes") or []:
                if token == "%":
                    cells.append("%")
                elif token:
                    cells.append(escape(str(token).strip()))
            if cells:
                bars.append(" · ".join(cells))
        if bars:
            parts.append(
                '<p class="setlist-print-grade-line">'
                + " &nbsp;|&nbsp; ".join(bars)
                + "</p>"
            )
        bloco.clear()

    for comp in grade_list:
        comp = dict(comp)
        if comp.get("secao"):
            flush_bloco()
            parts.append(
                '<p class="setlist-print-grade-sec"><strong>'
                + escape(str(comp["secao"]))
                + "</strong></p>"
            )
        bloco.append(comp)
    flush_bloco()
    return "".join(parts)


def prepare_cifra_sheet(cifra, semitones=0, viewer_user_id=None):
    """Monta cifra transposta para exibição/impressão (mesma lógica da página ver cifra)."""
    semi = int(semitones or 0)
    tom_orig = normalize_tom_label(cifra.get("tom_original") or "")
    display_key = key_at_transpose(tom_orig, semi) if semi else tom_orig

    from chordpro import strip_comment_lines_from_text

    conteudo = sanitize_tab_html_artifacts(cifra.get("conteudo") or "")
    conteudo = strip_comment_lines_from_text(conteudo)
    if semi:
        conteudo = pychord_transpose_text(conteudo, semi, tom_orig)
    conteudo = format_text_chords_br(conteudo, key_at_transpose(tom_orig, semi))

    cifra_data = _load_best_structured_cifra(cifra, semi)
    grouped_cifra = _group_cifra_data(cifra_data) if cifra_data else None
    has_tab = content_has_tablatura(conteudo)
    conteudo_html = None
    grade_html = None

    if has_tab:
        grouped_cifra = None
        conteudo_html = highlight_chords_play_html(conteudo)
    elif not grouped_cifra and (conteudo or "").strip():
        conteudo_html = highlight_chords_play_html(conteudo)
    elif not grouped_cifra and not conteudo_html:
        grade_data = _load_display_grade_data(cifra, semi)
        if grade_data:
            grade_html = _grade_flat_to_print_html(grade_data)

    lyrics_plain = _lyrics_at_semitones(cifra, semi)
    chordsheet_html = None
    from chordsheet_bridge import cifra_has_chordsheet, render_cifra_chordsheet_html

    if cifra_has_chordsheet(cifra):
        chordsheet_html = render_cifra_chordsheet_html(
            cifra,
            semitones=semi,
            display_key=display_key,
            viewer_user_id=viewer_user_id,
        )

    return {
        "titulo": cifra.get("titulo") or "Sem título",
        "artista": (cifra.get("artista") or "").strip(),
        "display_key": display_key,
        "tom_original": tom_orig,
        "semitones": semi,
        "grouped_cifra": grouped_cifra,
        "conteudo_html": conteudo_html,
        "grade_html": grade_html,
        "lyrics_plain": lyrics_plain,
        "chordsheet_html": chordsheet_html,
        "has_content": bool(grouped_cifra or conteudo_html or grade_html),
        "has_lyrics": bool((lyrics_plain or "").strip()),
        "has_chordsheet": bool(chordsheet_html),
    }


def _persist_leadsheet(cifra_id, payload: dict, meta: dict | None = None) -> None:
    """Salva LeadSheet, metadados da cifra e mantém grade_json legada sincronizada."""
    cifra = get_cifra(cifra_id)
    if not cifra:
        return
    meta = meta or {}
    flat = leadsheet_to_grade_flat(payload)
    leadsheet_json = json.dumps(payload, ensure_ascii=False)
    grade_json = json.dumps(flat, ensure_ascii=False) if flat else None
    song = payload.get("song") or {}
    audio = payload.get("audio") or {}
    bpm = song.get("tempo_bpm")
    dur = audio.get("duration_seconds")
    duracao_seg = int(dur) if dur else cifra.get("duracao_seg")
    update_cifra(
        cifra_id,
        meta.get("titulo") or cifra["titulo"],
        meta.get("artista") or cifra["artista"],
        meta.get("tom_original") or cifra["tom_original"],
        cifra["conteudo"],
        cifra.get("cifra_json"),
        grade_json,
        leadsheet_json,
        bpm if bpm is not None else cifra.get("bpm"),
        duracao_seg,
    )


def _effective_cifra_for_versao(cifra, user_id, versao=None):
    """Retorna cifra oficial ou mesclada com rascunho pessoal (?versao=minha)."""
    from cifra_user_draft import draft_differs_from_band, merge_cifra_with_draft

    if versao != "minha" or not user_id:
        return cifra
    draft = get_cifra_user_draft(cifra["id"], user_id)
    if draft and draft_differs_from_band(draft, cifra):
        return merge_cifra_with_draft(cifra, draft)
    return cifra


_UNSET = object()


def _batch_cifra_vocalist_transposes(
    cifra_ids: list[str], vocalist_ids: list[str]
) -> dict[str, dict[str, int]]:
    """Busca em lote semitons de transposição por (cifra_id, vocalist_id)."""
    if not cifra_ids or not vocalist_ids:
        return {}
    from db import get_db

    out: dict[str, dict[str, int]] = {
        str(cid): {str(vid): 0 for vid in vocalist_ids} for cid in cifra_ids
    }
    c_ph = ",".join("?" for _ in cifra_ids)
    v_ph = ",".join("?" for _ in vocalist_ids)
    db = get_db()
    try:
        c = db.cursor()
        c.execute(
            f"""SELECT cifra_id, vocalist_id, transpose_semitones
                FROM cifra_vocalist_transpose
                WHERE cifra_id IN ({c_ph}) AND vocalist_id IN ({v_ph})""",
            tuple(str(x) for x in cifra_ids) + tuple(str(x) for x in vocalist_ids),
        )
        for row in c.fetchall():
            cid = str(row["cifra_id"])
            vid = str(row["vocalist_id"])
            if cid in out:
                out[cid][vid] = normalize_transpose_semitones(
                    int(row["transpose_semitones"] or 0)
                )
    finally:
        db.close()
    return out


def _batch_cifra_user_drafts(cifra_ids: list[str], user_id: str) -> dict[str, dict]:
    """Busca em lote rascunhos pessoais do usuário para um conjunto de cifras."""
    if not cifra_ids or not user_id:
        return {}
    from db import get_db

    ph = ",".join("?" for _ in cifra_ids)
    db = get_db()
    try:
        c = db.cursor()
        c.execute(
            f"SELECT * FROM cifra_user_drafts WHERE user_id = ? AND cifra_id IN ({ph})",
            (str(user_id),) + tuple(str(x) for x in cifra_ids),
        )
        return {str(r["cifra_id"]): dict(r) for r in c.fetchall()}
    finally:
        db.close()


def _enrich_single_cifra_for_tocar(
    cifra,
    setlist_id=None,
    *,
    active_vocalist_id=_UNSET,
    transpose_by_vocalist=_UNSET,
):
    """Prepara uma cifra (fonte banda ou mesclada) para o modo tocar."""
    c = dict(cifra)
    band_id = c.get("band_id")
    if active_vocalist_id is _UNSET:
        active_vid = (
            get_active_vocalist_id(band_id, setlist_id=setlist_id) if band_id else None
        )
    else:
        active_vid = active_vocalist_id
    c["tom_original"] = normalize_tom_label(c.get("tom_original") or "")
    raw = sanitize_tab_html_artifacts(c.get("conteudo") or "")
    has_tab = content_has_tablatura(raw)
    structured = _load_best_structured_cifra(c, 0)
    c["cifra_structured"] = structured if structured else None
    grouped = _group_cifra_data(structured) if structured else None
    if grouped:
        c["html"] = render_grouped_cifra_html(grouped)
    else:
        c["html"] = highlight_chords_play_html(raw)
    c["tom_root"] = parse_tom_root(c.get("tom_original"))
    c["transpose_map"] = build_transpose_map(c.get("tom_original"))
    if band_id:
        if transpose_by_vocalist is _UNSET:
            tbv = {
                vid: normalize_transpose_semitones(semi)
                for vid, semi in get_cifra_transpose_by_vocalists(
                    c["id"], band_id
                ).items()
            }
        else:
            tbv = dict(transpose_by_vocalist or {})
        c["transpose_by_vocalist"] = tbv
        if active_vid and active_vid in tbv:
            semi = tbv[active_vid]
        elif active_vid:
            semi = get_cifra_vocalist_transpose(c["id"], active_vid)
        else:
            try:
                semi = int(c.get("transpose_semitones") or 0)
            except (TypeError, ValueError):
                semi = 0
        c["transpose_semitones"] = normalize_transpose_semitones(semi)
    else:
        c["transpose_by_vocalist"] = {}
        try:
            semi = int(c.get("transpose_semitones") or 0)
        except (TypeError, ValueError):
            semi = 0
        c["transpose_semitones"] = normalize_transpose_semitones(semi)
    c["has_tablatura"] = has_tab
    c["lyrics_plain"] = _lyrics_at_semitones(c, c.get("transpose_semitones") or 0)
    doc = resolve_leadsheet_document(c)
    if doc:
        c["leadsheet_json"] = json.dumps(doc, ensure_ascii=False)
    flat = resolve_to_grade_flat(c)
    if flat:
        c["grade_json"] = json.dumps(flat, ensure_ascii=False)
    return c


def enrich_cifra_for_tocar(
    cifra,
    setlist_id=None,
    user_id=None,
    *,
    active_vocalist_id=_UNSET,
    transpose_by_vocalist=_UNSET,
    draft=_UNSET,
):
    """Prepara cifra para o modo tocar; inclui campos da versão pessoal quando existir."""
    from cifra_user_draft import draft_differs_from_band, merge_cifra_with_draft

    result = _enrich_single_cifra_for_tocar(
        cifra,
        setlist_id=setlist_id,
        active_vocalist_id=active_vocalist_id,
        transpose_by_vocalist=transpose_by_vocalist,
    )
    result["has_personal_draft"] = False

    if user_id:
        user_draft = (
            get_cifra_user_draft(cifra["id"], user_id) if draft is _UNSET else draft
        )
        if user_draft and draft_differs_from_band(user_draft, cifra):
            personal = _enrich_single_cifra_for_tocar(
                merge_cifra_with_draft(cifra, user_draft),
                setlist_id=setlist_id,
                active_vocalist_id=active_vocalist_id,
                transpose_by_vocalist=transpose_by_vocalist,
            )
            result["has_personal_draft"] = True
            result["html_mine"] = personal["html"]
            result["cifra_structured_mine"] = personal.get("cifra_structured")
            result["lyrics_plain_mine"] = personal.get("lyrics_plain")
            result["has_tablatura_mine"] = personal.get("has_tablatura")
            result["tom_original_mine"] = personal.get("tom_original")
            result["tom_root_mine"] = personal.get("tom_root")
            result["transpose_map_mine"] = personal.get("transpose_map")
            result["grade_s_mine"] = personal.get("grade_json")
            result["leadsheet_s_mine"] = personal.get("leadsheet_json")
            if personal.get("titulo") != result.get("titulo"):
                result["titulo_mine"] = personal.get("titulo")
            if personal.get("artista") != result.get("artista"):
                result["artista_mine"] = personal.get("artista")

    return result


def _enrich_cifras_batch(
    cifras: list[dict],
    *,
    band_id: str | None = None,
    setlist_id=None,
    user_id: str | None = None,
    skip_errors: bool = False,
) -> list[dict]:
    """Enriquece uma lista de cifras para o modo tocar com consultas em lote."""
    if not cifras:
        return []
    cifra_ids = [str(c["id"]) for c in cifras if c.get("id") is not None]
    vocalists = get_band_vocalists(band_id) if band_id else []
    active_vid = (
        get_active_vocalist_id(band_id, setlist_id=setlist_id, vocalists=vocalists)
        if band_id
        else None
    )
    vocalist_ids = [str(v["id"]) for v in vocalists if v.get("id") is not None]
    tbv_map = (
        _batch_cifra_vocalist_transposes(cifra_ids, vocalist_ids)
        if band_id and vocalist_ids
        else {}
    )
    drafts_map = _batch_cifra_user_drafts(cifra_ids, user_id) if user_id else {}

    out: list[dict] = []
    for c in cifras:
        cid = str(c.get("id") or "")
        try:
            out.append(
                enrich_cifra_for_tocar(
                    c,
                    setlist_id=setlist_id,
                    user_id=user_id,
                    active_vocalist_id=active_vid if band_id else None,
                    transpose_by_vocalist=tbv_map.get(cid, {}) if band_id else {},
                    draft=drafts_map.get(cid),
                )
            )
        except Exception:
            if not skip_errors:
                raise
            from flask import current_app

            current_app.logger.exception(
                "Cifra %s ignorada no Modo Tocar (banda=%s)", c.get("id"), band_id
            )
    return out


def _leadsheet_meta_value(cifra, field: str) -> str:
    """Extrai campo de meta do LeadSheet/chordsheet embutido na cifra."""
    for key in ("leadsheet_json", "grade_json"):
        raw = cifra.get(key)
        if not raw:
            continue
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            meta = data.get("meta")
            if isinstance(meta, dict):
                val = meta.get(field)
                if val not in (None, ""):
                    return str(val).strip()
    doc = resolve_leadsheet_document(cifra)
    if not doc:
        return ""
    meta = doc.get("meta") if isinstance(doc, dict) else None
    if not meta:
        return ""
    val = meta.get(field)
    return str(val).strip() if val not in (None, "") else ""


def _resolve_play_notes(cifra) -> str:
    """Notas de palco: setlist sobrescreve notas gerais da cifra."""
    sl = (cifra.get("setlist_play_notes") or "").strip()
    if sl:
        return sl
    return (cifra.get("play_notes") or "").strip()


def play_cifra_client_payload(cifra, setlist_id=None, is_virtual=False):
    """Monta dict serializável para o JSON do modo tocar."""
    sl_id = None if is_virtual else setlist_id
    if "transpose_by_vocalist" in cifra:
        tom_orig = (cifra.get("tom_original") or "").strip()
        semi = normalize_transpose_semitones(cifra.get("transpose_semitones") or 0)
        tom_display = (
            key_at_transpose(tom_orig, semi) if semi else normalize_tom_label(tom_orig)
        )
    else:
        tom_display = cifra_display_key(cifra, setlist_id=sl_id)
    payload = {
        "id": cifra["id"],
        "titulo": cifra.get("titulo"),
        "artista": cifra.get("artista"),
        "tom": tom_display,
        "tom_original": cifra.get("tom_original"),
        "tom_root": cifra.get("tom_root"),
        "transpose_semitones": cifra.get("transpose_semitones") or 0,
        "transpose_by_vocalist": cifra.get("transpose_by_vocalist") or {},
        "transpose_map": cifra.get("transpose_map"),
        "has_tablatura": bool(cifra.get("has_tablatura")),
        "html": cifra.get("html"),
        "cifra_structured": cifra.get("cifra_structured"),
        "lyrics_plain": cifra.get("lyrics_plain") or "",
        "bpm": cifra.get("bpm"),
        "capo": _leadsheet_meta_value(cifra, "capo") or cifra.get("capo") or "",
        "time_signature": _leadsheet_meta_value(cifra, "time_signature") or "4/4",
        "duracao_seg": cifra.get("duracao_seg"),
        "play_notes": _resolve_play_notes(cifra),
        "grade_s": cifra.get("grade_json"),
        "leadsheet_s": cifra.get("leadsheet_json"),
        "has_personal_draft": bool(cifra.get("has_personal_draft")),
    }
    if payload["has_personal_draft"]:
        payload.update(
            {
                "html_mine": cifra.get("html_mine"),
                "cifra_structured_mine": cifra.get("cifra_structured_mine"),
                "lyrics_plain_mine": cifra.get("lyrics_plain_mine") or "",
                "has_tablatura_mine": cifra.get("has_tablatura_mine"),
                "tom_original_mine": cifra.get("tom_original_mine"),
                "tom_root_mine": cifra.get("tom_root_mine"),
                "transpose_map_mine": cifra.get("transpose_map_mine"),
                "grade_s_mine": cifra.get("grade_s_mine"),
                "leadsheet_s_mine": cifra.get("leadsheet_s_mine"),
            }
        )
        if cifra.get("titulo_mine"):
            payload["titulo_mine"] = cifra["titulo_mine"]
        if cifra.get("artista_mine"):
            payload["artista_mine"] = cifra["artista_mine"]
    return payload


def play_cifras_json_for_client(all_cifras, setlist_id=None, is_virtual=False):
    """JSON seguro para embutir em <script type="application/json">."""
    from flask import current_app

    items = []
    for c in all_cifras or []:
        try:
            items.append(
                play_cifra_client_payload(
                    c, setlist_id=setlist_id, is_virtual=is_virtual
                )
            )
        except Exception:
            current_app.logger.exception(
                "Payload do Modo Tocar ignorado para cifra %s",
                (c or {}).get("id"),
            )
            # Fallback mínimo para a lista não sumir no cliente
            try:
                items.append(
                    {
                        "id": c.get("id"),
                        "titulo": c.get("titulo") or "Música",
                        "artista": c.get("artista") or "",
                        "tom": "",
                        "html": c.get("html")
                        or '<p class="grade-empty-play">Cifra indisponível</p>',
                        "lyrics_plain": "",
                        "transpose_semitones": 0,
                        "transpose_by_vocalist": {},
                        "has_tablatura": False,
                        "has_personal_draft": False,
                    }
                )
            except Exception:
                continue
    return json.dumps(items, ensure_ascii=False, default=str).replace("</", "<\\/")


def play_cifras_json_b64_for_client(all_cifras, setlist_id=None, is_virtual=False):
    """JSON em base64 — evita quebra do HTML por conteúdo da cifra no embed."""
    import base64

    raw = play_cifras_json_for_client(
        all_cifras, setlist_id=setlist_id, is_virtual=is_virtual
    )
    return base64.b64encode(raw.encode("utf-8")).decode("ascii")


def _safe_url_for(endpoint: str, **values):
    try:
        return url_for(endpoint, **values)
    except Exception:
        return None


def _build_play_boot_configs(
    *,
    setlist,
    band,
    all_cifras,
    start_idx,
    is_virtual,
    exit_url,
    event_context,
    play_state_url,
    offline_pack_url,
    play_notes_url_tpl,
    can_edit,
    user_id,
    vocalists,
    active_vocalist_id,
    vocalist_name,
    play_target_key,
    start_versao,
    public_letras_url,
    band_invite_url,
    show_play_csat,
    show_play_pwa,
    show_real_song_cta,
    real_song_url,
    auto_follow_leader,
):
    """Monta configs JSON no Python — evita BuildError de url_for no Jinja."""
    from security import external_url_for

    band_id = band["id"] if band else None
    setlist_id = setlist.get("id") if setlist and not is_virtual else None

    if exit_url:
        resolved_exit = exit_url
    elif is_virtual and band_id:
        resolved_exit = _safe_url_for("bands.view", band_id=band_id) or "/"
    elif setlist_id is not None:
        resolved_exit = _safe_url_for("setlists.view", setlist_id=setlist_id) or "/"
    else:
        resolved_exit = _safe_url_for("dashboard") or "/"

    try:
        site_url = external_url_for("index")
    except Exception:
        site_url = "/"

    features = {
        "bandId": band_id,
        "bandName": (band.get("name") if band else "") or "",
        "setlistId": setlist_id,
        "songCount": len(all_cifras or []),
        "playStateUrl": play_state_url,
        "offlinePackUrl": offline_pack_url,
        "playNotesUrlTpl": play_notes_url_tpl,
        "canEdit": bool(can_edit),
        "userId": user_id,
        "event": event_context,
        "autoFollowLeader": bool(auto_follow_leader),
    }
    boot = {
        "startIdx": start_idx or 0,
        "bandId": band_id,
        "exitUrl": resolved_exit,
        "publicLetrasUrl": public_letras_url,
        "setlistId": setlist_id,
        "setlistVocalistUrl": (
            _safe_url_for("setlists.set_vocalist", setlist_id=setlist_id)
            if setlist_id is not None
            else None
        ),
        "addVocalistUrl": (
            _safe_url_for("bands.add_vocalist_api", band_id=band_id)
            if band_id
            else None
        ),
        "vocalistIds": [
            v.get("id") for v in (vocalists or []) if v.get("id") is not None
        ],
        "activeVocalistId": active_vocalist_id or "",
        "vocalistName": vocalist_name or "",
        "playTargetKey": play_target_key or "",
        "startVersao": start_versao or "",
        "chordsheetRenderUrlTpl": _safe_url_for(
            "cifras.chordsheet_render", cifra_id="__ID__"
        ),
        "transposedUrlTpl": _safe_url_for("cifras.get_transposed", cifra_id="__ID__"),
        "saveTransposeUrlTpl": _safe_url_for(
            "cifras.save_transpose", cifra_id="__ID__"
        ),
        "drawApiUrlTpl": _safe_url_for("cifras.api_get_play_draw", cifra_id="__ID__"),
        "bandName": (band.get("name") if band else "") or "",
        "canEdit": bool(can_edit),
        "membersUrl": (
            _safe_url_for("bands.members", band_id=band_id)
            if band_id and can_edit
            else None
        ),
        "bandInviteUrl": band_invite_url,
        "indicarUrl": _safe_url_for("assinatura_bp.voucher_indicar"),
        "siteUrl": site_url,
        "showPlayCsat": bool(show_play_csat),
        "playCsatUrl": _safe_url_for("ajuda.play_csat_submit"),
        "showPlayPwa": bool(show_play_pwa),
        "showRealSongCta": bool(show_real_song_cta),
        "realSongUrl": real_song_url,
        "pwaDismissUrl": _safe_url_for("ajuda.pwa_dismiss"),
    }
    return (
        json.dumps(features, ensure_ascii=False, default=str).replace("</", "<\\/"),
        json.dumps(boot, ensure_ascii=False, default=str).replace("</", "<\\/"),
    )


@cifras_bp.route("/band/<band_id>/offline-pack.json")
@login_required
def offline_pack(band_id):
    """Pacote JSON para armazenamento offline (IndexedDB) no dispositivo."""

    user_id = session["user_id"]
    band = get_band(band_id)
    if not band or not is_band_member(band_id, user_id):
        return jsonify({"detail": "Sem acesso."}), 403

    from monetizacao import pode_offline_pack, resposta_offline_paywall

    if not pode_offline_pack(band_id):
        return resposta_offline_paywall(band_id)

    cifras = get_band_cifras(band_id)
    enriched = _enrich_cifras_batch(cifras, band_id=band_id, user_id=user_id)
    payload = {
        "band_id": str(band_id),
        "band_name": band.get("name") or "",
        "saved_at": app_now_naive().strftime("%Y-%m-%dT%H:%M:%S"),
        "cifras": [play_cifra_client_payload(c) for c in enriched],
    }
    return jsonify(payload)


@cifras_bp.route("/<cifra_id>/play-notes", methods=["POST"])
@login_required
def save_cifra_play_notes(cifra_id):
    """Salva notas de palco gerais da música (banda)."""
    from db import get_cifra, set_cifra_play_notes

    user_id = session["user_id"]
    cifra = get_cifra(cifra_id)
    if not cifra:
        return jsonify({"ok": False, "error": "Cifra não encontrada"}), 404
    if not user_can_edit_cifra(cifra, user_id):
        return jsonify({"ok": False, "error": "Sem permissão"}), 403
    data = request.get_json(silent=True) or {}
    notes = (data.get("play_notes") or "").strip()
    set_cifra_play_notes(cifra_id, notes or None)
    return jsonify({"ok": True, "play_notes": notes})


@cifras_bp.route("/<cifra_id>/readiness", methods=["POST"])
@login_required
def set_readiness(cifra_id):
    """Atualiza o status de prontidão da música ('pronta', 'ensaio', 'aprender')."""
    from db import get_cifra, is_band_editor, update_cifra_readiness

    user_id = session["user_id"]
    cifra = get_cifra(cifra_id)
    if not cifra:
        return jsonify({"ok": False, "error": "Cifra não encontrada"}), 404
    band_id = cifra.get("band_id")
    if not band_id or not is_band_editor(band_id, user_id):
        return jsonify({"ok": False, "error": "Sem permissão"}), 403
    data = request.get_json(silent=True) or {}
    readiness = (data.get("readiness") or "").strip().lower()
    if readiness not in ("pronta", "ensaio", "aprender"):
        return jsonify({"ok": False, "error": "Status de prontidão inválido"}), 400
    update_cifra_readiness(cifra_id, readiness)
    return jsonify({"ok": True, "readiness": readiness})


@cifras_bp.route("/api/quick-nav", methods=["GET"])
@login_required
def api_quick_nav():
    """Retorna índice leve para a paleta global de busca e comando (Ctrl+K)."""
    from agenda_util import format_event_datetime
    from models_agenda import get_upcoming_events_for_user
    from models_setlist import get_band_setlists

    user_id = session["user_id"]
    owned = get_owned_bands(user_id) or []
    member_of = get_user_bands(user_id) or []
    owned_ids = {str(b["id"]) for b in owned}

    bands_map: dict[str, dict] = {}
    for b in owned + member_of:
        bid = str(b["id"])
        if bid not in bands_map:
            bands_map[bid] = dict(b)

    bands_out: list[dict] = []
    setlists_out: list[dict] = []
    cifras_out: list[dict] = []

    for bid, b in bands_map.items():
        b_name = b.get("name") or "Banda"
        b_cifras = get_band_cifras(bid) or []
        role = "admin" if bid in owned_ids else "member"
        bands_out.append(
            {
                "id": bid,
                "name": b_name,
                "role": role,
                "cifras_count": len(b_cifras),
                "url": url_for("bands.view", band_id=bid),
                "play_url": url_for("cifras.tocar_band", band_id=bid),
            }
        )

        for sl in get_band_setlists(bid) or []:
            sl_dict = dict(sl)
            sid = str(sl_dict["id"])
            setlists_out.append(
                {
                    "id": sid,
                    "name": sl_dict.get("name") or "Setlist",
                    "band_name": b_name,
                    "url": url_for("setlists.view", setlist_id=sid),
                    "play_url": url_for("setlists.tocar", setlist_id=sid),
                }
            )

        remaining = 250 - len(cifras_out)
        if remaining > 0 and b_cifras:
            slice_cifras = b_cifras[:remaining]
            active_vid = get_active_vocalist_id(bid)
            tbv_map = (
                _batch_cifra_vocalist_transposes(
                    [str(c["id"]) for c in slice_cifras if c.get("id") is not None],
                    [active_vid],
                )
                if active_vid
                else {}
            )
            for c in slice_cifras:
                cid = str(c["id"])
                tom_orig = (c.get("tom_original") or "").strip()
                if tom_orig:
                    if active_vid:
                        semi = (tbv_map.get(cid) or {}).get(active_vid, 0)
                    else:
                        try:
                            semi = int(c.get("transpose_semitones") or 0)
                        except (TypeError, ValueError):
                            semi = 0
                    semi = normalize_transpose_semitones(semi)
                    tom_label = (
                        key_at_transpose(tom_orig, semi)
                        if semi
                        else normalize_tom_label(tom_orig)
                    )
                else:
                    tom_label = ""
                cifras_out.append(
                    {
                        "id": cid,
                        "titulo": c.get("titulo")
                        or c.get("titulo_original")
                        or "Sem título",
                        "artista": c.get("artista") or "",
                        "tom": tom_label or "",
                        "readiness": (c.get("readiness") or "pronta").lower(),
                        "scope": b_name,
                        "url": url_for("cifras.view", cifra_id=cid),
                        "play_url": url_for(
                            "cifras.tocar_band", band_id=bid, start=cid
                        ),
                    }
                )

    personal = get_user_personal_cifras(user_id) or []
    for c in personal:
        if len(cifras_out) >= 250:
            break
        cid = str(c["id"])
        tom_label = normalize_tom_label(c.get("tom_original") or "")
        cifras_out.append(
            {
                "id": cid,
                "titulo": c.get("titulo") or "Sem título",
                "artista": c.get("artista") or "",
                "tom": tom_label or "",
                "readiness": (c.get("readiness") or "pronta").lower(),
                "scope": "Minha Coleção",
                "url": url_for("cifras.view", cifra_id=cid),
                "play_url": url_for("cifras.tocar_colecao", start=cid),
            }
        )

    events_raw = get_upcoming_events_for_user(user_id, limit=6) or []
    events_out = [
        {
            "id": str(ev["id"]),
            "title": ev.get("title") or "Evento",
            "band_name": ev.get("band_name") or "",
            "starts_at": format_event_datetime(ev.get("starts_at")),
            "event_type": ev.get("event_type") or "ensaio",
            "url": url_for("agenda.view", event_id=ev["id"]),
        }
        for ev in events_raw
    ]

    first_band_id = bands_out[0]["id"] if bands_out else None
    tocar_url = (
        url_for("cifras.tocar_band", band_id=first_band_id)
        if first_band_id
        else url_for("cifras.tocar_colecao")
    )
    add_cifra_url = (
        url_for("cifras.add", band_id=first_band_id)
        if first_band_id
        else url_for("cifras.add_personal")
    )

    actions_out = [
        {
            "id": "play_mode",
            "label": "Modo Tocar (Palco)",
            "subtitle": (
                f"Abrir palco de {bands_out[0]['name']}"
                if first_band_id
                else "Abrir palco da coleção pessoal"
            ),
            "icon": "fa-play",
            "url": tocar_url,
        },
        {
            "id": "add_song",
            "label": "Nova Música / Importar Cifra",
            "subtitle": "Buscar na biblioteca ou colar cifra",
            "icon": "fa-music",
            "url": add_cifra_url,
        },
        {
            "id": "my_library",
            "label": "Minha Coleção Pessoal",
            "subtitle": "Cifras pessoais e rascunhos",
            "icon": "fa-folder-open",
            "url": url_for("cifras.my_library"),
        },
        {
            "id": "my_agenda",
            "label": "Minha Agenda de Ensaios & Shows",
            "subtitle": "Calendário unificado e escalas",
            "icon": "fa-calendar-alt",
            "url": url_for("agenda.minha_agenda"),
        },
        {
            "id": "my_fees",
            "label": "Meu Financeiro & Cachês",
            "subtitle": "Valores recebidos e pendentes",
            "icon": "fa-wallet",
            "url": url_for("bands.my_fees"),
        },
        {
            "id": "studios",
            "label": "Estúdios de Ensaio",
            "subtitle": "Buscar e reservar salas",
            "icon": "fa-building",
            "url": url_for("studios.search"),
        },
        {
            "id": "create_band",
            "label": "Criar Nova Banda",
            "subtitle": "Organizar repertório e integrantes",
            "icon": "fa-plus",
            "url": url_for("bands.create", bem_vindo=1),
        },
    ]

    return jsonify(
        {
            "ok": True,
            "bands": bands_out,
            "setlists": setlists_out,
            "cifras": cifras_out,
            "events": events_out,
            "actions": actions_out,
        }
    )


@cifras_bp.route("/minha-colecao")
@login_required
def my_library():
    user_id = session["user_id"]
    from demo_onboarding import cifra_is_demo, list_demo_cifra_ids_for_user
    from monetizacao import user_pode_compartilhar_cifras

    own = get_user_personal_cifras(user_id)
    demo_ids = set(list_demo_cifra_ids_for_user(user_id))
    for c in own:
        c["is_demo"] = str(c.get("id")) in demo_ids or cifra_is_demo(c)
    shared = list_cifras_shared_with_user(user_id)
    return render_template(
        "cifras/library.html",
        cifras=own,
        shared_cifras=shared,
        can_share=user_pode_compartilhar_cifras(user_id),
        total=len(own),
        demo_count=len(demo_ids),
    )


@cifras_bp.route("/minha-colecao/apagar-demos", methods=["POST"])
@login_required
def delete_demo_library():
    user_id = session["user_id"]
    from demo_onboarding import delete_demo_library_for_user

    n = delete_demo_library_for_user(user_id)
    if n:
        flash(
            f"{n} música{'s' if n != 1 else ''} de demonstração removida{'s' if n != 1 else ''}.",
            "success",
        )
    else:
        flash("Não havia músicas de demonstração na coleção.", "info")
    return redirect(url_for("cifras.my_library"))


@cifras_bp.route("/minha-colecao/add", methods=["GET", "POST"])
@login_required
def add_personal():
    """Adicionar música à coleção pessoal (limite no Grátis)."""
    user_id = session["user_id"]
    if request.method == "POST":
        from monetizacao import check_limite_colecao_pessoal, resposta_limite_colecao

        if not check_limite_colecao_pessoal(user_id):
            return resposta_limite_colecao()

        titulo = request.form.get("titulo", "").strip()
        artista = request.form.get("artista", "").strip()
        tom_original = request.form.get("tom_original", "C").strip()
        conteudo = request.form.get("conteudo", "").strip()
        if not titulo or not artista:
            flash("Preencha título e artista", "danger")
            return render_template("cifras/add.html", band=None, personal=True)

        cifra_json, grade_json, bpm, duracao_seg = _parse_extra_fields(request.form)
        if cifra_json is False or grade_json is False:
            return render_template("cifras/add.html", band=None, personal=True)

        conteudo, cifra_json = _prepare_conteudo_for_save(
            conteudo,
            titulo=titulo,
            artista=artista,
            tom_original=tom_original,
            cifra_json_raw=cifra_json,
        )
        referencia_json = _finalize_referencia_json(
            request.form,
            titulo=titulo,
            artista=artista,
            tom_original=tom_original,
        )
        cifra_id = create_personal_cifra(
            user_id,
            titulo,
            artista,
            tom_original,
            conteudo or "",
            cifra_json,
            grade_json,
            None,
            bpm,
            duracao_seg,
            referencia_json=referencia_json,
        )
        from demo_onboarding import count_real_personal_cifras, log_primeira_cifra_real

        log_primeira_cifra_real(user_id, source="add_personal", cifra_id=str(cifra_id))
        if count_real_personal_cifras(user_id) == 1:
            flash(f"“{titulo}” no palco — essa é a sua, não um exemplo.", "success")
            return redirect(url_for("cifras.tocar_colecao", start=cifra_id, real=1))
        flash(f"“{titulo}” salva na sua coleção.", "success")
        nxt = (request.form.get("next") or "").strip()
        if nxt == "tocar":
            return redirect(url_for("cifras.tocar_colecao", start=cifra_id, real=1))
        return redirect(url_for("cifras.view", cifra_id=cifra_id))

    welcome = request.args.get("welcome") == "1"
    return render_template("cifras/add.html", band=None, personal=True, welcome=welcome)


@cifras_bp.route("/comecar", methods=["GET", "POST"])
@login_required
def comecar():
    """Primeiro uso: uma música real → Modo Tocar. Demo é opcional."""
    user_id = session["user_id"]
    from demo_onboarding import (
        log_primeira_cifra_real,
        seed_demo_library_for_user,
        user_needs_first_real_song,
    )

    if request.args.get("exemplo") == "1":
        seed_demo_library_for_user(user_id)
        return redirect(url_for("cifras.tocar_colecao", welcome=1, demo=1))

    if request.args.get("pular") == "1":
        session["skip_comecar"] = True
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        from monetizacao import check_limite_colecao_pessoal, resposta_limite_colecao

        if not check_limite_colecao_pessoal(user_id):
            return resposta_limite_colecao()

        titulo = request.form.get("titulo", "").strip()
        artista = request.form.get("artista", "").strip()
        tom_original = request.form.get("tom_original", "C").strip() or "C"
        conteudo = request.form.get("conteudo", "").strip()
        if not titulo or not artista:
            flash("Digite título e artista — ou busque na biblioteca.", "danger")
            return render_template(
                "cifras/comecar.html", needs_real=user_needs_first_real_song(user_id)
            )
        if not conteudo:
            flash("Cole a cifra ou escolha um resultado da biblioteca.", "danger")
            return render_template(
                "cifras/comecar.html", needs_real=user_needs_first_real_song(user_id)
            )

        cifra_json, grade_json, bpm, duracao_seg = _parse_extra_fields(request.form)
        if cifra_json is False or grade_json is False:
            return render_template("cifras/comecar.html", needs_real=True)

        conteudo, cifra_json = _prepare_conteudo_for_save(
            conteudo,
            titulo=titulo,
            artista=artista,
            tom_original=tom_original,
            cifra_json_raw=cifra_json,
        )
        referencia_json = _finalize_referencia_json(
            request.form,
            titulo=titulo,
            artista=artista,
            tom_original=tom_original,
        )
        cifra_id = create_personal_cifra(
            user_id,
            titulo,
            artista,
            tom_original,
            conteudo or "",
            cifra_json,
            grade_json,
            None,
            bpm,
            duracao_seg,
            referencia_json=referencia_json,
        )
        log_primeira_cifra_real(user_id, source="comecar", cifra_id=str(cifra_id))
        flash(f"Agora é a sua: “{titulo}”.", "success")
        return redirect(url_for("cifras.tocar_colecao", start=cifra_id, real=1))

    return render_template(
        "cifras/comecar.html",
        needs_real=user_needs_first_real_song(user_id),
    )


@cifras_bp.route("/minha-colecao/comecar.json", methods=["POST"])
@login_required
def comecar_salvar_json():
    """1 toque na busca: salva na coleção e devolve a URL do palco."""
    user_id = session["user_id"]
    from demo_onboarding import log_primeira_cifra_real
    from monetizacao import check_limite_colecao_pessoal, resposta_limite_colecao

    if not check_limite_colecao_pessoal(user_id):
        return resposta_limite_colecao()

    data = request.get_json(silent=True) or {}
    titulo = (data.get("titulo") or "").strip()
    artista = (data.get("artista") or "").strip()
    if not titulo or not artista:
        return jsonify({"ok": False, "error": "Título e artista obrigatórios"}), 400
    tom_original = (data.get("tom_original") or data.get("tom") or "C").strip() or "C"
    conteudo = data.get("conteudo") or ""
    cifra_json = data.get("cifra_json")
    grade_json = data.get("grade_json")
    if cifra_json is not None and not isinstance(cifra_json, str):
        cifra_json = json.dumps(cifra_json, ensure_ascii=False)
    if grade_json is not None and not isinstance(grade_json, str):
        grade_json = json.dumps(grade_json, ensure_ascii=False)

    referencia_raw = data.get("referencia_json")
    if isinstance(referencia_raw, dict):
        referencia_raw = json.dumps(referencia_raw, ensure_ascii=False)
    referencia_json = _finalize_referencia_json(
        {"referencia_json": referencia_raw or ""},
        titulo=titulo,
        artista=artista,
        tom_original=tom_original,
    )
    conteudo, cifra_json = _prepare_conteudo_for_save(
        conteudo,
        titulo=titulo,
        artista=artista,
        tom_original=tom_original,
        cifra_json_raw=cifra_json,
    )
    bpm = data.get("bpm")
    try:
        bpm = float(bpm) if bpm not in (None, "") else None
    except (TypeError, ValueError):
        bpm = None
    duracao_seg = data.get("duracao_seg")
    try:
        duracao_seg = int(float(duracao_seg)) if duracao_seg not in (None, "") else None
    except (TypeError, ValueError):
        duracao_seg = None
    cifra_id = create_personal_cifra(
        user_id,
        titulo,
        artista,
        tom_original,
        conteudo or "",
        cifra_json,
        grade_json,
        None,
        bpm,
        duracao_seg,
        referencia_json=referencia_json,
    )
    log_primeira_cifra_real(user_id, source="comecar_json", cifra_id=str(cifra_id))
    return jsonify(
        {
            "ok": True,
            "cifra_id": cifra_id,
            "play_url": url_for("cifras.tocar_colecao", start=cifra_id, real=1),
        }
    )


@cifras_bp.route("/<cifra_id>/compartilhar", methods=["GET", "POST"])
@login_required
def share_cifra(cifra_id):
    user_id = session["user_id"]
    cifra = get_cifra(cifra_id)
    if not cifra or not user_owns_personal_cifra(cifra, user_id):
        flash("Só o dono da coleção pode compartilhar esta música.", "danger")
        return redirect(url_for("cifras.my_library"))

    from monetizacao import (
        resposta_compartilhar_cifra_paywall,
        user_pode_compartilhar_cifras,
    )

    can_share_direct = user_pode_compartilhar_cifras(user_id)

    editable_bands = []
    seen = set()
    for b in list(get_owned_bands(user_id)) + list(get_user_bands(user_id)):
        if b["id"] in seen:
            continue
        seen.add(b["id"])
        if is_band_editor(b["id"], user_id):
            editable_bands.append(b)

    if not can_share_direct and not editable_bands:
        return resposta_compartilhar_cifra_paywall()

    shares = list_cifra_shares(cifra_id)

    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        if action == "band":
            band_id = (request.form.get("band_id") or "").strip()
            band = get_band(band_id) if band_id else None
            if not band or not is_band_editor(band_id, user_id):
                flash(
                    "Escolha uma banda em que você pode editar o repertório.", "warning"
                )
                return redirect(url_for("cifras.share_cifra", cifra_id=cifra_id))
            from monetizacao import LIMITES_GRATIS, check_limite, resposta_limite_plano

            if not check_limite(band, "musica"):
                resp = resposta_limite_plano("músicas", LIMITES_GRATIS["musica"])
                if resp:
                    return resp
            new_id = copy_cifra_to_band(cifra, band_id, owner_user_id=user_id)
            bn.cifra_created(band_id, user_id, new_id, cifra["titulo"])
            flash(f"“{cifra['titulo']}” copiada para {band['name']}.", "success")
            return redirect(url_for("cifras.view", cifra_id=new_id))

        if action == "user":
            if not can_share_direct:
                return resposta_compartilhar_cifra_paywall()
            ident = (request.form.get("user_login") or "").strip()
            target = get_user_by_login(ident) if ident else None
            if not target:
                flash(
                    "Usuário não encontrado (use e-mail ou username cadastrado).",
                    "warning",
                )
                return redirect(url_for("cifras.share_cifra", cifra_id=cifra_id))
            if str(target["id"]) == str(user_id):
                flash("Não dá para compartilhar consigo mesmo.", "warning")
                return redirect(url_for("cifras.share_cifra", cifra_id=cifra_id))
            if share_cifra_with_user(cifra_id, target["id"], user_id):
                flash(f"Compartilhada com {user_display_name(target)}.", "success")
            else:
                flash("Já estava compartilhada com essa pessoa.", "info")
            return redirect(url_for("cifras.share_cifra", cifra_id=cifra_id))

        if action == "unshare":
            other_id = (request.form.get("user_id") or "").strip()
            if other_id and unshare_cifra_with_user(cifra_id, other_id):
                flash("Acesso removido.", "success")
            return redirect(url_for("cifras.share_cifra", cifra_id=cifra_id))

    return render_template(
        "cifras/share.html",
        cifra=cifra,
        bands=editable_bands,
        shares=shares,
        user_display_name=user_display_name,
    )


@cifras_bp.route("/band/<band_id>")
@login_required
def list_by_band(band_id):
    user_id = session["user_id"]
    band = get_band(band_id)

    if not band or not is_band_member(band_id, user_id):
        flash("Sem acesso a essa banda", "danger")
        return redirect(url_for("dashboard"))

    cifras = get_band_cifras(band_id)
    return render_template(
        "cifras/list.html",
        band=band,
        cifras=cifras,
        is_member=True,
        can_edit=is_band_editor(band_id, user_id),
        is_admin=is_band_admin(band_id, user_id),
    )


@cifras_bp.route("/<cifra_id>")
@login_required
def view(cifra_id):
    user_id = session["user_id"]
    cifra = get_cifra(cifra_id)

    if not cifra:
        flash("Cifra não encontrada", "danger")
        return redirect(url_for("dashboard"))

    if not user_can_access_cifra(cifra, user_id):
        flash("Sem acesso", "danger")
        return redirect(url_for("dashboard"))

    personal = cifra_is_personal(cifra)
    band = get_band(cifra["band_id"]) if cifra.get("band_id") else None

    from cifra_user_draft import draft_differs_from_band, merge_cifra_with_draft

    draft = get_cifra_user_draft(cifra_id, user_id) if band else None
    viewing_personal = request.args.get("versao") == "minha" and draft
    display_source = merge_cifra_with_draft(cifra, draft) if viewing_personal else cifra
    has_personal_draft = bool(draft and draft_differs_from_band(draft, cifra))

    vocalists = get_band_vocalists(band["id"]) if band else []
    active_vocalist_id = (
        get_active_vocalist_id(band["id"], vocalists=vocalists) if band else None
    )
    active_vocalist = (
        next((v for v in vocalists if v.get("id") == active_vocalist_id), None)
        if active_vocalist_id
        else None
    )
    vocalist_name = (
        vocalist_entry_display_name(active_vocalist) if active_vocalist else None
    )
    vocalist_linked = bool(active_vocalist and active_vocalist.get("user_id"))

    transpositions = get_transposition_options(display_source["tom_original"])
    current_transpose = resolve_cifra_transpose(
        cifra_id,
        display_source["tom_original"],
        cifra=cifra,
        vocalist_id=active_vocalist_id,
    )
    display_key = key_at_transpose(display_source["tom_original"], current_transpose)

    display_source = _cifra_for_display(display_source)
    conteudo = sanitize_tab_html_artifacts(display_source["conteudo"] or "")
    if current_transpose != 0:
        conteudo = pychord_transpose_text(
            conteudo, current_transpose, display_source["tom_original"]
        )
    conteudo = format_text_chords_br(
        conteudo, key_at_transpose(display_source["tom_original"], current_transpose)
    )

    cifra_data = _load_best_structured_cifra(display_source, current_transpose)
    grade_data = _load_display_grade_data(display_source, current_transpose)
    leadsheet_document = _load_display_leadsheet(display_source, current_transpose)

    grouped_cifra = _group_cifra_data(cifra_data) if cifra_data else None
    conteudo_html = None
    if grouped_cifra:
        conteudo_html = render_grouped_cifra_html(grouped_cifra)
    elif (conteudo or "").strip():
        conteudo_html = highlight_chords_play_html(conteudo)
    owns_personal = user_owns_personal_cifra(cifra, user_id)
    if band:
        setlist = get_band_cifras(cifra["band_id"])
    elif owns_personal:
        setlist = get_user_personal_cifras(user_id)
    else:
        setlist = [cifra]
    cifra_index = next((i for i, c in enumerate(setlist) if c["id"] == cifra_id), 0)
    prev_cifra = setlist[cifra_index - 1] if cifra_index > 0 else None
    next_cifra = setlist[cifra_index + 1] if cifra_index < len(setlist) - 1 else None

    from chordsheet_bridge import cifra_has_chordsheet
    from monetizacao import user_pode_compartilhar_cifras
    from setlist_public import lyrics_from_cifra

    active_tab = (request.args.get("tab") or "cifra").strip().lower()
    if active_tab not in ("cifra", "chordsheet", "letra"):
        active_tab = "cifra"

    is_editor_band = bool(band and is_band_editor(band["id"], user_id))
    can_edit = is_editor_band if band else owns_personal
    return render_template(
        "cifras/view.html",
        cifra=display_source,
        band=band,
        personal=personal,
        is_owner=owns_personal,
        can_share=owns_personal,
        share_unlocked=user_pode_compartilhar_cifras(user_id),
        conteudo=conteudo,
        conteudo_html=conteudo_html,
        cifra_data=cifra_data,
        grade_data=grade_data,
        leadsheet_document=leadsheet_document,
        has_chordsheet=cifra_has_chordsheet(display_source) or bool(leadsheet_document),
        grouped_cifra=grouped_cifra,
        lyrics_plain=lyrics_from_cifra(display_source, vocalist_id=active_vocalist_id),
        active_tab=active_tab,
        transpositions=transpositions,
        current_transpose=current_transpose,
        display_key=display_key,
        setlist=setlist,
        cifra_index=cifra_index,
        prev_cifra=prev_cifra,
        next_cifra=next_cifra,
        vocalists=vocalists,
        active_vocalist_id=active_vocalist_id,
        vocalist_name=vocalist_name,
        vocalist_linked=vocalist_linked,
        is_admin=bool(band and is_band_admin(band["id"], user_id)),
        is_member=bool(band),
        can_edit=can_edit,
        viewing_personal=viewing_personal,
        has_personal_draft=has_personal_draft,
        can_publish_draft=is_editor_band,
        **_referencia_context(cifra),
    )


def render_play_mode(
    setlist,
    band,
    all_cifras,
    start_idx=0,
    is_virtual=False,
    exit_url=None,
    event_context=None,
):
    """Renderiza o modo tocar (mesmo layout para banda e setlist)."""
    from flask import current_app
    from flask import request as _req

    user_id = session.get("user_id")
    vocalists = []
    active_vocalist_id = None
    vocalist_name = None
    sl_id = None if is_virtual or not setlist else setlist.get("id")
    if band:
        try:
            vocalists = get_band_vocalists(band["id"]) or []
            active_vocalist_id = get_active_vocalist_id(
                band["id"], setlist_id=sl_id, vocalists=vocalists
            )
            active_v = (
                next((v for v in vocalists if v.get("id") == active_vocalist_id), None)
                if active_vocalist_id
                else None
            )
            vocalist_name = (
                vocalist_entry_display_name(active_v) or None if active_v else None
            )
        except Exception:
            current_app.logger.exception("Vocalistas do Modo Tocar indisponíveis")
    can_edit = False
    try:
        can_edit = bool(band and user_id and is_band_editor(band["id"], user_id))
    except Exception:
        can_edit = False
    play_state_url = None
    offline_pack_url = None
    offline_unlocked = False
    play_notes_url_tpl = None
    if band and band.get("id"):
        from monetizacao import pode_offline_pack

        try:
            offline_unlocked = pode_offline_pack(band["id"])
        except Exception:
            offline_unlocked = False

        try:
            play_state_url = _safe_url_for(
                "realtime.set_play_state", band_id=band["id"]
            )
            if setlist and not is_virtual and setlist.get("id"):
                offline_pack_url = _safe_url_for(
                    "setlists.offline_pack", setlist_id=setlist["id"]
                )
                play_notes_url_tpl = _safe_url_for(
                    "setlists.set_cifra_play_notes",
                    setlist_id=setlist["id"],
                    cifra_id="__ID__",
                )
            else:
                offline_pack_url = _safe_url_for(
                    "cifras.offline_pack", band_id=band["id"]
                )
                play_notes_url_tpl = _safe_url_for(
                    "cifras.save_cifra_play_notes", cifra_id="__ID__"
                )
        except Exception:
            current_app.logger.exception("URLs auxiliares do Modo Tocar indisponíveis")
    public_letras_url = None
    if setlist and not is_virtual and setlist.get("public_share_enabled"):
        share_token = (setlist.get("public_share_token") or "").strip()
        if share_token:
            try:
                from setlist_public import public_share_urls

                public_letras_url = public_share_urls(share_token)["letras"]
            except Exception:
                public_letras_url = None
    band_invite_url = None
    share_band_name = band["name"] if band else ""
    if band and can_edit and band.get("id"):
        try:
            from band_invites import make_band_invite_token
            from security import external_url_for

            band_invite_url = external_url_for(
                "auth.convite",
                token=make_band_invite_token(band["id"]),
            )
        except Exception:
            band_invite_url = None
    elif user_id:
        try:
            from db import get_owned_bands as _owned
            from db import is_band_editor as _editor

            owned = _owned(user_id) or []
            if owned and _editor(owned[0]["id"], user_id):
                from band_invites import make_band_invite_token
                from security import external_url_for

                band_invite_url = external_url_for(
                    "auth.convite",
                    token=make_band_invite_token(owned[0]["id"]),
                )
                share_band_name = owned[0].get("name") or share_band_name
        except Exception:
            pass

    from demo_onboarding import log_play_mode_real, play_list_is_demo_only

    demo_only = True
    play_mode_real_event_id = ""
    try:
        demo_only = play_list_is_demo_only(all_cifras)
        if user_id and not demo_only:
            play_mode_real_event_id = (
                log_play_mode_real(user_id, source="play_render") or ""
            )
    except Exception:
        current_app.logger.exception("Telemetria do Modo Tocar falhou")

    share_song = ""
    if all_cifras:
        idx = min(max(int(start_idx or 0), 0), len(all_cifras) - 1)
        share_song = (all_cifras[idx].get("titulo") or "").strip()

    gorjeta_url = None
    gorjeta_live_url = None
    gorjeta_total = 0.0
    gorjeta_requests_count = 0
    if (
        band
        and int(band.get("gorjeta_enabled") or 0)
        and int(
            band.get("gorjeta_show_play")
            if band.get("gorjeta_show_play") is not None
            else 1
        )
    ):
        try:
            from config import app_now_str
            from db import count_song_requests, sum_band_gorjetas
            from gorjeta_service import banda_gorjeta_pronta

            if banda_gorjeta_pronta(band) and band.get("gorjeta_slug"):
                event_id = (event_context or {}).get("id") if event_context else None
                setlist_q = None if is_virtual or not setlist else setlist.get("id")
                tip_kw = {"slug": band["gorjeta_slug"]}
                if event_id:
                    tip_kw["event"] = event_id
                if setlist_q:
                    tip_kw["setlist"] = setlist_q
                gorjeta_url = _safe_url_for("gorjeta.publica", **tip_kw)
                if event_id:
                    gorjeta_live_url = _safe_url_for(
                        "gorjeta.live_json", band_id=band["id"], event_id=event_id
                    )
                    gorjeta_total = sum_band_gorjetas(band["id"], event_id=event_id)
                    gorjeta_requests_count = count_song_requests(
                        band["id"], event_id=event_id
                    )
                else:
                    today = app_now_str()[:10]
                    live_base = _safe_url_for("gorjeta.live_json", band_id=band["id"])
                    gorjeta_live_url = (
                        f"{live_base}?from={today}&to={today}" if live_base else None
                    )
                    gorjeta_total = sum_band_gorjetas(
                        band["id"], from_date=today, to_date=today
                    )
                    gorjeta_requests_count = count_song_requests(band["id"])
        except Exception:
            current_app.logger.exception("Gorjetas no Modo Tocar indisponíveis")

    try:
        play_json = play_cifras_json_b64_for_client(
            all_cifras,
            setlist_id=sl_id,
            is_virtual=is_virtual,
        )
    except Exception:
        current_app.logger.exception("Falha ao serializar cifras do Modo Tocar")
        play_json = ""

    real_song_url = None
    if user_id:
        real_song_url = _safe_url_for("cifras.comecar")

    show_play_csat = False
    show_play_pwa = False
    try:
        show_play_csat = _should_show_play_csat(user_id) and not demo_only
        show_play_pwa = _should_show_play_pwa(user_id) and not demo_only
    except Exception:
        pass

    start_versao = (_req.args.get("versao") or "").strip().lower()
    play_target_key = session.get(PLAY_TARGET_KEY_SESSION) or ""
    play_features_json, play_boot_json = _build_play_boot_configs(
        setlist=setlist,
        band=band,
        all_cifras=all_cifras,
        start_idx=start_idx,
        is_virtual=is_virtual,
        exit_url=exit_url,
        event_context=event_context,
        play_state_url=play_state_url,
        offline_pack_url=offline_pack_url,
        play_notes_url_tpl=play_notes_url_tpl,
        can_edit=can_edit,
        user_id=user_id,
        vocalists=vocalists,
        active_vocalist_id=active_vocalist_id,
        vocalist_name=vocalist_name,
        play_target_key=play_target_key,
        start_versao=start_versao,
        public_letras_url=public_letras_url,
        band_invite_url=band_invite_url,
        show_play_csat=show_play_csat,
        show_play_pwa=show_play_pwa,
        show_real_song_cta=demo_only,
        real_song_url=real_song_url,
        auto_follow_leader=bool(event_context),
    )

    return render_template(
        "cifras/play_mode.html",
        setlist=setlist,
        band=band,
        all_cifras=all_cifras,
        play_cifras_json=play_json,
        play_features_json=play_features_json,
        play_boot_json=play_boot_json,
        start_idx=start_idx,
        is_virtual=is_virtual,
        exit_url=exit_url,
        vocalists=vocalists,
        active_vocalist_id=active_vocalist_id,
        vocalist_name=vocalist_name,
        can_edit=can_edit,
        play_target_key=play_target_key,
        start_versao=start_versao,
        event_context=event_context,
        play_state_url=play_state_url,
        offline_pack_url=offline_pack_url,
        offline_unlocked=offline_unlocked,
        play_notes_url_tpl=play_notes_url_tpl,
        user_id=user_id,
        auto_follow_leader=bool(event_context),
        public_letras_url=public_letras_url,
        band_invite_url=band_invite_url,
        share_band_name=share_band_name,
        share_song_title=share_song,
        show_play_csat=show_play_csat,
        show_play_pwa=show_play_pwa,
        show_real_song_cta=demo_only,
        real_song_url=real_song_url,
        play_mode_real_event_id=play_mode_real_event_id,
        gorjeta_url=gorjeta_url,
        gorjeta_live_url=gorjeta_live_url,
        gorjeta_total=gorjeta_total,
        gorjeta_requests_count=gorjeta_requests_count,
        song_request_status_url=(
            _safe_url_for(
                "gorjeta.pedido_status", band_id=band["id"], request_id="__ID__"
            )
            if band
            else None
        ),
    )


def _should_show_play_csat(user_id: str | None) -> bool:
    if not user_id:
        return False
    from db import get_owned_bands, get_user, get_user_bands
    from demo_onboarding import count_real_personal_cifras

    u = get_user(user_id) or {}
    if u.get("play_csat_submitted_at"):
        return False
    # Evita interromper a 1ª abertura logo após o cadastro antes de ter repertório ou banda
    has_band = bool(get_owned_bands(user_id) or get_user_bands(user_id))
    return has_band or count_real_personal_cifras(user_id) >= 2


def _should_show_play_pwa(user_id: str | None) -> bool:
    if not user_id:
        return False
    try:
        from db import user_should_see_pwa_prompt

        return user_should_see_pwa_prompt(user_id)
    except Exception:
        return False


@cifras_bp.route("/band/<band_id>/tocar")
@login_required
def tocar_band(band_id):
    """Modo tocar usando todas as cifras da banda como setlist virtual."""
    from flask import current_app

    user_id = session["user_id"]
    band = get_band(band_id)

    if not band or not is_band_member(band_id, user_id):
        flash("Sem acesso a essa banda", "danger")
        return redirect(url_for("dashboard"))

    from monetizacao import pode_modo_tocar_banda, resposta_modo_tocar_paywall

    if not pode_modo_tocar_banda(band_id):
        return resposta_modo_tocar_paywall(contexto="banda")

    try:
        from db import mark_user_play_mode_used
        from product_funnel import log_funnel_step

        mark_user_play_mode_used(user_id)
        log_funnel_step(user_id, "play_mode")
    except Exception:
        current_app.logger.exception("Telemetria pré-tocar falhou (banda)")

    try:
        from demo_onboarding import maybe_start_trial_on_value

        started = maybe_start_trial_on_value(user_id, reason="play_mode")
        if started:
            flash(
                "Trial Pro de 30 dias ativado — PDF e limites liberados nesta banda.",
                "info",
            )
    except Exception:
        pass

    all_cifras = _enrich_cifras_batch(
        get_band_cifras(band_id),
        band_id=band_id,
        user_id=user_id,
        skip_errors=True,
    )
    if not all_cifras:
        flash("Esta banda ainda não tem cifras tocáveis.", "warning")
        return redirect(url_for("bands.view", band_id=band_id))

    start_id = request.args.get("start")
    start_idx = 0
    if start_id:
        for i, c in enumerate(all_cifras):
            if str(c["id"]) == str(start_id):
                start_idx = i
                break

    virtual_setlist = {
        "id": None,
        "band_id": band_id,
        "name": f"Cifras de {band['name']}",
    }
    try:
        return render_play_mode(
            virtual_setlist, band, all_cifras, start_idx=start_idx, is_virtual=True
        )
    except Exception:
        current_app.logger.exception("Modo Tocar falhou (banda=%s)", band_id)
        flash("Não foi possível abrir o Modo Tocar. Tente de novo.", "danger")
        return redirect(url_for("bands.view", band_id=band_id))


@cifras_bp.route("/minha-colecao/tocar")
@login_required
def tocar_colecao():
    """Modo Tocar da coleção pessoal — demo livre; 1 aha real; depois Individual."""
    from flask import current_app

    user_id = session["user_id"]

    all_cifras = _enrich_cifras_batch(
        get_user_personal_cifras(user_id),
        user_id=user_id,
        skip_errors=True,
    )
    if not all_cifras:
        flash("Adicione uma música à sua coleção para abrir o Modo Tocar.", "warning")
        return redirect(url_for("cifras.comecar"))

    from monetizacao import pode_modo_tocar_colecao, resposta_modo_tocar_paywall

    if not pode_modo_tocar_colecao(user_id, all_cifras):
        return resposta_modo_tocar_paywall(contexto="colecao")

    try:
        from db import mark_user_play_mode_used
        from demo_onboarding import maybe_start_trial_on_value, play_list_is_demo_only
        from product_funnel import log_funnel_step

        log_funnel_step(user_id, "play_mode")
        demo_only = play_list_is_demo_only(all_cifras)
        if not demo_only:
            mark_user_play_mode_used(user_id)
            try:
                started = maybe_start_trial_on_value(
                    user_id, reason="play_mode_colecao"
                )
                if started:
                    flash("Trial Pro de 30 dias ativado na sua banda.", "info")
            except Exception:
                pass
    except Exception:
        current_app.logger.exception("Telemetria pré-tocar falhou (coleção)")

    start_id = request.args.get("start")
    start_idx = 0
    if start_id:
        for i, c in enumerate(all_cifras):
            if str(c["id"]) == str(start_id):
                start_idx = i
                break

    virtual_setlist = {"id": None, "band_id": None, "name": "Minha coleção"}
    try:
        return render_play_mode(
            virtual_setlist,
            None,
            all_cifras,
            start_idx=start_idx,
            is_virtual=True,
            exit_url=url_for("cifras.my_library"),
        )
    except Exception:
        current_app.logger.exception("Modo Tocar falhou (coleção)")
        flash("Não foi possível abrir o Modo Tocar. Tente de novo.", "danger")
        return redirect(url_for("cifras.my_library"))


@cifras_bp.route("/band/<band_id>/add", methods=["GET", "POST"])
@login_required
def add(band_id):
    user_id = session["user_id"]
    band = get_band(band_id)

    if not band or not is_band_editor(band_id, user_id):
        flash("Sem permissão", "danger")
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        titulo = request.form.get("titulo", "").strip()
        artista = request.form.get("artista", "").strip()
        tom_original = request.form.get("tom_original", "C").strip()
        conteudo = request.form.get("conteudo", "").strip()
        if not titulo or not artista:
            flash("Preencha título e artista", "danger")
            return render_template("cifras/add.html", band=band)

        from monetizacao import LIMITES_GRATIS, check_limite, resposta_limite_plano

        if not check_limite(band, "musica"):
            resp = resposta_limite_plano("músicas", LIMITES_GRATIS["musica"])
            if resp:
                return resp

        cifras_antes = count_band_cifras(band_id)
        cifra_json, grade_json, bpm, duracao_seg = _parse_extra_fields(request.form)
        if cifra_json is False or grade_json is False:
            return render_template("cifras/add.html", band=band)

        conteudo, cifra_json = _prepare_conteudo_for_save(
            conteudo,
            titulo=titulo,
            artista=artista,
            tom_original=tom_original,
            cifra_json_raw=cifra_json,
        )

        referencia_json = _finalize_referencia_json(
            request.form,
            titulo=titulo,
            artista=artista,
            tom_original=tom_original,
        )

        cifra_id = create_cifra(
            titulo,
            artista,
            tom_original,
            conteudo or "",
            band_id,
            cifra_json,
            grade_json,
            None,
            bpm,
            duracao_seg,
            referencia_json=referencia_json,
        )
        if cifras_antes == 0:
            from google_ads import mark_funnel_event
            from product_funnel import log_funnel_step

            mark_funnel_event("primeira_cifra")
            log_funnel_step(user_id, "primeira_cifra")
        bn.cifra_created(band_id, user_id, cifra_id, titulo)
        flash(f'Cifra "{titulo}" adicionada!', "success")
        return redirect(url_for("cifras.view", cifra_id=cifra_id))

    welcome = request.args.get("welcome") == "1"
    return render_template("cifras/add.html", band=band, welcome=welcome)


def _edit_page_context(cifra, band, active_tab=None, user_id=None):
    from chordsheet.examples import EXAMPLES
    from chordsheet_bridge import load_editor_initial
    from cifra_user_draft import draft_differs_from_band, merge_cifra_with_draft
    from setlist_public import lyrics_from_cifra

    tab = (active_tab or request.args.get("tab") or "cifra").strip().lower()
    if tab not in ("cifra", "chordsheet", "letra"):
        tab = "cifra"
    draft = get_cifra_user_draft(cifra["id"], user_id) if (user_id and band) else None
    display_cifra = merge_cifra_with_draft(cifra, draft) if draft else cifra
    initial = load_editor_initial(display_cifra, user_id=user_id)
    examples_public = {
        key: {
            "title": ex.get("title", key),
            "meta": ex.get("meta") or {},
            "source": ex.get("source") or "",
        }
        for key, ex in EXAMPLES.items()
    }
    return {
        "cifra": _cifra_for_display(display_cifra),
        "band": band,
        "active_tab": tab,
        "lyrics_plain": lyrics_from_cifra(display_cifra),
        "chordsheet_initial": initial,
        "chordsheet_examples": examples_public,
        "has_personal_draft": bool(
            draft and band and draft_differs_from_band(draft, cifra)
        ),
        "can_publish_draft": bool(
            band and user_id and is_band_editor(band["id"], user_id)
        ),
        "personal": bool(band is None),
        **_referencia_context(cifra),
    }


@cifras_bp.route("/<cifra_id>/edit", methods=["GET", "POST"])
@login_required
def edit(cifra_id):
    user_id = session["user_id"]
    cifra = get_cifra(cifra_id)

    if not cifra:
        flash("Cifra não encontrada", "danger")
        return redirect(url_for("dashboard"))

    band = get_band(cifra["band_id"]) if cifra.get("band_id") else None

    if not user_can_edit_cifra(cifra, user_id):
        flash("Sem permissão", "danger")
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        titulo = request.form.get("titulo", "").strip() or cifra["titulo"]
        artista = request.form.get("artista", "").strip() or cifra["artista"]
        tom_original = request.form.get("tom_original", cifra["tom_original"]).strip()
        conteudo = request.form.get("conteudo", "").strip() or cifra["conteudo"]
        if not titulo or not artista:
            flash("Preencha título e artista", "danger")
            cifra["titulo"] = titulo
            cifra["artista"] = artista
            cifra["tom_original"] = tom_original
            cifra["conteudo"] = conteudo
            return render_template(
                "cifras/edit.html", **_edit_page_context(cifra, band, user_id=user_id)
            )

        cifra_json_new, grade_json_new, bpm, duracao_seg = _parse_extra_fields(
            request.form
        )
        if cifra_json_new is False or grade_json_new is False:
            return render_template(
                "cifras/edit.html", **_edit_page_context(cifra, band, user_id=user_id)
            )

        # Mantém valores existentes se nada novo foi enviado
        cifra_json = (
            cifra_json_new if cifra_json_new is not None else cifra.get("cifra_json")
        )
        grade_json = (
            grade_json_new if grade_json_new is not None else cifra.get("grade_json")
        )
        leadsheet_json = cifra.get("leadsheet_json")
        if grade_json_new:
            try:
                parsed_g = json.loads(grade_json_new)
                if is_leadsheet_document(parsed_g):
                    leadsheet_json = grade_json_new
                    flat = leadsheet_to_grade_flat(parsed_g)
                    grade_json = (
                        json.dumps(flat, ensure_ascii=False) if flat else grade_json_new
                    )
                    song = parsed_g.get("song") or {}
                    audio = parsed_g.get("audio") or {}
                    if song.get("tempo_bpm") is not None:
                        bpm = song["tempo_bpm"]
                    if audio.get("duration_seconds") is not None:
                        duracao_seg = int(audio["duration_seconds"])
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        if bpm is None:
            bpm = cifra.get("bpm")
        if duracao_seg is None:
            duracao_seg = cifra.get("duracao_seg")

        conteudo, cifra_json = _prepare_conteudo_for_save(
            conteudo,
            titulo=titulo,
            artista=artista,
            tom_original=tom_original,
            cifra_json_raw=cifra_json,
        )

        update_cifra(
            cifra_id,
            titulo,
            artista,
            tom_original,
            conteudo,
            cifra_json,
            grade_json,
            leadsheet_json,
            bpm,
            duracao_seg,
        )

        referencia_json = _finalize_referencia_json(
            request.form,
            titulo=titulo,
            artista=artista,
            tom_original=tom_original,
        )
        if referencia_json:
            update_cifra_referencia(cifra_id, referencia_json)

        if cifra.get("band_id"):
            bn.cifra_updated(cifra["band_id"], user_id, cifra_id, titulo)
            _notify_band_realtime(
                cifra["band_id"], "cifra_updated", cifra_id=cifra_id, titulo=titulo
            )
        flash("Cifra atualizada!", "success")
        return redirect(url_for("cifras.view", cifra_id=cifra_id))

    return render_template(
        "cifras/edit.html", **_edit_page_context(cifra, band, user_id=user_id)
    )


@cifras_bp.route("/<cifra_id>/restaurar-referencia", methods=["POST"])
@login_required
def restaurar_referencia(cifra_id):
    user_id = session["user_id"]
    cifra = get_cifra(cifra_id)
    if not cifra:
        flash("Cifra não encontrada", "danger")
        return redirect(url_for("dashboard"))
    if not is_band_editor(cifra["band_id"], user_id):
        flash("Sem permissão", "danger")
        return redirect(url_for("dashboard"))

    from cifra_referencia import parse_referencia

    if not parse_referencia(cifra):
        flash("Esta cifra não tem versão de referência salva.", "warning")
        return redirect(url_for("cifras.edit", cifra_id=cifra_id))

    if not restore_cifra_from_referencia(cifra_id):
        flash("Não foi possível restaurar a cifra de referência.", "danger")
        return redirect(url_for("cifras.edit", cifra_id=cifra_id))

    bn.cifra_updated(cifra["band_id"], user_id, cifra_id, cifra["titulo"])
    _notify_band_realtime(
        cifra["band_id"], "cifra_updated", cifra_id=cifra_id, titulo=cifra["titulo"]
    )
    flash(
        "Cifra restaurada para a versão da biblioteca. As alterações da banda foram descartadas.",
        "success",
    )
    return redirect(url_for("cifras.edit", cifra_id=cifra_id, tab="cifra"))


@cifras_bp.route("/<cifra_id>/delete", methods=["POST"])
@login_required
def delete(cifra_id):
    user_id = session["user_id"]
    cifra = get_cifra(cifra_id)

    if not cifra:
        flash("Cifra não encontrada", "danger")
        return redirect(url_for("dashboard"))

    if not user_can_edit_cifra(cifra, user_id):
        flash("Sem permissão", "danger")
        return redirect(url_for("cifras.view", cifra_id=cifra_id))

    titulo = cifra["titulo"]
    band_id = cifra.get("band_id")
    delete_cifra(cifra_id)
    if band_id:
        bn.cifra_deleted(band_id, user_id, titulo)
        _notify_band_realtime(
            band_id, "cifra_deleted", cifra_id=cifra_id, titulo=titulo
        )
        flash("Cifra deletada", "success")
        return redirect(url_for("cifras.list_by_band", band_id=band_id))
    flash("Música removida da coleção.", "success")
    return redirect(url_for("cifras.my_library"))


@cifras_bp.route("/<cifra_id>/transpose", methods=["POST"])
@login_required
def save_transpose(cifra_id):
    """Salva transposição para o cantor(a) da banda (ou tom único se não houver cantor)."""
    cifra = get_cifra(cifra_id)
    if not cifra or not is_band_member(cifra["band_id"], session["user_id"]):
        return jsonify({"ok": False, "error": "Sem acesso"}), 403
    data = request.get_json(silent=True) or {}
    try:
        semitones = normalize_transpose_semitones(int(data.get("semitones", 0)))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Valor de semitons inválido"}), 400
    band_id = cifra["band_id"]
    vid = get_active_vocalist_id(band_id, data.get("vocalist_id"))
    set_cifra_transpose_semitones(cifra_id, semitones, vocalist_id=vid)
    tom = cifra.get("tom_original") or ""
    if semitones:
        session[PLAY_TARGET_KEY_SESSION] = key_at_transpose(tom, semitones)
    else:
        session.pop(PLAY_TARGET_KEY_SESSION, None)
    session.modified = True
    v = get_band_vocalist(vid) if vid else None
    vname = vocalist_entry_display_name(v) if v else None
    return jsonify(
        {
            "ok": True,
            "semitones": semitones,
            "display_key": key_at_transpose(tom, semitones),
            "vocalist_id": vid,
            "vocalist_name": vname,
        }
    )


@cifras_bp.route("/<cifra_id>/transpose", methods=["GET"])
@login_required
def get_transposed(cifra_id):
    """API para obter cifra transposta via AJAX.

    Suporta:
    - ?html=1 para HTML destacado (conteudo)
    - ?structured=1 para retornar cifra_json transposta
    - ?grade=1 para retornar grade_json transposta
    - ?lyrics=1 para letra sem acordes (transposta)
    """
    user_id = session["user_id"]
    cifra = get_cifra(cifra_id)

    if not cifra or not is_band_member(cifra["band_id"], user_id):
        return jsonify({"error": "Sem acesso"}), 403

    cifra = _effective_cifra_for_versao(cifra, user_id, request.args.get("versao"))

    semitones = request.args.get("semitones", 0, type=int)
    want_html = request.args.get("html", "0") == "1"
    want_structured = request.args.get("structured", "0") == "1"
    want_grade = request.args.get("grade", "0") == "1"
    want_lyrics = request.args.get("lyrics", "0") == "1"
    want_nashville = request.args.get("nashville", "").lower() in ("1", "true", "yes")

    raw = sanitize_tab_html_artifacts(cifra["conteudo"] or "")
    transposed = (
        pychord_transpose_text(raw, semitones, cifra["tom_original"])
        if semitones
        else raw
    )
    transposed = format_text_chords_br(
        transposed, key_at_transpose(cifra["tom_original"], semitones)
    )

    display_key = key_at_transpose(cifra["tom_original"], semitones)
    nashville_key = display_key if want_nashville else None

    payload = {
        "tom_original": cifra["tom_original"],
        "semitones": semitones,
        "display_key": display_key,
        "nashville": bool(want_nashville),
    }
    structured_data = None
    if want_html or want_structured:
        structured_data = _load_best_structured_cifra(cifra, semitones)

    if want_html:
        grouped = _group_cifra_data(structured_data) if structured_data else None
        if grouped:
            payload["html"] = render_grouped_cifra_html(
                grouped, nashville_key=nashville_key
            )
        else:
            payload["html"] = highlight_chords_play_html(
                transposed, nashville_key=nashville_key
            )
    else:
        payload["conteudo"] = transposed

    if want_structured:
        payload["cifra_data"] = structured_data

    if want_grade:
        payload["grade_data"] = _load_display_grade_data(cifra, semitones) or []
        leadsheet = _load_display_leadsheet(cifra, semitones)
        if leadsheet:
            payload["leadsheet"] = leadsheet

    if want_lyrics:
        payload["lyrics_plain"] = _lyrics_at_semitones(cifra, semitones)

    return jsonify(payload)


@cifras_bp.route("/<cifra_id>/chordsheet/render", methods=["GET"])
@login_required
def chordsheet_render(cifra_id):
    """Renderiza chord sheet (módulo chordsheet) em HTML para play mode e visualização."""
    from chordsheet_bridge import render_cifra_chordsheet_html

    user_id = session["user_id"]
    cifra = get_cifra(cifra_id)
    if not cifra or not is_band_member(cifra["band_id"], user_id):
        return jsonify({"ok": False, "error": "Sem acesso"}), 403

    cifra = _effective_cifra_for_versao(cifra, user_id, request.args.get("versao"))

    semitones = normalize_transpose_semitones(
        request.args.get("semitones", 0, type=int)
    )
    display_key = key_at_transpose(cifra["tom_original"], semitones)
    nashville = request.args.get("nashville", "").lower() in ("1", "true", "yes")
    html = render_cifra_chordsheet_html(
        cifra,
        semitones=semitones,
        display_key=display_key,
        viewer_user_id=user_id,
        nashville=nashville,
    )
    if not html:
        return jsonify({"ok": False, "error": "Grade harmônica indisponível"}), 404
    return jsonify({"ok": True, "html": html, "display_key": display_key})


@cifras_bp.route("/chord-info", methods=["GET"])
@login_required
def chord_info():
    """Retorna notas, posições e escalas para diagramas (API v1)."""
    from chord_diagram.api_service import fetch_progression_for_modal

    symbol = request.args.get("symbol", "").strip()
    instrument = request.args.get("instrument", "violao")
    key_ctx = request.args.get("key")
    payload = fetch_progression_for_modal(
        symbol, instrument=instrument, key_context=key_ctx
    )
    if payload.get("error") and not payload.get("chords"):
        return jsonify(payload), 400
    return jsonify(payload)


# ── LeadSheet (substitui grade harmônica) ───────────────────────────────────


@cifras_bp.route("/<cifra_id>/leadsheet")
@login_required
def leadsheet_editor(cifra_id):
    """Redireciona para edição unificada na aba Chord Sheet."""
    user_id = session["user_id"]
    cifra = get_cifra(cifra_id)
    if not cifra:
        flash("Cifra não encontrada", "danger")
        return redirect(url_for("dashboard"))
    if not is_band_editor(cifra["band_id"], user_id):
        flash("Sem permissão", "danger")
        return redirect(url_for("dashboard"))
    return redirect(url_for("cifras.edit", cifra_id=cifra_id, tab="chordsheet"))


@cifras_bp.route("/<cifra_id>/chordsheet/api/render", methods=["POST"])
@login_required
def chordsheet_api_render(cifra_id):
    from chordsheet.parser import parse_chart
    from chordsheet.render import render_chart_html
    from chordsheet_bridge import apply_chart_cifra_spelling
    from util import normalize_tom_label

    cifra = get_cifra(cifra_id)
    if not cifra or not is_band_member(cifra["band_id"], session["user_id"]):
        return jsonify({"ok": False, "error": "Sem acesso"}), 403
    data = request.get_json(force=True, silent=True) or {}
    try:
        meta = data.get("meta") or {}
        spell_key = normalize_tom_label(
            meta.get("key") or cifra.get("tom_original") or ""
        )
        chart = parse_chart(
            data.get("source", ""),
            meta=meta,
            prefs=data.get("prefs") or {},
        )
        if spell_key:
            apply_chart_cifra_spelling(chart, spell_key)
        html = render_chart_html(chart)
        return jsonify({"ok": True, "html": html, "bar_count": len(chart.bars)})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@cifras_bp.route("/<cifra_id>/chordsheet/api/transpose", methods=["POST"])
@login_required
def chordsheet_api_transpose(cifra_id):
    from dataclasses import asdict

    from chordsheet.parser import parse_chart
    from chordsheet.private_notes import merge_private_notes, split_private_notes
    from chordsheet.transpose import transpose_chart
    from chordsheet_bridge import apply_chart_cifra_spelling
    from util import (
        key_at_transpose,
        normalize_tom_label,
        normalize_transpose_semitones,
    )

    cifra = get_cifra(cifra_id)
    if not cifra or not is_band_editor(cifra["band_id"], session["user_id"]):
        return jsonify({"ok": False, "error": "Sem permissão"}), 403
    data = request.get_json(force=True, silent=True) or {}
    try:
        semitones = normalize_transpose_semitones(int(data.get("semitones", 0)))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "Valor de semitons inválido"}), 400
    try:
        meta = data.get("meta") or {}
        tom = normalize_tom_label(meta.get("key") or cifra.get("tom_original") or "")
        shared_source, private_notes = split_private_notes(data.get("source", ""))
        chart = parse_chart(
            shared_source,
            meta=meta,
            prefs=data.get("prefs") or {},
        )
        target_key = key_at_transpose(tom, semitones) if tom else ""
        transposed = transpose_chart(chart, semitones, source_key=tom or None)
        if target_key:
            apply_chart_cifra_spelling(transposed, target_key)
        return jsonify(
            {
                "ok": True,
                "source": merge_private_notes(transposed.to_source(), private_notes),
                "meta": asdict(transposed.meta),
            }
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@cifras_bp.route("/<cifra_id>/chordsheet/api/save", methods=["POST"])
@login_required
def chordsheet_api_save(cifra_id):
    from chordsheet_bridge import persist_chordsheet_payload

    cifra = get_cifra(cifra_id)
    if not cifra or not is_band_editor(cifra["band_id"], session["user_id"]):
        return jsonify({"ok": False, "error": "Sem permissão"}), 403
    data = request.get_json(force=True, silent=True) or {}
    autosave = bool(data.get("autosave"))
    try:
        persist_chordsheet_payload(cifra_id, data, user_id=session["user_id"])
        if not autosave:
            titulo = (
                (data.get("meta") or {}).get("title") or cifra.get("titulo") or "Cifra"
            )
            bn.cifra_updated(cifra["band_id"], session["user_id"], cifra_id, titulo)
            _notify_band_realtime(
                cifra["band_id"], "cifra_updated", cifra_id=cifra_id, titulo=titulo
            )
        cifra = get_cifra(cifra_id)
        return jsonify(
            {
                "ok": True,
                "autosave": autosave,
                "saved_at": str(cifra.get("updated_at") or "") if cifra else "",
            }
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@cifras_bp.route("/<cifra_id>/chordsheet/api/extract-from-cifra", methods=["POST"])
@login_required
def chordsheet_api_extract_from_cifra(cifra_id):
    """Gera texto-fonte da grade harmônica a partir dos acordes da cifra."""
    from chordsheet_bridge import extract_chordsheet_from_cifra

    cifra = get_cifra(cifra_id)
    if not cifra or not is_band_editor(cifra["band_id"], session["user_id"]):
        return jsonify({"ok": False, "error": "Sem permissão"}), 403
    data = request.get_json(force=True, silent=True) or {}
    ts = (data.get("time_signature") or "4/4").strip() or "4/4"
    source = extract_chordsheet_from_cifra(cifra, time_signature=ts)
    if not source:
        return jsonify(
            {
                "ok": False,
                "error": "Não encontramos acordes na cifra. Use [G]… na letra ou importe uma cifra primeiro.",
            }
        ), 400
    return jsonify(
        {
            "ok": True,
            "source": source,
            "meta": {
                "title": (cifra.get("titulo") or "").strip(),
                "artist": (cifra.get("artista") or "").strip(),
                "key": (cifra.get("tom_original") or "").strip(),
                "bpm": str(int(cifra["bpm"])) if cifra.get("bpm") else "",
                "time_signature": ts,
            },
        }
    )


@cifras_bp.route("/<cifra_id>/leadsheet/api/gerar", methods=["POST"])
@login_required
def leadsheet_api_gerar(cifra_id):
    cifra = get_cifra(cifra_id)
    if not cifra or not is_band_editor(cifra["band_id"], session["user_id"]):
        return jsonify({"ok": False, "error": "Sem permissão"}), 403
    try:
        data = request.form.to_dict()
        if not data.get("song_title"):
            data["song_title"] = cifra.get("titulo") or ""
        if not data.get("artist"):
            data["artist"] = cifra.get("artista") or ""
        if not data.get("song_key"):
            data["song_key"] = cifra.get("tom_original") or ""
        payload = build_payload(data)
        return jsonify({"ok": True, "payload": payload})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@cifras_bp.route("/<cifra_id>/leadsheet/api/salvar", methods=["POST"])
@login_required
def leadsheet_api_salvar(cifra_id):
    cifra = get_cifra(cifra_id)
    if not cifra or not is_band_editor(cifra["band_id"], session["user_id"]):
        return jsonify({"ok": False, "error": "Sem permissão"}), 403
    try:
        data = request.form.to_dict()
        if not data.get("song_title"):
            data["song_title"] = cifra.get("titulo") or ""
        if not data.get("artist"):
            data["artist"] = cifra.get("artista") or ""
        if not data.get("song_key"):
            data["song_key"] = cifra.get("tom_original") or ""
        payload = build_payload(data)
        meta = {
            "titulo": (data.get("song_title") or "").strip() or cifra.get("titulo"),
            "artista": (data.get("artist") or "").strip() or cifra.get("artista"),
            "tom_original": (data.get("song_key") or "").strip()
            or cifra.get("tom_original"),
        }
        _persist_leadsheet(cifra_id, payload, meta)
        titulo = meta.get("titulo") or cifra.get("titulo") or "Cifra"
        bn.cifra_updated(cifra["band_id"], session["user_id"], cifra_id, titulo)
        _notify_band_realtime(
            cifra["band_id"], "cifra_updated", cifra_id=cifra_id, titulo=titulo
        )
        return jsonify(
            {
                "ok": True,
                "redirect": url_for("cifras.view", cifra_id=cifra_id),
            }
        )
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@cifras_bp.route("/<cifra_id>/leadsheet/api/analisar-audio", methods=["POST"])
@login_required
def leadsheet_api_analisar(cifra_id):
    cifra = get_cifra(cifra_id)
    if not cifra or not is_band_editor(cifra["band_id"], session["user_id"]):
        return jsonify({"ok": False, "error": "Sem permissão"}), 403
    try:
        if "audio_file" not in request.files:
            raise ValueError("Envie um arquivo de áudio.")
        file = request.files["audio_file"]
        if not file or not file.filename:
            raise ValueError("Nenhum arquivo foi enviado.")
        ext = Path(file.filename).suffix.lower()
        if ext not in ALLOWED_AUDIO_EXTENSIONS:
            raise ValueError("Formato não suportado. Use: mp3, wav, m4a, flac ou ogg.")
        with tempfile.NamedTemporaryFile(prefix="ls_", suffix=ext, delete=False) as tmp:
            file.save(tmp.name)
            temp_path = Path(tmp.name)
        try:
            result = analyze_audio_for_leadsheet(temp_path)
        finally:
            temp_path.unlink(missing_ok=True)
        return jsonify({"ok": True, "analysis": result})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


def _draft_access(cifra_id: str, user_id: str):
    cifra = get_cifra(cifra_id)
    if not cifra or not is_band_member(cifra["band_id"], user_id):
        return None, None
    return cifra, cifra["band_id"]


@cifras_bp.route("/<cifra_id>/api/rascunho", methods=["GET"])
@login_required
def api_get_rascunho(cifra_id):
    user_id = session["user_id"]
    cifra, _ = _draft_access(cifra_id, user_id)
    if not cifra:
        return jsonify({"detail": "Sem acesso."}), 403
    draft = get_cifra_user_draft(cifra_id, user_id)
    from cifra_user_draft import draft_differs_from_band

    return jsonify(
        {
            "draft": draft,
            "has_draft": bool(draft and draft_differs_from_band(draft, cifra)),
            "can_publish": is_band_editor(cifra["band_id"], user_id),
        }
    )


@cifras_bp.route("/<cifra_id>/api/rascunho", methods=["PUT"])
@login_required
def api_save_rascunho(cifra_id):
    user_id = session["user_id"]
    cifra, band_id = _draft_access(cifra_id, user_id)
    if not cifra:
        return jsonify({"detail": "Sem acesso."}), 403
    if not is_band_editor(band_id, user_id):
        return jsonify({"detail": "Sem permissão para editar."}), 403

    from cifra_user_draft import draft_differs_from_band, draft_payload_from_form

    data = request.get_json(silent=True) or {}
    fields = draft_payload_from_form(data)
    if not fields:
        return jsonify({"detail": "Nada para salvar."}), 400

    for key in ("titulo", "artista", "tom_original", "conteudo"):
        if key not in fields or fields[key] in (None, ""):
            fields[key] = cifra.get(key)

    draft_id = upsert_cifra_user_draft(cifra_id, user_id, fields)
    draft = get_cifra_user_draft(cifra_id, user_id)
    return jsonify(
        {
            "ok": True,
            "draft_id": draft_id,
            "has_draft": bool(draft and draft_differs_from_band(draft, cifra)),
        }
    )


@cifras_bp.route("/<cifra_id>/api/rascunho/publicar", methods=["POST"])
@login_required
def api_publicar_rascunho(cifra_id):
    user_id = session["user_id"]
    cifra, band_id = _draft_access(cifra_id, user_id)
    if not cifra:
        return jsonify({"detail": "Sem acesso."}), 403
    if not is_band_editor(band_id, user_id):
        return jsonify({"detail": "Sem permissão para publicar na banda."}), 403
    if not publish_cifra_user_draft(cifra_id, user_id):
        return jsonify({"detail": "Rascunho não encontrado."}), 404
    titulo = get_cifra(cifra_id).get("titulo") or "Cifra"
    bn.cifra_updated(band_id, user_id, cifra_id, titulo)
    _notify_band_realtime(band_id, "cifra_published", cifra_id=cifra_id, titulo=titulo)
    return jsonify(
        {
            "ok": True,
            "redirect": url_for("cifras.view", cifra_id=cifra_id),
        }
    )


@cifras_bp.route("/<cifra_id>/api/rascunho/descartar", methods=["POST"])
@login_required
def api_descartar_rascunho(cifra_id):
    user_id = session["user_id"]
    cifra, _ = _draft_access(cifra_id, user_id)
    if not cifra:
        return jsonify({"detail": "Sem acesso."}), 403
    delete_cifra_user_draft(cifra_id, user_id)
    return jsonify({"ok": True})


@cifras_bp.route("/<cifra_id>/api/play-draw", methods=["GET"])
@login_required
def api_get_play_draw(cifra_id):
    user_id = session["user_id"]
    cifra, _ = _draft_access(cifra_id, user_id)
    if not cifra:
        return jsonify({"detail": "Sem acesso."}), 403
    from db import get_cifra_play_drawing

    row = get_cifra_play_drawing(cifra_id, user_id)
    strokes = []
    if row and row.get("strokes_json"):
        try:
            strokes = json.loads(row["strokes_json"])
        except ValueError:
            strokes = []
    return jsonify(
        {"strokes": strokes, "updated_at": row.get("updated_at") if row else None}
    )


@cifras_bp.route("/<cifra_id>/api/play-draw", methods=["PUT"])
@login_required
def api_save_play_draw(cifra_id):
    user_id = session["user_id"]
    cifra, _ = _draft_access(cifra_id, user_id)
    if not cifra:
        return jsonify({"detail": "Sem acesso."}), 403
    data = request.get_json(silent=True) or {}
    strokes = data.get("strokes")
    if not isinstance(strokes, list):
        return jsonify({"detail": "Campo strokes inválido."}), 400
    from db import upsert_cifra_play_drawing

    upsert_cifra_play_drawing(
        cifra_id, user_id, json.dumps(strokes, ensure_ascii=False)
    )
    return jsonify({"ok": True})
