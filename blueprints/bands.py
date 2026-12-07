import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

import band_notifications as bn
from band_invites import make_band_invite_token
from blueprints.auth import login_required
from config import app_now_str
from db import (
    can_delete_band,
    can_edit_band_settings,
    can_view_band_finance,
    create_band,
    delete_band,
    enrich_bands_for_display,
    get_all_bands,
    get_band,
    get_band_member_role,
    get_band_members,
    get_owned_bands,
    get_user,
    get_user_bands,
    is_band_admin,
    is_band_editor,
    is_band_member,
    is_superadmin,
    remove_band_member,
    set_band_logo_filename,
    set_band_member_finance_access,
    update_band,
    update_band_member_role,
    user_display_name,
)
from security import external_url_for

bands_bp = Blueprint("bands", __name__, url_prefix="/bands")


@bands_bp.route("/")
@login_required
def list_bands():
    user_id = session["user_id"]
    owned = enrich_bands_for_display(get_owned_bands(user_id))
    member_of = enrich_bands_for_display(get_user_bands(user_id))
    sa = is_superadmin(user_id)
    all_bands = enrich_bands_for_display(get_all_bands()) if sa else None
    return render_template(
        "bands/list.html",
        owned=owned,
        member_of=member_of,
        all_bands=all_bands,
        is_superadmin=sa,
    )


@bands_bp.route("/create", methods=["GET", "POST"])
@login_required
def create():
    user_id = session["user_id"]

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        description = request.form.get("description", "").strip()

        if not name:
            flash("Nome da banda é obrigatório", "danger")
            is_first_band = not get_owned_bands(user_id) and not get_user_bands(user_id)
            return render_template(
                "bands/create.html",
                is_first_band=is_first_band,
                bem_vindo=request.args.get("bem_vindo") == "1" or is_first_band,
            )

        from monetizacao import LIMITES_GRATIS, check_limite, resposta_limite_plano

        if not check_limite({"id": "", "owner_id": user_id}, "banda"):
            resp = resposta_limite_plano("bandas", LIMITES_GRATIS["banda"])
            if resp:
                return resp

        band_id = create_band(name, description, user_id)
        from db import copy_cifra_to_band, get_owned_bands, get_user_personal_cifras
        from demo_onboarding import cifra_is_demo
        from google_ads import mark_funnel_event
        from models_setlist import add_cifra_to_setlist, create_setlist
        from product_funnel import log_funnel_step

        is_first_band = len(get_owned_bands(user_id)) == 1
        copied_count = 0
        if is_first_band:
            mark_funnel_event("primeira_banda")
            log_funnel_step(user_id, "primeira_banda")
            try:
                band_obj = {"id": band_id, "owner_id": user_id}
                real_personal = [
                    c
                    for c in (get_user_personal_cifras(user_id) or [])
                    if not cifra_is_demo(c)
                ]
                copied_ids: list[str] = []
                for c in real_personal:
                    if not check_limite(band_obj, "musica"):
                        break
                    new_cid = copy_cifra_to_band(c, band_id, owner_user_id=user_id)
                    if new_cid:
                        copied_ids.append(str(new_cid))
                copied_count = len(copied_ids)
                if copied_ids and check_limite(band_obj, "setlist"):
                    sl_id = create_setlist(
                        band_id,
                        "Repertório do Ensaio",
                        "Setlist inicial criada automaticamente com suas músicas",
                    )
                    if sl_id:
                        for idx, cid in enumerate(copied_ids, start=1):
                            add_cifra_to_setlist(sl_id, cid, idx)
                        log_funnel_step(user_id, "primeira_setlist")
            except Exception:
                current_app.logger.exception(
                    "Falha ao copiar repertório inicial para a 1ª banda %s", band_id
                )
        import admin_notifications as an

        an.band_created(band_id, user_id)
        flash(f'Banda "{name}" criada com sucesso!', "success")
        if copied_count:
            flash(
                f"Já trouxemos {copied_count} música(s) da sua coleção e montamos a 1ª setlist do ensaio!",
                "info",
            )
        if is_first_band:
            flash(
                "Agora chama quem toca com você — um link no WhatsApp.",
                "info",
            )
            return redirect(url_for("bands.members", band_id=band_id))
        return redirect(url_for("bands.view", band_id=band_id))

    from db import get_owned_bands

    is_first_band = not get_owned_bands(user_id) and not get_user_bands(user_id)
    bem_vindo = request.args.get("bem_vindo") == "1" or is_first_band
    worship_d0 = request.args.get("worship") == "1"
    if worship_d0:
        flash(
            "Worship: cadastre esta 2ª banda/ministério agora — setlists e escala em todas as bandas da igreja.",
            "success",
        )
    return render_template(
        "bands/create.html",
        is_first_band=is_first_band,
        bem_vindo=bem_vindo,
        worship_d0=worship_d0,
    )


