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


# ---------------------------------------------------------------- visão estratégica (líderes do PO)

def _orc_info(p: dict, gerencias: dict[str, str]) -> dict:
    return {"orcamento": p["orcamento"], "projeto": p["descricao"], "gerente": p["gerente"], "gerencia": gerencias.get(p["orcamento"], ""),
            "origem": fontes.origem_diretriz(p["origem"], bool(p["asrnp_conv"])), "centro_custo": p["centro_custo"] or "",
            "situacao": "extinto" if p["extinto"] else "contingenciado" if p["contingenciado"] else "ativo",
            "plano": None if (p["contingenciado"] or p["extinto"]) else round(p["plano"], 2)}


def alinhamento(c: sqlite3.Connection) -> dict:
    """Diretriz > RE > RO com os orçamentos (do app e declarados no PO) e as entregas ligadas a cada RO. Valores distintos por orçamento:
    o mesmo orçamento pode servir a vários ROs, então os totais de RE e de diretriz não somam duas vezes."""
    from .api import gerencia_dos_projetos
    num = estrategia.numero
    cat = estrategia.arvore(c)
    por_id = {x["id"]: x for x in cat}
    projs = {p["orcamento"]: p for p in projetos_app(c)}
    ger = gerencia_dos_projetos(c)
    por_cc = {chave_cc(p["centro_custo"]): p["orcamento"] for p in projs.values() if p["centro_custo"]}
    app: dict[tuple, set] = {}
    for o, eid in c.execute("SELECT orcamento, estrategia_id FROM projeto_estrategia"):
        x = por_id.get(eid)
        if x and x["tipo"] in ("po", "re", "diretriz"):
            app.setdefault((x["tipo"], num(x["codigo"])), set()).add(o)
    ent: dict[str, list] = {}
    for r in c.execute("""SELECT x.estrategia_id, e.id, e.descricao, e.mes, e.orcamento, e.kpi, e.meta FROM entrega_estrategia x JOIN entregas e ON e.id=x.entrega_id ORDER BY e.mes, e.id"""):
        x = por_id.get(r["estrategia_id"])
        if x and x["tipo"] == "po":
            ent.setdefault(num(x["codigo"]), []).append({"id": r["id"], "descricao": r["descricao"], "mes": r["mes"], "orcamento": r["orcamento"], "kpi": r["kpi"], "meta": r["meta"]})
    blocos: dict[str, list] = {}
    for b in c.execute("SELECT * FROM po_orcamentos ORDER BY ro, bloco"):
        blocos.setdefault(b["ro"], []).append(dict(b))
    cg = {num(x["codigo"]): x for x in cat if x["tipo"] == "cg"}
    dirs = {num(x["codigo"]): x for x in cat if x["tipo"] == "diretriz"}
    res = {num(x["codigo"]): x for x in cat if x["tipo"] == "re"}

    ros_por_re: dict[str, list] = {}
    for x in (y for y in cat if y["tipo"] == "po"):
        ro = num(x["codigo"])
        orcs = {}
        for o in app.get(("po", ro), set()):
            orcs[o] = "app"
        for b in blocos.get(ro, []):
            o = por_cc.get(chave_cc(b["cc_codigo"])) if b["cc_codigo"] else None
            if o:
                orcs[o] = "ambos" if orcs.get(o) == "app" else orcs.get(o, "po")
        ind = cg.get(num(x["indicador"])) if num(x["indicador"]) else None
        item = {"codigo": ro, "descricao": x["descricao"], "objetivo": x["objetivo"], "meta": x["meta"], "conclusao": x["conclusao"], "responsavel": x["responsavel"],
                "indicador": f"{num(ind['codigo'])}. {ind['descricao']}" if ind else (x["indicador"] or ""), "fomento": x["fomento"],
                "blocos": [{k: b[k] for k in ("bloco", "origem", "financiador", "termo_aditivo", "situacao", "programa", "cc_papel", "cc_codigo")} for b in blocos.get(ro, [])],
                "orcamentos": [{**_orc_info(projs[o], ger), "vinculo": v} for o, v in sorted(orcs.items()) if o in projs and not projs[o]["extinto"]],
                "entregas": ent.get(ro, [])}
        item["sem_cc"] = sum(1 for b in item["blocos"] if not b["cc_codigo"])
        item["status"] = "com_orcamento" if item["orcamentos"] else "so_declarado" if item["blocos"] else "sem_orcamento"
        ros_por_re.setdefault(".".join(ro.split(".")[:2]), []).append(item)

    def valor(orcs: dict) -> float:
        return round(sum(v or 0 for v in orcs.values()), 2)
    saida, todos = [], {}
    for dcod in sorted(dirs, key=lambda k: int(k)):
        res_d = []
        dorcs: dict[str, float | None] = {}
        for rcod in sorted((k for k in res if k.split(".")[0] == dcod), key=lambda k: int(k.split(".")[1])):
            ros = sorted(ros_por_re.get(rcod, []), key=lambda i: int(i["codigo"].split(".")[2]))
            orcs = {o["orcamento"]: o["plano"] for r in ros for o in r["orcamentos"]}
            res_d.append({"codigo": rcod, "descricao": res[rcod]["descricao"], "lider": res[rcod]["lider"], "ros": ros,
                          "orcamentos_re": [_orc_info(projs[o], ger) for o in sorted(app.get(("re", rcod), set())) if o in projs and not projs[o]["extinto"]],
                          "n_ros": len(ros), "n_com_orcamento": sum(1 for r in ros if r["orcamentos"]), "n_entregas": sum(len(r["entregas"]) for r in ros),
                          "n_orcamentos": len(orcs), "valor": valor(orcs)})
            dorcs.update(orcs)
        todos.update(dorcs)
        saida.append({"codigo": dcod, "descricao": dirs[dcod]["descricao"], "res": res_d, "n_ros": sum(r["n_ros"] for r in res_d),
                      "n_com_orcamento": sum(r["n_com_orcamento"] for r in res_d), "n_orcamentos": len(dorcs), "valor": valor(dorcs)})
    todos_ros = [r for d in saida for re_ in d["res"] for r in re_["ros"]]
    ligados = set(todos)
    sem_ro = sorted(o for o, p in projs.items() if o not in ligados and not p["extinto"] and not p["fora_contabilidade"] and p["tipo"] == "despesa" and (p["plano"] > 0.005 or p["contingenciado"]))
    return {"diretrizes": saida, "po_carregado": bool(blocos),
            "kpis": {"ros": len(todos_ros), "ros_com_orcamento": sum(1 for r in todos_ros if r["orcamentos"]), "ros_so_declarado": sum(1 for r in todos_ros if r["status"] == "so_declarado"),
                     "ros_sem_orcamento": sum(1 for r in todos_ros if not r["orcamentos"] and not r["blocos"]), "ros_com_entregas": sum(1 for r in todos_ros if r["entregas"]),
                     "orcamentos_ligados": len(ligados), "valor_ligado": valor(todos),
                     "orcamentos_sem_ro": len(sem_ro), "valor_sem_ro": round(sum(projs[o]["plano"] for o in sem_ro if not projs[o]["contingenciado"]), 2)},
            "sem_ro": [_orc_info(projs[o], ger) for o in sem_ro]}


