"""Validação do Plano Operacional (PO) 2027 contra os orçamentos do app, e guarda das planilhas do detalhamento do PO."""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from . import config, po
from fastapi.responses import Response
from .api import _conn, exige_pmo, proprios, usuario_liberado
from .api_referencias import _grades, _ler_po, _processar
from .db import audit, tx

router = APIRouter(prefix="/api/po")


def _pasta():
    p = config.DATA_DIR / "po"
    p.mkdir(parents=True, exist_ok=True)
    return p


@router.get("/validacao")
def validacao(_: dict = Depends(exige_pmo), c: sqlite3.Connection = Depends(_conn)):
    return po.validar(c)


@router.get("/arquivos")
def arquivos(_: dict = Depends(exige_pmo), c: sqlite3.Connection = Depends(_conn)):
    return [dict(r) for r in c.execute("""SELECT diretriz, arquivo, COUNT(DISTINCT ro) AS ros, COUNT(*) AS blocos, MAX(importado_em) AS importado_em, MAX(importado_por) AS importado_por
                                          FROM po_orcamentos GROUP BY diretriz, arquivo ORDER BY diretriz+0""")]


@router.post("/importar")
async def importar(simular: bool = True, arquivos: list[UploadFile] = File(...), u: dict = Depends(exige_pmo)):
    """Lê uma ou mais planilhas do detalhamento do PO (uma por diretriz). Simulando, só mostra o que mudaria; gravando, atualiza o catálogo
    de ROs, os blocos de orçamento declarados e guarda a cópia do arquivo. Reenviar uma diretriz substitui os blocos dela."""
    lidos = []
    for a in arquivos:
        nome, dados = a.filename or "po.xlsx", await a.read()
        grades = _grades(nome, dados)
        blocos = po.ler_blocos(grades)
        catalogo = _ler_po(nome, dados)
        if catalogo is None or not blocos:
            raise HTTPException(422, f"{nome}: não reconheci o formato do detalhamento do PO (precisa da coluna 'ID RO' e dos blocos de orçamento).")
        lidos.append((nome, dados, blocos, catalogo))
    resumo = []
    for nome, dados, blocos, catalogo in lidos:
        sim = _processar("estrategia", catalogo, True, u, f"importado de {nome}")
        resumo.append({"arquivo": nome, "diretrizes": sorted({b["diretriz"] for b in blocos}, key=int), "ros": len({b["ro"] for b in blocos}), "blocos": len(blocos),
                       "com_cc": sum(1 for b in blocos if b["cc_codigo"]), "sem_cc": sum(1 for b in blocos if not b["cc_codigo"]),
                       "catalogo_novos": sim["novos"], "catalogo_alterados": sim["alterados"], "erros": sim["erros"]})
    if simular:
        return {"simulacao": True, "arquivos": resumo}
    if any(r["erros"] for r in resumo):
        raise HTTPException(422, "Há erros no catálogo de ROs. Corrija a planilha e confira de novo.")
    for nome, dados, blocos, catalogo in lidos:
        _processar("estrategia", catalogo, False, u, f"importado de {nome}")
        seguro = re.sub(r"[^A-Za-z0-9._-]", "_", nome)[:120]
        (_pasta() / f"{datetime.now():%Y%m%d-%H%M%S}-{seguro}").write_bytes(dados)
        with tx() as c:
            n = po.gravar_blocos(c, blocos, nome, u["login"])
            audit(c, u["login"], "importou detalhamento do PO", detalhe=f"{nome}: {n} blocos de orçamento")
    return {"simulacao": False, "arquivos": resumo}


@router.post("/aplicar-vinculos")
def aplicar(u: dict = Depends(exige_pmo)):
    """Cria os vínculos projeto-RO que o PO declara pelo centro de custo. Só acrescenta; nunca remove vínculos já feitos."""
    with tx() as c:
        criados = po.aplicar_vinculos(c)
        audit(c, u["login"], "aplicou vínculos do PO", detalhe=f"{len(criados)} vínculos criados")
    return {"criados": [{"orcamento": o, "ro": r} for o, r in criados]}


@router.get("/alinhamento")
def alinhamento(_: dict = Depends(exige_pmo), c: sqlite3.Connection = Depends(_conn)):
    """Visão dos líderes do PO: Diretriz > RE > RO com os orçamentos e as entregas ligados a cada RO."""
    return po.alinhamento(c)


@router.get("/vinculos/modelo")
def modelo_vinculos(u: dict = Depends(usuario_liberado), c: sqlite3.Connection = Depends(_conn)):
    """Planilha simples para o gestor ligar seus projetos e entregas aos ROs do PO."""
    dados = po.modelo_vinculos(c, sorted(proprios(c, u)))
    return Response(dados, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="vinculos_estrategicos.xlsx"'})


@router.post("/vinculos/importar")
async def importar_vinculos(simular: bool = True, arquivo: UploadFile = File(...), u: dict = Depends(usuario_liberado)):
    """Lê a planilha de vínculos de volta. Cada gestor só altera os projetos que enxerga."""
    nome, dados = arquivo.filename or "vinculos.xlsx", await arquivo.read()
    linhas = po.ler_vinculos(_grades(nome, dados))
    if not linhas:
        raise HTTPException(422, "Não reconheci a planilha de vínculos. Use o modelo baixado do app (aba 'Vínculos').")
    with tx() as c:
        r = po.aplicar_vinculos_planilha(c, linhas, set(proprios(c, u)), gravar=not simular)
        if not simular:
            if r["erros"]:
                raise HTTPException(422, "Há erros. Corrija e confira de novo antes de gravar:\n" + "\n".join(r["erros"][:10]))
            audit(c, u["login"], "importou vínculos estratégicos", detalhe=f"{r['projetos_alterados']} projetos, {r['entregas_alteradas']} entregas")
    return {**r, "simulacao": simular}