@bands_bp.route("/<band_id>")
@login_required
def view(band_id):
    user_id = session["user_id"]
    band = get_band(band_id)

    if not band:
        flash("Banda não encontrada", "danger")
        return redirect(url_for("dashboard"))

    if not is_band_member(band_id, user_id):
        flash("Você não tem acesso a essa banda", "danger")
        return redirect(url_for("dashboard"))

    from db import get_band_cifras
    from models_setlist import count_setlist_cifras_by_ids, get_band_setlists

    members = get_band_members(band_id)
    cifras = get_band_cifras(band_id)
    setlists_raw = get_band_setlists(band_id)
    sl_ids = [s["id"] for s in setlists_raw]
    sl_counts = count_setlist_cifras_by_ids(sl_ids)
    setlists = []
    for s in setlists_raw:
        s = dict(s)
        s["cifras_count"] = sl_counts.get(int(s["id"]), 0)
        setlists.append(s)
    owner = get_user(band["owner_id"])
    admin = is_band_admin(band_id, user_id)
    can_edit = is_band_editor(band_id, user_id)
    can_finance = can_view_band_finance(band_id, user_id)
    from blueprints.cifras import vocalist_label_for_band

    vocalist_name = vocalist_label_for_band(band_id)

    from band_logos import band_has_logo
    from gorjeta_service import banda_gorjeta_pronta
    from models_agenda import get_band_events, get_events_scale_summaries
    from monetizacao import pode_offline_pack

    offline_unlocked = pode_offline_pack(band_id)
    gorjeta_pronta = banda_gorjeta_pronta(band)
    gorjeta_public_url = None
    if gorjeta_pronta and band.get("gorjeta_slug"):
        gorjeta_public_url = url_for(
            "gorjeta.publica",
            slug=band["gorjeta_slug"],
            _external=True,
        )

    now = app_now_str()  # was strftime('%Y-%m-%d %H:%M:%S')
    all_events = get_band_events(band_id)
    scale_summaries = get_events_scale_summaries([e["id"] for e in all_events])
    for e in all_events:
        summary = scale_summaries.get(e["id"], {})
        e["scale_count"] = summary.get("count", 0)
        e["scale_preview"] = summary.get("preview", "")

    events_upcoming = [e for e in all_events if str(e.get("starts_at") or "") >= now]
    events_past = [e for e in all_events if str(e.get("starts_at") or "") < now]
    events_past.reverse()

    events_calendar = [
        {
            "id": e["id"],
            "title": e.get("title") or "",
            "event_type": e.get("event_type") or "ensaio",
            "starts_at": str(e.get("starts_at") or "")[:19],
            "location": e.get("location") or "",
            "scale_preview": e.get("scale_preview") or "",
            "url": url_for("agenda.view", event_id=e["id"]),
        }
        for e in all_events
    ]

    has_logo = band_has_logo(band)
    return render_template(
        "bands/view.html",
        band=band,
        members=members,
        cifras=cifras,
        setlists=setlists,
        events_upcoming=events_upcoming,
        events_past=events_past,
        events_calendar=events_calendar,
        owner=owner,
        vocalist_name=vocalist_name,
        is_admin=admin,
        is_member=True,
        can_edit=can_edit,
        can_view_finance=can_finance,
        is_superadmin=is_superadmin(user_id),
        band_has_logo=has_logo,
        band_logo_url=url_for("bands.band_logo", band_id=band_id)
        if has_logo
        else None,
        offline_unlocked=offline_unlocked,
        gorjeta_public_url=gorjeta_public_url,
        gorjeta_pronta=gorjeta_pronta,
    )


@bands_bp.route("/<band_id>/logo")
@login_required
def band_logo(band_id):
    """Serve o logo da banda (membros autenticados)."""
    band = get_band(band_id)
    user_id = session["user_id"]
    if not band or not is_band_member(band_id, user_id):
        abort(404)
    filename = (band.get("logo_filename") or "").strip()
    if not filename:
        abort(404)
    from band_logos import logo_path

    path = logo_path(band_id, filename)
    if not path:
        abort(404)
    return send_file(path, max_age=3600)


