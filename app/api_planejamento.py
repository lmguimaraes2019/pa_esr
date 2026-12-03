"""Visão do planejamento 2027: o que falta em cada etapa, por projeto, e a conclusão de cada usuário."""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import config, viagens as vg
from .api import _arred, _chave_nome, _conn, exige_acesso, exige_admin, excluindo_contingenciados, ids_contingenciados, permitidos, proprios, usuario_liberado
from .api_eventos import _calc as _calc_evento, _dolar
from .api_headcount import _calc as _calc_hc, _reajuste
from . import fontes, pessoal
from .db import MESES, audit, tx

router = APIRouter(prefix="/api/planejamento")


class ConcluirIn(BaseModel):
    concluido: bool = True
    obs: str = Field(default="", max_length=500)


def resumir(c: sqlite3.Connection, ids: list[str]) -> dict[str, dict]:
    """Situação de cada projeto nas cinco etapas do plano 2027."""
    ids = sorted(ids)
    marks = ",".join("?" for _ in ids) or "''"
    nomes = {r["orcamento"]: r for r in c.execute(f"SELECT orcamento, descricao, gerente, novo, tipo, contingenciado, finalidade, financiamento, COALESCE(NULLIF(origem_2027, ''), origem) AS origem FROM projetos WHERE orcamento IN ({marks})", ids)}
    fnomes = {f["codigo"]: f["nome"] for f in fontes.lista_fontes(c)}
    out = {o: {"orcamento": o, "projeto": nomes[o]["descricao"], "gerente": nomes[o]["gerente"], "novo": bool(nomes[o]["novo"]),
               "despesas": {"aprovado": 0.0, "plano": 0.0, "linhas": 0, "ajustadas": 0, "novas": 0, "excluidas": 0, "bloqueadas": 0},
               "receitas": {"n": 0, "total": 0.0},
               "viagens": {"n": 0, "total": 0.0, "pendentes": 0},
               "eventos": {"n": 0, "total": 0.0, "pendentes": 0},
               "headcount": {"n": 0, "total": 0.0, "pendentes": 0},
               "entregas": {"n": 0, "sem_conexao": 0, "pendentes": 0, "vinculado": False, "motivo": ""},
               "financiamento": {"fonte": fontes.efetivo(nomes[o]["origem"], nomes[o]["financiamento"]), "nome": fnomes.get(fontes.efetivo(nomes[o]["origem"], nomes[o]["financiamento"]), ""), "pendentes": 0}} for o in ids if o in nomes}

    # despesas: compara cada linha de 2027 com a de 2026
    usadas: set[int] = set()
    sql = (f"SELECT l.orcamento, l.fonte, l.base_id, {', '.join('l.' + m for m in MESES)}, "
           f"{', '.join('b.' + m + ' AS b_' + m for m in MESES)} FROM linhas l LEFT JOIN linhas b ON b.id=l.base_id "
           f"WHERE l.ciclo=? AND l.orcamento IN ({marks})")
    for r in c.execute(sql, (config.CICLO_PLANO, *ids)):
        d = out[r["orcamento"]]["despesas"]
        d["linhas"] += 1
        d["plano"] += sum(r[m] for m in MESES)
        if r["base_id"] is not None:
            usadas.add(r["base_id"])
        if r["fonte"] != "manual":
            d["bloqueadas"] += 1
        elif r["base_id"] is None:
            d["novas"] += 1
        elif any(abs(r[m] - r["b_" + m]) >= 0.005 for m in MESES):
            d["ajustadas"] += 1
    for r in c.execute(f"SELECT id, orcamento, {'+'.join(MESES)} AS t FROM linhas WHERE ciclo=? AND orcamento IN ({marks})", (config.CICLO_BASE, *ids)):
        d = out[r["orcamento"]]["despesas"]
        d["aprovado"] += r["t"]
        if r["id"] not in usadas:
            d["excluidas"] += 1

    for r in c.execute(f"SELECT orcamento, {'+'.join(MESES)} AS t FROM receitas WHERE ciclo=? AND orcamento IN ({marks})", (config.CICLO_PLANO, *ids)):
        out[r["orcamento"]]["receitas"]["n"] += 1
        out[r["orcamento"]]["receitas"]["total"] += r["t"]

    tar, bv, dolar = vg.tarifas_map(c), vg.bagagem_vezes(c), _dolar(c)
    for v in c.execute(f"SELECT * FROM viagens WHERE ciclo=? AND orcamento IN ({marks})", (config.CICLO_PLANO, *ids)):
        t = tar.get((v["tipo"], v["origem"], v["destino"]))
        x = out[v["orcamento"]]["viagens"]
        x["n"] += 1
        x["total"] += vg.calcular(v["tipo"], t, v["n_viagens"], v["dias"], v["pernoites"], bv, v["viajante"])["total"]
        if t is None or not v["edt"] or not v["tarefa"]:
            x["pendentes"] += 1
    for r in c.execute(f"SELECT * FROM eventos WHERE orcamento IN ({marks})", ids):
        d = _calc_evento(r, tar, bv, dolar)
        x = out[r["orcamento"]]["eventos"]
        x["n"] += 1; x["total"] += d["total"]; x["pendentes"] += 0 if d["completo"] else 1
    par, reaj = pessoal.parametros(c), _reajuste(c)
    for r in c.execute(f"SELECT * FROM headcount WHERE orcamento IN ({marks})", ids):
        d = _calc_hc(r, par, reaj)
        x = out[r["orcamento"]]["headcount"]
        x["n"] += r["quantidade"]; x["total"] += d["custo_pessoal_2027"]; x["pendentes"] += 1 if d["faltando"] else 0
        if d["custo_equip_2027"] and d["equip_orcamento"] == r["orcamento"]:
            x["total"] += d["custo_equip_2027"]
    for r in c.execute(f"SELECT * FROM headcount WHERE orcamento_equip<>'' AND orcamento_equip IN ({marks}) AND orcamento_equip<>orcamento", ids):      # equipamentos custeados por este projeto
        out[r["orcamento_equip"]]["headcount"]["total"] += _calc_hc(r, par, reaj)["custo_equip_2027"]

    for r in c.execute(f"""SELECT e.orcamento, COUNT(*) n,
                           SUM(CASE WHEN e.kpi='' AND NOT EXISTS (SELECT 1 FROM entrega_estrategia x WHERE x.entrega_id=e.id) THEN 1 ELSE 0 END) sem
                           FROM entregas e WHERE e.orcamento IN ({marks}) GROUP BY e.orcamento""", ids):
        out[r["orcamento"]]["entregas"].update(n=r["n"], sem_conexao=r["sem"] or 0)
    ligados = {r[0] for r in c.execute(f"SELECT orcamento FROM projeto_estrategia WHERE orcamento IN ({marks})", ids)}
    ligados |= {r[0] for r in c.execute(f"SELECT DISTINCT e.orcamento FROM entregas e JOIN entrega_estrategia x ON x.entrega_id=e.id WHERE e.orcamento IN ({marks})", ids)}
    for o in out:
        out[o]["entregas"]["vinculado"] = o in ligados

    for o, p in out.items():
        if nomes[o]["tipo"] == "receita":      # orçamento de receita: o total das linhas é receita (resultado positivo), não despesa
            p["receitas"]["total"] += p["despesas"]["plano"]
            p["receitas"]["n"] += p["despesas"]["linhas"]
            p["despesas"]["aprovado"] = p["despesas"]["plano"] = 0.0
        for k in ("despesas", "receitas", "viagens", "eventos", "headcount"):
            for f in ("aprovado", "plano", "total"):
                if f in p[k]:
                    p[k][f] = _arred(p[k][f])
        # todo projeto de despesa com orçamento em 2027 precisa informar as entregas previstas (exceto o contingenciado)
        # projetos de gestão da área e de headcount não têm entregas: ficam fora dessa pendência
        if nomes[o]["tipo"] == "despesa" and not nomes[o]["contingenciado"] and nomes[o]["finalidade"] not in ("gestao", "headcount") and p["despesas"]["plano"] > 0:
            if not p["entregas"]["n"]:
                p["entregas"].update(pendentes=1, motivo="sem entregas")
            # a falta de vínculo com o PO e o CG não é pendência (há projetos sem vínculo); só o relatório da diretoria executiva a lista
        # todo projeto de despesa com orçamento em 2027 precisa indicar de onde vem o recurso (fomento já é uma fonte; TBD também vale)
        if nomes[o]["tipo"] == "despesa" and not nomes[o]["contingenciado"] and p["despesas"]["plano"] > 0 and not p["financiamento"]["fonte"]:
            p["financiamento"]["pendentes"] = 1
        p["pendencias"] = (p["viagens"]["pendentes"] + p["eventos"]["pendentes"] + p["headcount"]["pendentes"] + p["entregas"]["pendentes"] + p["financiamento"]["pendentes"])
    return out


