"""Classificados — músicos e bandas se encontrando para facilitar GIGs."""

from __future__ import annotations

import re

from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from blueprints.auth import login_required
from db import (
    create_notification,
    get_user,
    get_user_bands,
    is_band_admin,
    is_superadmin,
)
from models_classifieds import (
    EXPIRA_DIAS,
    INSTRUMENTOS_SUGERIDOS,
    TIPOS,
    UFS,
    add_reply,
    count_by_tipo,
    create_classified,
    delete_classified,
    get_classified,
    increment_views,
    list_classifieds_by_user,
    list_replies,
    normalize_tags,
    renew_classified,
    search_classifieds,
    set_classified_active,
    update_classified,
    user_has_replied,
)

classificados_bp = Blueprint("classificados", __name__, url_prefix="/classificados")


def _uid() -> str:
    return session["user_id"]


def _uid_opt() -> str | None:
    return session.get("user_id")


def _can_manage(item: dict) -> bool:
    uid = _uid_opt()
    if not uid:
        return False
    return item["user_id"] == uid or bool(is_superadmin(uid))


def _get_or_404(cid: str) -> dict:
    item = get_classified(cid)
    if not item:
        abort(404)
    return item


def _digits(raw: str) -> str:
    return re.sub(r"\D", "", raw or "")[:15]


def _parse_form() -> tuple[dict, list[str]]:
    f = request.form
    errors: list[str] = []
    data = {
        "tipo": (f.get("tipo") or "").strip(),
        "titulo": (f.get("titulo") or "").strip()[:120],
        "descricao": (f.get("descricao") or "").strip()[:3000],
        "instrumentos": normalize_tags(f.get("instrumentos")),
        "estilos": normalize_tags(f.get("estilos")),
        "cidade": (f.get("cidade") or "").strip()[:80],
        "uf": (f.get("uf") or "").strip().upper()[:2],
        "data_gig": (f.get("data_gig") or "").strip()[:10] or None,
        "cache": (f.get("cache") or "").strip()[:60],
        "contato_whatsapp": _digits(f.get("contato_whatsapp")),
        "contato_email": (f.get("contato_email") or "").strip()[:120],
        "band_id": (f.get("band_id") or "").strip() or None,
    }
    if data["tipo"] not in TIPOS:
        errors.append("Escolha o tipo de anúncio.")
    if len(data["titulo"]) < 5:
        errors.append("O título precisa ter pelo menos 5 caracteres.")
    if not data["cidade"]:
        errors.append("Informe a cidade.")
    if data["uf"] and data["uf"] not in UFS:
        errors.append("UF inválida.")
    if data["data_gig"] and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data["data_gig"]):
        errors.append("Data da GIG inválida.")
    if data["contato_email"] and "@" not in data["contato_email"]:
        errors.append("E-mail de contato inválido.")
    if data["band_id"] and not is_band_admin(data["band_id"], _uid()):
        data["band_id"] = None
    return data, errors


def _form_ctx(item: dict | None = None, errors: list[str] | None = None) -> dict:
    bands = [b for b in (get_user_bands(_uid()) or []) if is_band_admin(b["id"], _uid())]
    return {
        "item": item or {},
        "errors": errors or [],
        "tipos": TIPOS,
        "ufs": UFS,
        "instrumentos_sugeridos": INSTRUMENTOS_SUGERIDOS,
        "bands": bands,
    }


@classificados_bp.route("")
@classificados_bp.route("/")
def index():
    filters = {
        "q": (request.args.get("q") or "").strip(),
        "tipo": (request.args.get("tipo") or "").strip(),
        "instrumento": (request.args.get("instrumento") or "").strip(),
        "cidade": (request.args.get("cidade") or "").strip(),
        "uf": (request.args.get("uf") or "").strip().upper(),
    }
    items = search_classifieds(**{k: v or None for k, v in filters.items()})
    return render_template(
        "classificados/index.html",
        items=items,
        filters=filters,
        tipos=TIPOS,
        ufs=UFS,
        counts=count_by_tipo(),
        instrumentos_sugeridos=INSTRUMENTOS_SUGERIDOS,
    )


@classificados_bp.route("/meus")
@login_required
def mine():
    return render_template(
        "classificados/mine.html", items=list_classifieds_by_user(_uid()), tipos=TIPOS
    )