@bands_bp.route("/<band_id>/settings", methods=["GET", "POST"])
@login_required
def settings(band_id):
    user_id = session["user_id"]
    band = get_band(band_id)

    if not band or not can_edit_band_settings(band_id, user_id):
        flash("Sem permissão para editar configurações desta banda", "danger")
        return redirect(
            url_for("bands.view", band_id=band_id) if band else url_for("dashboard")
        )

    if request.method == "POST":
        from db import (
            add_band_vocalists_from_text,
            band_vocalist_belongs_to_band,
            delete_band_vocalist,
            get_band_vocalists,
            get_user_by_username,
        )

        action = request.form.get("action", "save_band")

        if action == "save_band":
            name = request.form.get("name", "").strip() or band["name"]
            description = request.form.get("description", "").strip()
            update_band(band_id, name, description)
            bn.band_updated(band_id, user_id)
            flash("Configurações atualizadas", "success")

        elif action == "save_gorjeta":
            from db import gorjeta_slug_taken, update_band_gorjeta
            from gorjeta_service import (
                parse_valores_sugeridos,
                slugify_band_name,
                validate_gorjeta_slug,
                valores_to_storage,
            )
            from pix_emv import normalize_pix_key

            pix_chave = normalize_pix_key(request.form.get("pix_chave") or "")
            slug = (
                request.form.get("gorjeta_slug") or ""
            ).strip().lower() or slugify_band_name(band["name"])
            err = validate_gorjeta_slug(slug)
            if err:
                flash(err, "danger")
                return redirect(url_for("bands.settings", band_id=band_id))
            if gorjeta_slug_taken(slug, exclude_band_id=band_id):
                flash("Esse link de gorjeta já está em uso. Escolha outro.", "danger")
                return redirect(url_for("bands.settings", band_id=band_id))
            enabled = request.form.get("gorjeta_enabled") == "1"
            if enabled and not pix_chave:
                flash("Informe a chave Pix para ativar a gorjeta.", "danger")
                return redirect(url_for("bands.settings", band_id=band_id))
            valores = parse_valores_sugeridos(request.form.get("gorjeta_valores"))
            update_band_gorjeta(
                band_id,
                pix_chave=pix_chave or None,
                gorjeta_slug=slug,
                gorjeta_mensagem=(request.form.get("gorjeta_mensagem") or "").strip()
                or None,
                gorjeta_enabled=enabled,
                gorjeta_show_play=request.form.get("gorjeta_show_play") == "1",
                gorjeta_show_pdf=request.form.get("gorjeta_show_pdf") == "1",
                gorjeta_valores=valores_to_storage(valores),
            )
            flash(
                "Gorjeta Pix atualizada. O público paga direto na sua chave — sem comissão.",
                "success",
            )
        elif action == "add_vocalist":
            raw = request.form.get("vocalist_names", "").strip()
            if not raw:
                flash("Informe o nome de cantora/cantor.", "danger")
            else:
                linked_user_id = None
                if request.form.get("vocalist_link_account") == "1":
                    linked_user_id = request.form.get("vocalist_user_id", "").strip()
                    username = request.form.get("vocalist_username", "").strip()
                    if username and not linked_user_id:
                        u = get_user_by_username(username)
                        if not u:
                            flash(f'Usuário "{username}" não encontrado.', "danger")
                            return redirect(url_for("bands.settings", band_id=band_id))
                        linked_user_id = u["id"]
                    if linked_user_id and not get_user(linked_user_id):
                        flash("Conta não encontrada.", "danger")
                        return redirect(url_for("bands.settings", band_id=band_id))
                try:
                    add_band_vocalists_from_text(band_id, raw, linked_user_id or None)
                    bn.vocalist_added(band_id, user_id, raw)
                    flash("Cantoras/cantores adicionados.", "success")
                except ValueError as e:
                    flash(str(e), "danger")

        elif action == "upload_logo":
            from band_logos import save_band_logo_upload

            logo_file = request.files.get("logo")
            filename, err = save_band_logo_upload(band_id, logo_file)
            if err:
                flash(err, "danger")
            else:
                set_band_logo_filename(band_id, filename)
                bn.band_updated(band_id, user_id)
                flash("Logo da banda atualizado.", "success")

        elif action == "remove_logo":
            from band_logos import delete_band_logo_files

            delete_band_logo_files(band_id)
            set_band_logo_filename(band_id, None)
            bn.band_updated(band_id, user_id)
            flash("Logo removido.", "success")

        elif action == "delete_vocalist":
            vid = request.form.get("vocalist_id", "").strip()
            if vid and band_vocalist_belongs_to_band(vid, band_id):
                from db import get_band_vocalist, vocalist_entry_display_name

                v = get_band_vocalist(vid)
                vname = vocalist_entry_display_name(v) if v else "Cantor(a)"
                delete_band_vocalist(vid)
                bn.vocalist_removed(band_id, session["user_id"], vname)
                flash("Cantora/cantor removido.", "success")
            else:
                flash("Cantora/cantor não encontrado.", "danger")

        return redirect(url_for("bands.settings", band_id=band_id))

    from db import get_band_vocalists
    from gorjeta_service import (
        banda_gorjeta_pronta,
        parse_valores_sugeridos,
        slugify_band_name,
    )

    band_members = get_band_members(band_id)
    vocalists = get_band_vocalists(band_id)
    from band_logos import band_has_logo

    gorjeta_public_url = None
    if band.get("gorjeta_slug") and banda_gorjeta_pronta(band):
        gorjeta_public_url = url_for(
            "gorjeta.publica",
            slug=band["gorjeta_slug"],
            _external=True,
        )
    has_logo = band_has_logo(band)
    return render_template(
        "bands/settings.html",
        band=band,
        band_members=band_members,
        vocalists=vocalists,
        band_has_logo=has_logo,
        band_logo_url=url_for("bands.band_logo", band_id=band_id)
        if has_logo
        else None,
        gorjeta_valores_txt=", ".join(
            str(v) for v in parse_valores_sugeridos(band.get("gorjeta_valores"))
        ),
        gorjeta_slug_default=band.get("gorjeta_slug")
        or slugify_band_name(band.get("name") or ""),
        gorjeta_public_url=gorjeta_public_url,
    )


@bands_bp.route("/<band_id>/vocalists/api", methods=["POST"])
@login_required
def add_vocalist_api(band_id):
    """Adiciona cantora/cantor via AJAX (view da cifra, modo tocar)."""
    from db import add_band_vocalist, get_band_vocalists, vocalist_entry_display_name

    user_id = session["user_id"]
    band = get_band(band_id)
    if not band or not is_band_member(band_id, user_id):
        return jsonify({"ok": False, "error": "Sem acesso"}), 403
    if not is_band_editor(band_id, user_id):
        return jsonify({"ok": False, "error": "Sem permissão"}), 403

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "Informe o nome."}), 400
    try:
        vid = add_band_vocalist(band_id, name)
        bn.vocalist_added(band_id, user_id, name)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    vocalists = get_band_vocalists(band_id)
    return jsonify(
        {
            "ok": True,
            "vocalist_id": vid,
            "vocalists": [
                {"id": v["id"], "name": vocalist_entry_display_name(v)}
                for v in vocalists
            ],
        }
    )


@bands_bp.route("/<band_id>/members")
@login_required
def members(band_id):
    user_id = session["user_id"]
    band = get_band(band_id)

    if not band or not is_band_admin(band_id, user_id):
        flash("Sem permissão", "danger")
        return redirect(
            url_for("bands.view", band_id=band_id) if band else url_for("dashboard")
        )

    from db import get_band_vocalists

    band_members = get_band_members(band_id)
    vocalist_user_ids = {
        v["user_id"] for v in get_band_vocalists(band_id) if v.get("user_id")
    }
    token = make_band_invite_token(band_id)
    invite_url = external_url_for("auth.convite", token=token)
    from band_member_invites import list_pending_invites_for_band
    from user_instruments import enrich_members_with_instruments

    enrich_members_with_instruments(band_members)

    return render_template(
        "bands/members.html",
        band=band,
        band_members=band_members,
        vocalist_user_ids=vocalist_user_ids,
        invite_url=invite_url,
        pending_invites=list_pending_invites_for_band(band_id),
        is_owner=(band["owner_id"] == user_id),
    )


