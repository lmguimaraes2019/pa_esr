"""Administração: importação das tabelas de referência (tarifas de viagens, catálogo de equipamentos e tabela salarial).

Cada importação lê uma planilha .xlsx ou .csv, mostra o que muda (conferência) e só grava quando o administrador confirma.
O arquivo modelo de cada tabela já traz os valores vigentes: basta baixar, editar e importar de volta.
"""
from __future__ import annotations

import csv
import io
import re
import sqlite3
import unicodedata
from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from . import equipamentos, estrategia, pessoal, sync, viagens as vg
from .api import _conn, exige_admin
from .db import audit, tx

router = APIRouter(prefix="/api/referencias")
LIMITE = 10 * 1024 * 1024
AMOSTRA = 300

TABELAS = {
    "viagens": {"nome": "Tarifas de viagens", "colunas": ["tipo", "origem", "destino", *vg.CAMPOS_TARIFA]},
    "equipamentos": {"nome": "Catálogo de equipamentos", "colunas": ["codigo", "tipo", "nome", "perfil", "valor"]},
    "salarios": {"nome": "Tabela salarial", "colunas": ["trajetoria", "nivel", "grupo", "inicio", "fim"]},
    "estrategia": {"nome": "Estratégia: diretrizes, REs, ROs do PO e indicadores do CG", "colunas": ["tipo", "codigo", "descricao", "meta", "objetivo", "indicador", "conclusao", "responsavel", "fomento", "lider"]},
}
ROTULOS = {
    "tipo": "Tipo", "origem": "Origem", "destino": "Destino", "passagem": "Passagem", "hospedagem": "Hospedagem", "bagagem": "Bagagem",
    "aux_transporte": "Aux. transporte", "ajuda_custo": "Ajuda de custo", "seguro": "Seguro", "codigo": "Código", "nome": "Equipamento",
    "perfil": "Perfil", "valor": "Valor", "trajetoria": "Trajetória", "nivel": "Nível", "grupo": "Grupo", "inicio": "Início da faixa (80%)",
    "fim": "Fim da faixa (120%)", "descricao": "Descrição", "meta": "Meta ou critério", "objetivo": "Objetivo", "indicador": "Indicador do CG (código)",
    "conclusao": "Conclusão", "responsavel": "Responsável", "fomento": "Fomento ou fonte", "lider": "Líder",
}
ALIAS = {
    "tipo": ["tipo", "categoria"], "origem": ["origem"], "destino": ["destino"],
    "passagem": ["passagem"], "hospedagem": ["hospedagem"], "bagagem": ["bagagem"],
    "aux_transporte": ["aux_transporte", "aux._transporte", "auxilio_transporte", "aux_transp"], "ajuda_custo": ["ajuda_custo", "ajuda_de_custo"], "seguro": ["seguro"],
    "codigo": ["codigo", "nivel_modelo", "cod"], "nome": ["nome", "equipamento", "modelo", "equipamento_modelo", "item", "descricao"],
    "perfil": ["perfil", "observacao", "perfil_observacao"], "valor": ["valor", "valor_r", "valor_(r$)", "preco"],
    "trajetoria": ["trajetoria"], "nivel": ["nivel"], "grupo": ["grupo"],
    "inicio": ["inicio", "inicio_da_faixa", "inicio_da_faixa_(80%)", "faixa_inicio", "minimo"], "fim": ["fim", "fim_da_faixa", "fim_da_faixa_(120%)", "faixa_fim", "maximo"],
    "descricao": ["descricao", "resultado_chave", "nome", "enunciado"], "meta": ["meta", "criterio", "criterios", "meta_criterio", "meta_ou_criterio"],
    "objetivo": ["objetivo"], "indicador": ["indicador", "indicador_cg", "indicador_qim", "indicador_do_cg_(codigo)", "indicador_do_cg"], "conclusao": ["conclusao"],
    "responsavel": ["responsavel"], "fomento": ["fomento", "fomento_ou_fonte", "fonte"], "lider": ["lider"],
    "referencia": ["referencia", "valor_100%", "ponto_medio", "salario_referencia", "100%"],
}


