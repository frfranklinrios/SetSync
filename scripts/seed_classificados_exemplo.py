"""Cria anúncios-modelo nos Classificados (marcados como exemplo).

Os exemplos:
- exibem o selo "Exemplo" e um aviso de que não são vagas reais;
- não têm contatos nem aceitam "Tenho interesse";
- ficam fora do sitemap/Google (noindex);
- somem da listagem quando houver EXEMPLOS_ATE_N_REAIS anúncios reais.

Uso:
    python scripts/seed_classificados_exemplo.py            # cria se não existir
    python scripts/seed_classificados_exemplo.py --reset    # recria
    python scripts/seed_classificados_exemplo.py --remove   # apaga todos os exemplos
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from config import app_now_naive  # noqa: E402
from db import get_db, init_db, is_superadmin  # noqa: E402

EXEMPLOS = [
    {
        "tipo": "banda_procura_musico",
        "titulo": "Banda de pop rock procura baixista para shows em bares",
        "descricao": "Somos um quarteto com repertório de pop rock nacional e internacional (Skank, Jota Quest, Coldplay, The Killers). "
        "Tocamos de 2 a 4 vezes por mês em bares e eventos. Ensaios semanais às quartas à noite.\n\n"
        "Procuramos baixista com equipamento próprio e disponibilidade aos fins de semana.",
        "instrumentos": "Baixo",
        "estilos": "Pop rock, Rock nacional",
        "cidade": "São Paulo",
        "uf": "SP",
        "cache": "Divisão do cachê",
    },
    {
        "tipo": "gig_freela",
        "titulo": "Preciso de baterista substituto para casamento no sábado",
        "descricao": "Nosso baterista teve um imprevisto. Casamento com 3 horas de música: MPB, pop e dance. "
        "Setlist e cifras enviados com antecedência pelo Uníssono. Bateria no local.",
        "instrumentos": "Bateria",
        "estilos": "MPB, Pop, Dance",
        "cidade": "Belo Horizonte",
        "uf": "MG",
        "cache": "R$ 400",
        "dias_gig": 11,
    },
    {
        "tipo": "musico_procura_banda",
        "titulo": "Vocalista com 8 anos de experiência procura banda autoral",
        "descricao": "Canto há 8 anos, já participei de bandas de covers e de festivais. "
        "Quero entrar num projeto autoral de indie ou rock alternativo, com ensaios regulares e vontade de gravar.",
        "instrumentos": "Vocal, Violão",
        "estilos": "Indie, Rock alternativo",
        "cidade": "Curitiba",
        "uf": "PR",
    },
    {
        "tipo": "musico_freela",
        "titulo": "Tecladista disponível para freelas, eventos e louvor",
        "descricao": "Toco teclado e piano, leio cifra e partitura. Disponível para casamentos, eventos corporativos, "
        "ministérios de louvor e substituições. Tenho teclado e retorno próprios.",
        "instrumentos": "Teclado, Piano",
        "estilos": "Gospel, MPB, Pop",
        "cidade": "Fortaleza",
        "uf": "CE",
        "cache": "A combinar",
    },
    {
        "tipo": "banda_procura_musico",
        "titulo": "Ministério de louvor procura guitarrista para os cultos de domingo",
        "descricao": "Nossa igreja tem dois cultos aos domingos e ensaio às quintas. "
        "Buscamos guitarrista comprometido, que goste de timbres ambientes e toque em equipe.",
        "instrumentos": "Guitarra",
        "estilos": "Gospel, Worship",
        "cidade": "Recife",
        "uf": "PE",
    },
    {
        "tipo": "gig_freela",
        "titulo": "Sax para happy hour corporativo — 2 horas de jazz e bossa",
        "descricao": "Evento corporativo em hotel. Formação: piano, contrabaixo e sax. "
        "Repertório de standards de jazz e bossa nova.",
        "instrumentos": "Sax",
        "estilos": "Jazz, Bossa nova",
        "cidade": "Rio de Janeiro",
        "uf": "RJ",
        "cache": "R$ 600",
        "dias_gig": 18,
    },
    {
        "tipo": "banda_procura_musico",
        "titulo": "Grupo de samba e pagode procura cavaquinista",
        "descricao": "Roda de samba fixa às sextas e eventos aos sábados. "
        "Procuramos cavaquinista que conheça o repertório clássico (Zeca, Fundo de Quintal, Arlindo).",
        "instrumentos": "Cavaquinho",
        "estilos": "Samba, Pagode",
        "cidade": "Salvador",
        "uf": "BA",
        "cache": "Cachê fixo por evento",
    },
    {
        "tipo": "musico_procura_banda",
        "titulo": "Baterista procura banda de rock/metal para ensaiar e tocar",
        "descricao": "Toco há 12 anos, pedal duplo, influências de Metallica, Foo Fighters e Sepultura. "
        "Tenho kit próprio e disponibilidade à noite.",
        "instrumentos": "Bateria",
        "estilos": "Rock, Metal",
        "cidade": "Porto Alegre",
        "uf": "RS",
    },
]


def _owner_id(c) -> str:
    c.execute("SELECT id FROM users ORDER BY created_at ASC")
    for row in c.fetchall():
        uid = dict(row)["id"]
        if is_superadmin(uid):
            return uid
    raise SystemExit("Nenhum superadmin encontrado para ser dono dos exemplos.")


def remove(c) -> int:
    c.execute("SELECT id FROM gig_classifieds WHERE exemplo = 1")
    ids = [dict(r)["id"] for r in c.fetchall()]
    for cid in ids:
        c.execute("DELETE FROM gig_classified_replies WHERE classified_id = ?", (cid,))
        c.execute("DELETE FROM gig_classifieds WHERE id = ?", (cid,))
    return len(ids)


def main() -> None:
    init_db()
    args = set(sys.argv[1:])
    db = get_db()
    c = db.cursor()
    if "--remove" in args or "--reset" in args:
        n = remove(c)
        db.commit()
        print(f"Removidos {n} exemplos.")
        if "--remove" in args:
            db.close()
            return
    c.execute("SELECT COUNT(*) AS n FROM gig_classifieds WHERE exemplo = 1")
    if dict(c.fetchone())["n"]:
        print("Exemplos já existem (use --reset para recriar).")
        db.close()
        return
    owner = _owner_id(c)
    now = app_now_naive()
    for i, ad in enumerate(EXEMPLOS):
        created = (now - timedelta(hours=7 * i + 2)).strftime("%Y-%m-%d %H:%M:%S")
        data_gig = (now + timedelta(days=ad["dias_gig"])).strftime("%Y-%m-%d") if ad.get("dias_gig") else None
        c.execute(
            """INSERT INTO gig_classifieds
               (id, user_id, band_id, tipo, titulo, descricao, instrumentos, estilos, cidade, uf,
                data_gig, cache, contato_whatsapp, contato_email, ativo, views, created_at, updated_at,
                expires_at, exemplo)
               VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', 1, 0, ?, ?, NULL, 1)""",
            (
                str(uuid.uuid4()), owner, ad["tipo"], ad["titulo"], ad["descricao"],
                ad["instrumentos"], ad["estilos"], ad["cidade"], ad["uf"],
                data_gig, ad.get("cache", ""), created, created,
            ),
        )
    db.commit()
    db.close()
    print(f"Criados {len(EXEMPLOS)} anúncios de exemplo.")


if __name__ == "__main__":
    main()