@bands_bp.route("/<band_id>/invite", methods=["POST"])
@login_required
def invite(band_id):
    user_id = session["user_id"]
    band = get_band(band_id)

    if not band or not is_band_admin(band_id, user_id):
        return jsonify({"error": "Sem permissão"}), 403

    email = request.form.get("email", "").strip()
    if not email:
        flash(
            "Se o e-mail estiver cadastrado, a pessoa receberá um convite para aceitar.",
            "info",
        )
        return redirect(url_for("bands.members", band_id=band_id))

    # Buscar usuário por email
    from db import get_db

    db = get_db()
    try:
        c = db.cursor()
        c.execute("SELECT id FROM users WHERE email = ?", (email,))
        row = c.fetchone()
    finally:
        db.close()

    if not row:
        flash(
            "Se o e-mail estiver cadastrado, a pessoa receberá um convite para aceitar.",
            "info",
        )
        return redirect(url_for("bands.members", band_id=band_id))

    invited_user_id = row["id"]

    if is_band_member(band_id, invited_user_id):
        flash("Usuário já é membro", "danger")
        return redirect(url_for("bands.members", band_id=band_id))

    from band_member_invites import create_band_member_invite

    result = create_band_member_invite(band_id, invited_user_id, user_id)
    if result == "already_pending":
        flash("Já existe um convite pendente para este usuário.", "info")
        return redirect(url_for("bands.members", band_id=band_id))
    if result == "already_member":
        flash("Usuário já é membro", "danger")
        return redirect(url_for("bands.members", band_id=band_id))

    user = get_user(invited_user_id)
    bn.band_invite_sent(band_id, user_id, invited_user_id)
    flash(
        f"Convite enviado para {user_display_name(user)}. A pessoa precisa aceitar para entrar na banda.",
        "success",
    )
    return redirect(url_for("bands.members", band_id=band_id))


@bands_bp.route("/<band_id>/invite/cancel/<invite_id>", methods=["POST"])
@login_required
def cancel_invite(band_id, invite_id):
    user_id = session["user_id"]
    band = get_band(band_id)
    if not band or not is_band_admin(band_id, user_id):
        flash("Sem permissão", "danger")
        return redirect(
            url_for("bands.members", band_id=band_id) if band else url_for("dashboard")
        )

    from band_member_invites import cancel_band_member_invite

    if cancel_band_member_invite(invite_id, band_id):
        flash("Convite cancelado.", "info")
    else:
        flash("Convite não encontrado.", "warning")
    return redirect(url_for("bands.members", band_id=band_id))


@bands_bp.route("/<band_id>/members/<member_id>/role", methods=["POST"])
@login_required
def set_member_role(band_id, member_id):
    user_id = session["user_id"]
    band = get_band(band_id)

    if not band or not is_band_admin(band_id, user_id):
        flash("Só administradores da banda podem alterar papéis de membros.", "danger")
        return redirect(
            url_for("bands.view", band_id=band_id) if band else url_for("dashboard")
        )

    if member_id == band["owner_id"]:
        flash("O titular da banda não pode ter o papel alterado.", "warning")
        return redirect(url_for("bands.members", band_id=band_id))

    current_role = get_band_member_role(band_id, member_id)
    if current_role == "admin" and band["owner_id"] != user_id:
        flash("Só o titular pode alterar o papel de administradores.", "warning")
        return redirect(url_for("bands.members", band_id=band_id))

    role = (request.form.get("role") or "member").strip().lower()
    if role not in ("member", "editor", "admin"):
        role = "member"
    if role == "admin" and band["owner_id"] != user_id:
        flash("Só o titular da banda pode promover administradores.", "warning")
        return redirect(url_for("bands.members", band_id=band_id))

    if update_band_member_role(band_id, member_id, role):
        target = get_user(member_id)
        labels = {
            "admin": "administrador da banda",
            "editor": "editor",
            "member": "membro",
        }
        flash(
            f"{user_display_name(target)} agora é {labels.get(role, role)} em {band['name']}.",
            "success",
        )
    else:
        flash("Não foi possível atualizar o papel.", "danger")
    return redirect(url_for("bands.members", band_id=band_id))


@bands_bp.route("/<band_id>/members/<member_id>/finance-access", methods=["POST"])
@login_required
def set_member_finance_access(band_id, member_id):
    """Admin libera ou revoga visão do financeiro completo da banda."""
    user_id = session["user_id"]
    band = get_band(band_id)
    if not band or not is_band_admin(band_id, user_id):
        flash("Só administradores podem liberar o financeiro da banda.", "danger")
        return redirect(
            url_for("bands.view", band_id=band_id) if band else url_for("dashboard")
        )
    if member_id == band["owner_id"] or is_band_admin(band_id, member_id):
        flash("Administradores já veem o financeiro completo.", "info")
        return redirect(url_for("bands.members", band_id=band_id))
    if not is_band_member(band_id, member_id):
        flash("Membro não encontrado.", "warning")
        return redirect(url_for("bands.members", band_id=band_id))

    enabled = request.form.get("can_view_finance") in ("1", "on", "true", "yes")
    if set_band_member_finance_access(band_id, member_id, enabled):
        target = get_user(member_id)
        if enabled:
            flash(
                f"{user_display_name(target)} agora vê o financeiro completo de {band['name']}.",
                "success",
            )
        else:
            flash(
                f"{user_display_name(target)} deixou de ver o financeiro completo — "
                "continua vendo só os próprios cachês.",
                "info",
            )
    else:
        flash("Não foi possível atualizar o acesso.", "danger")
    return redirect(url_for("bands.members", band_id=band_id))