def _etapas(projetos: list[dict]) -> dict:
    soma = lambda k, f: sum(p[k][f] for p in projetos)
    return {
        "despesas": {"projetos": len(projetos), "sem_ajuste": sum(1 for p in projetos if not (p["despesas"]["ajustadas"] or p["despesas"]["novas"] or p["despesas"]["excluidas"])),
                     "plano": _arred(soma("despesas", "plano")), "ajustadas": soma("despesas", "ajustadas") + soma("despesas", "novas") + soma("despesas", "excluidas")},
        "receitas": {"n": soma("receitas", "n"), "total": _arred(soma("receitas", "total")), "sem_receita": sum(1 for p in projetos if not p["receitas"]["n"])},
        "viagens": {"n": soma("viagens", "n"), "total": _arred(soma("viagens", "total")), "pendentes": soma("viagens", "pendentes")},
        "eventos": {"n": soma("eventos", "n"), "total": _arred(soma("eventos", "total")), "pendentes": soma("eventos", "pendentes")},
        "headcount": {"n": soma("headcount", "n"), "total": _arred(soma("headcount", "total")), "pendentes": soma("headcount", "pendentes")},
        "entregas": {"n": soma("entregas", "n"), "sem_conexao": soma("entregas", "sem_conexao"), "pendentes": soma("entregas", "pendentes"), "projetos": len(projetos)},
        "financiamento": {"pendentes": soma("financiamento", "pendentes"), "projetos": len(projetos),
                          "intercompany": sum(1 for p in projetos if p["financiamento"]["fonte"] == "intercompany"),
                          "tbd": sum(1 for p in projetos if p["financiamento"]["fonte"] == "tbd")},
    }