# ---------------------------------------------------------------- planilha simples para os gestores fazerem os vínculos

def modelo_vinculos(c: sqlite3.Connection, orcamentos: list[str]) -> bytes:
    """Planilha para os gestores indicarem, por projeto e por entrega, a que ROs do PO estão ligados. Volta pelo importador."""
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation  # noqa: F401
    num = estrategia.numero
    cat = estrategia.arvore(c)
    por_id = {x["id"]: x for x in cat}
    ros = [x for x in cat if x["tipo"] == "po"]
    projs = {p["orcamento"]: p for p in projetos_app(c)}
    app: dict[str, set] = {}
    ent_ros: dict[int, set] = {}
    for o, eid in c.execute("SELECT orcamento, estrategia_id FROM projeto_estrategia"):
        if por_id.get(eid, {"tipo": ""})["tipo"] == "po":
            app.setdefault(o, set()).add(num(por_id[eid]["codigo"]))
    for en, eid in c.execute("SELECT entrega_id, estrategia_id FROM entrega_estrategia"):
        if por_id.get(eid, {"tipo": ""})["tipo"] == "po":
            ent_ros.setdefault(en, set()).add(num(por_id[eid]["codigo"]))
    po_por_cc: dict[str, set] = {}
    for b in c.execute("SELECT ro, cc_codigo FROM po_orcamentos WHERE cc_codigo<>''"):
        po_por_cc.setdefault(chave_cc(b["cc_codigo"]), set()).add(b["ro"])
    ordem = lambda s: tuple(int(n) for n in s.split("."))      # noqa: E731
    wb = Workbook()
    ws = wb.active
    ws.title = "Vínculos"
    azul, verde = PatternFill("solid", fgColor="1F3A5F"), PatternFill("solid", fgColor="FFF4CC")
    ws["A1"] = "Vínculos estratégicos: projetos e entregas com os ROs do PO 2027"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = ("Preencha só a coluna amarela, com os códigos dos ROs separados por ponto e vírgula (ex.: 7.1.1; 7.1.3). Consulte a aba 'ROs do PO'. "
                "A linha do projeto liga o orçamento; as linhas de entrega ligam cada entrega. Não altere as colunas A e B. Depois, envie a planilha de volta no app (Alinhamento estratégico).")
    ws["A2"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells("A2:H2")
    ws.row_dimensions[2].height = 48
    cab = ["Orçamento", "ID da entrega", "Nível", "Projeto / entrega", "Gerente", "Origem", "ROs do PO (preencher)", "Sugestão do PO pelo centro de custo"]
    for j, t in enumerate(cab, 1):
        x = ws.cell(row=4, column=j, value=t)
        x.font, x.fill = Font(bold=True, color="FFFFFF"), azul
        x.alignment = Alignment(wrap_text=True, vertical="center")
    r = 4
    for o in sorted(orcamentos):
        p = projs.get(o)
        if not p or p["extinto"]:
            continue
        sug = "; ".join(sorted(po_por_cc.get(chave_cc(p["centro_custo"]), set()), key=ordem)) if p["centro_custo"] else ""
        r += 1
        for j, v in enumerate([o, "", "Projeto", p["descricao"], p["gerente"], fontes.origem_diretriz(p["origem"], bool(p["asrnp_conv"])),
                               "; ".join(sorted(app.get(o, set()), key=ordem)), sug], 1):
            ws.cell(row=r, column=j, value=v)
        for j in range(1, 9):
            ws.cell(row=r, column=j).font = Font(bold=True)
        ws.cell(row=r, column=7).fill = verde
        for e in c.execute("SELECT id, descricao, mes FROM entregas WHERE orcamento=? ORDER BY ordem, id", (o,)):
            r += 1
            for j, v in enumerate([o, e["id"], "Entrega", "   " + e["descricao"], "", "", "; ".join(sorted(ent_ros.get(e["id"], set()), key=ordem)), ""], 1):
                ws.cell(row=r, column=j, value=v)
            ws.cell(row=r, column=7).fill = verde
    for col, w in zip("ABCDEFGH", (11, 11, 10, 60, 24, 26, 30, 30)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "E5"
    ws2 = wb.create_sheet("ROs do PO")
    for j, t in enumerate(["RO", "RE", "Diretriz", "Enunciado", "Responsável", "Indicador do CG", "Conclusão"], 1):
        x = ws2.cell(row=1, column=j, value=t)
        x.font, x.fill = Font(bold=True, color="FFFFFF"), azul
    dirs = {num(x["codigo"]): x["descricao"] for x in cat if x["tipo"] == "diretriz"}
    for i, x in enumerate(sorted(ros, key=lambda y: ordem(num(y["codigo"]))), 2):
        n = num(x["codigo"])
        for j, v in enumerate([n, ".".join(n.split(".")[:2]), dirs.get(n.split(".")[0], n.split(".")[0]), x["descricao"], x["responsavel"], x["indicador"], x["conclusao"]], 1):
            ws2.cell(row=i, column=j, value=v).alignment = Alignment(wrap_text=True, vertical="top")
    for col, w in zip("ABCDEFG", (9, 8, 36, 80, 16, 14, 11)):
        ws2.column_dimensions[col].width = w
    ws2.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def ler_vinculos(grades: list[list[list]]) -> list[dict]:
    """Linhas da planilha de vínculos: {linha, orcamento, entrega (id ou None), ros (lista de códigos)}."""
    g = next((x for x in grades if any(_n(c) == "orcamento" for l in x[:6] for c in l)), None)
    if g is None:
        return []
    h = next(i for i, l in enumerate(g) if any(_n(c) == "orcamento" for c in l))
    cab = [_n(x) for x in g[h]]
    col = lambda n: next((i for i, c in enumerate(cab) if c.startswith(n)), None)
    io_, ie, ir = col("orcamento"), col("iddaentrega"), col("rosdopo")
    if io_ is None or ir is None:
        return []
    saida = []
    for k, l in enumerate(g[h + 1:], h + 2):
        o = _txt(l[io_]) if io_ < len(l) else ""
        if not o:
            continue
        eid = l[ie] if ie is not None and ie < len(l) else None
        try:
            eid = int(eid) if eid not in (None, "") else None
        except (TypeError, ValueError):
            eid = None
        bruto = str(l[ir] or "") if ir < len(l) else ""
        saida.append({"linha": k, "orcamento": o, "entrega": eid, "ros": [t for t in re.split(r"[;,\s]+", bruto) if t]})
    return saida


def aplicar_vinculos_planilha(c: sqlite3.Connection, linhas: list[dict], permitidos: set[str], gravar: bool) -> dict:
    """Atualiza os vínculos com ROs (só os de tipo RO; diretriz, RE e CG ficam como estão). Linha do projeto vale pelo projeto, linha de entrega pela entrega."""
    cat = {estrategia.numero(x["codigo"]): x["id"] for x in c.execute("SELECT id, codigo FROM estrategia WHERE tipo='po'")}
    ids_po = set(cat.values())
    erros, mudancas, n_proj, n_ent = [], [], 0, 0
    for l in linhas:
        if l["orcamento"] not in permitidos:
            erros.append(f"Linha {l['linha']}: você não tem acesso ao orçamento {l['orcamento']}.")
            continue
        ruins = [t for t in l["ros"] if estrategia.numero(t) not in cat or estrategia.numero(t) != t.strip()]
        if ruins:
            erros.append(f"Linha {l['linha']}: RO desconhecido: {', '.join(ruins)}.")
            continue
        novos = {cat[estrategia.numero(t)] for t in l["ros"]}
        if l["entrega"] is None:
            atual = {r[0] for r in c.execute("SELECT estrategia_id FROM projeto_estrategia WHERE orcamento=?", (l["orcamento"],))} & ids_po
            if atual == novos:
                continue
            n_proj += 1
            mudancas.append({"linha": l["linha"], "orcamento": l["orcamento"], "nivel": "projeto", "entra": sorted(_cod(c, novos - atual)), "sai": sorted(_cod(c, atual - novos))})
            if gravar:
                for i in atual - novos:
                    c.execute("DELETE FROM projeto_estrategia WHERE orcamento=? AND estrategia_id=?", (l["orcamento"], i))
                for i in novos - atual:
                    c.execute("INSERT INTO projeto_estrategia (orcamento, estrategia_id) VALUES (?,?)", (l["orcamento"], i))
        else:
            if not c.execute("SELECT 1 FROM entregas WHERE id=? AND orcamento=?", (l["entrega"], l["orcamento"])).fetchone():
                erros.append(f"Linha {l['linha']}: a entrega {l['entrega']} não pertence ao orçamento {l['orcamento']}.")
                continue
            atual = {r[0] for r in c.execute("SELECT estrategia_id FROM entrega_estrategia WHERE entrega_id=?", (l["entrega"],))} & ids_po
            if atual == novos:
                continue
            n_ent += 1
            mudancas.append({"linha": l["linha"], "orcamento": l["orcamento"], "nivel": f"entrega {l['entrega']}", "entra": sorted(_cod(c, novos - atual)), "sai": sorted(_cod(c, atual - novos))})
            if gravar:
                for i in atual - novos:
                    c.execute("DELETE FROM entrega_estrategia WHERE entrega_id=? AND estrategia_id=?", (l["entrega"], i))
                for i in novos - atual:
                    c.execute("INSERT INTO entrega_estrategia (entrega_id, estrategia_id) VALUES (?,?)", (l["entrega"], i))
    return {"linhas": len(linhas), "projetos_alterados": n_proj, "entregas_alteradas": n_ent, "mudancas": mudancas[:200], "erros": erros[:100]}


def _cod(c: sqlite3.Connection, ids: set[int]) -> list[str]:
    return [estrategia.numero(r[0]) for i in ids for r in c.execute("SELECT codigo FROM estrategia WHERE id=?", (i,))]