@bands_bp.route("/<band_id>/remove-member/<user_id_to_remove>", methods=["POST"])
@login_required
def remove_member(band_id, user_id_to_remove):
    user_id = session["user_id"]
    band = get_band(band_id)

    if not band or not is_band_admin(band_id, user_id):
        return jsonify({"error": "Sem permissão"}), 403

    if band["owner_id"] == user_id_to_remove:
        flash("Não é possível remover a pessoa titular da banda", "danger")
        return redirect(url_for("bands.members", band_id=band_id))

    remove_band_member(band_id, user_id_to_remove)
    user = get_user(user_id_to_remove)
    bn.member_removed(band_id, user_id, user_id_to_remove)
    flash(f"{user_display_name(user)} removido da banda", "success")
    return redirect(url_for("bands.members", band_id=band_id))


@bands_bp.route("/<band_id>/equipe", methods=["GET", "POST"])
@login_required
def equipe(band_id):
    """Funções, formações salvas e lista de reserva por função."""
    user_id = session["user_id"]
    band = get_band(band_id)
    if not band or not can_edit_band_settings(band_id, user_id):
        flash("Sem permissão para gerenciar a equipe desta banda.", "danger")
        return redirect(
            url_for("bands.view", band_id=band_id) if band else url_for("dashboard")
        )

    from models_band_team import (
        add_band_role,
        create_lineup,
        delete_band_role,
        delete_lineup,
        ensure_default_band_roles,
        get_lineup,
        list_band_lineups,
        list_band_roles,
        list_role_substitutes,
        set_role_substitutes,
        update_lineup,
    )

    if request.method == "POST":
        action = request.form.get("action", "")

        if action == "add_role":
            label = (request.form.get("role_label") or "").strip()
            if add_band_role(band_id, label):
                flash(f"Função «{label}» adicionada.", "success")
            else:
                flash("Função já existe ou nome inválido.", "warning")

        elif action == "delete_role":
            label = (request.form.get("role_label") or "").strip()
            if label:
                delete_band_role(band_id, label)
                flash("Função removida.", "info")

        elif action == "save_substitutes":
            role_label = (request.form.get("role_label") or "").strip()
            user_ids = request.form.getlist("substitute_ids")
            set_role_substitutes(band_id, role_label, user_ids)
            flash(f"Reservas para {role_label} atualizadas.", "success")

        elif action == "create_lineup":
            name = (request.form.get("lineup_name") or "").strip()
            if not name:
                flash("Informe o nome da formação.", "warning")
            else:
                members = []
                for uid in request.form.getlist("lineup_member_ids"):
                    role = (
                        request.form.get(f"lineup_role_{uid}") or ""
                    ).strip() or None
                    members.append({"user_id": uid, "role_label": role})
                create_lineup(band_id, name, members)
                flash(f"Formação «{name}» criada.", "success")

        elif action == "delete_lineup":
            lineup_id = (request.form.get("lineup_id") or "").strip()
            lu = get_lineup(lineup_id) if lineup_id else None
            if lu and lu.get("band_id") == band_id:
                delete_lineup(lineup_id)
                flash("Formação removida.", "info")

        elif action == "update_lineup":
            lineup_id = (request.form.get("lineup_id") or "").strip()
            lu = get_lineup(lineup_id) if lineup_id else None
            if not lu or lu.get("band_id") != band_id:
                flash("Formação inválida.", "danger")
            else:
                name = (request.form.get("lineup_name") or "").strip() or lu["name"]
                members = []
                for uid in request.form.getlist("lineup_member_ids"):
                    role = (
                        request.form.get(f"lineup_role_{uid}") or ""
                    ).strip() or None
                    members.append({"user_id": uid, "role_label": role})
                update_lineup(lineup_id, name, members)
                flash("Formação atualizada.", "success")

        return redirect(url_for("bands.equipe", band_id=band_id))

    ensure_default_band_roles(band_id)
    band_members = get_band_members(band_id)
    roles = list_band_roles(band_id)
    lineups = list_band_lineups(band_id)
    substitutes = list_role_substitutes(band_id)

    lineup_details: dict[str, list[dict]] = {lu["id"]: [] for lu in lineups}
    if lineup_details:
        from db import get_db

        lu_ids = list(lineup_details.keys())
        placeholders = ",".join("?" for _ in lu_ids)
        db = get_db()
        try:
            c = db.cursor()
            c.execute(
                f"""SELECT m.*, u.display_name, u.username, u.email
                    FROM band_lineup_members m
                    JOIN users u ON u.id = m.user_id
                    WHERE m.lineup_id IN ({placeholders})
                    ORDER BY m.sort_order, u.display_name, u.username""",
                tuple(lu_ids),
            )
            for r in c.fetchall():
                d = dict(r)
                lineup_details.setdefault(d["lineup_id"], []).append(d)
        finally:
            db.close()

    subs_by_role: dict[str, list[str]] = {}
    for s in substitutes:
        subs_by_role.setdefault(s["role_label"], []).append(s["user_id"])

    return render_template(
        "bands/equipe.html",
        band=band,
        band_members=band_members,
        roles=roles,
        lineups=lineups,
        lineup_details=lineup_details,
        substitutes_by_role=subs_by_role,
        user_display_name=user_display_name,
    )


BAND_EXPENSE_CATEGORIES = (
    ("ensaio", "Ensaio / estúdio"),
    ("equipamento", "Equipamento"),
    ("transporte", "Transporte"),
    ("marketing", "Marketing"),
    ("outros", "Outros"),
)


def _require_band_finance_viewer(band_id: str):
    """Financeiro completo da banda — admin ou indicado."""
    user_id = session.get("user_id")
    band = get_band(band_id)
    if not band or not user_id or not can_view_band_finance(band_id, user_id):
        return None, None
    return band, user_id