def _sem_acento(t: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", str(t)) if unicodedata.category(ch) != "Mn")


def _chave(t) -> str:
    return re.sub(r"[\s]+", "_", _sem_acento(str(t or "")).strip().lower())


def _numero(v) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = re.sub(r"[^\d,.\-]", "", str(v))
    if not t or t in "-.,":
        return None
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".")
    elif "," in t:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _grades(nome: str, dados: bytes) -> list[list[list]]:
    """Todas as abas (xlsx) ou o único bloco (csv/txt) do arquivo, como listas de linhas."""
    if len(dados) > LIMITE:
        raise HTTPException(413, "Arquivo grande demais (limite de 10 MB).")
    if dados[:2] == b"PK":
        import openpyxl
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            wb = openpyxl.load_workbook(io.BytesIO(dados), read_only=True, data_only=True)
        return [[list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets]
    if nome.lower().endswith((".csv", ".txt", ".tsv")):
        texto = dados.decode("utf-8-sig", errors="replace") if b"\xef\xbf\xbd" not in dados else dados.decode("latin-1")
        try:
            dialeto = csv.Sniffer().sniff(texto[:4096], delimiters=";,\t")
        except csv.Error:
            dialeto = csv.excel
        return [list(csv.reader(io.StringIO(texto), dialeto))]
    raise HTTPException(422, "Envie uma planilha .xlsx ou um arquivo .csv.")


def _ler(nome: str, dados: bytes) -> list[dict]:
    """Linhas do arquivo como dicionários com os cabeçalhos normalizados."""
    linhas = [l for l in _grades(nome, dados)[0] if any(str(x).strip() for x in l if x is not None)]
    if len(linhas) < 2:
        raise HTTPException(422, "O arquivo não tem linhas de dados.")
    cab = [_chave(x) for x in linhas[0]]
    return [{cab[i]: (v if not isinstance(v, str) else v.strip()) for i, v in enumerate(l) if i < len(cab) and cab[i]} for l in linhas[1:]]


def _n(t) -> str:
    return re.sub(r"[^a-z0-9]", "", _sem_acento(str(t or "")).lower())


def _ler_po(nome: str, dados: bytes) -> list[dict] | None:
    """Lê a planilha do ateliê do Plano de Operação (coluna 'ID RO'; uma aba ou arquivo por RE). Devolve None se o arquivo não tem esse formato."""
    saida: dict[tuple, dict] = {}
    achou = False
    for g in _grades(nome, dados):
        h = next((i for i, l in enumerate(g) if any(_n(x) == "idro" for x in l) and any(_n(x).startswith("enunciado") for x in l)), None)
        if h is None:      # abas sem a coluna 'Enunciado' (orientações, resumo, comentários) não trazem ROs
            continue
        achou = True
        lider, titulos = "", {}
        for l in g[:h]:
            for x in l:
                for linha in str(x or "").splitlines():
                    m = re.match(r"\s*(RE|DIRETRIZ)\s*(\d+(?:\.\d+)?)\s*[·:\-]\s*(.+)", linha.strip(), re.I)
                    if m:
                        titulos[("re" if m.group(1).upper() == "RE" else "diretriz", m.group(2))] = m.group(3).strip().strip('"')
                    elif re.match(r"\s*L[ií]der\s*:", linha, re.I):
                        lider = linha.strip().strip('"').split("Relações")[0].strip()
        cab = [_n(x) for x in g[h]]
        col = lambda *nomes: next((i for i, c in enumerate(cab) if any(c.startswith(n) for n in nomes)), None)
        ix = {"enun": col("enunciado"), "obj": col("objetivo"), "met": col("metrica"), "qim": col("indicadorqim"), "con": col("conclusao"),
              "resp": col("responsavelcandidato"), "o1": col("origem1"), "f1": col("financiadorfontedareceita1"), "ta": col("termoaditivo")}
        if ix["enun"] is None:
            raise HTTPException(422, "A planilha do PO precisa da coluna 'Enunciado'.")
        pega = lambda l, k: str(l[ix[k]]).strip() if ix[k] is not None and ix[k] < len(l) and l[ix[k]] not in (None, "") else ""
        for l in g[h + 1:]:
            cod = str(l[0] or "").strip() if l else ""
            if not re.fullmatch(r"\d+\.\d+\.\d+", cod):
                continue
            re_cod, dir_cod = ".".join(cod.split(".")[:2]), cod.split(".")[0]
            qim = pega(l, "qim")
            m = re.match(r"\s*(\d+)\s*[.\-:]\s*(.+)", qim)
            if m:
                saida[("cg", m.group(1))] = {"tipo": "cg", "codigo": m.group(1), "descricao": m.group(2).strip(), "meta": "Indicador QIM " + m.group(1)}
            fom = [x for x in (pega(l, "o1"), pega(l, "f1")) if x and _n(x) != "naoseaplica"]
            if pega(l, "ta"):
                fom.append("TA: " + pega(l, "ta"))
            saida[("po", cod)] = {"tipo": "po", "codigo": cod, "descricao": pega(l, "enun"), "meta": pega(l, "met"), "objetivo": pega(l, "obj"),
                                  "indicador": m.group(1) if m else "", "conclusao": pega(l, "con"), "responsavel": pega(l, "resp"), "fomento": " | ".join(fom)}
            for tipo, k in (("re", re_cod), ("diretriz", dir_cod)):
                if (tipo, k) in titulos:
                    saida.setdefault((tipo, k), {"tipo": tipo, "codigo": k, "descricao": titulos[(tipo, k)], "lider": lider if tipo == "re" else ""})
    if not achou:
        return None
    return list(saida.values())


def _pega(linha: dict, campo: str):
    for a in ALIAS[campo]:
        if a in linha and linha[a] not in (None, ""):
            return linha[a]
    return None


def _exige_colunas(linhas: list[dict], campos: list[str]) -> None:
    presentes = set().union(*(l.keys() for l in linhas))
    faltam = [ROTULOS[c] for c in campos if not any(a in presentes for a in ALIAS[c])]
    if faltam:
        raise HTTPException(422, "Colunas não encontradas na primeira linha do arquivo: " + ", ".join(faltam) + ". Baixe o modelo para ver os cabeçalhos.")


# ---------------------------------------------------------------- leitura e conferência de cada tabela

def _tipo_viagem(v) -> str | None:
    t = _chave(v)
    return "nac" if t in ("nac", "nacional") else "int" if t in ("int", "internacional") else None


def _preparar_viagens(c: sqlite3.Connection, linhas: list[dict]) -> dict:
    _exige_colunas(linhas, ["tipo", "origem", "destino", "passagem"])
    atuais = {(r["tipo"], r["origem"].upper(), r["destino"].upper()): r for r in c.execute("SELECT * FROM viagem_tarifas")}
    novos, erros, vistos = [], [], set()
    for n, l in enumerate(linhas, start=2):
        tipo, o, d = _tipo_viagem(_pega(l, "tipo")), str(_pega(l, "origem") or "").strip(), str(_pega(l, "destino") or "").strip()
        if not (tipo and o and d):
            erros.append(f"Linha {n}: informe tipo (nacional ou internacional), origem e destino.")
            continue
        chave = (tipo, o.upper(), d.upper())
        if chave in vistos:
            erros.append(f"Linha {n}: tarifa repetida ({o} para {d}).")
            continue
        vistos.add(chave)
        vals = {}
        for k in vg.CAMPOS_TARIFA:
            x = _pega(l, k)
            v = _numero(x) if x is not None else 0.0
            if v is None or v < 0 or v > 1e7:
                erros.append(f"Linha {n}: valor inválido em {ROTULOS[k]}.")
                v = 0.0
            vals[k] = round(v, 2)
        novos.append({"chave": chave, "tipo": tipo, "origem": o, "destino": d, **vals})
    mudancas, iguais, add = [], 0, 0
    for x in novos:
        a = atuais.get(x["chave"])
        rot = f"{'Nacional' if x['tipo'] == 'nac' else 'Internacional'}: {x['origem']} para {x['destino']}"
        if not a:
            add += 1
            mudancas.append({"item": rot, "situacao": "novo", "antes": "", "depois": ", ".join(f"{ROTULOS[k]} {x[k]:.2f}" for k in vg.CAMPOS_TARIFA if x[k])})
        else:
            dif = [k for k in vg.CAMPOS_TARIFA if abs(a[k] - x[k]) >= 0.005]
            if dif:
                mudancas.append({"item": rot, "situacao": "alterado", "antes": ", ".join(f"{ROTULOS[k]} {a[k]:.2f}" for k in dif),
                                 "depois": ", ".join(f"{ROTULOS[k]} {x[k]:.2f}" for k in dif)})
            else:
                iguais += 1
    ausentes = [f"{'Nacional' if k[0] == 'nac' else 'Internacional'}: {r['origem']} para {r['destino']}" for k, r in atuais.items() if k not in vistos]
    return {"lidos": len(novos), "novos": add, "alterados": len(mudancas) - add, "iguais": iguais, "ausentes": ausentes, "mudancas": mudancas,
            "erros": erros, "aviso": "As tarifas que não constam no arquivo continuam como estão." if ausentes else "", "_dados": novos, "_atuais": atuais}


def _aplicar_viagens(c: sqlite3.Connection, p: dict) -> None:
    for x in p["_dados"]:
        a = p["_atuais"].get(x["chave"])
        if a:
            c.execute(f"UPDATE viagem_tarifas SET {', '.join(k + '=?' for k in vg.CAMPOS_TARIFA)} WHERE id=?", (*[x[k] for k in vg.CAMPOS_TARIFA], a["id"]))
        else:
            vals = [x[k] for k in vg.CAMPOS_TARIFA]
            c.execute("INSERT INTO viagem_tarifas (tipo, origem, destino, passagem, hospedagem, bagagem, aux_transporte, ajuda_custo, seguro, "
                      "ref_passagem, ref_hospedagem, ref_bagagem, ref_aux_transporte, ref_ajuda_custo, ref_seguro) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (x["tipo"], x["origem"], x["destino"], *vals, *vals))


_TIPOS_EQ = {"computador": "computador", "notebook": "computador", "desktop": "computador", "monitor": "monitor", "monitores": "monitor",
             "periferico": "periferico", "acessorio": "periferico", "dock": "periferico", "periferico_acessorio": "periferico"}


def _preparar_equipamentos(c: sqlite3.Connection, linhas: list[dict]) -> dict:
    _exige_colunas(linhas, ["codigo", "tipo", "nome", "valor"])
    atuais = {i["codigo"]: i for i in equipamentos.catalogo()}
    novos, erros, vistos = [], [], set()
    for n, l in enumerate(linhas, start=2):
        cod, nome = str(_pega(l, "codigo") or "").strip(), str(_pega(l, "nome") or "").strip()
        tipo = _TIPOS_EQ.get(_chave(_pega(l, "tipo")))
        valor = _numero(_pega(l, "valor"))
        if not (cod and nome):
            erros.append(f"Linha {n}: informe código e equipamento.")
        elif not tipo:
            erros.append(f"Linha {n} ({cod}): tipo deve ser computador, monitor ou periférico.")
        elif valor is None or valor < 0 or valor > 1e7:
            erros.append(f"Linha {n} ({cod}): valor inválido.")
        elif cod in vistos:
            erros.append(f"Linha {n}: código {cod} repetido.")
        else:
            vistos.add(cod)
            novos.append({"codigo": cod, "tipo": tipo, "nome": nome, "perfil": str(_pega(l, "perfil") or "").strip(), "valor": round(valor, 2)})
    mudancas, iguais = [], 0
    for x in novos:
        a = atuais.get(x["codigo"])
        if not a:
            mudancas.append({"item": f"{x['codigo']} | {x['nome']}", "situacao": "novo", "antes": "", "depois": f"{x['tipo']}, R$ {x['valor']:.2f}"})
        else:
            dif = [k for k in ("tipo", "nome", "perfil", "valor") if a.get(k) != x[k]]
            if dif:
                mudancas.append({"item": f"{x['codigo']} | {x['nome']}", "situacao": "alterado",
                                 "antes": "; ".join(f"{k} {a.get(k)}" for k in dif), "depois": "; ".join(f"{k} {x[k]}" for k in dif)})
            else:
                iguais += 1
    ausentes = [f"{k} | {a['nome']}" for k, a in atuais.items() if k not in vistos]
    usados = {r[0] for r in c.execute("SELECT computador FROM headcount UNION SELECT monitor FROM headcount UNION SELECT periferico FROM headcount") if r[0]}
    for cod in sorted(usados - vistos):
        erros.append(f"O equipamento {cod} está em posições de headcount e não consta no arquivo. Mantenha-o no catálogo ou ajuste as posições antes.")
    return {"lidos": len(novos), "novos": sum(1 for m in mudancas if m["situacao"] == "novo"), "alterados": sum(1 for m in mudancas if m["situacao"] == "alterado"),
            "iguais": iguais, "ausentes": ausentes, "mudancas": mudancas, "erros": erros,
            "aviso": "Os equipamentos que não constam no arquivo saem do catálogo." if ausentes else "", "_dados": novos}


def _norm_traj(t) -> str:
    return re.sub(r"\s+", " ", _sem_acento(str(t or "")).strip().upper())


def _preparar_salarios(c: sqlite3.Connection, linhas: list[dict]) -> dict:
    _exige_colunas(linhas, ["trajetoria", "nivel", "grupo"])
    presentes = set().union(*(l.keys() for l in linhas))
    tem_faixa = any(a in presentes for a in ALIAS["inicio"]) and any(a in presentes for a in ALIAS["fim"])
    if not tem_faixa and not any(a in presentes for a in ALIAS["referencia"]):
        raise HTTPException(422, "Informe o início e o fim da faixa, ou uma coluna de salário de referência (100%).")
    atuais = {(f["trajetoria"], f["nivel"], f["grupo"]): f for f in pessoal.tabela_salarial()}
    novos, erros, vistos = [], [], set()
    for n, l in enumerate(linhas, start=2):
        t, nv, g = _norm_traj(_pega(l, "trajetoria")), _norm_traj(_pega(l, "nivel")), _norm_traj(_pega(l, "grupo"))
        ini, fim, ref = _numero(_pega(l, "inicio")), _numero(_pega(l, "fim")), _numero(_pega(l, "referencia"))
        if ini is None and fim is None and ref is not None:
            ini, fim = round(ref * 0.8, 2), round(ref * 1.2, 2)
        if not (t and nv and g):
            erros.append(f"Linha {n}: informe trajetória, nível e grupo.")
        elif ini is None or fim is None or ini <= 0 or fim < ini or fim > 1e7:
            erros.append(f"Linha {n} ({t} / {nv} / {g}): faixa inválida (o fim deve ser maior ou igual ao início).")
        elif (t, nv, g) in vistos:
            erros.append(f"Linha {n}: {t} / {nv} / {g} repetido.")
        else:
            vistos.add((t, nv, g))
            novos.append({"trajetoria": t, "nivel": nv, "grupo": g, "inicio": round(ini, 2), "fim": round(fim, 2)})
    mudancas, iguais = [], 0
    for x in novos:
        a = atuais.get((x["trajetoria"], x["nivel"], x["grupo"]))
        rot = f"{x['trajetoria']} / {x['nivel']} / {x['grupo']}"
        if not a:
            mudancas.append({"item": rot, "situacao": "novo", "antes": "", "depois": f"{x['inicio']:.2f} a {x['fim']:.2f}"})
        elif abs(a["inicio"] - x["inicio"]) >= 0.005 or abs(a["fim"] - x["fim"]) >= 0.005:
            mudancas.append({"item": rot, "situacao": "alterado", "antes": f"{a['inicio']:.2f} a {a['fim']:.2f}", "depois": f"{x['inicio']:.2f} a {x['fim']:.2f}"})
        else:
            iguais += 1
    ausentes = [" / ".join(k) for k in atuais if k not in vistos]
    for r in c.execute("SELECT DISTINCT trajetoria, nivel, grupo FROM headcount"):
        if (r[0], r[1], r[2]) not in vistos:
            erros.append(f"A faixa {r[0]} / {r[1]} / {r[2]} está em posições de headcount e não consta no arquivo. Mantenha-a na tabela ou ajuste as posições antes.")
    return {"lidos": len(novos), "novos": sum(1 for m in mudancas if m["situacao"] == "novo"), "alterados": sum(1 for m in mudancas if m["situacao"] == "alterado"),
            "iguais": iguais, "ausentes": ausentes, "mudancas": mudancas, "erros": erros,
            "aviso": "As faixas que não constam no arquivo saem da tabela." if ausentes else "", "_dados": novos}


_TIPOS_ESTRATEGIA = {"po": "po", "ro": "po", "rc": "po", "plano_de_operacao": "po", "plano_operacao": "po", "resultado_operacional": "po", "resultado-chave": "po", "resultado_chave": "po", "okr": "po",
                     "re": "re", "resultado_estrategico": "re", "diretriz": "diretriz", "direcionador": "diretriz", "direcionador_estrategico": "diretriz",
                     "cg": "cg", "contrato_de_gestao": "cg", "contrato_gestao": "cg", "indicador": "cg", "indicador_cg": "cg", "qim": "cg"}


def _rot(tipo: str, cod: str) -> str:
    return f"{estrategia.ROTULO_TIPO[tipo]} {cod}"


def _preparar_estrategia(c: sqlite3.Connection, linhas: list[dict]) -> dict:
    _exige_colunas(linhas, ["tipo", "codigo", "descricao"])
    atuais = {(r["tipo"], r["codigo"].upper()): r for r in c.execute("SELECT * FROM estrategia")}
    novos, erros, vistos = [], [], set()
    for n, l in enumerate(linhas, start=2):
        tipo = _TIPOS_ESTRATEGIA.get(_chave(_pega(l, "tipo")))
        cod, desc = str(_pega(l, "codigo") or "").strip(), str(_pega(l, "descricao") or "").strip()
        if not (cod and desc):
            erros.append(f"Linha {n}: informe código e descrição.")
        elif not tipo:
            erros.append(f"Linha {n} ({cod}): tipo deve ser Diretriz, RE, RO (ou PO) ou CG.")
        elif (tipo, cod.upper()) in vistos:
            erros.append(f"Linha {n}: {cod} repetido.")
        else:
            vistos.add((tipo, cod.upper()))
            x = {"tipo": tipo, "codigo": cod, "descricao": desc[:500], "meta": str(_pega(l, "meta") or "").strip()[:500]}
            x.update({k: str(_pega(l, k) or "").strip()[:1000] for k in estrategia.CAMPOS_EXTRA})
            x["indicador"] = estrategia.numero(x["indicador"]) or x["indicador"]
            novos.append(x)
    # pais que o arquivo não traz e o catálogo também não tem: entram com título provisório, para a hierarquia ficar completa
    existentes = {(k[0], estrategia.numero(k[1])) for k in atuais} | {(x["tipo"], estrategia.numero(x["codigo"])) for x in novos}
    provisorios = []
    for x in list(novos):
        if x["tipo"] != "po":
            continue
        partes = estrategia.numero(x["codigo"]).split(".")
        for t, k in (("re", ".".join(partes[:2])), ("diretriz", partes[0])):
            if len(partes) >= 3 and k and (t, k) not in existentes:
                existentes.add((t, k))
                provisorios.append({"tipo": t, "codigo": k, "descricao": f"{'RE' if t == 're' else 'Diretriz'} {k} (informe o título)", "meta": "", **{e: "" for e in estrategia.CAMPOS_EXTRA}})
        ind = x["indicador"]
        if ind and ("cg", ind) not in existentes:
            existentes.add(("cg", ind))
            provisorios.append({"tipo": "cg", "codigo": ind, "descricao": f"Indicador {ind} (informe o nome)", "meta": "", **{e: "" for e in estrategia.CAMPOS_EXTRA}})
    novos += provisorios
    mudancas, iguais = [], 0
    for x in novos:
        a = atuais.get((x["tipo"], x["codigo"].upper()))
        rot = f"{_rot(x['tipo'], x['codigo'])} | {x['descricao'][:80]}"
        if not a:
            mudancas.append({"item": rot, "situacao": "novo", "antes": "", "depois": x["meta"]})
        elif a["descricao"] != x["descricao"] or (x["meta"] and a["meta"] != x["meta"]) or any(x[k] and a[k] != x[k] for k in estrategia.CAMPOS_EXTRA):
            mudancas.append({"item": rot, "situacao": "alterado", "antes": f"{a['descricao'][:60]} | {a['meta'][:40]}", "depois": f"{x['descricao'][:60]} | {x['meta'][:40]}"})
        else:
            iguais += 1
    ausentes = [_rot(k[0], r["codigo"]) for k, r in atuais.items() if k not in vistos]
    return {"lidos": len(novos), "novos": sum(1 for m in mudancas if m["situacao"] == "novo"), "alterados": sum(1 for m in mudancas if m["situacao"] == "alterado"),
            "iguais": iguais, "ausentes": ausentes, "mudancas": mudancas, "erros": erros,
            "aviso": ("Os itens que não constam no arquivo continuam no catálogo e nos vínculos já feitos. " if ausentes else "")
                     + (f"{len(provisorios)} item(ns) acima do RO não vieram no arquivo e entram com título provisório; ajuste-os em um novo arquivo." if provisorios else ""),
            "_dados": novos, "_atuais": atuais}


def _aplicar_estrategia(c: sqlite3.Connection, p: dict) -> None:
    estrategia.gravar(c, p["_dados"])


PREPARAR = {"estrategia": _preparar_estrategia, "viagens": _preparar_viagens, "equipamentos": _preparar_equipamentos, "salarios": _preparar_salarios}


# ---------------------------------------------------------------- rotas

def _tabela(tipo: str) -> dict:
    if tipo not in TABELAS:
        raise HTTPException(404, "Tabela não encontrada.")
    return TABELAS[tipo]


@router.get("")
def situacao(_: dict = Depends(exige_admin), c: sqlite3.Connection = Depends(_conn)):
    eq = equipamentos.carregar()
    ti = pessoal.tabela_info()
    return [
        {"tipo": "viagens", "nome": TABELAS["viagens"]["nome"], "registros": c.execute("SELECT COUNT(*) FROM viagem_tarifas").fetchone()[0],
         "origem": "banco de dados", "detalhe": "Passagem, hospedagem, bagagem, auxílio de transporte, ajuda de custo e seguro por rota.",
         "colunas": [ROTULOS[k] for k in TABELAS["viagens"]["colunas"]]},
        {"tipo": "equipamentos", "nome": TABELAS["equipamentos"]["nome"], "registros": len(eq["itens"]), "origem": eq.get("origem", "importado"),
         "detalhe": f"Catálogo de Hardware Homologado, atualizado em {eq['atualizado_em']}.", "colunas": [ROTULOS[k] for k in TABELAS["equipamentos"]["colunas"]]},
        {"tipo": "estrategia", "nome": TABELAS["estrategia"]["nome"], "registros": c.execute("SELECT COUNT(*) FROM estrategia").fetchone()[0],
         "origem": "banco de dados", "detalhe": "Diretrizes, resultados estratégicos (RE), resultados operacionais (RO) do Plano de Operação e indicadores do Contrato de Gestão. Os gestores vinculam cada orçamento e cada entrega a eles.",
         "colunas": [ROTULOS[k] for k in TABELAS["estrategia"]["colunas"]]},
        {"tipo": "salarios", "nome": TABELAS["salarios"]["nome"], "registros": len(ti["faixas"]), "origem": ti["origem"],
         "detalhe": f"{ti['nome']}: faixas por trajetória, nível e grupo (80% a 120% da referência).", "colunas": [ROTULOS[k] for k in TABELAS["salarios"]["colunas"]]},
    ]


@router.get("/{tipo}/modelo")
def modelo(tipo: str, _: dict = Depends(exige_admin), c: sqlite3.Connection = Depends(_conn)):
    """Planilha com os valores vigentes, para baixar, editar e importar de volta."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    cols = _tabela(tipo)["colunas"]
    if tipo == "viagens":
        linhas = [[("nacional" if r["tipo"] == "nac" else "internacional") if k == "tipo" else r[k] for k in cols]
                  for r in c.execute("SELECT * FROM viagem_tarifas ORDER BY tipo, origem, destino")]
    elif tipo == "equipamentos":
        linhas = [[i[k] for k in cols] for i in equipamentos.catalogo()]
    elif tipo == "estrategia":
        linhas = [[r[k] if k != "tipo" else estrategia.ROTULO_TIPO[r["tipo"]] for k in cols] for r in estrategia.arvore(c)]
    else:
        linhas = [[f[k] for k in cols] for f in pessoal.tabela_salarial()]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = TABELAS[tipo]["nome"][:30]
    ws.append([ROTULOS[k] for k in cols])
    for cel in ws[1]:
        cel.font, cel.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="003366")
    for l in linhas:
        ws.append(l)
    for i, k in enumerate(cols, start=1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = 60 if k == "nome" else 26
    if tipo == "estrategia":
        aj = wb.create_sheet("Como preencher")
        for l in (["Preencha a aba da tabela e importe o arquivo. Também é aceita a planilha do ateliê do PO (coluna 'ID RO'), uma aba por RE."],
                  ["Tipo: Diretriz (direcionador estratégico), RE (resultado estratégico), RO (resultado operacional do Plano de Operação) ou CG (indicador do Contrato de Gestão)."],
                  ["Código: a numeração do PO (Diretriz 7, RE 7.1, RO 7.1.1) ou o número do indicador do CG (ex.: 10). É a chave: o mesmo código atualiza o item."],
                  ["A hierarquia vem do código: o RO 7.1.1 fica sob o RE 7.1 e a Diretriz 7."],
                  ["Indicador do CG: no RO, o código do indicador que ele move (ex.: 10). Os demais campos são opcionais."]):
            aj.append(l)
        aj.column_dimensions["A"].width = 120
    buf = io.BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="modelo_{tipo}.xlsx"'})


def _processar(tipo: str, linhas: list[dict], simular: bool, u: dict, origem: str, deslocar: int = 0) -> dict:
    """Confere (simular) ou grava a tabela a partir das linhas lidas de um arquivo ou editadas na tela."""
    with tx() as c:
        p = PREPARAR[tipo](c, linhas)
        if deslocar:      # na grade da tela a primeira linha é a 1 (no arquivo é a 2, depois do cabeçalho)
            p["erros"] = [re.sub(r"^Linha (\d+)", lambda m: f"Linha {int(m.group(1)) - deslocar}", e) for e in p["erros"]]
        limpo = {k: v for k, v in p.items() if not k.startswith("_")}
        limpo.update(simulacao=simular, tipo=tipo, mudancas=p["mudancas"][:AMOSTRA], mais_mudancas=max(0, len(p["mudancas"]) - AMOSTRA),
                     ausentes=p["ausentes"][:50], mais_ausentes=max(0, len(p["ausentes"]) - 50), erros=p["erros"][:50], mais_erros=max(0, len(p["erros"]) - 50))
        if simular:
            return limpo
        if p["erros"]:
            raise HTTPException(422, "Há erros. Corrija e confira de novo antes de gravar:\n" + "\n".join(p["erros"][:10]))
        hoje = datetime.now().strftime("%d/%m/%Y")
        if tipo == "viagens":
            _aplicar_viagens(c, p)
        elif tipo == "estrategia":
            _aplicar_estrategia(c, p)
        elif tipo == "equipamentos":
            equipamentos.gravar(p["_dados"], hoje, origem)
        else:
            pessoal.gravar_tabela(p["_dados"], f"Tabela Salarial: {origem} em {hoje}")
        audit(c, u["login"], f"atualizou {TABELAS[tipo]['nome'].lower()}",
              detalhe=f"{origem}: {limpo['novos']} novos, {limpo['alterados']} alterados, {len(p['ausentes'])} ausentes")
        sync.sincronizar_todos(c, u["login"])      # custos de viagens, eventos e headcount passam a usar os valores novos
        return limpo


@router.post("/{tipo}/importar")
async def importar(tipo: str, simular: bool = True, arquivo: UploadFile = File(...), u: dict = Depends(exige_admin)):
    _tabela(tipo)
    conteudo = await arquivo.read()
    linhas = (_ler_po(arquivo.filename or "", conteudo) if tipo == "estrategia" else None) or _ler(arquivo.filename or "", conteudo)
    return _processar(tipo, linhas, simular, u, f"importado de {arquivo.filename}")


# ---------------------------------------------------------------- edição valor a valor, na tela

CHAVES = {"viagens": ["tipo", "origem", "destino"], "estrategia": ["tipo", "codigo"], "equipamentos": [], "salarios": []}
NUMERICOS = {"passagem", "hospedagem", "bagagem", "aux_transporte", "ajuda_custo", "seguro", "valor", "inicio", "fim"}
LONGOS = {"descricao", "meta", "objetivo", "fomento", "lider", "nome", "perfil"}
OPCOES = {("viagens", "tipo"): [["nacional", "Nacional"], ["internacional", "Internacional"]],
          ("equipamentos", "tipo"): [["computador", "Computador"], ["monitor", "Monitor"], ["periferico", "Periférico"]],
          ("estrategia", "tipo"): [["diretriz", "Diretriz"], ["re", "RE"], ["po", "RO"], ["cg", "CG"]]}


def _linhas_atuais(c: sqlite3.Connection, tipo: str) -> list[dict]:
    cols = TABELAS[tipo]["colunas"]
    if tipo == "viagens":
        return [{k: ("nacional" if r["tipo"] == "nac" else "internacional") if k == "tipo" else r[k] for k in cols}
                for r in c.execute("SELECT * FROM viagem_tarifas ORDER BY tipo, origem, destino")]
    if tipo == "equipamentos":
        return [{k: i.get(k, "") for k in cols} for i in equipamentos.catalogo()]
    if tipo == "estrategia":
        return [{k: r[k] for k in cols} for r in estrategia.arvore(c)]
    return [{k: f[k] for k in cols} for f in pessoal.tabela_salarial()]


class ItensIn(BaseModel):
    linhas: list[dict] = Field(max_length=5000)


@router.get("/{tipo}/itens")
def itens(tipo: str, _: dict = Depends(exige_admin), c: sqlite3.Connection = Depends(_conn)):
    """Valores vigentes da tabela, para a grade de edição da tela."""
    cols = _tabela(tipo)["colunas"]
    return {"tipo": tipo, "substitui": tipo in ("equipamentos", "salarios"),
            "colunas": [{"k": k, "rotulo": ROTULOS[k], "chave": k in CHAVES[tipo], "numero": k in NUMERICOS, "longo": k in LONGOS, "opcoes": OPCOES.get((tipo, k))} for k in cols],
            "linhas": _linhas_atuais(c, tipo)}


@router.post("/{tipo}/itens")
def gravar_itens(tipo: str, d: ItensIn, simular: bool = True, u: dict = Depends(exige_admin)):
    """Confere ou grava a tabela editada na tela, com as mesmas regras da importação de arquivo."""
    cols = _tabela(tipo)["colunas"]
    linhas = [{k: ("" if l.get(k) is None else l.get(k)) for k in cols} for l in d.linhas]
    if not linhas:
        raise HTTPException(422, "A tabela não pode ficar vazia.")
    return _processar(tipo, linhas, simular, u, "edição na tela", deslocar=1)