def _situacao(c: sqlite3.Connection, u: dict) -> dict:
    projetos = list(resumir(c, list(proprios(c, u))).values())
    if u["perfil"] != "admin":
        # entregas são responsabilidade do gestor do projeto: quem só enxerga o projeto de outro gestor não recebe essa pendência
        eu = _chave_nome(u["nome"])
        for p in projetos:
            if (p["entregas"]["pendentes"] or p["financiamento"]["pendentes"]) and _chave_nome(p["gerente"]) != eu:
                p["entregas"].update(pendentes=0, motivo="")
                p["financiamento"]["pendentes"] = 0
                p["pendencias"] = p["viagens"]["pendentes"] + p["eventos"]["pendentes"] + p["headcount"]["pendentes"]
    etapas = _etapas(projetos)
    # headcount que o usuário lançou em projeto de outro gestor também é pendência dele
    ids = proprios(c, u)
    par, reaj = pessoal.parametros(c), _reajuste(c)
    for r in c.execute("SELECT * FROM headcount WHERE criado_por=?", (u["login"],)).fetchall():
        if r["orcamento"] in ids:
            continue
        d = _calc_hc(r, par, reaj)
        x = etapas["headcount"]
        x["n"] += r["quantidade"]; x["total"] = _arred(x["total"] + d["custo_2027"]); x["pendentes"] += 1 if d["faltando"] else 0
    pend = etapas["viagens"]["pendentes"] + etapas["eventos"]["pendentes"] + etapas["headcount"]["pendentes"] + etapas["entregas"]["pendentes"] + etapas["financiamento"]["pendentes"]
    return {"projetos": projetos, "etapas": etapas, "pendencias": pend}


DIRETORIA = ("leandro", "celia")      # projetos cadastrados com estes gerentes pertencem à Diretoria Adjunta
GER_DSS = "DSS - Diretoria de Serviços e Soluções"
GER_DIR = "Diretoria Adjunta"
ORDEM_CARGO = {"diretor_executivo": 0, "pmo": 1, "diretor_adjunto": 2, "gerente": 3, "coordenador": 4}


def _sem_acento(t: str) -> str:
    import unicodedata
    return "".join(ch for ch in unicodedata.normalize("NFD", t or "") if unicodedata.category(ch) != "Mn").lower().strip()


def _executado(c: sqlite3.Connection, ids: set[str]) -> float:
    if not ids:
        return 0.0
    marks = ",".join("?" for _ in ids)
    return _arred(c.execute(f"SELECT COALESCE(SUM(realizado),0) FROM execucao WHERE orcamento IN ({marks})", sorted(ids)).fetchone()[0])