def _require_band_member(band_id: str):
    user_id = session.get("user_id")
    band = get_band(band_id)
    if not band or not user_id or not is_band_member(band_id, user_id):
        return None, None
    return band, user_id


def _require_band_admin(band_id: str):
    user_id = session["user_id"]
    band = get_band(band_id)
    if not band or not is_band_admin(band_id, user_id):
        return None, None
    return band, user_id


def _parse_finance_period() -> tuple[int, int]:
    from band_finance import default_finance_period

    y, m, _, _ = default_finance_period()
    try:
        y = int(request.args.get("ano") or request.form.get("ano") or y)
        m = int(request.args.get("mes") or request.form.get("mes") or m)
    except (TypeError, ValueError):
        pass
    m = max(m, 1)
    m = min(m, 12)
    y = max(y, 2000)
    y = min(y, 2100)
    return y, m


def _finance_redirect(band_id: str):
    y, m = _parse_finance_period()
    return redirect(url_for("bands.finance", band_id=band_id, ano=y, mes=m))


def _load_band_finance_report(
    band_id: str, year: int, month: int, *, band: dict | None = None
):
    from band_finance import build_band_finance_report, month_bounds
    from db import list_band_gorjetas, sum_band_gorjetas
    from models_band_finance import (
        list_band_events_for_finance,
        list_band_expenses,
        list_band_studio_bookings_for_finance,
    )

    if band is None:
        band = get_band(band_id)
    if not band:
        return None
    from_date, to_date = month_bounds(year, month)
    events = list_band_events_for_finance(band_id, from_date=from_date, to_date=to_date)
    bookings = list_band_studio_bookings_for_finance(
        band_id,
        from_date=from_date,
        to_date=to_date,
    )
    expenses = list_band_expenses(band_id, from_date=from_date, to_date=to_date)
    tips = list_band_gorjetas(band_id, from_date=from_date, to_date=to_date, limit=100)
    tips_total = sum_band_gorjetas(band_id, from_date=from_date, to_date=to_date)
    report = build_band_finance_report(
        band=band,
        events=events,
        bookings=bookings,
        expenses=expenses,
        year=year,
        month=month,
        gorjetas_total=tips_total,
        gorjetas=tips,
    )
    return band, report, from_date, to_date


def _resolve_band_finance_user(band_id: str):
    pdfgen = request.args.get("pdfgen", "").lower() in ("1", "true", "yes")
    if pdfgen:
        from security import verify_band_finance_pdf_token

        uid = verify_band_finance_pdf_token(request.args.get("pdf_token", ""), band_id)
        if not uid:
            return None, None
        band = get_band(band_id)
        if not band or not can_view_band_finance(band_id, uid):
            return None, None
        return band, uid
    return _require_band_finance_viewer(band_id)


def _load_my_fees_context(user_id: str):
    from band_finance import build_member_fee_report, month_bounds
    from models_band_finance import list_member_fee_events

    year, month = _parse_finance_period()
    from_date, to_date = month_bounds(year, month)
    band_filter = (request.args.get("banda_id") or "").strip() or None

    owned = get_owned_bands(user_id)
    member_of = get_user_bands(user_id)
    bands_map = {b["id"]: b for b in owned}
    for b in member_of:
        bands_map.setdefault(b["id"], b)
    bands = sorted(bands_map.values(), key=lambda b: (b.get("name") or "").lower())

    if band_filter and band_filter not in bands_map:
        band_filter = None

    events = list_member_fee_events(
        user_id,
        from_date=from_date,
        to_date=to_date,
        band_id=band_filter,
    )
    report = build_member_fee_report(
        user_id=user_id,
        events=events,
        year=year,
        month=month,
        name_for_user=user_display_name,
    )
    return {
        "report": report,
        "bands": bands,
        "band_filter": band_filter,
        "from_date": from_date,
        "to_date": to_date,
        "year": year,
        "month": month,
        "band_name": (bands_map.get(band_filter) or {}).get("name")
        if band_filter
        else None,
    }


def _resolve_my_fees_user():
    pdfgen = request.args.get("pdfgen", "").lower() in ("1", "true", "yes")
    if pdfgen:
        from security import verify_my_fees_pdf_token

        uid = verify_my_fees_pdf_token(request.args.get("pdf_token", ""))
        return uid
    return session.get("user_id")


def _my_fees_query_args(year: int, month: int, band_filter: str | None = None) -> dict:
    args = {"ano": year, "mes": month}
    if band_filter:
        args["banda_id"] = band_filter
    return args


@bands_bp.route("/meus-caches")
@login_required
def my_fees():
    """Cachês pessoais do músico em todas as bandas (com filtro)."""
    ctx = _load_my_fees_context(session["user_id"])
    return render_template(
        "bands/my_fees.html",
        report=ctx["report"],
        bands=ctx["bands"],
        band_filter=ctx["band_filter"],
        from_date=ctx["from_date"],
        to_date=ctx["to_date"],
        query_args=_my_fees_query_args(ctx["year"], ctx["month"], ctx["band_filter"]),
    )


