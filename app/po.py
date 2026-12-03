"""Plano Operacional (PO) 2027: leitura dos blocos de orçamento de cada RO e conferência com os projetos do app.

A planilha do detalhamento do PO traz, para cada RO, até cinco blocos de orçamento (origem, financiador, termo aditivo, situação do recurso,
programa e o centro de custo do PCO). O código do centro de custo é a chave que liga o RO ao projeto do app.
"""
from __future__ import annotations

import re
import sqlite3

from . import config, estrategia, fontes
from .db import MESES

BLOCOS = 5
ORIGEM_PO = {"cgfomentoordinario": "ordinario", "cgfomentoextraordinario": "extraordinario", "asrnp": "asrnp", "asrnpconv": "asrnp", "asrnpconv ": "asrnp"}
ROTULO_ORIGEM = {"ordinario": "CG/Fomento Ordinário", "extraordinario": "CG/Fomento Extraordinário", "asrnp": "AsRNP"}


def _n(t) -> str:
    import unicodedata
    s = "".join(ch for ch in unicodedata.normalize("NFD", str(t or "")) if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _txt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    t = str(v).strip()
    return "" if _n(t) in ("naoseaplica",) else t


def codigo_cc(v) -> str:
    """Centro de custo como texto só com dígitos (o Excel pode entregá-lo como número)."""
    if v is None or v == "":
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    d = re.sub(r"\D", "", str(v))
    return d.zfill(13) if d and len(d) < 13 else d


def chave_cc(cod: str) -> str:
    return (cod or "").lstrip("0")


def familia_origem(t: str) -> str:
    n = _n(t)
    return ORIGEM_PO.get(n, "")


def familia_app(origem: str, conv: bool = False) -> str:
    o = fontes.origem_diretriz(origem, conv)
    return "ordinario" if "Ordin" in o else "extraordinario" if "Extraordin" in o else "asrnp" if "AsRNP" in o else ""


def ler_blocos(grades: list[list[list]]) -> list[dict]:
    """Blocos de orçamento de todas as abas de RE (aba com a coluna 'ID RO'). Só entram blocos com origem ou centro de custo."""
    saida = []
    for g in grades:
        h = next((i for i, l in enumerate(g) if any(_n(x) == "idro" for x in l)), None)
        if h is None:
            continue
        cab = [_n(x) for x in g[h]]
        ix = {}
        for j, c in enumerate(cab):
            ix.setdefault(c, j)
        for l in g[h + 1:]:
            ro = str(l[0] or "").strip() if l else ""
            if not re.fullmatch(r"\d+\.\d+\.\d+", ro):
                continue
            pega = lambda nome: _txt(l[ix[nome]]) if nome in ix and ix[nome] < len(l) else ""
            for b in range(1, BLOCOS + 1):
                origem = pega(f"origem{b}")
                bruto = next((l[ix[k]] for k in (f"centrodecusto{b}codigopco", f"orcamento{b}codigopco") if k in ix and ix[k] < len(l) and l[ix[k]] not in (None, "")), None)
                cc = codigo_cc(bruto)
                if not (origem or cc):
                    continue
                prog = pega(f"programacontratualizado{b}") if b > 1 or not pega("programainstitucional1") else pega("programainstitucional1")
                if _n(prog) == "outro" or not prog:
                    prog = pega(f"qualcontratualizado{b}") or prog
                if b == 1 and (not prog or _n(prog) == "nenhum"):
                    prog = pega("qualinstitucional") or pega("programainstitucionalcandidato") or prog
                saida.append({"ro": ro, "bloco": b, "diretriz": ro.split(".")[0], "re": ".".join(ro.split(".")[:2]), "origem": origem,
                              "financiador": pega(f"financiadorfontedareceita{b}"), "termo_aditivo": pega(f"termoaditivo{b}"), "situacao": pega(f"situacaodorecurso{b}"),
                              "ploa": pega(f"constanoploa2027{b}"), "pac": pega(f"entregaescopodopac{b}"), "programa": prog,
                              "cc_papel": pega(f"centrodecusto{b}pooups"), "cc_codigo": cc})
    return saida


def gravar_blocos(c: sqlite3.Connection, blocos: list[dict], arquivo: str, usuario: str) -> int:
    """Substitui os blocos das diretrizes presentes no arquivo (reenviar uma diretriz atualiza só ela)."""
    for d in {b["diretriz"] for b in blocos}:
        c.execute("DELETE FROM po_orcamentos WHERE diretriz=?", (d,))
    for b in blocos:
        c.execute("""INSERT OR REPLACE INTO po_orcamentos (ro, bloco, diretriz, re, origem, financiador, termo_aditivo, situacao, ploa, pac, programa, cc_papel, cc_codigo, arquivo, importado_por)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (b["ro"], b["bloco"], b["diretriz"], b["re"], b["origem"], b["financiador"], b["termo_aditivo"], b["situacao"], b["ploa"], b["pac"], b["programa"],
                   b["cc_papel"], b["cc_codigo"], arquivo[:200], usuario))
    return len(blocos)


# ---------------------------------------------------------------- conferência com os orçamentos

def projetos_app(c: sqlite3.Connection) -> list[dict]:
    soma = " + ".join(f"COALESCE(l.{m},0)" for m in MESES)
    rows = c.execute(f"""SELECT p.orcamento, p.descricao, p.gerente, p.centro_custo, p.contingenciado, p.extinto, p.fora_contabilidade, p.tipo, p.asrnp_conv,
                                COALESCE(NULLIF(p.origem_2027,''), p.origem) AS origem,
                                (SELECT COALESCE(SUM({soma}),0) FROM linhas l WHERE l.ciclo=? AND l.orcamento=p.orcamento) AS plano
                         FROM projetos p WHERE p.tipo='despesa'""", (config.CICLO_PLANO,)).fetchall()
    return [dict(r) for r in rows]


def validar(c: sqlite3.Connection) -> dict:
    blocos = [dict(r) for r in c.execute("SELECT * FROM po_orcamentos ORDER BY diretriz+0, re, ro, bloco")]
    ros = {estrategia.numero(r["codigo"]): dict(r) for r in c.execute("SELECT * FROM estrategia WHERE tipo='po'")}
    projs = projetos_app(c)
    por_cc = {chave_cc(p["centro_custo"]): p for p in projs if p["centro_custo"]}
    vinc = {}      # orçamento -> ROs vinculados no app (direto ou por entrega)
    cat = {r["id"]: r for r in c.execute("SELECT id, tipo, codigo FROM estrategia")}
    for r in c.execute("SELECT orcamento, estrategia_id FROM projeto_estrategia"):
        if cat.get(r[1], {"tipo": ""})["tipo"] == "po":
            vinc.setdefault(r[0], set()).add(estrategia.numero(cat[r[1]]["codigo"]))
    for r in c.execute("SELECT e.orcamento, x.estrategia_id FROM entrega_estrategia x JOIN entregas e ON e.id=x.entrega_id"):
        if cat.get(r[1], {"tipo": ""})["tipo"] == "po":
            vinc.setdefault(r[0], set()).add(estrategia.numero(cat[r[1]]["codigo"]))

    linhas, problemas = [], []
    def prob(gravidade, tipo, ro, orc, texto):
        problemas.append({"gravidade": gravidade, "tipo": tipo, "ro": ro, "orcamento": orc, "texto": texto})
    ccs_po = set()
    for b in blocos:
        p = por_cc.get(chave_cc(b["cc_codigo"])) if b["cc_codigo"] else None
        if b["cc_codigo"]:
            ccs_po.add(chave_cc(b["cc_codigo"]))
        fam_po, fam_app = familia_origem(b["origem"]), familia_app(p["origem"], bool(p["asrnp_conv"])) if p else ""
        linha = {**b, "projeto": p["descricao"] if p else "", "orc_app": p["orcamento"] if p else "", "origem_app": p["origem"] if p else "",
                 "plano": round(p["plano"], 2) if p else None, "situacao_app": ("extinto" if p and p["extinto"] else "contingenciado" if p and p["contingenciado"] else "ativo") if p else "",
                 "vinculado": bool(p and b["ro"] in vinc.get(p["orcamento"], set()))}
        linhas.append(linha)
        if not b["cc_codigo"]:
            prob("aviso", "sem_cc", b["ro"], "", f"RO {b['ro']}, bloco {b['bloco']} ({b['origem'] or 'sem origem'}): ainda sem centro de custo no PO.")
            continue
        if not p:
            prob("erro", "cc_inexistente", b["ro"], "", f"RO {b['ro']}, bloco {b['bloco']}: o centro de custo {b['cc_codigo']} não está em nenhum projeto do app.")
            continue
        if p["extinto"]:
            prob("erro", "extinto", b["ro"], p["orcamento"], f"RO {b['ro']} aponta para {p['orcamento']} ({p['descricao']}), que é uma ação extinta.")
        elif p["contingenciado"]:
            prob("aviso", "contingenciado", b["ro"], p["orcamento"], f"RO {b['ro']} aponta para {p['orcamento']} ({p['descricao']}), que está contingenciado.")
        if fam_po and fam_app and fam_po != fam_app:
            prob("erro", "origem", b["ro"], p["orcamento"], f"RO {b['ro']}: origem {b['origem']} no PO, mas {p['origem']} no app ({p['orcamento']}).")
        if not p["extinto"] and not p["contingenciado"] and p["plano"] <= 0.005:
            prob("aviso", "sem_valor", b["ro"], p["orcamento"], f"RO {b['ro']} aponta para {p['orcamento']} ({p['descricao']}), que não tem valor em 2027.")
        if b["ro"] not in vinc.get(p["orcamento"], set()):
            prob("info", "vinculo_a_criar", b["ro"], p["orcamento"], f"{p['orcamento']} ({p['descricao']}) ainda não está vinculado ao RO {b['ro']} no app.")
    todos_ros = {b["ro"] for b in blocos} | {k for k in ros if k.split(".")[0] in {b["diretriz"] for b in blocos}}
    for ro in sorted(todos_ros, key=lambda x: tuple(int(n) for n in x.split(".") if n.isdigit())):
        if not any(b["ro"] == ro for b in blocos):
            prob("aviso", "ro_sem_orcamento", ro, "", f"RO {ro}: o PO não declara nenhum orçamento para ele.")
        elif not any(b["ro"] == ro and b["cc_codigo"] for b in blocos):
            prob("aviso", "ro_sem_orcamento", ro, "", f"RO {ro}: nenhum bloco do PO tem centro de custo ainda.")
    # vínculos que o app tem e o PO não confirma
    po_ros_por_cc: dict[str, set[str]] = {}
    for b in blocos:
        if b["cc_codigo"]:
            po_ros_por_cc.setdefault(chave_cc(b["cc_codigo"]), set()).add(b["ro"])
    diretrizes_po = {b["diretriz"] for b in blocos}
    for o, ros_app in sorted(vinc.items()):
        p = next((x for x in projs if x["orcamento"] == o), None)
        if not p or p["contingenciado"] or p["extinto"]:
            continue
        for ro in sorted(ros_app):
            if ro.split(".")[0] in diretrizes_po and ro not in po_ros_por_cc.get(chave_cc(p["centro_custo"]), set()):
                prob("aviso", "vinculo_fora_do_po", ro, o, f"{o} ({p['descricao']}) está vinculado ao RO {ro} no app, mas o PO não declara o centro de custo dele nesse RO.")
    # orçamentos do app com valor em 2027 que nenhum RO declara
    sem_ro = []
    for p in projs:
        if p["extinto"] or p["contingenciado"] or p["fora_contabilidade"] or p["plano"] <= 0.005:
            continue
        if not p["centro_custo"]:
            prob("aviso", "app_sem_cc", "", p["orcamento"], f"{p['orcamento']} ({p['descricao']}): sem centro de custo no app; não dá para localizar no PO.")
        elif chave_cc(p["centro_custo"]) not in ccs_po and blocos:
            sem_ro.append({"orcamento": p["orcamento"], "projeto": p["descricao"], "centro_custo": p["centro_custo"], "plano": round(p["plano"], 2), "gerente": p["gerente"]})
            prob("aviso", "orcamento_sem_ro", "", p["orcamento"], f"{p['orcamento']} ({p['descricao']}): o centro de custo {p['centro_custo']} não aparece em nenhum RO do PO carregado.")
    cont = {t: sum(1 for x in problemas if x["tipo"] == t) for t in {x["tipo"] for x in problemas}}
    return {"carregado": bool(blocos), "diretrizes": sorted(diretrizes_po, key=int), "ros": len({b["ro"] for b in blocos}), "blocos": len(blocos),
            "arquivos": sorted({b["arquivo"] for b in blocos if b["arquivo"]}), "linhas": linhas, "problemas": problemas, "contagem": cont,
            "erros": sum(1 for x in problemas if x["gravidade"] == "erro"), "avisos": sum(1 for x in problemas if x["gravidade"] == "aviso"),
            "sugestoes": sum(1 for x in problemas if x["tipo"] == "vinculo_a_criar"), "sem_ro": sem_ro,
            "enunciados": {k: v["descricao"] for k, v in ros.items()}}


def aplicar_vinculos(c: sqlite3.Connection) -> list[tuple[str, str]]:
    """Cria no app os vínculos projeto-RO que o PO declara pelo centro de custo (só acrescenta; nunca remove). Ignora extintos e contingenciados."""
    cat = {estrategia.numero(r["codigo"]): r["id"] for r in c.execute("SELECT id, codigo FROM estrategia WHERE tipo='po'")}
    por_cc = {chave_cc(p["centro_custo"]): p for p in projetos_app(c) if p["centro_custo"] and not p["extinto"] and not p["contingenciado"]}
    criados = []
    for b in c.execute("SELECT ro, cc_codigo FROM po_orcamentos WHERE cc_codigo<>''").fetchall():
        p, eid = por_cc.get(chave_cc(b["cc_codigo"])), cat.get(b["ro"])
        if p and eid and not c.execute("SELECT 1 FROM projeto_estrategia WHERE orcamento=? AND estrategia_id=?", (p["orcamento"], eid)).fetchone():
            c.execute("INSERT INTO projeto_estrategia (orcamento, estrategia_id) VALUES (?,?)", (p["orcamento"], eid))
            criados.append((p["orcamento"], b["ro"]))
    return criados