@classificados_bp.route("/novo", methods=["GET", "POST"])
@login_required
def new():
    if request.method == "POST":
        data, errors = _parse_form()
        if errors:
            return render_template("classificados/form.html", **_form_ctx(data, errors)), 400
        cid = create_classified(_uid(), data)
        flash("Anúncio publicado! Boa sorte na GIG 🎸", "success")
        return redirect(url_for("classificados.detail", cid=cid))
    user = get_user(_uid()) or {}
    preset = {
        "tipo": request.args.get("tipo") or "",
        "contato_email": user.get("email") or "",
        "contato_whatsapp": user.get("phone") or "",
    }
    return render_template("classificados/form.html", **_form_ctx(preset))


@classificados_bp.route("/<cid>")
def detail(cid):
    item = _get_or_404(cid)
    can_manage = _can_manage(item)
    uid = _uid_opt()
    if not item["visivel"] and not can_manage:
        abort(404)
    if item["user_id"] != uid:
        increment_views(cid)
    return render_template(
        "classificados/detail.html",
        item=item,
        can_manage=can_manage,
        is_owner=bool(uid) and item["user_id"] == uid,
        logged_in=bool(uid),
        replies=list_replies(cid) if can_manage else [],
        already_replied=bool(uid) and user_has_replied(cid, uid),
        related=[
            r for r in search_classifieds(tipo=item["tipo"], uf=item.get("uf") or None, limit=4)
            if r["id"] != cid
        ][:3],
    )


@classificados_bp.route("/<cid>/editar", methods=["GET", "POST"])
@login_required
def edit(cid):
    item = _get_or_404(cid)
    if not _can_manage(item):
        abort(403)
    if request.method == "POST":
        data, errors = _parse_form()
        if errors:
            return render_template(
                "classificados/form.html", **_form_ctx({**item, **data}, errors)
            ), 400
        update_classified(cid, data)
        flash("Anúncio atualizado.", "success")
        return redirect(url_for("classificados.detail", cid=cid))
    return render_template("classificados/form.html", **_form_ctx(item))


@classificados_bp.route("/<cid>/status", methods=["POST"])
@login_required
def toggle(cid):
    item = _get_or_404(cid)
    if not _can_manage(item):
        abort(403)
    set_classified_active(cid, not item["ativo"])
    flash("Anúncio reaberto." if not item["ativo"] else "Anúncio encerrado.", "info")
    return redirect(request.referrer or url_for("classificados.mine"))


@classificados_bp.route("/<cid>/renovar", methods=["POST"])
@login_required
def renew(cid):
    item = _get_or_404(cid)
    if not _can_manage(item):
        abort(403)
    renew_classified(cid)
    flash(f"Anúncio renovado por mais {EXPIRA_DIAS} dias.", "success")
    return redirect(request.referrer or url_for("classificados.detail", cid=cid))


@classificados_bp.route("/<cid>/excluir", methods=["POST"])
@login_required
def remove(cid):
    item = _get_or_404(cid)
    if not _can_manage(item):
        abort(403)
    delete_classified(cid)
    flash("Anúncio excluído.", "info")
    return redirect(url_for("classificados.mine"))


@classificados_bp.route("/<cid>/interesse", methods=["POST"])
@login_required
def reply(cid):
    item = _get_or_404(cid)
    if not item["visivel"] or item.get("exemplo") or item["user_id"] == _uid():
        abort(400)
    msg = (request.form.get("mensagem") or "").strip()[:1500]
    if len(msg) < 5:
        flash("Escreva uma mensagem curta se apresentando.", "warning")
        return redirect(url_for("classificados.detail", cid=cid))
    add_reply(cid, _uid(), msg)
    me = get_user(_uid()) or {}
    nome = me.get("display_name") or me.get("username") or "Um músico"
    try:
        create_notification(
            item["user_id"],
            band_id=None,
            actor_user_id=_uid(),
            type="classificado_interesse",
            title=f"{nome} se interessou pelo seu anúncio",
            body=f"“{item['titulo']}”: {msg[:140]}",
            url_path=url_for("classificados.detail", cid=cid),
        )
    except Exception:  # notificação nunca deve quebrar o fluxo
        pass
    flash("Interesse enviado! O anunciante recebeu seu contato.", "success")
    return redirect(url_for("classificados.detail", cid=cid))