@bands_bp.route("/meus-caches/evento/<event_id>/confirmar-recebido", methods=["POST"])
@login_required
def confirmar_cache_recebido(event_id):
    """Músico confirma que recebeu o PIX da sua fatia."""
    user_id = session["user_id"]
    from models_agenda import get_band_event
    from models_band_finance import get_member_fee_line, set_fee_line_paid

    event = get_band_event(event_id)
    if not event:
        flash("Show não encontrado.", "warning")
        return redirect(url_for("bands.my_fees"))
    band_id = event.get("band_id")
    if not band_id or not is_band_member(band_id, user_id):
        flash("Sem acesso a este show.", "danger")
        return redirect(url_for("bands.my_fees"))
    line = get_member_fee_line(event_id, user_id)
    if not line:
        flash("Você não tem fatia registrada neste show.", "warning")
        return redirect(url_for("agenda.view", event_id=event_id) + "#fechamento-noite")
    set_fee_line_paid(line["id"], paid=True, event_id=event_id)
    flash(
        "Marcamos como recebido. Se precisar desfazer, peça ao admin da banda.",
        "success",
    )
    return redirect(url_for("bands.my_fees", banda_id=band_id))


@bands_bp.route("/meus-caches/imprimir")
def my_fees_print():
    uid = _resolve_my_fees_user()
    if not uid:
        if "user_id" not in session:
            return redirect(url_for("auth.login", next=request.path))
        flash("Sem acesso.", "danger")
        return redirect(url_for("bands.my_fees"))

    from config import app_now_str
    from studio_finance_pdf import period_label

    ctx = _load_my_fees_context(uid)
    pdfgen = request.args.get("pdfgen", "").lower() in ("1", "true", "yes")
    return render_template(
        "bands/my_fees_print.html",
        report=ctx["report"],
        band_filter=ctx["band_filter"],
        band_name=ctx["band_name"],
        from_date=ctx["from_date"],
        to_date=ctx["to_date"],
        period_label=period_label(ctx["year"], ctx["month"]),
        generated_at=app_now_str()[:16].replace("T", " "),
        pdfgen=pdfgen,
        query_args=_my_fees_query_args(ctx["year"], ctx["month"], ctx["band_filter"]),
    )


@bands_bp.route("/meus-caches/exportar-pdf")
@login_required
def my_fees_export_pdf():
    from io import BytesIO

    from my_fees_pdf import build_my_fees_pdf_download_name, generate_my_fees_pdf_bytes

    uid = session["user_id"]
    ctx = _load_my_fees_context(uid)
    year, month = ctx["year"], ctx["month"]
    band_filter = ctx["band_filter"]
    try:
        pdf_bytes = generate_my_fees_pdf_bytes(
            uid,
            year=year,
            month=month,
            band_id=band_filter,
        )
    except Exception as exc:
        current_app.logger.exception("PDF meus cachês falhou: %s", exc)
        flash(
            "Não foi possível gerar o PDF agora. Tente imprimir pelo navegador.",
            "danger",
        )
        return redirect(
            url_for(
                "bands.my_fees_print", **_my_fees_query_args(year, month, band_filter)
            )
        )
    filename = build_my_fees_pdf_download_name(year, month, ctx["band_name"])
    return send_file(
        BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=filename,
    )


@bands_bp.route("/<band_id>/financeiro")
@login_required
def finance(band_id):
    band, uid = _require_band_finance_viewer(band_id)
    if not band:
        if not get_band(band_id):
            flash("Banda não encontrada.", "danger")
            return redirect(url_for("dashboard"))
        if is_band_member(band_id, session.get("user_id")):
            flash(
                "O financeiro completo da banda é só para administradores "
                "ou quem eles liberarem. Abra Meu financeiro para ver sua parte.",
                "info",
            )
            return redirect(url_for("bands.my_fees", banda_id=band_id))
        flash(
            "Você precisa ser integrante desta banda para ver o financeiro.", "danger"
        )
        return redirect(url_for("dashboard"))
    # Admin real da banda (não superadmin global) — controla formulários de edição
    role = get_band_member_role(band_id, uid)
    is_admin = bool(band.get("owner_id") == uid or role in ("owner", "admin"))
    year, month = _parse_finance_period()
    loaded = _load_band_finance_report(band_id, year, month, band=band)
    if not loaded:
        flash("Banda não encontrada.", "danger")
        return redirect(url_for("dashboard"))
    band, report, from_date, to_date = loaded
    from agenda_util import event_type_label
    from conversion_levers import banda_eh_paga, count_band_shows_with_fee, cta_pro

    finance_paywall = None
    if not banda_eh_paga(band_id) and count_band_shows_with_fee(band_id) >= 1:
        finance_paywall = cta_pro(banda_id=band_id)
    gorjeta_public_url = None
    from gorjeta_service import banda_gorjeta_pronta

    if band.get("gorjeta_slug") and banda_gorjeta_pronta(band):
        gorjeta_public_url = url_for(
            "gorjeta.publica",
            slug=band["gorjeta_slug"],
            _external=True,
        )
    return render_template(
        "bands/finance.html",
        band=band,
        report=report,
        expense_categories=BAND_EXPENSE_CATEGORIES,
        from_date=from_date,
        to_date=to_date,
        event_type_label=event_type_label,
        is_admin=is_admin,
        finance_paywall=finance_paywall,
        gorjeta_public_url=gorjeta_public_url,
    )


@bands_bp.route("/<band_id>/financeiro/imprimir")
def finance_print(band_id):
    band, uid = _resolve_band_finance_user(band_id)
    if not band:
        if "user_id" not in session:
            return redirect(url_for("auth.login", next=request.path))
        flash("Sem acesso.", "danger")
        return redirect(url_for("bands.view", band_id=band_id))
    year, month = _parse_finance_period()
    loaded = _load_band_finance_report(band_id, year, month, band=band)
    if not loaded:
        flash("Banda não encontrada.", "danger")
        return redirect(url_for("dashboard"))
    band, report, from_date, to_date = loaded
    from agenda_util import event_type_label
    from config import app_now_str
    from studio_finance_pdf import period_label

    pdfgen = request.args.get("pdfgen", "").lower() in ("1", "true", "yes")
    expense_labels = dict(BAND_EXPENSE_CATEGORIES)
    return render_template(
        "bands/finance_print.html",
        band=band,
        report=report,
        from_date=from_date,
        to_date=to_date,
        period_label=period_label(year, month),
        generated_at=app_now_str()[:16].replace("T", " "),
        expense_labels=expense_labels,
        event_type_label=event_type_label,
        pdfgen=pdfgen,
    )