def _agrega(c: sqlite3.Connection, ids, ext=()) -> dict:
    """ids: ações vivas em 2027. ext: ações extintas, que mantêm só o aprovado e o executado de 2026 (plano 2027 zerado)."""
    ids = sorted(set(ids))
    ext = sorted(set(ext) - set(ids))
    res = list(resumir(c, ids).values())
    ap_ext = sum(p["despesas"]["aprovado"] for p in resumir(c, ext).values()) if ext else 0.0
    return {"projetos": len(res), "extintas": len(ext), "aprovado": _arred(sum(p["despesas"]["aprovado"] for p in res) + ap_ext),
            "executado": _executado(c, set(ids) | set(ext)),
            "plano": _arred(sum(p["despesas"]["plano"] for p in res)), "receitas": _arred(sum(p["receitas"]["total"] for p in res)),
            "pendencias": sum(p["pendencias"] for p in res)}


def _nivel(gerencia: str) -> str:
    g = _sem_acento(gerencia)
    return "dss" if g.startswith("dss") else "diretoria" if g.startswith("diretoria adjunta") else "gerencia"


def _por_gerencia(c: sqlite3.Connection) -> list[dict]:
    """Acompanhamento do admin, em níveis: DSS, Diretoria Adjunta e gerências.
    DSS e Diretoria Adjunta somam todos os projetos da ESR (a DSS repete a Diretoria Adjunta); abaixo da Diretoria
    ficam Leandro e Célia, só com os projetos cadastrados em nome de cada um; cada gerência, os projetos
    que seus gestores acompanham (cada projeto uma vez, ainda que gerente e coordenador o acompanhem)."""
    cont = ids_contingenciados(c) if excluindo_contingenciados() else set()      # relatórios: contingenciados ficam fora dos totais
    todos_ids = [r[0] for r in c.execute("SELECT orcamento FROM projetos WHERE extinto=0") if r[0] not in cont]
    todos_ext = [r[0] for r in c.execute("SELECT orcamento FROM projetos WHERE extinto=1")]
    grupos: dict[str, list[dict]] = {GER_DSS: [], GER_DIR: []}
    for r in c.execute("SELECT * FROM users WHERE ativo=1 ORDER BY nome").fetchall():
        nome = (r["gerencia"] or "").strip()
        nv = _nivel(nome)
        grupos.setdefault(GER_DSS if nv == "dss" else GER_DIR if nv == "diretoria" else nome, []).append(dict(r))
    out = []
    ordem = sorted(grupos.items(), key=lambda kv: ({GER_DSS: 0, GER_DIR: 1}.get(kv[0], 3 if kv[0] == "" else 2), kv[0].lower()))
    for nome, membros in ordem:
        nv = _nivel(nome) if nome else "gerencia"
        if nv == "diretoria" and not membros and not todos_ids:
            continue
        ids: set[str] = set()
        ids_ext: set[str] = set()
        pessoas, pend, todos_concluidos, conc_em, responsaveis = [], 0, True, None, 0
        for m in membros:
            cu = c.execute("SELECT concluido_em, obs FROM conclusoes WHERE login=?", (m["login"],)).fetchone()
            base = {"login": m["login"], "nome": m["nome"], "cargo": m["cargo"], "projetos": None, "plano": None, "pendencias": 0,
                    "concluido_em": cu["concluido_em"] if cu else None, "obs": cu["obs"] if cu else ""}
            if nv == "diretoria":      # projetos em que o nome do usuário é o gerente cadastrado
                pri = _sem_acento(m["nome"]).split(" ")[0]
                meus = [r["orcamento"] for r in c.execute("SELECT orcamento, gerente FROM projetos WHERE extinto=0") if _sem_acento(r["gerente"]).startswith(pri) and r["orcamento"] not in cont]
                meus_ext = [r["orcamento"] for r in c.execute("SELECT orcamento, gerente FROM projetos WHERE extinto=1") if _sem_acento(r["gerente"]).startswith(pri)]
                a = _agrega(c, meus, meus_ext)
                base.update(projetos=a["projetos"], plano=a["plano"], pendencias=a["pendencias"], aprovado=a["aprovado"], executado=a["executado"], receitas=a["receitas"])
            elif m["perfil"] != "admin" and nv == "gerencia":
                if m["cargo"] == "coordenador":      # coordenadores não têm projetos sob sua responsabilidade: ficam sem valores
                    base["coordenador"] = True
                    pessoas.append(base)
                    continue
                # projetos do gestor: os que têm o nome dele como gerente (os demais que ele acompanha pertencem a outros gestores)
                proprios = [r[0] for r in c.execute(
                    "SELECT orcamento FROM projetos WHERE extinto=0 AND gerente IN (SELECT gerente FROM user_gerentes WHERE user_id=?)", (m["id"],)) if r[0] not in cont]
                ids_ext |= {r[0] for r in c.execute(
                    "SELECT orcamento FROM projetos WHERE extinto=1 AND gerente IN (SELECT gerente FROM user_gerentes WHERE user_id=?)", (m["id"],))}
                ids |= set(proprios)      # a gerência mostra só os projetos pelos quais ela é responsável, não os que apenas acompanha
                a = _agrega(c, proprios, [r[0] for r in c.execute(
                    "SELECT orcamento FROM projetos WHERE extinto=1 AND gerente IN (SELECT gerente FROM user_gerentes WHERE user_id=?)", (m["id"],))])
                responsaveis += 1
                pend += a["pendencias"]
                todos_concluidos = todos_concluidos and bool(cu)
                if cu and (conc_em is None or cu["concluido_em"] > conc_em):
                    conc_em = cu["concluido_em"]
                base.update(projetos=a["projetos"], plano=a["plano"], aprovado=a["aprovado"], executado=a["executado"],
                            receitas=a["receitas"], pendencias=a["pendencias"])
            pessoas.append(base)
        pessoas.sort(key=lambda p: (ORDEM_CARGO.get(p["cargo"], 9), p["nome"].lower()))
        if nv in ("dss", "diretoria"):      # a DSS repete a Diretoria Adjunta: ambas somam todos os projetos da ESR
            a = _agrega(c, todos_ids, todos_ext)
        else:
            a = _agrega(c, ids, ids_ext)
        out.append({"gerencia": nome, "nivel": nv, **a, "concluido": nv == "gerencia" and todos_concluidos and responsaveis > 0,
                    "concluido_em": conc_em if todos_concluidos else None, "pessoas": pessoas})
    return out


