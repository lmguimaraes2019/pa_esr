"""Informa o centro de custo do PCO nos projetos do plano, conforme a lista enviada pelo PMO (30/11/2026), com os 5 codigos que divergiam ajustados ao cadastro do Protheus (Saldo por Periodo DSS3).

Uso (na VPS):  docker compose exec app python -m app.lancar_centros_custo            (confere e mostra o que mudaria)
               docker compose exec app python -m app.lancar_centros_custo --gravar   (grava)

Critérios:
- o projeto é encontrado pelo nome (sem acento, hífen ou espaço);
- só grava se todos os projetos da lista forem encontrados (um por nome) e nenhum código se repetir;
- se o projeto já tem outro código, a mudança é mostrada como "TROCA" e gravada, com registro no histórico.
"""
from __future__ import annotations

import re
import sys
import unicodedata

from .db import audit, tx

AUTOR = "carga centros de custo"
LISTA = [
    ("0020000002336", "DSS-ESR-FOMENTO-CONSULTORIA-EDUCACIONAL-INDICADOR-10"),
    ("0030000003018", "DSS-ESR-RA-GACAD"),
    ("0030000003010", "DSS-ESR-RA-GESTAO DE TERCEIROS"),
    ("0200000000601", "DSS-ESR-ASSOCIACAO-GESTAO OPERACIONAL DE VENDAS DAS UNIDADES"),
    ("0020000000378", "DSS-ESR-FOMENTO-GESTAO DAS VAGAS CG"),
    ("0030000002651", "DSS-ESR-RA-INFOVIA ESTADUAIS NORTE"),
    ("0200000002882", "DSS-ESR-ASSOCIACAO-HACKER DO BEM-PESSOAL"),
    ("0000000000629", "DSS-ESR-FOMENTO-ACOES-INTERNACIONAIS"),
    ("0020000001063", "DSS-ESR-FOMENTO-PESSOAL"),
    ("0030000003007", "DSS-ESR-RA-GESTAO OPERACIONAL DA ESR"),
    ("0030000003017", "DSS-ESR-RA-PESSOAL"),
    ("0200000001044", "DSS-ESR-ASSOCIACAO-GROWTH"),
    ("0030000003009", "DSS-ESR-RA-GROWTH"),
    ("0020000002902", "DSS-ESR-FOMENTO-COMPUTACAO PESSOAL E LICENCA DE SOFTWARE"),
    ("0020000000888", "DSS-ESR-FOMENTO-GESTAO DE TI DA ESR"),
    ("0000000000632", "DSS-ESR-RA- GTIC EVOLUCOES SISTEMICAS"),
    ("0000000000631", "DSS-ESR-RA-APLICATIVO ESR"),
    ("0030000003008", "DSS-ESR-RA-SUSTENTACAO TI"),
]


def chave(txt: str) -> str:
    s = unicodedata.normalize("NFKD", txt or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def executar(c, gravar: bool = False, saida=print) -> int:
    projetos = c.execute("SELECT orcamento, descricao, centro_custo FROM projetos WHERE tipo='despesa'").fetchall()
    erros, mudancas = [], []
    codigos = [cod for cod, _ in LISTA]
    for cod in {x for x in codigos if codigos.count(x) > 1}:
        erros.append(f"O código {cod} aparece mais de uma vez na lista.")
    for cod, nome in LISTA:
        achados = [p for p in projetos if chave(p["descricao"]) == chave(nome)]
        if len(achados) != 1:
            erros.append(f"'{nome}': {len(achados)} projeto(s) encontrado(s) no app.")
            continue
        mudancas.append((cod, achados[0]))
    destinos = {p["orcamento"] for _, p in mudancas}
    for cod, p in mudancas:      # um código só pode estar em um orçamento (fora os que esta carga também muda)
        outro = c.execute("SELECT orcamento FROM projetos WHERE centro_custo=? AND orcamento<>?", (cod, p["orcamento"])).fetchone()
        if outro and outro["orcamento"] not in destinos:
            erros.append(f"O código {cod} já está no orçamento {outro['orcamento']}, que não faz parte da lista.")
    if erros:
        saida("NADA GRAVADO. Corrija antes:")
        for e in erros:
            saida("  - " + e)
        return 1
    novos = trocas = iguais = 0
    for cod, p in mudancas:
        atual = p["centro_custo"] or ""
        if atual == cod:
            iguais += 1
            situacao = "igual"
        elif atual:
            trocas += 1
            situacao = f"TROCA (era {atual})"
        else:
            novos += 1
            situacao = "novo"
        saida(f"{p['orcamento']:>8}  {cod}  {situacao:<28} {p['descricao']}")
    saida(f"\n{novos} novo(s), {trocas} troca(s), {iguais} já igual(is).")
    if not gravar:
        saida("Conferência apenas. Use --gravar para gravar.")
        return 0
    # libera todos os códigos que serão trocados antes de gravar, para trocas cruzadas não esbarrarem na regra de unicidade
    for cod, p in mudancas:
        if (p["centro_custo"] or "") not in ("", cod):
            c.execute("UPDATE projetos SET centro_custo='' WHERE orcamento=?", (p["orcamento"],))
    for cod, p in mudancas:
        if (p["centro_custo"] or "") != cod:
            c.execute("UPDATE projetos SET centro_custo=? WHERE orcamento=?", (cod, p["orcamento"]))
            audit(c, AUTOR, "informou o centro de custo", p["orcamento"], detalhe=f"{p['centro_custo'] or 'vazio'} para {cod}")
    saida("Gravado.")
    return 0


if __name__ == "__main__":
    with tx() as conn:
        codigo = executar(conn, gravar="--gravar" in sys.argv)
    sys.exit(codigo)