@bands_bp.route("/<band_id>/financeiro/exportar-pdf")
@login_required
def finance_export_pdf(band_id):
    from io import BytesIO

    from conversion_levers import pode_pdf_financeiro_banda, resposta_paywall_conversao

    if not pode_pdf_financeiro_banda(band_id):
        return resposta_paywall_conversao(
            "PDF do caixa da banda faz parte do Pro. Meu financeiro (sua fatia) continua grátis.",
            banda_id=band_id,
        )
    from band_finance_pdf import (
        build_finance_pdf_download_name,
        generate_band_finance_pdf_bytes,
    )

    band, uid = _require_band_finance_viewer(band_id)
    if not band:
        flash("Sem permissão para o financeiro da banda.", "danger")
        return redirect(url_for("bands.view", band_id=band_id))
    year, month = _parse_finance_period()
    try:
        pdf_bytes = generate_band_finance_pdf_bytes(
            band_id,
            uid,
            year=year,
            month=month,
        )
    except Exception as exc:
        current_app.logger.exception("PDF financeiro da banda falhou: %s", exc)
        flash(
            "Não foi possível gerar o PDF agora. Tente imprimir pelo navegador.",
            "danger",
        )
        return redirect(
            url_for("bands.finance_print", band_id=band_id, ano=year, mes=month)
        )
    filename = build_finance_pdf_download_name(band["name"], year, month)
    return send_file(
        BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=filename,
    )


@bands_bp.route("/<band_id>/financeiro/evento/<event_id>", methods=["POST"])
@login_required
def save_event_finance(band_id, event_id):
    band, uid = _require_band_admin(band_id)
    if not band:
        flash(
            "Somente administradores da banda podem alterar cachês e despesas.",
            "warning",
        )
        return _finance_redirect(band_id)
    from band_finance import parse_money_field
    from db import update_event_fees
    from models_agenda import get_band_event

    event = get_band_event(event_id)
    if not event or event.get("band_id") != band_id:
        flash("Evento não encontrado.", "danger")
        return _finance_redirect(band_id)

    fee_total = parse_money_field(request.form.get("fee_total"))
    if fee_total is None:
        flash("Informe o valor do cachê.", "warning")
        return _finance_redirect(band_id)

    fee_transport = parse_money_field(request.form.get("fee_transport_discount")) or 0.0
    fee_equipment = parse_money_field(request.form.get("fee_equipment_discount")) or 0.0
    fee_notes = (request.form.get("fee_notes") or "").strip()[:500] or None
    fee_settled = request.form.get("fee_settled") == "1"

    update_event_fees(
        event_id,
        fee_total=fee_total,
        fee_transport_discount=fee_transport,
        fee_equipment_discount=fee_equipment,
        fee_notes=fee_notes,
        fee_settled=fee_settled,
    )
    from models_band_finance import clear_event_fee_lines

    clear_event_fee_lines(event_id)
    flash(
        "Totais do cachê atualizados. Abra o evento e use "
        "Fechamento de noite para definir quanto cada um recebe.",
        "success",
    )
    return _finance_redirect(band_id)


@bands_bp.route("/<band_id>/financeiro/despesa", methods=["POST"])
@login_required
def add_band_expense(band_id):
    band, uid = _require_band_admin(band_id)
    if not band:
        flash(
            "Somente administradores da banda podem alterar cachês e despesas.",
            "warning",
        )
        return _finance_redirect(band_id)
    from band_finance import parse_money_field
    from models_band_finance import create_band_expense

    data = (request.form.get("data") or "").strip()[:10]
    descricao = (request.form.get("descricao") or "").strip()
    valor = parse_money_field(request.form.get("valor"))
    categoria = (request.form.get("categoria") or "outros").strip()[:40]
    if not data or not descricao or valor is None or valor <= 0:
        flash("Preencha data, descrição e valor da despesa.", "danger")
        return _finance_redirect(band_id)
    create_band_expense(
        band_id,
        data=data,
        descricao=descricao,
        valor=valor,
        categoria=categoria,
        created_by_user_id=uid,
    )
    flash("Despesa registrada.", "success")
    return _finance_redirect(band_id)


@bands_bp.route("/<band_id>/financeiro/despesa/<expense_id>/excluir", methods=["POST"])
@login_required
def delete_band_expense_route(band_id, expense_id):
    band, uid = _require_band_admin(band_id)
    if not band:
        flash(
            "Somente administradores da banda podem alterar cachês e despesas.",
            "warning",
        )
        return _finance_redirect(band_id)
    from models_band_finance import delete_band_expense

    if delete_band_expense(expense_id, band_id):
        flash("Despesa removida.", "success")
    else:
        flash("Despesa não encontrada.", "danger")
    return _finance_redirect(band_id)


@bands_bp.route("/<band_id>/delete", methods=["POST"])
@login_required
def delete(band_id):
    user_id = session["user_id"]
    band = get_band(band_id)

    if not band or not can_delete_band(band_id, user_id):
        flash("Sem permissão para excluir esta banda", "danger")
        return redirect(
            url_for("bands.view", band_id=band_id) if band else url_for("dashboard")
        )

    name = band["name"]
    delete_band(band_id)
    import admin_notifications as an

    an.band_deleted(band_id, user_id, name)
    flash(f'Banda "{name}" excluída com sucesso.', "success")
    return redirect(url_for("bands.list_bands"))