def _dispensa(c: sqlite3.Connection, u: dict) -> str | None:
    """Motivo pelo qual o usuário não precisa marcar o planejamento como concluído (ou None se precisa)."""
    if u.get("cargo") in ("diretor_executivo", "pmo"):
        return "Pelo seu cargo, você não precisa marcar o planejamento como concluído."
    if u.get("cargo") == "coordenador":
        gerente_concluiu = c.execute(
            "SELECT 1 FROM users g JOIN user_gerentes a ON a.user_id=g.id JOIN user_gerentes b ON b.gerente=a.gerente "
            "JOIN conclusoes cn ON cn.login=g.login WHERE b.user_id=? AND g.cargo='gerente' AND g.ativo=1 AND g.id<>? LIMIT 1",
            (u["id"], u["id"])).fetchone()
        if gerente_concluiu:
            return "O gerente a quem você está subordinado já concluiu o planejamento; você não precisa marcar o seu."
    return None


@router.get("")
def planejamento(u: dict = Depends(usuario_liberado), c: sqlite3.Connection = Depends(_conn)):
    s = _situacao(c, u)
    conc = c.execute("SELECT concluido_em, obs FROM conclusoes WHERE login=?", (u["login"],)).fetchone()
    s["concluido"] = dict(conc) if conc else None
    s["dispensado"] = None if conc else _dispensa(c, u)
    if u["perfil"] == "admin":
        s["gerencias"] = _por_gerencia(c)
    return s


@router.get("/projeto/{orcamento}")
def do_projeto(orcamento: str, u: dict = Depends(usuario_liberado), c: sqlite3.Connection = Depends(_conn)):
    exige_acesso(c, u, orcamento)
    return resumir(c, [orcamento])[orcamento]


@router.post("/concluir")
def concluir(d: ConcluirIn, u: dict = Depends(usuario_liberado)):
    with tx() as c:
        if d.concluido:
            s = _situacao(c, u)
            if s["pendencias"]:
                raise HTTPException(409, f"Ainda há {s['pendencias']} pendência(s) em Viagens, Eventos ou Headcount. Resolva antes de concluir.")
            c.execute("INSERT INTO conclusoes (login, obs) VALUES (?,?) ON CONFLICT(login) DO UPDATE SET concluido_em=datetime('now'), obs=excluded.obs",
                      (u["login"], d.obs.strip()))
            audit(c, u["login"], "concluiu o planejamento 2027", detalhe=d.obs.strip())
        else:
            c.execute("DELETE FROM conclusoes WHERE login=?", (u["login"],))
            audit(c, u["login"], "reabriu o planejamento 2027")
    return {"ok": True}
