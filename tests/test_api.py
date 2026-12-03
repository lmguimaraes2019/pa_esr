import pytest
from fastapi.testclient import TestClient

from app import config, db
from conftest import ADMIN_SENHA, F_TEMPLATE, precisa_dados

pytestmark = precisa_dados


@pytest.fixture()
def client(env, monkeypatch):
    monkeypatch.setattr(config, "TEMPLATE_PATH", F_TEMPLATE)
    from app.main import app
    with TestClient(app, base_url="http://testserver") as c:
        yield c


def entrar(client, login="leandro", senha=ADMIN_SENHA):
    r = client.post("/api/login", json={"login": login, "senha": senha})
    return r


def gestor_liberado(client, login="luciana", senha="NovaSenha2027x"):
    r = client.post("/api/usuarios/%d/reset-senha" % _uid(login))
    temp = r.json()["senha_temporaria"]
    client.post("/api/logout")
    assert entrar(client, login, temp).json()["trocar_senha"] is True
    assert client.get("/api/projetos").status_code == 403          # bloqueado até trocar a senha
    assert client.post("/api/me/senha", json={"atual": temp, "nova": senha}).status_code == 200
    return client


def _uid(login):
    with db.tx() as c:
        return c.execute("SELECT id FROM users WHERE login=?", (login,)).fetchone()[0]


def test_exige_login(client):
    assert client.get("/api/projetos").status_code == 401
    assert entrar(client, senha="errada").status_code == 401


def test_bloqueio_por_tentativas(client):
    for _ in range(5):
        entrar(client, senha="x")
    assert entrar(client).status_code == 429


def test_admin_ve_tudo_e_resumo_bate(client):
    assert entrar(client).status_code == 200
    ps = client.get("/api/projetos").json()
    assert len(ps) == 18
    r = client.get("/api/resumo").json()
    assert r["total_plano"] == pytest.approx(22_016_487.22, abs=1.0)
    assert r["total_base"] == pytest.approx(r["total_plano"], abs=0.01)
    assert {p["orcamento"] for p in ps if "Nº do Projeto" in p["pendencias"]} == {"7044"}


def test_gestor_so_ve_seus_projetos_e_edita_com_auditoria(client):
    entrar(client)
    todos = client.get("/api/projetos").json()
    gestor_liberado(client)
    meus = client.get("/api/projetos").json()
    assert 0 < len(meus) < len(todos)
    assert {p["gerente"] for p in meus} == {meus[0]["gerente"]}
    alheio = next(p for p in todos if p["orcamento"] not in {m["orcamento"] for m in meus})
    assert client.get(f"/api/projetos/{alheio['orcamento']}").status_code == 404
    assert client.post("/api/export/preflight").status_code in (404, 405)
    assert client.get("/api/export/preflight").status_code == 403
    assert client.get("/api/usuarios").status_code == 403

    det = client.get(f"/api/projetos/{meus[0]['orcamento']}").json()
    ln = det["linhas"][0]
    meses = [1000.0] + [0.0] * 11
    r = client.put(f"/api/linhas/{ln['id']}", json={"meses": meses})
    assert r.status_code == 200 and r.json()["total"] == 1000 and r.json()["editada"]
    assert r.json()["ref"]["total"] == ln["ref"]["total"]          # 2026 permanece como referência
    assert client.put(f"/api/linhas/{ln['id']}", json={"meses": [-1] + [0] * 11}).status_code == 422
    assert client.put(f"/api/linhas/{ln['id']}", json={"conta_codigo": "000"}).status_code == 422
    assert client.delete(f"/api/linhas/{ln['id']}").status_code == 200
    client.post("/api/logout")
    entrar(client)
    acoes = client.get("/api/auditoria").json()
    assert [a["usuario"] for a in acoes if a["acao"] in ("editou linha", "excluiu linha")] == ["luciana", "luciana"]


def test_nova_linha_e_validacoes(client):
    entrar(client)
    contas = client.get("/api/contas").json()
    assert len(contas) == 130
    body = {"edt": "1", "tarefa": "01", "conta_codigo": contas[0]["codigo"], "meses": [10] * 12}
    r = client.post("/api/projetos/6839/linhas", json=body)
    assert r.status_code == 201 and r.json()["ref"] is None and r.json()["total"] == 120
    assert client.post("/api/projetos/6839/linhas", json={**body, "meses": [1] * 11}).status_code == 422
    assert client.post("/api/projetos/9999/linhas", json=body).status_code == 404


def test_premissas_simulacao_e_aplicacao_preservam_editadas(client):
    entrar(client)
    base = client.get("/api/resumo").json()["total_plano"]
    ln = client.get("/api/projetos/6839").json()["linhas"][0]
    client.put(f"/api/linhas/{ln['id']}", json={"obs": "ajuste manual"})
    assert client.put("/api/premissas", json={"reajuste_pessoal": 5, "reajuste_geral": 3, "dolar": 5.8}).status_code == 200
    sim = client.post("/api/premissas/aplicar", json={}).json()
    assert sim["simulacao"] and sim["total_depois"] > sim["total_antes"]
    assert client.get("/api/resumo").json()["total_plano"] == pytest.approx(base)   # simular não grava
    ok = client.post("/api/premissas/aplicar", json={"simular": False}).json()
    assert ok["linhas_editadas_preservadas"] == 1
    assert client.get("/api/resumo").json()["total_plano"] > base
    assert client.put("/api/premissas", json={"reajuste_pessoal": 500, "reajuste_geral": 0, "dolar": 5}).status_code == 422


def test_exportacao_bloqueada_ate_preencher_numero(client):
    entrar(client)
    pre = client.get("/api/export/preflight").json()
    assert pre["bloqueado"]
    assert client.get("/api/export/xlsx").status_code == 409
    assert client.patch("/api/projetos/7044", json={"n_projeto": "abc"}).status_code == 422
    assert client.patch("/api/projetos/7044", json={"n_projeto": "2999"}).status_code == 200
    r = client.get("/api/export/xlsx")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert "Planejamento_Anual_2027_ESR_" in r.headers["content-disposition"]


def test_usuarios_admin_e_csrf(client):
    entrar(client)
    r = client.post("/api/usuarios", json={"login": "novo.gestor", "nome": "Novo Gestor", "perfil": "gestor", "gerente": "X", "gerencia": "G", "cargo": "gerente"})
    assert r.status_code == 201 and len(r.json()["senha_temporaria"]) >= 10
    assert client.post("/api/usuarios", json={"login": "novo.gestor", "nome": "Outro", "perfil": "admin", "gerencia": "G", "cargo": "pmo"}).status_code == 409
    me = client.get("/api/me").json()
    assert client.patch(f"/api/usuarios/{me['id']}", json={"ativo": False}).status_code == 400
    r = client.post("/api/logout", headers={"origin": "https://malicioso.example"})
    assert r.status_code == 403


def test_editar_acessos_do_usuario(client):
    entrar(client)
    dados = client.get("/api/usuarios").json()
    g1, g2 = dados["gerentes"][0], dados["gerentes"][1]
    r = client.post("/api/usuarios", json={"login": "ed.teste", "nome": "Ed Teste", "perfil": "gestor", "gerentes": [g1], "gerencia": "G", "cargo": "gerente"})
    assert r.status_code == 201 and r.json()["gerentes"] == [g1]
    uid = r.json()["id"]
    r = client.patch(f"/api/usuarios/{uid}", json={"gerentes": [g1, g2], "projetos": [dados["projetos"][0]["orcamento"]], "nome": "Ed Novo"})
    assert r.status_code == 200 and r.json()["gerentes"] == sorted([g1, g2]) and r.json()["nome"] == "Ed Novo"
    assert client.patch(f"/api/usuarios/{uid}", json={"gerentes": [], "projetos": []}).status_code == 422
    assert client.patch(f"/api/usuarios/{uid}", json={"gerentes": [g2]}).json()["gerentes"] == [g2]


def test_restaurar_linha_e_importar_execucao(client):
    entrar(client)
    p = client.get("/api/projetos").json()[0]["orcamento"]
    d = client.get(f"/api/projetos/{p}").json()
    l = next(x for x in d["linhas"] if x["fonte"] != "viagens" and x["base_id"])
    assert client.delete(f"/api/linhas/{l['id']}").status_code == 200
    d2 = client.get(f"/api/projetos/{p}").json()
    rem = [x for x in d2["passado"] if x["removida"]]
    assert any(x["id"] == l["base_id"] for x in rem)
    assert client.post(f"/api/linhas/{l['base_id']}/restaurar").status_code == 201
    assert client.post(f"/api/linhas/{l['base_id']}/restaurar").status_code == 409
    from conftest import F_PROTHEUS
    with open(F_PROTHEUS, "rb") as f:
        r = client.post("/api/execucao/importar?simular=true", files={"arquivo": ("p.xlsx", f)})
    assert r.status_code == 200 and r.json()["simulacao"] and r.json()["linhas"] > 0
    with open(F_PROTHEUS, "rb") as f:
        r2 = client.post("/api/execucao/importar?simular=false", files={"arquivo": ("p.xlsx", f)})
    assert r2.status_code == 200
    assert r2.json()["realizado_depois"] == r.json()["realizado_depois"] == r.json()["realizado_antes"]
    assert client.post("/api/execucao/importar", files={"arquivo": ("x.xlsx", b"nao e excel")}).status_code == 422


def test_receitas(client):
    entrar(client)
    r = client.get("/api/receitas").json()
    assert r["totais"]["receita_2026"] == 6000000 and r["linhas"][0]["fonte"] == "Growth"
    orc = r["projetos"][0]["orcamento"]
    c = client.post("/api/receitas", json={"orcamento": orc, "fonte": "Parcerias", "meses": [1000] * 12})
    assert c.status_code == 201 and c.json()["total"] == 12000
    rid = c.json()["id"]
    assert client.put(f"/api/receitas/{rid}", json={"meses": [2000] + [0] * 11}).json()["total"] == 2000
    assert client.post("/api/receitas", json={"orcamento": orc, "fonte": "X", "meses": [1] * 11}).status_code == 422
    assert client.post("/api/receitas", json={"orcamento": "9999", "fonte": "X", "meses": [1] * 12}).status_code == 404
    t = client.get("/api/receitas").json()["totais"]
    assert t["receita"] == 6000000 + 2000
    assert client.delete(f"/api/receitas/{rid}").status_code == 200


def test_excluir_e_restaurar_grupo(client):
    entrar(client)
    p = client.get("/api/projetos").json()[0]["orcamento"]
    d = client.get(f"/api/projetos/{p}").json()
    l = next(x for x in d["linhas"] if x["fonte"] != "viagens")
    n = sum(1 for x in d["linhas"] if x["edt"] == l["edt"])
    r = client.delete(f"/api/projetos/{p}/linhas", params={"edt": l["edt"]})
    assert r.status_code == 200 and r.json()["linhas"] == n
    assert client.delete(f"/api/projetos/{p}/linhas", params={"edt": l["edt"]}).status_code == 404
    assert client.post(f"/api/projetos/{p}/linhas/restaurar", params={"edt": l["edt"]}).json()["linhas"] == n
    assert client.post(f"/api/projetos/{p}/linhas/restaurar", params={"edt": l["edt"]}).json()["linhas"] == 0


def test_orcamento_novo_e_mudanca_de_origem(client):
    entrar(client)
    L = client.get("/api/listas").json()
    assert "Associacao" in L["origens"] and L["gerentes"]
    r = client.post("/api/projetos", json={"descricao": "Projeto de teste novo", "origem": "Associacao", "gerente": L["gerentes"][0]})
    assert r.status_code == 201
    o = r.json()["orcamento"]
    assert o.startswith("N27-")
    assert client.post("/api/projetos", json={"descricao": "Outro", "origem": "Inexistente", "gerente": L["gerentes"][0]}).status_code == 422
    lista = {p["orcamento"]: p for p in client.get("/api/projetos").json()}
    assert lista[o]["novo"] is True and lista[o]["total_2027"] == 0
    d = client.get(f"/api/projetos/{o}").json()
    assert d["projeto"]["novo"] is True and d["linhas"] == []
    assert client.post(f"/api/projetos/{o}/linhas", json={"edt": "01", "tarefa": "Teste", "conta_codigo": client.get("/api/contas").json()[0]["codigo"], "meses": [10] * 12}).status_code == 201
    assert client.patch(f"/api/projetos/{o}", json={"origem": "Fomento"}).status_code == 200
    assert client.get(f"/api/projetos/{o}").json()["projeto"]["origem"] == "Fomento"
    assert client.patch(f"/api/projetos/{o}", json={"origem": "Xis"}).status_code == 422
    seg = client.get("/api/export/preflight").json()
    assert not any(a["nivel"] == "erro" and o == (a["orcamento"] or "") for a in seg["avisos"])      # novo sem Nº segue como NOVO, não bloqueia


def test_origem_2027_nao_altera_2026(client):
    entrar(client)
    ps = client.get("/api/projetos").json()
    p = next(x for x in ps if not x["novo"] and x["origem"] == "Associacao" and x["total_2026"] > 0)
    o = p["orcamento"]
    antes = {x["nome"]: x for x in client.get("/api/resumo").json()["por_origem"]}
    assert client.patch(f"/api/projetos/{o}", json={"origem": "Fomento"}).status_code == 200
    d = client.get(f"/api/projetos/{o}").json()["projeto"]
    assert d["origem"] == "Fomento" and d["origem_2026"] == "Associacao"
    depois = {x["nome"]: x for x in client.get("/api/resumo").json()["por_origem"]}
    assert depois["Associacao"]["base"] == antes["Associacao"]["base"]          # 2026 intacto
    assert depois["Fomento"]["base"] == antes["Fomento"]["base"]
    assert round(depois["Associacao"]["plano"], 2) == round(antes["Associacao"]["plano"] - p["total_2027"], 2)
    assert round(depois["Fomento"]["plano"], 2) == round(antes["Fomento"]["plano"] + p["total_2027"], 2)
    lista = {x["orcamento"]: x for x in client.get("/api/projetos").json()}
    assert lista[o]["origem"] == "Fomento" and lista[o]["origem_2026"] == "Associacao"
    client.patch(f"/api/projetos/{o}", json={"origem": "Associacao"})


def test_headcount_formulas_da_planilha(client):
    entrar(client)
    h = client.get("/api/headcount").json()
    assert len(h["tabela"]) == 42 and h["itens"] == []
    orc = h["projetos"][0]["orcamento"]
    tf = h["tarefas"][orc]["lista"][0]
    # faixa PLENO GRUPO 01 da Gestão do Negócio: 6418,58 a 9627,88; posição 0 = início da faixa
    r = client.post("/api/headcount", json={"orcamento": orc, "funcao": "Analista", "cargo": "Analista Pleno", "trajetoria": "GESTAO DO NEGOCIO",
                                            "nivel": "PLENO", "grupo": "GRUPO 01", "posicao": 0, "mes_inicio": 7, "quantidade": 2,
                                            "justificativa": "Demanda nova", "gerencia": "Diretoria Adjunta", "edt": tf["edt"], "tarefa": tf["tarefa"]})
    assert r.status_code == 201
    d = r.json()
    assert d["custo"]["salario"] == 6418.58 and d["meses_2027"] == 6 and d["faltando"] == []
    j = 6418.58
    esperado = (j * 1.269044 + j * 0.09) + (22 * 35 + 299.77 + 1208.5158888888889 + j * 0.005811) \
        + ((j / 30 * 10) / 12 + (j / 12 + (j / 30 * 10) / 12) / 3 + j / 12)
    assert abs(d["custo"]["mensal"] - esperado) < 0.02 and abs(d["anualizado"] - esperado * 12 * 2) < 0.1
    assert abs(d["custo_2027"] - esperado * 6 * 2) < 0.1
    # o orçamento do projeto acompanha: linhas bloqueadas com o mesmo total
    p = client.get(f"/api/projetos/{orc}").json()
    bloq = [x for x in p["linhas"] if x["fonte"] == "headcount"]
    assert bloq and abs(sum(x["total"] for x in bloq) - d["custo_2027"]) < 0.5
    assert client.put(f"/api/linhas/{bloq[0]['id']}", json={"meses": [1] * 12}).status_code == 409
    assert client.delete(f"/api/linhas/{bloq[0]['id']}").status_code == 409
    assert client.post("/api/headcount", json={"orcamento": orc, "trajetoria": "X", "nivel": "Y", "grupo": "Z"}).status_code == 422
    assert client.delete(f"/api/headcount/{d['id']}").status_code == 200
    assert not [x for x in client.get(f"/api/projetos/{orc}").json()["linhas"] if x["fonte"] == "headcount"]


def test_eventos_calculam_viagem(client):
    entrar(client)
    e = client.get("/api/eventos").json()
    assert e["tarifas"]
    orc = e["projetos"][0]["orcamento"]
    tf = e["tarefas"][orc]["lista"][0]
    t = next(x for x in e["tarifas"] if x["tipo"] == "nac")
    r = client.post("/api/eventos", json={"orcamento": orc, "nome": "Congresso X", "local": "Recife", "tipo": "nac", "mes": 5, "n_pessoas": 2,
                                          "dias": 3, "inscricao": 1000, "origem": t["origem"], "destino": t["destino"], "pessoas": ["Ana"],
                                          "justificativa": "", "edt": tf["edt"], "tarefa": tf["tarefa"]})
    assert r.status_code == 201
    d = r.json()
    assert d["inscricao_total"] == 2000 and d["viagem"]["total"] > 0 and d["total"] == round(2000 + d["viagem"]["total"], 2)
    assert "justificativa" in d["faltando"] and any("pessoas" in x for x in d["faltando"]) and not d["completo"]
    r2 = client.put(f"/api/eventos/{d['id']}", json={**{k: d[k] for k in ("orcamento", "nome", "local", "tipo", "mes", "n_pessoas", "dias", "inscricao", "moeda", "origem", "destino", "edt", "tarefa")},
                                                  "pessoas": ["Ana", "Bia"], "justificativa": "Divulgação"})
    assert r2.json()["completo"] is True
    p = client.get(f"/api/projetos/{orc}").json()
    bloq = [x for x in p["linhas"] if x["fonte"] in ("eventos", "viagens")]
    assert abs(sum(x["total"] for x in bloq) - d["total"]) < 0.05 and any(x["conta_codigo"] == "51040104" for x in bloq)
    assert sum(x["total"] for x in bloq if x["fonte"] == "eventos") == 2000      # só a inscrição; a viagem vem da aba Viagens
    # a viagem do evento aparece na aba Viagens, ligada ao evento, e não pode ser alterada por lá
    vs = [v for v in client.get("/api/viagens").json()["viagens"] if v["evento_id"] == d["id"]]
    assert len(vs) == 1 and vs[0]["n_viagens"] == 2 and vs[0]["orcamento"] == orc and abs(vs[0]["custo"]["total"] - d["viagem"]["total"]) < 0.05
    assert client.delete(f"/api/viagens/{vs[0]['id']}").status_code == 409
    assert client.get("/api/eventos").json()["totais"]["eventos"] == 1
    assert client.delete(f"/api/eventos/{d['id']}").status_code == 200
    assert not [v for v in client.get("/api/viagens").json()["viagens"] if v["evento_id"] == d["id"]]
    assert not [x for x in client.get(f"/api/projetos/{orc}").json()["linhas"] if x["fonte"] in ("eventos", "viagens")]


def test_planejamento_resumo_e_conclusao(client):
    entrar(client)
    h = client.get("/api/headcount").json()
    orc = h["projetos"][0]["orcamento"]
    client.post("/api/headcount", json={"orcamento": orc, "trajetoria": "GESTAO DO NEGOCIO", "nivel": "PLENO", "grupo": "GRUPO 01"})
    pl = client.get("/api/planejamento").json()
    assert pl["etapas"]["headcount"]["pendentes"] == 1 and pl["pendencias"] >= 1 and pl["concluido"] is None
    assert isinstance(pl["gerencias"], list)
    pr = client.get(f"/api/planejamento/projeto/{orc}").json()
    assert pr["headcount"]["n"] == 1 and pr["pendencias"] >= 1
    assert client.post("/api/planejamento/concluir", json={"concluido": True}).status_code == 409
    for x in client.get("/api/headcount").json()["itens"]:
        client.delete(f"/api/headcount/{x['id']}")
    for v in client.get("/api/viagens").json()["viagens"]:      # a carga de viagens traz itens ainda sem tarefa
        if not v["orcamento"] or not v["edt"] or not v["tem_tarifa"]:
            client.delete(f"/api/viagens/{v['id']}")
    pend = client.get("/api/planejamento").json()
    assert pend["pendencias"] == pend["etapas"]["entregas"]["pendentes"] + pend["etapas"]["financiamento"]["pendentes"] > 0      # só faltam as entregas e a fonte de financiamento
    for p in client.get("/api/projetos").json():
        client.post(f"/api/projetos/{p['orcamento']}/entregas/lote", json={"linhas": ["Entrega prevista do projeto"]})
        client.patch(f"/api/projetos/{p['orcamento']}", json={"financiamento": "tbd"})
    assert client.get("/api/planejamento").json()["pendencias"] == 0
    assert client.post("/api/planejamento/concluir", json={"concluido": True, "obs": "ok"}).status_code == 200
    assert client.get("/api/planejamento").json()["concluido"]["obs"] == "ok"
    assert client.post("/api/planejamento/concluir", json={"concluido": False}).status_code == 200
    assert client.get("/api/planejamento").json()["concluido"] is None


def test_receita_intercompany(client):
    entrar(client)
    r = client.get("/api/receitas").json()
    orc, origem, gestor = r["projetos"][0]["orcamento"], r["origens"][0], r["gerentes"][0]
    base = r["totais"]["receita"]
    corpo = {"orcamento": orc, "tipo": "intercompany", "ano": 2027, "cliente": "Projeto Alfa", "origem_cliente": origem, "gestor_cliente": gestor, "valor": 1200000.01}
    assert client.post("/api/receitas", json={**corpo, "cliente": ""}).status_code == 422
    assert client.post("/api/receitas", json={**corpo, "origem_cliente": "Inventada"}).status_code == 422
    assert client.post("/api/receitas", json={**corpo, "valor": None}).status_code == 422
    c = client.post("/api/receitas", json=corpo)
    assert c.status_code == 201
    d = c.json()
    assert d["fonte"] == "Transferência intercompany" and d["total"] == 1200000.01 and len(d["meses"]) == 12 and d["cliente"] == "Projeto Alfa"
    t = client.get("/api/receitas").json()["totais"]
    assert t["receita"] == round(base + 1200000.01, 2) and t["intercompany"] == 1200000.01
    # outro ano fica registrado, mas não soma em 2027
    o = client.put(f"/api/receitas/{d['id']}", json={"ano": 2028}).json()
    assert o["ano"] == 2028      # o ano é só referência: a transferência sempre conta em 2027
    assert client.get("/api/receitas").json()["totais"]["receita"] == round(base + 1200000.01, 2)
    assert sum(m["receita"] for m in client.get("/api/receitas").json()["mensal"]) == base      # sem calendário
    assert client.put(f"/api/receitas/{d['id']}", json={"ano": 2019}).status_code == 422
    assert client.put(f"/api/receitas/{d['id']}", json={"ano": 2027, "valor": 600}).json()["total"] == 600
    assert client.delete(f"/api/receitas/{d['id']}").status_code == 200


def test_orcamento_de_receita(client):
    entrar(client)
    r0 = client.get("/api/receitas").json()
    origem, gerente = r0["origens"][0], r0["gerentes"][0]
    d0, rec0 = r0["totais"]["despesa"], r0["totais"]["receita"]
    resumo0 = client.get("/api/resumo").json()["total_plano"]
    c = client.post("/api/projetos", json={"descricao": "Receita de teste", "origem": origem, "gerente": gerente, "tipo": "receita"})
    assert c.status_code == 201
    orc = c.json()["orcamento"]
    assert client.post("/api/projetos", json={"descricao": "X", "origem": origem, "gerente": gerente, "tipo": "outro"}).status_code == 422
    assert [p for p in client.get("/api/projetos").json() if p["orcamento"] == orc][0]["tipo"] == "receita"
    # só o valor anual, sem calendarizar
    k = client.post("/api/receitas", json={"orcamento": orc, "fonte": "Parcerias", "valor": 120000})
    assert k.status_code == 201 and k.json()["total"] == 120000
    r1 = client.get("/api/receitas").json()
    assert r1["totais"]["despesa"] == d0 and r1["totais"]["receita"] == round(rec0 + 120000, 2)
    assert client.get("/api/resumo").json()["total_plano"] == resumo0


def test_editar_tipo_e_excluir_orcamento(client):
    entrar(client)
    r0 = client.get("/api/receitas").json()
    origem, gerente = r0["origens"][0], r0["gerentes"][0]
    orc = client.post("/api/projetos", json={"descricao": "Orçamento de teste", "origem": origem, "gerente": gerente}).json()["orcamento"]
    tipo = lambda: [p for p in client.get("/api/projetos").json() if p["orcamento"] == orc][0]["tipo"]
    assert tipo() == "despesa"
    assert client.patch(f"/api/projetos/{orc}", json={"tipo": "receita"}).status_code == 200 and tipo() == "receita"
    assert client.patch(f"/api/projetos/{orc}", json={"tipo": "xx"}).status_code == 422
    assert client.patch(f"/api/projetos/{orc}", json={"tipo": "despesa"}).status_code == 200 and tipo() == "despesa"
    client.post("/api/receitas", json={"orcamento": orc, "fonte": "Parcerias", "valor": 1000})
    from app.db import tx
    with tx() as c:      # sobra de outro ciclo também não pode travar a exclusão
        c.execute("INSERT INTO receitas (ciclo, orcamento, fonte) VALUES (2026, ?, 'Antiga')", (orc,))
    d = client.delete(f"/api/projetos/{orc}")
    assert d.status_code == 200 and d.json()["removidos"]["receitas"] == 2
    assert not [p for p in client.get("/api/projetos").json() if p["orcamento"] == orc]
    # orçamento que existia em 2026 não pode ser excluído
    existente = next(p["orcamento"] for p in client.get("/api/projetos").json() if not p["novo"])
    assert client.delete(f"/api/projetos/{existente}").status_code == 409


def test_headcount_em_projeto_de_outro_gestor(client):
    entrar(client)
    h = client.get("/api/headcount").json()
    assert all("meu" in p for p in h["projetos"]) and len(h["projetos"]) >= 5
    assert client.get("/api/headcount/parametros").json()["parametros"]
    gestor_liberado(client, "luciana")
    h = client.get("/api/headcount").json()
    alheio = next(p for p in h["projetos"] if not p["meu"])
    tf = h["tarefas"][alheio["orcamento"]]["lista"][0]
    corpo = {"orcamento": alheio["orcamento"], "funcao": "Analista", "cargo": "Pleno", "trajetoria": "GESTAO DO NEGOCIO", "nivel": "PLENO",
             "grupo": "GRUPO 01", "justificativa": "x", "edt": tf["edt"], "tarefa": tf["tarefa"]}
    r = client.post("/api/headcount", json=corpo)
    assert r.status_code == 201, r.text
    hid = r.json()["id"]
    assert [i for i in client.get("/api/headcount").json()["itens"] if i["id"] == hid]       # quem lançou enxerga
    assert client.get("/api/headcount/parametros").status_code == 403
    assert client.put(f"/api/headcount/{hid}", json={**corpo, "quantidade": 2}).status_code == 200
    assert client.delete(f"/api/headcount/{hid}").status_code == 200


def test_acompanhamento_por_gerencia(client):
    entrar(client)
    r = client.post("/api/usuarios", json={"login": "coord.x", "nome": "Coord X", "perfil": "gestor", "gerencia": "Gerência Teste",
                                           "cargo": "coordenador", "gerentes": [client.get("/api/usuarios").json()["gerentes"][0]]})
    assert r.status_code == 201, r.text
    assert r.json()["gerencia"] == "Gerência Teste" and r.json()["cargo"] == "coordenador"
    p = client.get("/api/planejamento").json()
    g = {x["gerencia"]: x for x in p["gerencias"]}
    assert "Gerência Teste" in g
    t = g["Gerência Teste"]
    assert t["pessoas"][0]["login"] == "coord.x" and t["projetos"] >= 0
    assert {"aprovado", "executado", "plano", "pendencias"} <= set(t)


def test_gerencia_e_cargo_obrigatorios_e_niveis(client):
    entrar(client)
    sem = {"login": "sem.cargo", "nome": "Sem Cargo", "perfil": "admin"}
    assert client.post("/api/usuarios", json=sem).status_code == 422
    for lg, cargo, ger in (("dir.exec", "diretor_executivo", "DSS - Diretoria de Serviços e Soluções"), ("pmo.x", "pmo", "DSS - Diretoria de Serviços e Soluções"),
                           ("dir.adj", "diretor_adjunto", "Diretoria Adjunta")):
        r = client.post("/api/usuarios", json={"login": lg, "nome": "Pessoa " + lg, "perfil": "admin", "gerencia": ger, "cargo": cargo})
        assert r.status_code == 201, r.text
    g = client.get("/api/planejamento").json()["gerencias"]
    assert [x["nivel"] for x in g[:2]] == ["dss", "diretoria"]
    assert g[0]["projetos"] == g[1]["projetos"] > 0 and g[0]["plano"] == g[1]["plano"]      # DSS repete a Diretoria Adjunta
    assert {p["cargo"] for p in g[0]["pessoas"]} == {"diretor_executivo", "pmo"}


def test_pa_por_projeto_inclui_receitas(client):
    entrar(client)
    ps = client.get("/api/projetos").json()
    alvo = next(p for p in ps if p["tipo"] == "despesa")
    antes = alvo["receitas_2027"]
    r = client.post("/api/receitas", json={"orcamento": alvo["orcamento"], "tipo": "intercompany", "ano": 2026, "cliente": "Cliente X",
                                           "origem_cliente": "Fomento", "gestor_cliente": "Fulano", "valor": 1200})
    assert r.status_code in (200, 201), r.text
    depois = next(p for p in client.get("/api/projetos").json() if p["orcamento"] == alvo["orcamento"])
    assert round(depois["receitas_2027"] - antes, 2) == 1200
    assert round(depois["resultado_2027"], 2) == round(depois["receitas_2027"] - depois["total_2027"], 2)


def test_contingenciado_e_apagar_numero(client):
    entrar(client)
    p = next(x for x in client.get("/api/projetos").json() if x["tipo"] == "despesa" and x["n_linhas"])
    o = p["orcamento"]
    assert client.patch(f"/api/projetos/{o}", json={"n_projeto": "1234"}).status_code == 200
    assert client.patch(f"/api/projetos/{o}", json={"n_projeto": ""}).status_code == 200
    x = next(y for y in client.get("/api/projetos").json() if y["orcamento"] == o)
    assert x["n_projeto"] == "" and "Nº do Projeto" in x["pendencias"]
    assert client.patch(f"/api/projetos/{o}", json={"contingenciado": True}).status_code == 200
    x = next(y for y in client.get("/api/projetos").json() if y["orcamento"] == o)
    assert x["contingenciado"] and x["pendencias"] == []
    assert client.get(f"/api/projetos/{o}").json()["projeto"]["contingenciado"] is True


def test_descricao_do_projeto(client):
    entrar(client)
    o = client.get("/api/projetos").json()[0]["orcamento"]
    assert client.patch(f"/api/projetos/{o}", json={"detalhe": "  Objetivo do projeto em 2027.  "}).status_code == 200
    assert client.get(f"/api/projetos/{o}").json()["projeto"]["detalhe"] == "Objetivo do projeto em 2027."
    assert client.patch(f"/api/projetos/{o}", json={"detalhe": "x" * 3001}).status_code == 422


def test_headcount_com_equipamentos_do_catalogo(client):
    entrar(client)
    h = client.get("/api/headcount").json()
    assert len(h["catalogo"]["itens"]) == 11
    orc = h["projetos"][0]["orcamento"]
    tf = h["tarefas"][orc]["lista"][0]
    base = {"orcamento": orc, "funcao": "Analista", "cargo": "Pleno", "trajetoria": "GESTAO DO NEGOCIO", "nivel": "PLENO", "grupo": "GRUPO 01",
            "posicao": 0, "mes_inicio": 3, "quantidade": 2, "justificativa": "x", "edt": tf["edt"], "tarefa": tf["tarefa"]}
    sem = client.post("/api/headcount", json=base).json()
    com = client.post("/api/headcount", json={**base, "computador": "N2.B", "monitor": "M2", "periferico": "DS1"})
    assert com.status_code == 201, com.text
    com = com.json()
    unit = 7203.00 + 850.00 + 1219.00
    assert com["equipamentos"]["unitario"] == unit and com["equipamentos"]["total"] == unit * 2
    assert round(com["custo_2027"] - sem["custo_2027"], 2) == unit * 2
    assert round(com["anualizado"] - sem["anualizado"], 2) == 0
    hw = [x for x in client.get(f"/api/projetos/{orc}").json()["linhas"] if x["conta_codigo"] == "13010102" and x["fonte"] == "headcount"]
    assert hw and hw[0]["meses"][2] == unit * 2 and sum(hw[0]["meses"]) == unit * 2      # só no mês de início
    assert client.post("/api/headcount", json={**base, "monitor": "N2.B"}).status_code == 422      # código de outro tipo


def _xlsx(linhas):
    import io
    import openpyxl
    wb = openpyxl.Workbook()
    for l in linhas:
        wb.active.append(l)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _envia(client, tipo, dados, simular, nome="t.xlsx"):
    return client.post(f"/api/referencias/{tipo}/importar?simular={'true' if simular else 'false'}", files={"arquivo": (nome, dados)})


def test_importar_equipamentos(client):
    entrar(client)
    assert len(client.get("/api/referencias").json()) == 4
    modelo = client.get("/api/referencias/equipamentos/modelo")
    assert modelo.status_code == 200 and modelo.content[:2] == b"PK"
    arq = _xlsx([["Código", "Tipo", "Equipamento", "Perfil", "Valor"],
                 ["D1", "computador", "Desktop Mini", "Regular", "5.500,00"], ["M1", "monitor", "Monitor 24", "", 700], ["DS1", "periférico", "Dock", "", 1300]])
    sim = _envia(client, "equipamentos", arq, True).json()
    assert sim["novos"] == 0 and sim["alterados"] == 3 and len(sim["ausentes"]) == 8 and sim["erros"] == []
    h = client.get("/api/headcount").json()
    assert len(h["catalogo"]["itens"]) == 11      # simulação não grava
    assert _envia(client, "equipamentos", arq, False).status_code == 200
    h = client.get("/api/headcount").json()
    assert [i["codigo"] for i in h["catalogo"]["itens"]] == ["D1", "M1", "DS1"] and h["catalogo"]["itens"][0]["valor"] == 5500.0
    ruim = _xlsx([["Código", "Tipo", "Equipamento", "Valor"], ["X1", "carro", "Fusca", 10]])
    assert _envia(client, "equipamentos", ruim, True).json()["erros"]
    assert _envia(client, "equipamentos", ruim, False).status_code == 422


def test_importar_salarios_e_tarifas(client):
    entrar(client)
    h = client.get("/api/headcount").json()
    f = next(x for x in h["tabela"] if x["trajetoria"] == "GESTAO DO NEGOCIO" and x["nivel"] == "PLENO" and x["grupo"] == "GRUPO 01")
    arq = _xlsx([["Trajetória", "Nível", "Grupo", "Início da faixa (80%)", "Fim da faixa (120%)"], ["Gestão do Negócio", "Pleno", "Grupo 01", 7000, 10000]])
    sim = _envia(client, "salarios", arq, True).json()
    assert sim["alterados"] == 1 and sim["novos"] == 0 and sim["erros"] == []
    assert _envia(client, "salarios", arq, False).status_code == 200
    h2 = client.get("/api/headcount").json()
    assert len(h2["tabela"]) == 1 and h2["tabela"][0]["inicio"] == 7000 and h2["tabela"][0]["trajetoria"] == f["trajetoria"]
    # tarifas: atualiza as existentes e inclui novas, sem apagar as demais
    t = client.get("/api/viagens/tarifas").json()
    ex = t[0]
    csv_ = ("tipo;origem;destino;passagem;hospedagem;bagagem;aux_transporte;ajuda_custo;seguro\n"
            f"{'nacional' if ex['tipo'] == 'nac' else 'internacional'};{ex['origem']};{ex['destino']};1.234,50;100;0;0;0;0\n"
            "nacional;ORIGEM X;DESTINO Y;500;200;50;30;40;0\n").encode()
    sim = _envia(client, "viagens", csv_, True, "t.csv").json()
    assert sim["novos"] == 1 and sim["alterados"] == 1 and sim["erros"] == []
    assert _envia(client, "viagens", csv_, False, "t.csv").status_code == 200
    t2 = client.get("/api/viagens/tarifas").json()
    assert len(t2) == len(t) + 1
    assert next(x for x in t2 if x["id"] == ex["id"])["passagem"] == 1234.5


def test_excluir_grupo_com_linhas_de_headcount(client):
    entrar(client)
    h = client.get("/api/headcount").json()
    orc = h["projetos"][0]["orcamento"]
    tf = h["tarefas"][orc]["lista"][0]
    r = client.post("/api/headcount", json={"orcamento": orc, "funcao": "A", "cargo": "B", "trajetoria": "GESTAO DO NEGOCIO", "nivel": "PLENO",
                                            "grupo": "GRUPO 01", "justificativa": "x", "edt": tf["edt"], "tarefa": tf["tarefa"]})
    assert r.status_code == 201
    q = {"edt": tf["edt"], "tarefa": tf["tarefa"]}
    assert client.delete(f"/api/projetos/{orc}/linhas", params=q).status_code == 409
    antes = [x for x in client.get(f"/api/projetos/{orc}").json()["linhas"] if x["edt"] == tf["edt"] and x["tarefa"] == tf["tarefa"]]
    ok = client.delete(f"/api/projetos/{orc}/linhas", params={**q, "somente_manuais": "true"})
    depois = [x for x in client.get(f"/api/projetos/{orc}").json()["linhas"] if x["edt"] == tf["edt"] and x["tarefa"] == tf["tarefa"]]
    assert ok.status_code in (200, 404) and all(x["fonte"] == "headcount" for x in depois) and depois
    assert len(depois) <= len(antes)


def test_entregas_e_conexao_estrategica(client):
    entrar(client)
    # catálogo do PO e do CG, importado pelo administrador
    arq = _xlsx([["Tipo", "Código", "Descrição", "Meta ou critério"],
                 ["PO", "RC 6.1.2", "900 alunos capacitados via parcerias", "Q3"], ["CG", "Indicador 10", "Alinhamento da consultoria educacional", ""]])
    assert _envia(client, "estrategia", arq, False).status_code == 200
    ps = [p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and p["total_2027"] > 0]
    orc = ps[0]["orcamento"]
    d = client.get(f"/api/projetos/{orc}/entregas").json()
    assert d["entregas"] == [] and {e["codigo"] for e in d["catalogo"]} >= {"Indicador 10", "RC 6.1.2"}
    # sem entregas: pendência do projeto
    assert client.get(f"/api/planejamento/projeto/{orc}").json()["entregas"]["pendentes"] == 1
    po = next(e["id"] for e in d["catalogo"] if e["tipo"] == "po")
    r = client.post(f"/api/projetos/{orc}/entregas", json={"descricao": "Turmas de parceiros concluídas", "mes": 9, "kpi": "Alunos capacitados", "meta": "300", "estrategia": [po, 99999]})
    assert r.status_code == 201
    assert client.post(f"/api/projetos/{orc}/entregas/lote", json={"linhas": ["- Curso novo publicado", "  ", "Relatório final"]}).json()["incluidas"] == 2
    ent = client.get(f"/api/projetos/{orc}/entregas").json()["entregas"]
    assert len(ent) == 3 and ent[0]["estrategia"] == [po] and ent[0]["mes"] == 9 and ent[1]["descricao"] == "Curso novo publicado"
    res = client.get(f"/api/planejamento/projeto/{orc}").json()["entregas"]
    assert res["pendentes"] == 0 and res["n"] == 3 and res["sem_conexao"] == 2
    assert client.put(f"/api/entregas/{ent[1]['id']}", json={"descricao": "Curso novo publicado", "mes": 3, "estrategia": [po]}).status_code == 200
    cob = client.get("/api/estrategia/cobertura").json()
    rc = next(i for i in cob["itens"] if i["tipo"] == "po")
    assert rc["entregas"] == 2 and rc["projetos"] == 1 and rc["plano_projetos"] > 0
    cg = next(i for i in cob["itens"] if i["tipo"] == "cg" and i["codigo"] == "Indicador 10")
    assert cg["entregas"] == 0
    assert orc not in {x["orcamento"] for x in cob["sem_vinculo"]}
    assert client.delete(f"/api/entregas/{ent[2]['id']}").status_code == 200
    assert len(client.get(f"/api/projetos/{orc}/entregas").json()["entregas"]) == 2
    # contingenciado não exige entregas
    ctg = ps[1]["orcamento"]
    assert client.get(f"/api/planejamento/projeto/{ctg}").json()["entregas"]["pendentes"] == 1
    client.patch(f"/api/projetos/{ctg}", json={"contingenciado": True})
    assert client.get(f"/api/planejamento/projeto/{ctg}").json()["entregas"]["pendentes"] == 0


LINHAS_PO = [
    ['RE 7.2 · Produtos do Hackers do Bem consolidados no portfólio da ESR'],
    ["Líder: Fulano · Par: Ciclana"],
    ["ID RO", "▸ Enunciado", "▸ Objetivo · para quê", "▸ Métrica", "▸ Indicador QIM", "▸ Conclusão", "▸ Responsável candidato · execução", "▸ Origem 1", "▸ Financiador / fonte da receita 1"],
    ["SGE · não editar", "obrigatório", "obrigatório", "obrigatório", "obrigatório", "obrigatório", "desejável", "obrigatório", "se aplicável"],
    ["7.2.1", "Hackers do Bem relançado", "Sustentar o programa", "3 desafios regionais", "", "Q3", "DPDI", "AsRNP", "Lei de Informática PPI"],
    ["7.2.2", "Produtos incorporados ao portfólio", "Atualizar o portfólio", "4 produtos", "10. Índice de Desenvolvimento da Capacitação", "Q3", "ESR", "AsRNP", "não se aplica"],
]


def test_importar_planilha_do_po_e_vincular_projeto(client):
    entrar(client)
    r = _envia(client, "estrategia", _xlsx(LINHAS_PO), True)
    assert r.status_code == 200 and not r.json()["erros"]
    assert r.json()["novos"] == 5      # 2 ROs + RE 7.2 + diretriz 7 provisória + indicador 10
    assert _envia(client, "estrategia", _xlsx(LINHAS_PO), False).status_code == 200
    ps = [p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and p["total_2027"] > 0]
    orc = ps[0]["orcamento"]
    d = client.get(f"/api/projetos/{orc}/entregas").json()
    cat = {(e["tipo"], e["codigo"]): e for e in d["catalogo"]}
    ro = cat[("po", "7.2.2")]
    assert ro["indicador"] == "10" and ro["responsavel"] == "ESR" and "AsRNP" in ro["fomento"]
    assert cat[("re", "7.2")]["descricao"].startswith("Produtos do Hackers") and "Fulano" in cat[("re", "7.2")]["lider"]
    # sem vínculo não é pendência (só aparece no relatório da diretoria); vincular ao RO cobre RE, diretriz e indicador do CG
    client.post(f"/api/projetos/{orc}/entregas/lote", json={"linhas": ["Produto X no ar"]})
    assert client.get(f"/api/planejamento/projeto/{orc}").json()["entregas"]["pendentes"] == 0
    assert client.put(f"/api/projetos/{orc}/estrategia", json={"ids": [ro["id"], 99999]}).json()["vinculos"] == [ro["id"]]
    assert client.get(f"/api/planejamento/projeto/{orc}").json()["entregas"]["pendentes"] == 0
    cob = {(i["tipo"], i["codigo"]): i for i in client.get("/api/estrategia/cobertura").json()["itens"]}
    for k in (("po", "7.2.2"), ("re", "7.2"), ("diretriz", "7"), ("cg", "10")):
        assert cob[k]["projetos"] == 1 and cob[k]["plano_projetos"] > 0
    assert cob[("po", "7.2.1")]["projetos"] == 0


def test_carga_inicial_do_po_2027(client):
    from app import db, estrategia
    with db.tx() as c:
        assert estrategia.semear_po(c) and not estrategia.semear_po(c)
        arv = estrategia.arvore(c)
    cod = {(e["tipo"], e["codigo"]): e for e in arv}
    assert sum(1 for e in arv if e["tipo"] == "po") == 9 and ("diretriz", "7") in cod and ("cg", "10") in cod
    ro = cod[("po", "7.1.2")]
    assert {cod[("re", "7.1")]["id"], cod[("diretriz", "7")]["id"], cod[("cg", "10")]["id"]} == set(ro["pais"])
    assert estrategia.fecho(arv, {ro["id"]}) >= set(ro["pais"])


def test_replicar_para_2027(client):
    entrar(client)
    ps = [p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and p["total_2027"] > 0 and not p["novo"]]
    orc, total = ps[0]["orcamento"], ps[0]["total_2027"]
    client.post(f"/api/projetos/{orc}/entregas/lote", json={"linhas": ["Entrega que acompanha"]})
    pre = client.get(f"/api/projetos/{orc}/replicar").json()
    assert pre["elegivel"] and pre["contagem"]["linhas"] > 0 and pre["contagem"]["entregas"] == 1
    origens = client.get("/api/listas").json()["origens"]
    nova = next(o for o in origens if o != ps[0]["origem"])
    assert client.post(f"/api/projetos/{orc}/replicar", json={"descricao": "Projeto replicado 2027", "origem": "Inexistente"}).status_code == 422
    r = client.post(f"/api/projetos/{orc}/replicar", json={"descricao": "Projeto replicado 2027", "origem": nova})
    assert r.status_code == 201
    chave = r.json()["orcamento"]
    todos = {p["orcamento"]: p for p in client.get("/api/projetos").json()}
    a, b = todos[orc], todos[chave]
    assert a["total_2027"] == 0 and a["n_linhas"] == 0 and a["total_2026"] > 0      # origem sem linhas de 2027, 2026 intacto
    assert a["replicado_para"] == chave and a["replicado_nome"] == "Projeto replicado 2027" and a["replicado_origem"] == nova
    assert b["total_2027"] == total and b["novo"] and b["replicado_de"] == orc and b["origem"] == nova and b["descricao"] == "Projeto replicado 2027"
    assert len(client.get(f"/api/projetos/{chave}/entregas").json()["entregas"]) == 1 and client.get(f"/api/projetos/{orc}/entregas").json()["entregas"] == []
    assert client.get(f"/api/projetos/{orc}/replicar").json()["elegivel"] is False
    assert client.post(f"/api/projetos/{orc}/replicar", json={"descricao": "Outra vez", "origem": nova}).status_code == 409
    assert client.get(f"/api/projetos/{chave}/replicar").json()["elegivel"] is False       # o novo orçamento não tem 2026
    assert client.get(f"/api/projetos/{orc}").json()["projeto"]["replicado_para"] == chave
    # apagar a réplica devolve a marca de migração
    assert client.delete(f"/api/projetos/{chave}").status_code == 200
    assert client.get(f"/api/projetos/{orc}").json()["projeto"]["replicado_para"] == ""


def test_renomear_meta_e_acao(client):
    entrar(client)
    orc = next(p["orcamento"] for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and p["total_2027"] > 0)
    ls = client.get(f"/api/projetos/{orc}").json()["linhas"]
    edt, tar = ls[0]["edt"], ls[0]["tarefa"]
    n = sum(1 for l in ls if l["edt"] == edt and l["tarefa"] == tar)
    r = client.patch(f"/api/projetos/{orc}/grupo", json={"edt": edt, "tarefa": tar, "novo_nome": "Ação renomeada"})
    assert r.status_code == 200 and r.json()["linhas"] == n
    depois = client.get(f"/api/projetos/{orc}").json()["linhas"]
    assert sum(1 for l in depois if l["tarefa"] == "Ação renomeada" and l["edt"] == edt) == n
    assert client.patch(f"/api/projetos/{orc}/grupo", json={"edt": edt, "novo_nome": "Meta nova"}).status_code == 200
    assert all(l["edt"] == "Meta nova" for l in client.get(f"/api/projetos/{orc}").json()["linhas"] if l["tarefa"] == "Ação renomeada")
    assert client.patch(f"/api/projetos/{orc}/grupo", json={"edt": "nao existe", "novo_nome": "x"}).status_code == 404
    # nova ação dentro de uma Meta/EDT existente
    nl = client.post(f"/api/projetos/{orc}/linhas", json={"edt": "Meta nova", "tarefa": "Segunda ação", "conta_codigo": depois[0]["conta_codigo"], "meses": [100] + [0] * 11})
    assert nl.status_code == 201


def test_editar_tabelas_de_referencia_na_tela(client):
    entrar(client)
    # tarifa de viagem: altera um valor e confere antes de gravar
    t = client.get("/api/referencias/viagens/itens").json()
    assert t["colunas"][0]["chave"] and not t["substitui"] and t["linhas"]
    linhas = t["linhas"]
    linhas[0]["passagem"] = "1.234,50"
    r = client.post("/api/referencias/viagens/itens?simular=true", json={"linhas": linhas}).json()
    assert r["simulacao"] and r["alterados"] == 1 and not r["erros"]
    assert client.post("/api/referencias/viagens/itens?simular=false", json={"linhas": linhas}).status_code == 200
    assert client.get("/api/referencias/viagens/itens").json()["linhas"][0]["passagem"] == 1234.5
    # erro: número da linha conta a partir de 1
    linhas[2]["tipo"] = "xyz"
    e = client.post("/api/referencias/viagens/itens?simular=true", json={"linhas": linhas}).json()["erros"]
    assert e and e[0].startswith("Linha 3")
    assert client.post("/api/referencias/viagens/itens?simular=false", json={"linhas": linhas}).status_code == 422
    # equipamentos substituem a tabela: nova linha entra, valor alterado grava
    eq = client.get("/api/referencias/equipamentos/itens").json()
    assert eq["substitui"]
    ls = eq["linhas"] + [{"codigo": "ZZ9", "tipo": "monitor", "nome": "Monitor teste", "perfil": "", "valor": "999,90"}]
    assert client.post("/api/referencias/equipamentos/itens?simular=false", json={"linhas": ls}).status_code == 200
    assert any(i["codigo"] == "ZZ9" and i["valor"] == 999.9 for i in client.get("/api/referencias/equipamentos/itens").json()["linhas"])
    # estratégia: editar o texto de um item sem mexer nos demais
    from app import db, estrategia
    with db.tx() as c:
        estrategia.semear_po(c)
    es = client.get("/api/referencias/estrategia/itens").json()["linhas"]
    ro = next(x for x in es if x["tipo"] == "po" and x["codigo"] == "7.1.2")
    ro["conclusao"] = "Q2"
    assert client.post("/api/referencias/estrategia/itens?simular=false", json={"linhas": es}).json()["alterados"] == 1
    assert next(x for x in client.get("/api/referencias/estrategia/itens").json()["linhas"] if x["codigo"] == "7.1.2")["conclusao"] == "Q2"
    # salários
    sal = client.get("/api/referencias/salarios/itens").json()["linhas"]
    sal[0]["fim"] = sal[0]["fim"] + 100
    assert client.post("/api/referencias/salarios/itens?simular=false", json={"linhas": sal}).status_code == 200


def test_relatorio_do_diretor_executivo(client):
    import io
    import zipfile
    from lxml import etree
    entrar(client)
    r = client.get("/api/export/relatorio")
    assert r.status_code == 200
    assert "wordprocessingml.document" in r.headers["content-type"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.testzip() is None
    xml = z.read("word/document.xml").decode("utf-8")
    etree.fromstring(xml.encode("utf-8"))                       # XML bem formado
    assert "Visão geral" in xml and "Projetos" in xml and "Planejamento Anual 2027" in xml
    assert "Digitar título" not in xml and "Lorem" not in xml    # sem sobra do modelo
    assert "wordprocessingml.document.main+xml" in z.read("[Content_Types].xml").decode()
    assert not [n for n in z.namelist() if n.startswith(("word/charts", "word/embeddings"))]
    projetos = client.get("/api/projetos").json()
    for p in projetos:                                           # um capítulo por projeto
        assert p["orcamento"] in xml
    assert "PLANEJAMENTO ANUAL 2027" in z.read("word/header2.xml").decode()


def test_relatorios_abertos_a_todos_os_usuarios(client):
    entrar(client)
    gestor_liberado(client)
    assert client.get("/api/export/relatorio").status_code == 200
    assert client.get("/api/export/apresentacao").status_code == 200
    assert client.get("/api/export/orcamento").status_code == 200
    assert client.get("/api/export/xlsx").status_code == 403      # a planilha do PMO continua só para o administrador


def test_reparo_de_referencias_para_estrategia_v1(tmp_path, monkeypatch):
    """Base antiga com FK para estrategia_v1: o reparo recria as tabelas e a exclusão de projeto volta a funcionar."""
    import sqlite3
    from app import config, db
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "x.db")
    db.init_db()
    c = sqlite3.connect(config.DB_PATH)
    c.execute("PRAGMA foreign_keys=OFF")
    c.execute("INSERT INTO projetos (orcamento, descricao, origem, gerente, novo) VALUES ('N27-009','x','FNDCT','g',1)")
    c.execute("INSERT INTO estrategia (tipo, codigo, descricao) VALUES ('po','ZZ9','a')")
    c.execute("INSERT INTO projeto_estrategia SELECT 'N27-009', id FROM estrategia WHERE codigo='ZZ9'")
    c.execute("PRAGMA writable_schema=ON")
    c.execute("UPDATE sqlite_master SET sql=replace(sql,'estrategia(id)','estrategia_v1(id)') WHERE name IN ('projeto_estrategia','entrega_estrategia')")
    c.execute("PRAGMA writable_schema=OFF"); c.commit(); c.close()
    db.init_db()
    c = db.connect()
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE sql LIKE '%estrategia_v1%'").fetchone()
    assert c.execute("SELECT COUNT(*) FROM projeto_estrategia").fetchone()[0] == 1
    c.execute("DELETE FROM projeto_estrategia WHERE orcamento='N27-009'")
    c.execute("DELETE FROM projetos WHERE orcamento='N27-009'")


def test_viagens_lancam_valor_na_acao_do_projeto_sem_detalhes(client):
    """A ação "Viagens nacionais" nasce vazia no projeto; o valor entra pela página Viagens e a ação sobrevive se as viagens saírem."""
    entrar(client)
    r0 = client.get("/api/receitas").json()
    orc = client.post("/api/projetos", json={"descricao": "Projeto com viagens", "origem": r0["origens"][0], "gerente": r0["gerentes"][0]}).json()["orcamento"]
    vazia = {"edt": "Meta 1", "tarefa": "Viagens nacionais", "conta_codigo": "51030504", "meses": [0] * 12}
    assert client.post(f"/api/projetos/{orc}/linhas", json=vazia).status_code == 201
    t = next(x for x in client.get("/api/viagens").json()["opcoes"]["tarifas"] if x["tipo"] == "nac")
    corpo = {"tipo": "nac", "mes": 3, "origem": t["origem"], "destino": t["destino"], "n_viagens": 2, "dias": 3, "pernoites": None,
             "objetivo": "teste", "area": "", "orcamento": orc, "edt": "Meta 1", "tarefa": "Viagens nacionais"}
    vid = client.post("/api/viagens", json=corpo)
    assert vid.status_code == 201, vid.text
    linhas = client.get(f"/api/projetos/{orc}").json()["linhas"]
    assert sum(l["total"] for l in linhas) > 0 and all(l["fonte"] == "viagens" for l in linhas if l["total"] > 0)
    assert client.put(f"/api/viagens/{vid.json()['id']}", json={**corpo, "n_viagens": 4}).status_code == 200
    dobro = sum(l["total"] for l in client.get(f"/api/projetos/{orc}").json()["linhas"])
    assert dobro > sum(l["total"] for l in linhas)
    assert client.delete(f"/api/viagens/{vid.json()['id']}").status_code == 200
    depois = client.get(f"/api/projetos/{orc}").json()["linhas"]
    assert depois and sum(l["total"] for l in depois) == 0          # a ação continua no projeto, zerada
    assert all(l["tarefa"] == "Viagens nacionais" for l in depois)


def test_gestor_de_2027_editavel_e_2026_preservado(client):
    entrar(client)
    r0 = client.get("/api/receitas").json()
    p = next(x for x in client.get("/api/projetos").json() if not x["novo"])
    antigo = p["gerente"]
    outro = next(g for g in r0["gerentes"] if g != antigo)
    assert client.patch(f"/api/projetos/{p['orcamento']}", json={"gerente": outro}).status_code == 200
    d = client.get(f"/api/projetos/{p['orcamento']}").json()["projeto"]
    assert d["gerente"] == outro and d["gerente_2026"] == antigo and d["descricao"] == p["descricao"] and d["n_projeto"] == p["n_projeto"]
    assert client.patch(f"/api/projetos/{p['orcamento']}", json={"gerente": "Fulano Inexistente"}).status_code == 422
    assert client.patch(f"/api/projetos/{p['orcamento']}", json={"gerente": antigo}).status_code == 200
    assert client.get(f"/api/projetos/{p['orcamento']}").json()["projeto"]["gerente_2026"] == antigo


def test_evento_sem_tarefa_vai_para_acao_propria_e_guarda_site(client):
    entrar(client)
    r0 = client.get("/api/receitas").json()
    orc = client.post("/api/projetos", json={"descricao": "Projeto com eventos", "origem": r0["origens"][0], "gerente": r0["gerentes"][0]}).json()["orcamento"]
    t = next(x for x in client.get("/api/viagens").json()["opcoes"]["tarifas"] if x["tipo"] == "nac")
    corpo = {"orcamento": orc, "nome": "Congresso X", "local": "Recife, Brasil", "tipo": "nac", "mes": 5, "n_pessoas": 1, "dias": 2, "inscricao": 1000,
             "origem": t["origem"], "destino": t["destino"], "pessoas": ["Ana"], "justificativa": "teste", "site": "www.congressox.com.br"}
    r = client.post("/api/eventos", json=corpo)
    assert r.status_code == 201, r.text
    assert r.json()["site"] == "https://www.congressox.com.br" and "tarefa do orçamento que recebe o valor" not in r.json()["faltando"]
    linhas = client.get(f"/api/projetos/{orc}").json()["linhas"]
    assert linhas and all(l["fonte"] in ("eventos", "viagens") and l["edt"] == "Eventos" for l in linhas) and sum(l["total"] for l in linhas) >= 1000
    assert client.post("/api/eventos", json={**corpo, "site": "texto sem endereco"}).status_code == 422


def test_coordenador_sem_valores_e_projetos_concluidos_em_verde(client):
    entrar(client)
    ger = client.get("/api/usuarios").json()["gerentes"][0]
    base = {"perfil": "gestor", "gerencia": "Gerência T2", "gerentes": [ger]}
    assert client.post("/api/usuarios", json={**base, "login": "ger.t2", "nome": "Gerente T2", "cargo": "gerente"}).status_code == 201
    assert client.post("/api/usuarios", json={**base, "login": "coord.t2", "nome": "Coord T2", "cargo": "coordenador"}).status_code == 201
    g = next(x for x in client.get("/api/planejamento").json()["gerencias"] if x["gerencia"] == "Gerência T2")
    pes = {p["login"]: p for p in g["pessoas"]}
    assert pes["coord.t2"]["projetos"] is None and pes["coord.t2"]["plano"] is None      # coordenador sem projetos: valores vazios
    assert pes["ger.t2"]["projetos"] >= 1 and g["concluido"] is False
    assert not any(p["planejamento_concluido"] for p in client.get("/api/projetos").json())
    with db.tx() as c:
        c.execute("INSERT INTO conclusoes (login, obs) VALUES ('ger.t2', '')")
    ps = client.get("/api/projetos").json()
    assert all(p["planejamento_concluido"] for p in ps if p["gerente"] == ger)
    assert not any(p["planejamento_concluido"] for p in ps if p["gerente"] != ger)
    g = next(x for x in client.get("/api/planejamento").json()["gerencias"] if x["gerencia"] == "Gerência T2")
    assert g["concluido"] is True      # a conclusão da gerência depende do gerente, não do coordenador


def test_apagar_usuario_so_considera_o_papel_de_gestor(client):
    entrar(client)
    d = client.get("/api/usuarios").json()
    ger = next(p["gerente"] for p in d["projetos"])
    outro = next(g for g in d["gerentes"] if g != ger)
    n = sum(1 for p in d["projetos"] if p["gerente"] == ger)
    # quem só enxerga projetos de um gerente (visibilidade) apaga direto, sem afetar projeto algum
    r = client.post("/api/usuarios", json={"login": "so.ve", "nome": "Fulano Visitante", "perfil": "gestor", "gerencia": "Gerência T3", "cargo": "coordenador", "gerentes": [ger]})
    r = client.delete(f"/api/usuarios/{r.json()['id']}")
    assert r.status_code == 200 and r.json()["projetos_reatribuidos"] == 0
    assert sum(1 for p in client.get("/api/usuarios").json()["projetos"] if p["gerente"] == ger) == n
    # quem é o gerente cadastrado nos projetos precisa indicar o novo gestor
    r = client.post("/api/usuarios", json={"login": "apaga.me", "nome": ger, "perfil": "gestor", "gerencia": "Gerência T3", "cargo": "gerente", "gerentes": [ger]})
    uid = r.json()["id"]
    assert client.delete(f"/api/usuarios/{uid}").status_code == 409
    assert client.delete(f"/api/usuarios/{uid}?novo_gerente={ger}").status_code == 422
    r = client.delete(f"/api/usuarios/{uid}?novo_gerente={outro}")
    assert r.status_code == 200 and r.json()["projetos_reatribuidos"] == n
    assert not any(p["gerente"] == ger for p in client.get("/api/usuarios").json()["projetos"])
    assert client.delete(f"/api/usuarios/{_uid('leandro')}").status_code == 400


def test_pendencia_de_entregas_so_para_o_gestor_do_projeto(client):
    entrar(client)
    d = client.get("/api/usuarios").json()
    ger = next(p["gerente"] for p in d["projetos"])
    alheio = next(p["orcamento"] for p in d["projetos"] if p["gerente"] != ger)
    client.post("/api/usuarios", json={"login": "coord.t4", "nome": "Coord T4", "perfil": "gestor", "gerencia": "Gerência T4", "cargo": "coordenador", "projetos": [alheio]})
    with db.tx() as c:
        c.execute("DELETE FROM entregas WHERE orcamento=?", (alheio,))
        c.execute("UPDATE linhas SET m01=1000 WHERE id=(SELECT id FROM linhas WHERE ciclo=2027 AND orcamento=? LIMIT 1)", (alheio,))
    assert client.get(f"/api/planejamento/projeto/{alheio}").json()["entregas"]["pendentes"] == 1      # para o administrador segue pendente
    r = client.post(f"/api/usuarios/{_uid('coord.t4')}/reset-senha").json()["senha_temporaria"]
    client.post("/api/logout")
    entrar(client, "coord.t4", r)
    client.post("/api/me/senha", json={"atual": r, "nova": "NovaSenha2027x"})
    assert client.get("/api/planejamento").json()["pendencias"] == 0      # o projeto sem entregas é de outro gestor


def test_conclusao_dispensada_para_diretoria_pmo_e_coordenador_de_gerente_concluido(client):
    entrar(client)
    ger = client.get("/api/usuarios").json()["gerentes"][0]
    mk = lambda login, cargo: client.post("/api/usuarios", json={"login": login, "nome": login, "perfil": "gestor", "gerencia": "G T5", "cargo": cargo, "gerentes": [ger]})
    for login, cargo in (("pmo.t5", "pmo"), ("de.t5", "diretor_executivo"), ("ger.t5", "gerente"), ("co.t5", "coordenador")):
        assert mk(login, cargo).status_code == 201
    def vê(login):
        senha = client.post(f"/api/usuarios/{_uid(login)}/reset-senha").json()["senha_temporaria"]
        client.post("/api/logout"); entrar(client, login, senha)
        client.post("/api/me/senha", json={"atual": senha, "nova": "NovaSenha2027x"})
        d = client.get("/api/planejamento").json()["dispensado"]
        client.post("/api/logout"); entrar(client)
        return d
    assert vê("pmo.t5") and vê("de.t5")
    assert vê("ger.t5") is None and vê("co.t5") is None      # gerente ainda não concluiu
    with db.tx() as c:
        c.execute("INSERT INTO conclusoes (login, obs) VALUES ('ger.t5', '')")
    assert vê("co.t5") and "subordinado" in vê("co.t5")
    assert vê("ger.t5") is None      # o gerente, ao concluir, vê o estado de concluído (dispensado só vale sem conclusão própria)


def test_projeto_sem_valor_em_2027_fica_no_relatorio_e_fora_da_planilha(client):
    import io, zipfile
    entrar(client)
    L = client.get("/api/listas").json()
    o = client.post("/api/projetos", json={"descricao": "Projeto Sem Valor ZZ", "origem": L["origens"][0], "gerente": L["gerentes"][0]}).json()["orcamento"]
    xml = zipfile.ZipFile(io.BytesIO(client.get("/api/export/relatorio").content)).read("word/document.xml").decode("utf-8")
    assert o in xml and "sem nenhum valor em 2027" in xml
    pre = client.get("/api/export/preflight").json()
    meus = [a for a in pre["avisos"] if o == (a["orcamento"] or "")]
    assert meus and all(a["nivel"] == "aviso" for a in meus)      # só informa: não entra na planilha e não bloqueia a exportação


def test_finalidade_do_projeto_e_exposicao_cambial(client):
    entrar(client)
    L = client.get("/api/listas").json()
    o = client.post("/api/projetos", json={"descricao": "DSS-ESR-TESTE-PESSOAL ZZ", "origem": L["origens"][0], "gerente": L["gerentes"][0], "finalidade": "headcount"}).json()["orcamento"]
    ps = {p["orcamento"]: p for p in client.get("/api/projetos").json()}
    assert ps[o]["finalidade"] == "headcount" and all(p["finalidade"] in ("caixa", "headcount") for p in ps.values())
    assert client.patch(f"/api/projetos/{o}", json={"finalidade": "caixa"}).status_code == 200
    assert client.get(f"/api/projetos/{o}").json()["projeto"]["finalidade"] == "caixa"
    assert client.patch(f"/api/projetos/{o}", json={"finalidade": "xis"}).status_code == 422
    corpo = {"orcamento": o, "sc_andamento": "Não", "ponto_focal": "Celia Lopes", "tipo": "HW", "descricao": "Hardware diversos", "moeda": "USD",
             "valor": 3000, "pais_origem": "EUA", "trimestre": 2}
    r = client.post("/api/exposicao", json=corpo)
    assert r.status_code == 201 and r.json()["completo"] and r.json()["diretoria"] == "DSS" and r.json()["gerencia"] == "ESR"
    xid = r.json()["id"]
    assert client.post("/api/exposicao", json={**corpo, "moeda": "EUR", "valor": 100, "trimestre": 1}).status_code == 201
    assert client.post("/api/exposicao", json={**corpo, "moeda": "BRL"}).status_code == 422
    d = client.get("/api/exposicao").json()
    assert d["totais"]["usd"] == 3000 and d["totais"]["eur"] == 100 and d["totais"]["itens"] == 2
    assert client.put(f"/api/exposicao/{xid}", json={**corpo, "valor": 3500}).json()["valor"] == 3500
    assert client.post("/api/exposicao", json={**corpo, "moeda": "GBP", "valor": 50, "trimestre": 3}).status_code == 201
    g = client.get("/api/exposicao").json()
    assert g["totais"]["gbp"] == 50 and g["cambio"]["GBP"] > 0 and g["por_trimestre"][2]["gbp"] == 50
    gid = next(i["id"] for i in g["itens"] if i["moeda"] == "GBP")
    assert client.delete(f"/api/exposicao/{gid}").status_code == 200
    x = client.get("/api/exposicao/xlsx")
    assert x.status_code == 200 and x.content[:2] == b"PK"
    from openpyxl import load_workbook
    import io as _io
    ws = load_workbook(_io.BytesIO(x.content)).active
    assert ws["L1"].value == "Valor total USD" and ws["M2"].value == 100 and ws["P2"].value == "1º TRIMESTRE 2027"      # ordenado por trimestre
    assert ws["L3"].value == 3500 and ws["K3"].value == "USD" and ws["A3"].value == "NÃO" and ws["P3"].value == "2º TRIMESTRE 2027"
    assert client.delete(f"/api/exposicao/{xid}").status_code == 200
    assert client.get("/api/exposicao").json()["totais"]["itens"] == 1


def test_finalidades_do_projeto_e_resumo(client):
    entrar(client)
    L = client.get("/api/listas").json()
    o = client.post("/api/projetos", json={"descricao": "Projeto Finalidade ZZ", "origem": L["origens"][0], "gerente": L["gerentes"][0], "finalidade": "investimento"}).json()["orcamento"]
    assert next(p for p in client.get("/api/projetos").json() if p["orcamento"] == o)["finalidade"] == "investimento"
    for n in ("caixa", "headcount", "sustentacao", "crescimento", "capacitacao", "gestao", "investimento"):
        assert client.patch(f"/api/projetos/{o}", json={"finalidade": n}).status_code == 200
        assert client.get(f"/api/projetos/{o}").json()["projeto"]["finalidade"] == n
    assert client.patch(f"/api/projetos/{o}", json={"finalidade": "outra"}).status_code == 422
    for p in client.get("/api/projetos").json():                      # todos os projetos do seed passam a investimento
        assert client.patch(f"/api/projetos/{p['orcamento']}", json={"finalidade": "investimento"}).status_code == 200
    r = client.get("/api/resumo").json()
    assert "Investimento" in {x["nome"] for x in r["por_finalidade"]}
    assert abs(sum(x["plano"] for x in r["por_finalidade"]) - sum(x["plano"] for x in r["por_origem"])) < 0.05
    for o in r["por_origem"]:                                          # a quebra por finalidade fecha com o total da origem
        assert abs(sum(f["plano"] for f in o["finalidades"]) - o["plano"]) < 0.05 and abs(sum(f["base"] for f in o["finalidades"]) - o["base"]) < 0.05


def test_projeto_de_gestao_da_area_nao_exige_entregas(client):
    entrar(client)
    pend = [x for x in client.get("/api/planejamento").json()["projetos"] if x["entregas"]["pendentes"]]
    assert pend, "o seed deve ter projeto com orçamento 2027 e sem entregas"
    o = pend[0]["orcamento"]
    assert client.patch(f"/api/projetos/{o}", json={"finalidade": "gestao"}).status_code == 200
    depois = next(x for x in client.get("/api/planejamento").json()["projetos"] if x["orcamento"] == o)
    assert depois["entregas"]["pendentes"] == 0


def test_projeto_de_headcount_nao_exige_entregas(client):
    entrar(client)
    pend = [x for x in client.get("/api/planejamento").json()["projetos"] if x["entregas"]["pendentes"]]
    assert pend
    o = pend[0]["orcamento"]
    assert client.patch(f"/api/projetos/{o}", json={"finalidade": "headcount"}).status_code == 200
    depois = next(x for x in client.get("/api/planejamento").json()["projetos"] if x["orcamento"] == o)
    assert depois["entregas"]["pendentes"] == 0


def test_po_2027_completo_preserva_vinculos(client):
    from app import db, estrategia
    entrar(client)
    o = client.get("/api/projetos").json()[0]["orcamento"]
    with db.tx() as c:
        estrategia.semear_po(c)
        ro = c.execute("SELECT id FROM estrategia WHERE tipo='po' AND codigo='7.1.2'").fetchone()["id"]
        antes = c.execute("SELECT COUNT(*) FROM estrategia").fetchone()[0]
    assert client.put(f"/api/projetos/{o}/estrategia", json={"ids": [ro]}).status_code == 200
    with db.tx() as c:
        r = estrategia.carregar_po_completo(c)
        assert r["novos"] > 100 and estrategia.carregar_po_completo(c)["ja_carregado"]
        n = {t: c.execute("SELECT COUNT(*) FROM estrategia WHERE tipo=?", (t,)).fetchone()[0] for t in ("diretriz", "re", "po", "cg")}
        assert n["diretriz"] == 12 and n["re"] == 30 and n["po"] == 146
        assert c.execute("SELECT id FROM estrategia WHERE tipo='po' AND codigo='7.1.2'").fetchone()["id"] == ro      # mesma linha, mesmo id
        assert c.execute("SELECT 1 FROM projeto_estrategia WHERE orcamento=? AND estrategia_id=?", (o, ro)).fetchone()
        assert c.execute("SELECT indicador FROM estrategia WHERE id=?", (ro,)).fetchone()[0] == "9"      # indicador atualizado pela planilha
        assert estrategia.carregar_po_completo(c, forcar=True)["novos"] == 0      # idempotente
        assert c.execute("SELECT COUNT(*) FROM estrategia").fetchone()[0] > antes


def test_apresentacao_executiva(client):
    import io
    from pptx import Presentation
    entrar(client)
    r = client.get("/api/export/apresentacao")
    assert r.status_code == 200 and "presentationml" in r.headers["content-type"]
    prs = Presentation(io.BytesIO(r.content))
    assert len(prs.slides) == 17
    textos = " ".join(sh.text_frame.text for s in prs.slides for sh in s.shapes if sh.has_text_frame)
    assert "ORÇAMENTO ESR 2027" in textos and "RESUMO EXECUTIVO" in textos and "OBRIGADO" in textos
    assert sum(1 for s in prs.slides for sh in s.shapes if sh.has_chart) >= 4


def test_acao_extinta_sai_dos_totais_e_pode_ser_reativada(client):
    entrar(client)
    antes = client.get("/api/resumo").json()
    alvo = max((p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa"), key=lambda p: p["total_2027"])
    assert alvo["total_2027"] > 0
    assert client.patch(f"/api/projetos/{alvo['orcamento']}", json={"extinto": True}).status_code == 200
    depois = client.get("/api/resumo").json()
    assert abs((antes["total_plano"] - depois["total_plano"]) - alvo["total_2027"]) < 0.05
    assert depois["total_base"] == antes["total_base"]                         # o aprovado de 2026 continua nos totais
    assert depois["extintos"]["n"] == 1 and depois["extintos"]["aprovado_2026"] > 0 and depois["extintos"]["lista"][0]["orcamento"] == alvo["orcamento"]
    p = next(x for x in client.get("/api/projetos").json() if x["orcamento"] == alvo["orcamento"])
    assert p["extinto"] and p["total_2027"] == 0                                   # continua na lista (para reativar), sem valor em 2027
    assert client.get(f"/api/projetos/{alvo['orcamento']}").json()["projeto"]["extinto"] is True
    assert alvo["orcamento"] not in {x["orcamento"] for x in client.get("/api/planejamento").json()["projetos"]}
    assert client.patch(f"/api/projetos/{alvo['orcamento']}", json={"extinto": False}).status_code == 200
    assert abs(client.get("/api/resumo").json()["total_plano"] - antes["total_plano"]) < 0.05


def test_gerencia_conta_so_projetos_pelos_quais_e_responsavel(client):
    entrar(client)
    g = client.get("/api/usuarios").json()["gerentes"]
    ger, outro = g[0], g[1]
    base = {"perfil": "gestor", "gerencia": "Gerência Conta", "cargo": "gerente"}
    # acompanha projetos de dois gerentes, mas só um é o responsável direto
    r = client.post("/api/usuarios", json={**base, "login": "g.conta", "nome": "Gestor Conta", "gerentes": [ger]})
    assert r.status_code == 201, r.text
    linha = next(x for x in client.get("/api/planejamento").json()["gerencias"] if x["gerencia"] == "Gerência Conta")
    esperado = [p for p in client.get("/api/projetos").json() if p["gerente"] == ger and not p["extinto"]]
    assert linha["projetos"] == len(esperado)


def test_headcount_vinculado_a_gerencia(client):
    entrar(client)
    h = client.get("/api/headcount").json()
    assert "Diretoria Adjunta" in h["gerencias"]
    orc = h["projetos"][0]["orcamento"]
    base = {"orcamento": orc, "funcao": "Analista", "cargo": "Analista Pleno", "trajetoria": "GESTAO DO NEGOCIO", "nivel": "PLENO", "grupo": "GRUPO 01", "justificativa": "x"}
    r = client.post("/api/headcount", json={**base, "gerencia": "Gerência Inexistente"})
    assert r.status_code == 422
    r = client.post("/api/headcount", json={**base, "gerencia": "Diretoria Adjunta"})
    assert r.status_code == 201 and r.json()["gerencia"] == "Diretoria Adjunta" and "gerência" not in r.json()["faltando"]
    sem = client.post("/api/headcount", json=base).json()
    assert "gerência" in sem["faltando"]
    por = {x["gerencia"]: x for x in client.get("/api/headcount").json()["por_gerencia"]}
    assert por["Diretoria Adjunta"]["posicoes"] == 1 and "Sem gerência" in por


def test_fonte_de_financiamento_intercompany_e_tbd(client):
    entrar(client)
    ps = client.get("/api/projetos").json()
    fomento = next(p for p in ps if p["origem"] in ("Fomento", "FNDCT") and p["tipo"] == "despesa" and p["total_2027"] > 0)
    assert fomento["financiamento"] == "fomento" and "Fonte de financiamento" not in fomento["pendencias"]      # fomento já tem fonte
    outro = max((p for p in ps if p["tipo"] == "despesa" and p["origem"] not in ("Fomento", "FNDCT") and p["total_2027"] > 0), key=lambda p: p["total_2027"])
    assert outro["financiamento"] == "" and "Fonte de financiamento" in outro["pendencias"]
    q0 = client.get("/api/financiamento").json()
    assert q0["pendentes"] >= 1 and next(g for g in q0["grupos"] if g["fonte"] == "intercompany")["n"] == 0
    assert client.patch(f"/api/projetos/{outro['orcamento']}", json={"financiamento": "xpto"}).status_code == 422
    assert client.patch(f"/api/projetos/{outro['orcamento']}", json={"financiamento": "intercompany", "financiamento_obs": "Repasse das áreas"}).status_code == 200
    d = client.get(f"/api/projetos/{outro['orcamento']}").json()["projeto"]
    assert d["financiamento"] == "intercompany" and d["financiamento_obs"] == "Repasse das áreas"
    q = client.get("/api/financiamento").json()
    inter = next(g for g in q["grupos"] if g["fonte"] == "intercompany")
    assert inter["n"] == 1 and inter["valor"] == pytest.approx(outro["total_2027"], abs=0.01) and inter["projetos"][0]["orcamento"] == outro["orcamento"]
    assert q["pendentes"] == q0["pendentes"] - 1 and q["intercompany_custeado"] == inter["valor"]
    # a receita intercompany lançada aparece ao lado do que ela custeia
    r = client.get("/api/receitas").json()
    assert client.post("/api/receitas", json={"orcamento": r["projetos"][0]["orcamento"], "tipo": "intercompany", "cliente": "Projeto Alfa", "origem_cliente": r["origens"][0], "gestor_cliente": r["gerentes"][0], "valor": 900000}).status_code == 201
    q2 = client.get("/api/financiamento").json()
    assert q2["intercompany_receita"] == 900000 and q2["intercompany_saldo"] == pytest.approx(900000 - inter["valor"], abs=0.01)
    # TBD resolve a pendência sem indicar fonte
    assert client.patch(f"/api/projetos/{fomento['orcamento']}", json={"financiamento": "tbd"}).status_code == 200
    assert next(g for g in client.get("/api/financiamento").json()["grupos"] if g["fonte"] == "tbd")["n"] == 1


def test_memoria_de_calculo_receita_liquida_e_teto(client):
    from app import fontes
    assert fontes.liquida(1000.0, "Associação")["liquida"] == 840.0
    assert fontes.liquida(1000.0, "Fomento")["liquida"] == 1000.0
    entrar(client)
    assert "teto" in client.get("/api/resumo").json()
    ps = client.get("/api/projetos").json()
    p = next(x for x in ps if "Memória de cálculo" in x["pendencias"])
    client.patch(f"/api/projetos/{p['orcamento']}", json={"memoria": "qtd x preço"})
    q = next(x for x in client.get("/api/projetos").json() if x["orcamento"] == p["orcamento"])
    assert "Memória de cálculo" not in q["pendencias"] and q["memoria"] == "qtd x preço"


def test_tarifas_2027_e_origem_das_diretrizes(client):
    from app import fontes
    assert fontes.origem_diretriz("Associacao") == "AsRNP (020)"
    assert fontes.origem_diretriz("Associacao", True) == "AsRNP CONV (010)"
    assert fontes.origem_diretriz("RA").startswith("CG/Fomento Extraordin")
    assert fontes.origem_diretriz("FNDCT").endswith("(001)")
    entrar(client)
    ps = client.get("/api/projetos").json()
    assert all(p["origem_diretriz"] for p in ps)
    a = next((p for p in ps if p["origem"].lower().startswith("associa")), None)
    if a:
        assert client.patch(f"/api/projetos/{a['orcamento']}", json={"asrnp_conv": True}).status_code == 200
        b = next(p for p in client.get("/api/projetos").json() if p["orcamento"] == a["orcamento"])
        assert b["origem_diretriz"] == "AsRNP CONV (010)"
    from app import db
    with db.tx() as c:
        c.execute("DELETE FROM meta WHERE chave='tarifas_2027'")
    db.init_db()      # reaplica a migração das tarifas 2027
    t = {(x["tipo"], x["origem"], x["destino"]): x for x in client.get("/api/viagens/tarifas").json()}
    assert t[("nac", "Centro-Oeste", "Centro-Oeste")]["passagem"] == 2176
    assert t[("nac", "Norte", "Sul")]["aux_transporte"] == 0


def test_diretrizes_pessoal_recurso_e_premissas(client):
    from app import sync
    assert sync.CONTAS_PESSOAL["provisao_ferias"] == "51010104" and sync.CONTAS_PESSOAL["provisao_13"] == "51010110"
    assert "internet" not in sync.CONTAS_PESSOAL
    entrar(client)
    prem = client.get("/api/premissas").json()
    assert prem["dolar"]["valor"] == 5.45
    a = next((p for p in client.get("/api/projetos").json() if p["origem_diretriz"].startswith("AsRNP") and "Situação do recurso (Associação)" in p["pendencias"]), None)
    if a:
        assert client.patch(f"/api/projetos/{a['orcamento']}", json={"recurso_situacao": "assinado"}).status_code == 200
        b = client.get(f"/api/projetos/{a['orcamento']}").json()["projeto"]
        assert b["recurso_situacao"] == "assinado" and any("aditivado" in x for x in b["alertas"])


def test_fontes_de_financiamento_editaveis(client):
    entrar(client)
    base = client.get("/api/financiamento/fontes").json()
    assert [f["codigo"] for f in base][:4] == ["fomento", "intercompany", "receita", "tbd"]
    r = client.post("/api/financiamento/fontes", json={"nome": "Convênio FINEP"})
    assert r.status_code == 201
    cod = next(f["codigo"] for f in r.json() if f["nome"] == "Convênio FINEP")
    assert client.post("/api/financiamento/fontes", json={"nome": "convênio finep"}).status_code == 409
    alvo = next(p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and p["total_2027"] > 0 and not p["financiamento"])
    assert client.patch(f"/api/projetos/{alvo['orcamento']}", json={"financiamento": cod}).status_code == 200
    q = client.get("/api/financiamento").json()
    assert any(g["fonte"] == cod and g["n"] == 1 and g["nome"] == "Convênio FINEP" for g in q["grupos"])
    assert client.delete(f"/api/financiamento/fontes/{cod}").status_code == 409      # em uso
    assert client.delete("/api/financiamento/fontes/fomento").status_code == 409     # base
    assert client.patch(f"/api/projetos/{alvo['orcamento']}", json={"financiamento": "inexistente"}).status_code == 422
    assert client.put("/api/financiamento/fontes/tbd", json={"nome": "A definir"}).status_code == 200
    client.patch(f"/api/projetos/{alvo['orcamento']}", json={"financiamento": "tbd"})
    assert client.delete(f"/api/financiamento/fontes/{cod}").status_code == 200


def test_evento_rnp_marcado_e_devolvido(client):
    entrar(client)
    h = client.get("/api/eventos").json()
    orc = h["projetos"][0]["orcamento"]
    r = client.post("/api/eventos", json={"orcamento": orc, "nome": "Workshop RNP", "tipo": "nac", "rnp": True})
    assert r.status_code == 201 and r.json()["rnp"] is True
    eid = r.json()["id"]
    assert client.put(f"/api/eventos/{eid}", json={"orcamento": orc, "nome": "Workshop RNP", "tipo": "nac", "rnp": False}).json()["rnp"] is False


def test_execucao_detalhada_e_saldo_sem_empenhado(client):
    entrar(client)
    d = client.get("/api/execucao-detalhe").json()
    assert d["carregado"] and d["itens"]
    cf = d["conferencia"]
    assert abs(cf["realizado_execucao"] - cf["realizado_lancamentos"]) < 1 and abs(cf["empenhado_execucao"] - cf["empenhado_lancamentos"]) < 1
    assert {x["tipo"] for x in d["itens"]} <= {"Realizado", "Empenhado"} and all(x["gerencia"] for x in d["itens"])
    o = next(p for p in client.get("/api/projetos").json() if p["realizado_2026"] > 0 and p["empenhado_2026"] > 0)["orcamento"]
    for x in client.get(f"/api/projetos/{o}").json()["passado"]:
        if x["aprovado"] > 0:
            assert abs(x["saldo"] - (x["aprovado"] - x["realizado"])) < 0.02
            break


def test_projeto_da_diretoria_fica_em_outros_projetos(client):
    entrar(client)
    h = client.get("/api/headcount").json()
    da = next((p for p in h["projetos"] if p["gerencia"] == "Diretoria Adjunta"), None)
    if da is None:
        with db.tx() as c:
            o = c.execute("SELECT orcamento FROM projetos WHERE tipo='despesa' AND extinto=0 AND lower(gerente) NOT LIKE 'leandro%' LIMIT 1").fetchone()[0]
            c.execute("UPDATE projetos SET gerente='Leandro Guimarães' WHERE orcamento=?", (o,))
        da = {"orcamento": o}
    orc = da["orcamento"]
    gestor_liberado(client, "luciana")
    assert orc not in {p["orcamento"] for p in client.get("/api/projetos").json()}
    ev = client.get("/api/eventos").json()
    assert orc in {p["orcamento"] for p in ev["projetos"] if p["outro"]}          # pode lançar
    tf = ev["tarefas"][orc]["lista"][0]
    t = next(x for x in ev["tarifas"] if x["tipo"] == "nac")
    antes = ev["totais"]["total"]
    r = client.post("/api/eventos", json={"orcamento": orc, "nome": "Evento DA", "local": "SP", "tipo": "nac", "mes": 4, "n_pessoas": 1, "dias": 2,
                                          "inscricao": 500, "origem": t["origem"], "destino": t["destino"], "pessoas": ["Ana"],
                                          "justificativa": "x", "edt": tf["edt"], "tarefa": tf["tarefa"]})
    assert r.status_code == 201, r.text
    ev = client.get("/api/eventos").json()
    assert [i for i in ev["itens"] if i["id"] == r.json()["id"] and i["outro"]]
    assert ev["totais"]["total"] == antes and orc not in {p["orcamento"] for p in ev["por_projeto"]}      # fora dos totais próprios
    assert ev["outros"] and ev["outros"][0]["orcamento"] == orc
    o = client.get("/api/outros-projetos").json()
    x = next(p for p in o["projetos"] if p["orcamento"] == orc)
    assert x["eventos"] > 0 and o["total"] >= x["total"] > 0
    assert client.delete(f"/api/eventos/{r.json()['id']}").status_code == 200


def test_receitas_informam_tipo_e_centro_do_projeto(client):
    entrar(client)
    d = client.get("/api/receitas").json()
    assert d["projetos"] and all({"tipo", "centro_receita", "centro_nome", "centro_acessivel"} <= set(p) for p in d["projetos"])


def test_fluxo_de_recursos(client):
    entrar(client)
    d = client.get("/api/fluxo").json()
    assert d["total_custo"] > 0 and d["entra"] and d["sai"]
    assert round(sum(x["valor"] for x in d["sai"] if x["para"] != "Receita acima do custo"), 2) == d["total_custo"]
    # tudo que sai de uma origem é igual ao que entra nela
    for o in d["origens"]:
        e = sum(x["valor"] for x in d["entra"] if x["para"] == o["origem"]); s = sum(x["valor"] for x in d["sai"] if x["de"] == o["origem"])
        assert abs(e - s) < 0.05


def test_exporta_planilha_do_orcamento(client):
    import io
    from openpyxl import load_workbook
    entrar(client)
    r = client.get("/api/export/orcamento")
    assert r.status_code == 200 and "spreadsheetml" in r.headers["content-type"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames[:7] == ["Sumário", "Viagens", "Headcount", "Eventos", "Equipamentos TIC", "Receitas", "Exposição cambial"]
    assert all(len(w._images) == 1 for w in wb.worksheets)
    sumario = wb["Sumário"]
    cab = [c.value for c in sumario[6]]
    assert cab[:3] == ["Orçamento", "Nº do projeto", "Projeto"] and "Previsto 2027" in cab and "Executado 2026" in cab
    projetos = client.get("/api/projetos").json()
    vivos = [p for p in projetos if p["tipo"] != "receita" and not p["extinto"]]
    extintos = [p for p in projetos if p["extinto"]]
    for p in vivos[:5]:
        assert p["orcamento"] in wb.sheetnames
    for p in extintos:
        assert p["orcamento"] not in wb.sheetnames
    assert sumario.max_row >= len(projetos) + 6


def test_planilha_do_orcamento_traz_os_lancamentos(client):
    import io
    from openpyxl import load_workbook
    entrar(client)
    h = client.get("/api/headcount").json()
    orc = h["projetos"][0]["orcamento"]
    tf = h["tarefas"][orc]["lista"][0]
    assert client.post("/api/headcount", json={"orcamento": orc, "funcao": "Analista", "cargo": "Analista Pleno", "trajetoria": "GESTAO DO NEGOCIO", "nivel": "PLENO",
                                               "grupo": "GRUPO 01", "posicao": 0, "mes_inicio": 7, "quantidade": 2, "justificativa": "Demanda nova",
                                               "gerencia": "Diretoria Adjunta", "edt": tf["edt"], "tarefa": tf["tarefa"],
                                               "computador": "N2.B", "monitor": "M2", "periferico": "DS1"}).status_code == 201
    e = client.get("/api/eventos").json()
    t = next(x for x in e["tarifas"] if x["tipo"] == "nac")
    tfe = e["tarefas"][orc]["lista"][0]
    assert client.post("/api/eventos", json={"orcamento": orc, "nome": "Congresso X", "local": "Recife", "tipo": "nac", "mes": 5, "n_pessoas": 2, "dias": 3, "inscricao": 1000,
                                             "origem": t["origem"], "destino": t["destino"], "pessoas": ["Ana"], "justificativa": "", "edt": tfe["edt"],
                                             "tarefa": tfe["tarefa"]}).status_code == 201
    assert client.post("/api/exposicao", json={"orcamento": orc, "sc_andamento": "Não", "ponto_focal": "Ana", "tipo": "HW", "descricao": "Servidores", "moeda": "USD",
                                               "valor": 3000, "pais_origem": "EUA", "trimestre": 2}).status_code == 201
    wb = load_workbook(io.BytesIO(client.get("/api/export/orcamento").content))
    def dados(nome):
        return [row for row in wb[nome].iter_rows(min_row=7, values_only=True) if row[0] == orc]
    assert len(dados("Headcount")) == 1 and len(dados("Eventos")) == 1 and len(dados("Viagens")) == 1
    assert len(dados("Equipamentos TIC")) == 1
    x = dados("Exposição cambial")
    assert len(x) == 1 and x[0][16] == 3000 and str(x[0][19]).startswith("=Q")
    # aba do projeto sem a coluna "Origem da linha"
    cab = next(r for r in wb[orc].iter_rows(values_only=True) if r[0] == "EDT")
    assert cab[:5] == ("EDT", "Tarefa", "Conta", "Descrição da conta", "Jan") and "Origem da linha" not in cab


def test_transfere_linha_com_a_estrutura(client):
    entrar(client)
    ps = [p["orcamento"] for p in client.get("/api/projetos").json() if p["tipo"] == "despesa"]
    a, b = ps[0], ps[1]
    conta = client.get("/api/contas").json()[0]["codigo"] if client.get("/api/contas").status_code == 200 else None
    assert conta
    meses = [8167.0] * 12
    nova = client.post(f"/api/projetos/{a}/linhas", json={"edt": "99-ESTRUTURA TESTE", "tarefa": "99.01-ACAO TESTE", "conta_codigo": conta, "meses": meses}).json()
    antes_a = client.get(f"/api/projetos/{a}").json()["totais"]["plano"]
    antes_b = client.get(f"/api/projetos/{b}").json()["totais"]["plano"]
    sim = client.post("/api/linhas/transferir", json={"ids": [nova["id"]], "destino": b, "simular": True}).json()
    assert sim["valor"] == 98004.0 and sim["destino"]["depois"] == round(antes_b + 98004, 2)
    assert sim["criar_no_destino"]["metas"] == ["99-ESTRUTURA TESTE"] and sim["criar_no_destino"]["acoes"][0]["tarefa"] == "99.01-ACAO TESTE"
    assert sim["sai_da_origem"]["metas"] == ["99-ESTRUTURA TESTE"] and len(sim["sai_da_origem"]["acoes"]) == 1
    assert client.get(f"/api/projetos/{a}").json()["totais"]["plano"] == antes_a      # simular não grava
    ok = client.post("/api/linhas/transferir", json={"ids": [nova["id"]], "destino": b, "simular": False})
    assert ok.status_code == 200, ok.text
    da, db = client.get(f"/api/projetos/{a}").json(), client.get(f"/api/projetos/{b}").json()
    assert round(da["totais"]["plano"], 2) == round(antes_a - 98004, 2) and round(db["totais"]["plano"], 2) == round(antes_b + 98004, 2)
    assert not any(x["edt"] == "99-ESTRUTURA TESTE" for x in da["linhas"])            # a estrutura some da origem
    assert any(x["edt"] == "99-ESTRUTURA TESTE" and x["tarefa"] == "99.01-ACAO TESTE" for x in db["linhas"])
    # parcial, renomeando a ação, e soma em linha igual
    parc = client.post("/api/linhas/transferir", json={"ids": [x["id"] for x in db["linhas"] if x["edt"] == "99-ESTRUTURA TESTE"], "destino": a, "valor": 4000,
                                                       "tarefa": "99.02-OUTRA", "simular": False})
    assert parc.status_code == 200, parc.text
    da, db = client.get(f"/api/projetos/{a}").json(), client.get(f"/api/projetos/{b}").json()
    assert any(x["tarefa"] == "99.02-OUTRA" and round(x["total"], 2) == 4000 for x in da["linhas"])
    assert any(x["tarefa"] == "99.01-ACAO TESTE" and round(x["total"], 2) == 94004 for x in db["linhas"])
    # erros
    assert client.post("/api/linhas/transferir", json={"ids": [nova["id"]], "destino": "NAO-EXISTE", "simular": True}).status_code == 404
    assert client.post("/api/linhas/transferir", json={"ids": [x["id"] for x in db["linhas"] if x["tarefa"] == "99.01-ACAO TESTE"], "destino": b, "simular": True}).status_code == 422


def test_headcount_com_equipamentos_custeados_por_outro_projeto(client):
    entrar(client)
    h = client.get("/api/headcount").json()
    a, b = [p["orcamento"] for p in h["projetos"]][:2]
    ta, tb = h["tarefas"][a]["lista"][0], h["tarefas"][b]["lista"][0]
    base = {"orcamento": a, "funcao": "Analista", "cargo": "Analista Pleno", "trajetoria": "GESTAO DO NEGOCIO", "nivel": "PLENO", "grupo": "GRUPO 01", "posicao": 0,
            "mes_inicio": 3, "quantidade": 2, "justificativa": "x", "gerencia": "Diretoria Adjunta", "edt": ta["edt"], "tarefa": ta["tarefa"], "computador": "N2.B", "monitor": "M2"}
    r = client.post("/api/headcount", json={**base, "orcamento_equip": b, "edt_equip": tb["edt"], "tarefa_equip": tb["tarefa"]})
    assert r.status_code == 201, r.text
    hid = r.json()["id"]
    def linhas(o, conta):
        return [x for x in client.get(f"/api/projetos/{o}").json()["linhas"] if x["fonte"] == "headcount" and x["conta_codigo"] == conta]
    import app.equipamentos as eq
    hw = linhas(b, eq.CONTA_HARDWARE)
    assert len(hw) == 1 and hw[0]["edt"] == tb["edt"] and hw[0]["tarefa"] == tb["tarefa"] and hw[0]["total"] > 0     # equipamentos no projeto B
    assert linhas(a, eq.CONTA_HARDWARE) == []                                                                         # e não no A
    assert any(x["fonte"] == "headcount" and x["conta_codigo"] != eq.CONTA_HARDWARE for x in client.get(f"/api/projetos/{a}").json()["linhas"])   # salário no A
    pp = {x["orcamento"]: x for x in client.get("/api/headcount").json()["por_projeto"]}
    assert pp[b]["equipamentos"] == hw[0]["total"] and pp[b]["posicoes"] == 0 and pp[a]["equipamentos"] == 0
    # volta para o mesmo projeto: o equipamento retorna ao A
    assert client.put(f"/api/headcount/{hid}", json={**base, "orcamento_equip": a}).status_code == 200
    assert linhas(b, eq.CONTA_HARDWARE) == [] and len(linhas(a, eq.CONTA_HARDWARE)) == 1
    # sem tarefa escolhida: cai na tarefa padrão, criada no projeto
    assert client.put(f"/api/headcount/{hid}", json={**base, "orcamento_equip": b}).status_code == 200
    assert linhas(b, eq.CONTA_HARDWARE)[0]["tarefa"] == "Computação pessoal"
    assert client.delete(f"/api/headcount/{hid}").status_code == 200 and linhas(b, eq.CONTA_HARDWARE) == []


def test_gerencias_em_eventos_viagens_e_resumo(client):
    entrar(client)
    e = client.get("/api/eventos").json()
    assert "Diretoria Adjunta" in e["gerencias"]
    orc = e["projetos"][0]["orcamento"]; t = next(x for x in e["tarifas"] if x["tipo"] == "nac"); tf = e["tarefas"][orc]["lista"][0]
    base = {"orcamento": orc, "nome": "Evento G", "local": "Recife", "tipo": "nac", "mes": 5, "n_pessoas": 2, "dias": 2, "inscricao": 100, "origem": t["origem"],
            "destino": t["destino"], "pessoas": ["A", "B"], "justificativa": "x", "edt": tf["edt"], "tarefa": tf["tarefa"]}
    assert client.post("/api/eventos", json={**base, "gerencias": ["Gerência Inexistente"]}).status_code == 422
    r = client.post("/api/eventos", json={**base, "gerencias": ["Diretoria Adjunta"]})
    assert r.status_code == 201 and r.json()["gerencias"] == ["Diretoria Adjunta"]
    ev = next(x for x in client.get("/api/eventos").json()["itens"] if x["nome"] == "Evento G")
    assert ev["ger_filtro"] == ["Diretoria Adjunta"]
    vs = client.get("/api/viagens").json()
    assert "Diretoria Adjunta" in vs["gerencias"]
    assert any(v["evento_id"] == ev["id"] and v["ger_filtro"] == ["Diretoria Adjunta"] for v in vs["viagens"])      # a viagem do evento herda a gerência
    vm = client.post("/api/viagens", json={"tipo": "nac", "mes": 3, "origem": t["origem"], "destino": t["destino"], "n_viagens": 1, "dias": 2, "gerencia": "Diretoria Adjunta", "orcamento": orc, "edt": tf["edt"], "tarefa": tf["tarefa"]})
    assert vm.status_code == 201
    # sem gerência informada, vale a do projeto
    sem = client.post("/api/eventos", json={**base, "nome": "Evento sem gerência"}).json()
    assert next(x for x in client.get("/api/eventos").json()["itens"] if x["id"] == sem["id"])["ger_filtro"]
    # resumo e fluxo filtrados por gerência
    total = client.get("/api/resumo").json()
    ger = total["gerencias"][0]
    filtrado = client.get("/api/resumo", params={"gerencia": ger}).json()
    assert filtrado["total_plano"] <= total["total_plano"] and filtrado["gerencia"] == ger
    assert client.get("/api/fluxo", params={"gerencia": ger}).status_code == 200
    # as listas de receitas e exposição trazem a gerência
    assert all("gerencia" in l for l in client.get("/api/receitas").json()["linhas"])


def test_desassociar_projeto_de_item_da_estrategia(client):
    entrar(client)
    arq = _xlsx([["Tipo", "Código", "Descrição", "Meta ou critério"], ["PO", "RC 6.1.2", "900 alunos capacitados via parcerias", "Q3"]])
    assert _envia(client, "estrategia", arq, False).status_code == 200
    orc = next(p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and p["total_2027"] > 0)["orcamento"]
    po = next(e for e in client.get(f"/api/projetos/{orc}/entregas").json()["catalogo"] if e["tipo"] == "po")
    assert client.put(f"/api/projetos/{orc}/estrategia", json={"ids": [po["id"]]}).status_code == 200
    cob = {i["id"]: i for i in client.get("/api/estrategia/cobertura").json()["itens"]}
    assert cob[po["id"]]["projetos"] == 1
    r = client.delete(f"/api/estrategia/cobertura/{orc}/{po['id']}")
    assert r.status_code == 200 and r.json()["removidos"] == 1
    cob = {i["id"]: i for i in client.get("/api/estrategia/cobertura").json()["itens"]}
    assert cob[po["id"]]["projetos"] == 0
    assert client.delete(f"/api/estrategia/cobertura/{orc}/999999").status_code == 404
    assert client.delete(f"/api/estrategia/cobertura/NAO-EXISTE/{po['id']}").status_code == 404


def test_planejamento_com_gerencia_sem_projetos_e_headcount_existente(client):
    entrar(client)
    from app.api_planejamento import resumir
    from app.db import tx
    with tx() as c:
        assert resumir(c, []) == {}


def test_resumo_e_fluxo_sem_contingenciados(client):
    entrar(client)
    orc = next(p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and p["total_2027"] > 0)
    com = client.get("/api/resumo").json()["total_plano"]
    assert client.patch(f"/api/projetos/{orc['orcamento']}", json={"contingenciado": True}).status_code == 200
    assert client.get("/api/resumo?contingenciados=true").json()["total_plano"] == com
    sem = client.get("/api/resumo?contingenciados=false").json()["total_plano"]
    assert round(com - sem, 2) == round(orc["total_2027"], 2)
    assert client.get("/api/fluxo?contingenciados=false").status_code == 200


def test_projeto_fora_da_contabilidade(client):
    entrar(client)
    ps = [p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and p["total_2027"] > 0]
    alvo = ps[0]
    antes = client.get("/api/resumo").json()["total_plano"]
    assert client.patch(f"/api/projetos/{alvo['orcamento']}", json={"fora_contabilidade": True}).status_code == 200
    assert alvo["orcamento"] not in [p["orcamento"] for p in client.get("/api/projetos").json()]
    assert round(antes - client.get("/api/resumo").json()["total_plano"], 2) == round(alvo["total_2027"], 2)
    assert client.get(f"/api/projetos/{alvo['orcamento']}").status_code == 200      # a página do projeto continua abrindo (vem dos eventos e viagens)
    assert client.get("/api/export/relatorio").status_code == 200
    assert client.patch(f"/api/projetos/{alvo['orcamento']}", json={"fora_contabilidade": False}).status_code == 200
    assert round(client.get("/api/resumo").json()["total_plano"], 2) == round(antes, 2)


def test_conexao_estrategica_ignora_contingenciados(client):
    entrar(client)
    arq = _xlsx([["Tipo", "Código", "Descrição", "Meta ou critério"], ["PO", "RC 6.1.2", "900 alunos capacitados via parcerias", "Q3"]])
    assert _envia(client, "estrategia", arq, False).status_code == 200
    orc = next(p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and p["total_2027"] > 0)["orcamento"]
    po = next(e for e in client.get(f"/api/projetos/{orc}/entregas").json()["catalogo"] if e["tipo"] == "po")
    client.put(f"/api/projetos/{orc}/estrategia", json={"ids": [po["id"]]})
    cob = client.get("/api/estrategia/cobertura").json()
    assert orc in [x["orcamento"] for i in cob["itens"] for x in i["lista_projetos"]]
    client.patch(f"/api/projetos/{orc}", json={"contingenciado": True})
    cob = client.get("/api/estrategia/cobertura").json()
    assert orc not in [x["orcamento"] for i in cob["itens"] for x in i["lista_projetos"]]
    assert orc not in [x["orcamento"] for x in cob["sem_vinculo"]]


def test_template_do_pco_liberado_para_o_pmo(client):
    entrar(client)
    ger = client.get("/api/usuarios").json()["gerentes"][0]
    r = client.post("/api/usuarios", json={"login": "pmo.t", "nome": "Pessoa PMO", "perfil": "gestor", "cargo": "pmo", "gerencia": "PMO", "gerentes": [ger]})
    assert r.status_code == 201, r.text
    gestor_liberado(client, "pmo.t")
    assert client.get("/api/me").json()["cargo"] == "pmo"
    assert client.get("/api/export/preflight").status_code == 200
    r = client.get("/api/export/xlsx")
    assert r.status_code in (200, 409)
    client.post("/api/logout")
    entrar(client)
    gestor_liberado(client)       # luciana não é do PMO
    assert client.get("/api/export/preflight").status_code == 403
    assert client.get("/api/export/xlsx").status_code == 403


def test_template_do_pco_sem_contingenciados_nem_projeto_da_dss_e_planilha_completa_com_marcas(client):
    import io
    from openpyxl import load_workbook
    entrar(client)
    ps = [p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and p["total_2027"] > 0]
    cont, dss = ps[0], ps[1]
    base = client.get("/api/export/preflight").json()["total"]
    client.patch(f"/api/projetos/{cont['orcamento']}", json={"contingenciado": True})
    client.patch(f"/api/projetos/{dss['orcamento']}", json={"fora_contabilidade": True})
    pre = client.get("/api/export/preflight").json()
    assert round(base - pre["total"], 2) == round(cont["total_2027"] + dss["total_2027"], 2)
    assert any("não vai na exportação" in a["mensagem"] for a in pre["avisos"])
    wb = load_workbook(io.BytesIO(client.get("/api/export/orcamento").content))
    textos = [str(c.value) for row in wb["Sumário"].iter_rows() for c in row if c.value is not None]
    assert cont["orcamento"] in textos and "Contingenciado" in textos
    assert dss["orcamento"] in textos and "Informativo (DSS)" in textos


def test_projetos_trazem_o_valor_de_pessoal_separado(client):
    entrar(client)
    ps = client.get("/api/projetos").json()
    assert all(k in ps[0] for k in ("pessoal_2026", "pessoal_2027", "pessoal_realizado_2026"))
    assert all(p["pessoal_2027"] <= p["total_2027"] + 0.01 for p in ps)
    assert all(p["pessoal_2026"] <= p["total_2026"] + 0.01 for p in ps)


def test_viajante_externo_usa_o_auxilio_transporte_proprio(client):
    entrar(client)
    t = next(x for x in client.get("/api/viagens/tarifas").json() if x["tipo"] == "nac")
    corpo_t = {k: t[k] for k in ("passagem", "hospedagem", "bagagem", "ajuda_custo", "seguro")} | {"aux_transporte": 30}
    assert client.put(f"/api/viagens/tarifas/{t['id']}", json={**corpo_t, "aux_transporte_ext": 90}).status_code == 200
    t = next(x for x in client.get("/api/viagens/tarifas").json() if x["id"] == t["id"])
    assert next(x for x in client.get("/api/viagens/tarifas").json() if x["id"] == t["id"])["aux_transporte_ext"] == 90
    dados = client.get("/api/viagens").json()
    pr = next(p for p in dados["opcoes"]["projetos"] if p["tarefas"])
    tf = pr["tarefas"][0]
    base = {"tipo": "nac", "mes": 3, "origem": t["origem"], "destino": t["destino"], "n_viagens": 2, "dias": 2, "orcamento": pr["orcamento"], "edt": tf["edt"], "tarefa": tf["tarefa"]}
    i = client.post("/api/viagens", json=base).json()["id"]
    e = client.post("/api/viagens", json={**base, "viajante": "externo"}).json()["id"]
    v = {x["id"]: x for x in client.get("/api/viagens").json()["viagens"]}
    assert v[i]["viajante"] == "interno" and v[e]["viajante"] == "externo"
    assert v[i]["custo"]["aux_transporte"] == round(t["aux_transporte"] * 2, 2)
    assert v[e]["custo"]["aux_transporte"] == 180.0
    assert round(v[e]["custo"]["total"] - v[i]["custo"]["total"], 2) == round(180 - t["aux_transporte"] * 2, 2)
    assert client.put(f"/api/viagens/{i}", json={**base, "viajante": "externo"}).status_code == 200      # o usuário pode editar e marcar o tipo
    assert next(x for x in client.get("/api/viagens").json()["viagens"] if x["id"] == i)["custo"]["aux_transporte"] == 180.0
    assert client.post("/api/viagens", json={**base, "viajante": "visitante"}).status_code == 422


def test_previsao_de_execucao_ate_o_fim_do_ano(client):
    import io
    from openpyxl import load_workbook
    entrar(client)
    ps = client.get("/api/projetos").json()
    p = next(x for x in ps if x["tipo"] == "despesa" and not x["extinto"] and x["total_2026"] > 0 and not x["fora_contabilidade"])
    o = p["orcamento"]
    assert p["previsao_2026"] is None
    # nao pode ser menor que o realizado
    if p["realizado_2026"] > 1:
        assert client.put(f"/api/projetos/{o}/previsao-2026", json={"valor": p["realizado_2026"] / 2}).status_code == 422
    alvo = round(p["total_2026"] * 0.9 + p["realizado_2026"] * 0.1, 2)
    assert client.put(f"/api/projetos/{o}/previsao-2026", json={"valor": alvo}).status_code == 200
    p2 = next(x for x in client.get("/api/projetos").json() if x["orcamento"] == o)
    assert p2["previsao_2026"] == alvo and p2["previsao_por"] == "leandro"
    assert client.get(f"/api/projetos/{o}").json()["projeto"]["previsao_2026"] == alvo
    # a planilha do diretor traz a previsao e o % previsto
    wb = load_workbook(io.BytesIO(client.get("/api/export/orcamento").content))
    cab = [c.value for c in wb["Sumário"][6]]
    assert "Previsão de execução 31/12/2026" in cab and "% previsto de execução" in cab
    col = cab.index("Previsão de execução 31/12/2026")
    achou = [row[col].value for row in wb["Sumário"].iter_rows(min_row=7) if row[0].value == o]
    assert achou and abs(achou[0] - alvo) < 0.01
    # limpar
    assert client.put(f"/api/projetos/{o}/previsao-2026", json={"valor": None}).status_code == 200
    assert next(x for x in client.get("/api/projetos").json() if x["orcamento"] == o)["previsao_2026"] is None


def test_previsao_exige_acesso_ao_projeto(client):
    entrar(client)
    todos = client.get("/api/projetos").json()
    gestor_liberado(client)
    meus = client.get("/api/projetos").json()
    alheio = next(p for p in todos if p["orcamento"] not in {m["orcamento"] for m in meus})
    assert client.put(f"/api/projetos/{alheio['orcamento']}/previsao-2026", json={"valor": 1}).status_code == 404
    proprio = next(m for m in meus if m["total_2026"] > 0)
    assert client.put(f"/api/projetos/{proprio['orcamento']}/previsao-2026", json={"valor": proprio["total_2026"]}).status_code == 200


def test_carga_de_pessoal_2027(client):
    from app import config, lancar_pessoal
    from app.db import tx
    entrar(client)
    with tx() as c:
        msgs = []
        # sem o projeto DSS-ESR-RA-PESSOAL a carga nao grava nada
        assert lancar_pessoal.executar(c, gravar=True, saida=msgs.append) == 1
        assert c.execute("SELECT COUNT(*) FROM linhas WHERE atualizado_por=?", (lancar_pessoal.AUTOR,)).fetchone()[0] == 0
        c.execute("UPDATE projetos SET descricao='DSS-ESR-RA-PESSOAL', origem='RA' WHERE descricao='DSS-ESR-ASSOCIACAO-PESSOAL'")
        for o in [r[0] for r in c.execute("SELECT orcamento FROM projetos WHERE UPPER(descricao) IN ('DSS-ESR-FOMENTO-PESSOAL','DSS-ESR-RA-PESSOAL','DSS-ESR-ASSOCIACAO-HACKER DO BEM-PESSOAL')")]:
            c.execute("DELETE FROM linhas WHERE ciclo=? AND orcamento=?", (config.CICLO_PLANO, o))
        assert lancar_pessoal.executar(c, gravar=False, saida=msgs.append) == 0       # conferencia nao grava
        assert c.execute("SELECT COUNT(*) FROM linhas WHERE atualizado_por=?", (lancar_pessoal.AUTOR,)).fetchone()[0] == 0
        assert lancar_pessoal.executar(c, gravar=True, saida=msgs.append) == 0
        n, tot = c.execute("SELECT COUNT(*), SUM(m01+m02+m03+m04+m05+m06+m07+m08+m09+m10+m11+m12) FROM linhas WHERE atualizado_por=?", (lancar_pessoal.AUTOR,)).fetchone()
        assert n == 36 and abs(tot - 9329359.84) < 0.01
        ra = c.execute("SELECT l.tarefa, l.conta_codigo, l.m01, l.edt FROM linhas l JOIN projetos p ON p.orcamento=l.orcamento WHERE p.descricao='DSS-ESR-RA-PESSOAL' AND l.atualizado_por='carga pessoal 2027' ORDER BY l.id").fetchall()
        assert len(ra) == 11 and ra[0][0] == "SALÁRIOS" and ra[0][1] == "51010101" and ra[0][2] == 124426.77 and ra[0][3] == "CLT"
        # rodar de novo exige --refazer
        assert lancar_pessoal.executar(c, gravar=True, saida=msgs.append) == 1
        assert lancar_pessoal.executar(c, gravar=True, refazer=True, saida=msgs.append) == 0
        assert c.execute("SELECT COUNT(*) FROM linhas WHERE atualizado_por=?", (lancar_pessoal.AUTOR,)).fetchone()[0] == 36


def test_centro_de_custo_do_pco(client):
    import io
    from openpyxl import load_workbook
    entrar(client)
    p = next(x for x in client.get("/api/projetos").json() if x["tipo"] == "despesa" and not x["extinto"] and not x["fora_contabilidade"])
    outro = next(x for x in client.get("/api/projetos").json() if x["tipo"] == "despesa" and x["orcamento"] != p["orcamento"] and not x["fora_contabilidade"])
    assert p["centro_custo"] == ""
    assert client.patch(f"/api/projetos/{p['orcamento']}", json={"centro_custo": "abc"}).status_code == 422
    assert client.patch(f"/api/projetos/{p['orcamento']}", json={"centro_custo": "0030000003007"}).status_code == 200
    assert client.get(f"/api/projetos/{p['orcamento']}").json()["projeto"]["centro_custo"] == "0030000003007"
    assert next(x for x in client.get("/api/projetos").json() if x["orcamento"] == p["orcamento"])["centro_custo"] == "0030000003007"
    # o mesmo centro de custo nao vai para dois orcamentos
    assert client.patch(f"/api/projetos/{outro['orcamento']}", json={"centro_custo": "0030000003007"}).status_code == 409
    # aparece na planilha do diretor
    wb = load_workbook(io.BytesIO(client.get("/api/export/orcamento").content))
    cab = [c.value for c in wb["Sumário"][6]]
    col = cab.index("Centro de custo (PCO)")
    assert any(row[col].value == "0030000003007" for row in wb["Sumário"].iter_rows(min_row=7))
    # apagar
    assert client.patch(f"/api/projetos/{p['orcamento']}", json={"centro_custo": ""}).status_code == 200
    assert client.get(f"/api/projetos/{p['orcamento']}").json()["projeto"]["centro_custo"] == ""
    # gestor comum nao altera
    gestor_liberado(client)
    meu = next(x for x in client.get("/api/projetos").json() if x["total_2026"] > 0)
    assert client.patch(f"/api/projetos/{meu['orcamento']}", json={"centro_custo": "0030000003008"}).status_code == 403


def test_excluir_viagens_da_acao_pela_pagina_do_projeto(client):
    entrar(client)
    t = next(x for x in client.get("/api/viagens/tarifas").json() if x["tipo"] == "nac")
    dados = client.get("/api/viagens").json()
    pr = next(p for p in dados["opcoes"]["projetos"] if p["tarefas"])
    tf = pr["tarefas"][0]
    base = {"tipo": "nac", "mes": 3, "origem": t["origem"], "destino": t["destino"], "n_viagens": 2, "dias": 2, "orcamento": pr["orcamento"], "edt": tf["edt"], "tarefa": tf["tarefa"]}
    assert client.post("/api/viagens", json=base).status_code == 201
    assert client.post("/api/viagens", json={**base, "mes": 5}).status_code == 201
    linhas = lambda: [l for l in client.get(f"/api/projetos/{pr['orcamento']}").json()["linhas"] if l["fonte"] == "viagens" and l["edt"] == tf["edt"] and l["tarefa"] == tf["tarefa"]]
    assert linhas()                       # a linha de viagens aparece bloqueada no projeto
    q = {"edt": tf["edt"], "tarefa": tf["tarefa"]}
    r = client.delete(f"/api/viagens/projeto/{pr['orcamento']}", params=q)
    assert r.status_code == 200 and r.json()["excluidas"] >= 2
    assert not linhas()                   # sem viagens, a linha some do projeto
    assert client.delete(f"/api/viagens/projeto/{pr['orcamento']}", params=q).status_code == 404


def test_linha_travada_sem_origem_vira_linha_normal(client):
    from app import db
    entrar(client)
    p = client.get("/api/projetos").json()[0]
    o = p["orcamento"]
    with db.tx() as c:
        conta = c.execute("SELECT codigo FROM contas LIMIT 1").fetchone()[0]
        c.execute("INSERT INTO linhas (ciclo, orcamento, edt, tarefa, conta_codigo, fonte) VALUES (?,?,?,?,?,?)",
                  (db.config.CICLO_PLANO, o, "ORF", "ORF.1", conta, "viagens"))
    ls = client.get(f"/api/projetos/{o}").json()["linhas"]       # abrir o projeto libera a linha
    orf = next(l for l in ls if l["edt"] == "ORF")
    assert orf["fonte"] == "manual"
    assert client.delete(f"/api/linhas/{orf['id']}").status_code == 200


def test_carga_de_centros_de_custo(client):
    from app import lancar_centros_custo as lcc
    from app.db import tx
    entrar(client)
    with tx() as c:
        msgs = []
        base = c.execute("SELECT * FROM projetos WHERE tipo='despesa' LIMIT 1").fetchone()
        cols = [k for k in base.keys()]
        for i, (cod, nome) in enumerate(lcc.LISTA):      # garante que todos os projetos da lista existam, com um troca de codigo
            if not [p for p in c.execute("SELECT descricao FROM projetos WHERE tipo='despesa'") if lcc.chave(p[0]) == lcc.chave(nome)]:
                novo = dict(base); novo["orcamento"] = f"T{i:03d}"; novo["descricao"] = nome; novo["centro_custo"] = ""; novo["n_projeto"] = ""
                c.execute(f"INSERT INTO projetos ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [novo[k] for k in cols])
        c.execute("UPDATE projetos SET centro_custo='' WHERE tipo='despesa'")
        c.execute("UPDATE projetos SET centro_custo='0030000003099' WHERE descricao='DSS-ESR-RA-GESTAO OPERACIONAL DA ESR'")
        assert lcc.executar(c, gravar=False, saida=msgs.append) == 0
        assert c.execute("SELECT COUNT(*) FROM projetos WHERE centro_custo='0030000003007'").fetchone()[0] == 0      # conferencia nao grava
        assert any("TROCA" in m for m in msgs)
        assert lcc.executar(c, gravar=True, saida=msgs.append) == 0
        got = {r[0]: r[1] for r in c.execute("SELECT descricao, centro_custo FROM projetos WHERE tipo='despesa' AND centro_custo<>''")}
        assert len(got) >= 18 and got["DSS-ESR-RA-GESTAO OPERACIONAL DA ESR"] == "0030000003007"
        # nome inexistente: nao grava nada
        c.execute("UPDATE projetos SET descricao='OUTRO NOME' WHERE descricao='DSS-ESR-RA-GROWTH'")
        c.execute("UPDATE projetos SET centro_custo='' WHERE tipo='despesa'")
        assert lcc.executar(c, gravar=True, saida=msgs.append) == 1
        assert c.execute("SELECT COUNT(*) FROM projetos WHERE centro_custo<>''").fetchone()[0] == 0


def test_resumos_do_sumario_cobrem_todos_os_projetos(client):
    import io, re
    from openpyxl import load_workbook
    entrar(client)
    wb = load_workbook(io.BytesIO(client.get("/api/export/orcamento").content))
    ws = wb["Sumário"]
    ini = 7
    fim = next(r for r in range(ini, ws.max_row + 1) if str(ws.cell(row=r, column=3).value or "").startswith("Total (conforme filtro)")) - 1
    assert fim >= ini and ws.cell(row=ini, column=1).value and ws.cell(row=fim, column=1).value      # primeira e ultima linha de projeto
    achou = 0
    for row in ws.iter_rows(min_row=fim + 2):
        for cel in row:
            if isinstance(cel.value, str) and cel.value.startswith(("=SUMIF(", "=SUMIFS(", "=IFERROR(N")):
                refs = re.findall(r"\$?[A-Z]+\$(\d+):\$?[A-Z]+\$(\d+)", cel.value)
                assert refs and all((int(a), int(b)) == (ini, fim) for a, b in refs), (cel.coordinate, cel.value)
                achou += 1
    assert achou >= 10


def test_contingenciados_ficam_em_secao_propria_na_planilha(client):
    import io
    from openpyxl import load_workbook
    entrar(client)
    alvo = max((p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and not p["extinto"]), key=lambda p: p["total_2027"])
    assert client.patch(f"/api/projetos/{alvo['orcamento']}", json={"contingenciado": True}).status_code == 200
    wb = load_workbook(io.BytesIO(client.get("/api/export/orcamento").content))
    ws = wb["Sumário"]
    fim = next(r for r in range(7, ws.max_row + 1) if str(ws.cell(row=r, column=3).value or "").startswith("Total (conforme filtro)")) - 1
    principal = [ws.cell(row=r, column=1).value for r in range(7, fim + 1)]
    assert alvo["orcamento"] not in principal
    titulo = next(r for r in range(fim, ws.max_row + 1) if str(ws.cell(row=r, column=3).value or "").startswith("Ações contingenciadas"))
    resumo = next(r for r in range(fim, ws.max_row + 1) if ws.cell(row=r, column=3).value == "Resumo por origem de recursos")
    assert titulo < resumo and alvo["orcamento"] in [ws.cell(row=r, column=1).value for r in range(titulo, resumo)]
    assert alvo["orcamento"] in wb.sheetnames      # a aba do projeto continua existindo


def test_contingenciados_ficam_fora_dos_totais_do_relatorio_e_da_apresentacao(client):
    import io
    import zipfile
    from pptx import Presentation
    from app import relatorio
    from app.db import connect
    entrar(client)
    alvo = max((p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa" and not p["extinto"]), key=lambda p: p["total_2027"])
    assert alvo["total_2027"] > 0
    u = {"id": 1, "login": "gestor", "perfil": "admin", "cargo": "", "nome": "Admin"}
    c = connect()
    antes = relatorio.coletar(c, u)
    assert not antes["contingenciados"]
    assert client.patch(f"/api/projetos/{alvo['orcamento']}", json={"contingenciado": True}).status_code == 200
    depois = relatorio.coletar(connect(), u)
    assert abs((antes["resumo"]["total_plano"] - depois["resumo"]["total_plano"]) - alvo["total_2027"]) < 0.05      # sai do total
    assert [p["orcamento"] for p in depois["contingenciados"]] == [alvo["orcamento"]]
    assert alvo["orcamento"] not in [p["orcamento"] for p in depois["projetos"]]
    xml = zipfile.ZipFile(io.BytesIO(client.get("/api/export/relatorio").content)).read("word/document.xml").decode("utf-8")
    assert "Ações contingenciadas" in xml and alvo["orcamento"] in xml
    prs = Presentation(io.BytesIO(client.get("/api/export/apresentacao").content))
    textos = " ".join(sh.text_frame.text for s in prs.slides for sh in s.shapes if sh.has_text_frame)
    assert "AÇÕES CONTINGENCIADAS (FORA DOS TOTAIS)" in textos.upper()


def _planilha_po(cc_a="0030000099001", cc_b="0000000000000"):
    """Detalhamento do PO mínimo: diretriz 7, RE 7.1, dois ROs (o 7.1.2 sem orçamento declarado)."""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "RE 7.1"
    ws.append(["RE 7.1 · Formação"])
    ws.append(["Líder: Fulana"])
    ws.append(["ID RO", "▸ Enunciado", "▸ Objetivo · para quê", "▸ Métrica", "▸ Indicador QIM", "▸ Conclusão", "▸ Responsável candidato · quem", "▸ Origem 1",
               "▸ Financiador / fonte da receita 1", "▸ Termo aditivo 1", "▸ Orçamento 1 · código PCO", "▸ Origem 2", "▸ Orçamento 2 · código PCO"])
    ws.append(["SGE · não editar"] + ["obrigatório"] * 12)
    ws.append(["7.1.1", "Formar pessoas", "Objetivo", "100 vagas", "", "Q4", "Resp", "CG/Fomento Ordinário", "não se aplica", "", cc_a, "AsRNP", cc_b])
    ws.append(["7.1.2", "Outro RO", "Objetivo", "1", "", "Q4", "Resp", "", "", "", "", "", ""])
    import io
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def test_validacao_do_po(client):
    entrar(client)
    assert client.get("/api/po/validacao").json()["carregado"] is False
    orc = next(p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa")["orcamento"]
    assert client.patch(f"/api/projetos/{orc}", json={"centro_custo": "0030000099001"}).status_code == 200
    dados = _planilha_po()
    sim = client.post("/api/po/importar?simular=true", files=[("arquivos", ("RNP-PO-2027-Detalhamento-Diretriz-07.xlsx", dados))]).json()
    assert sim["simulacao"] and sim["arquivos"][0]["blocos"] == 2 and sim["arquivos"][0]["com_cc"] == 2
    assert client.get("/api/po/validacao").json()["carregado"] is False      # simular não grava
    assert client.post("/api/po/importar?simular=false", files=[("arquivos", ("RNP-PO-2027-Detalhamento-Diretriz-07.xlsx", dados))]).status_code == 200
    v = client.get("/api/po/validacao").json()
    assert v["carregado"] and v["diretrizes"] == ["7"] and v["blocos"] == 2
    tipos = {(p["tipo"], p["ro"]) for p in v["problemas"]}
    assert ("cc_inexistente", "7.1.1") in tipos                       # o segundo bloco aponta para um centro de custo que nenhum projeto tem
    assert ("ro_sem_orcamento", "7.1.2") in tipos
    assert ("vinculo_a_criar", "7.1.1") in tipos
    assert any(l["orc_app"] == orc for l in v["linhas"])
    assert client.get("/api/po/arquivos").json()[0]["blocos"] == 2
    # aplicar cria o vínculo e a validação deixa de sugeri-lo; reenviar a diretriz substitui os blocos
    criados = client.post("/api/po/aplicar-vinculos").json()["criados"]
    assert {"orcamento": orc, "ro": "7.1.1"} in criados
    assert client.post("/api/po/aplicar-vinculos").json()["criados"] == []
    assert ("vinculo_a_criar", "7.1.1") not in {(p["tipo"], p["ro"]) for p in client.get("/api/po/validacao").json()["problemas"]}
    client.post("/api/po/importar?simular=false", files=[("arquivos", ("v2.xlsx", _planilha_po(cc_b="")))])
    assert client.get("/api/po/validacao").json()["blocos"] == 2
    # planilha fora do formato é recusada
    assert client.post("/api/po/importar?simular=true", files=[("arquivos", ("x.xlsx", _xlsx([["a", "b"], [1, 2]])))]).status_code == 422


def test_aba_alinhamento_estrategico(client):
    import io
    import openpyxl
    entrar(client)
    orc = next(p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa")["orcamento"]
    client.patch(f"/api/projetos/{orc}", json={"centro_custo": "0030000099001"})
    client.post("/api/po/importar?simular=false", files=[("arquivos", ("po.xlsx", _planilha_po()))])
    r = client.get("/api/export/orcamento")
    assert r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert "Alinhamento estratégico" in wb.sheetnames
    ws = wb["Alinhamento estratégico"]
    linhas = [[c.value for c in row] for row in ws.iter_rows(min_row=5)]
    ros = [l for l in linhas if l[2] == "7.1.1"]
    assert ros and ros[0][5] == orc and ros[0][12] == "PO"
    assert any(l[2] == "7.1.2" and l[12] == "Sem orçamento vinculado" for l in linhas if len(l) > 12) or any("Sem orçamento vinculado" in str(l) for l in linhas)
    assert len(wb["Alinhamento estratégico"]._images) == 1


def test_alinhamento_estrategico_e_planilha_de_vinculos(client):
    import io
    import openpyxl
    entrar(client)
    orc = next(p for p in client.get("/api/projetos").json() if p["tipo"] == "despesa")["orcamento"]
    client.patch(f"/api/projetos/{orc}", json={"centro_custo": "0030000099001"})
    client.post("/api/po/importar?simular=false", files=[("arquivos", ("po.xlsx", _planilha_po()))])
    a = client.get("/api/po/alinhamento").json()
    assert a["po_carregado"] and a["kpis"]["ros"] >= 2
    ro1 = next(r for d in a["diretrizes"] for e in d["res"] for r in e["ros"] if r["codigo"] == "7.1.1")
    assert ro1["status"] == "com_orcamento" and ro1["orcamentos"][0]["orcamento"] == orc and ro1["orcamentos"][0]["vinculo"] == "po"
    ro2 = next(r for d in a["diretrizes"] for e in d["res"] for r in e["ros"] if r["codigo"] == "7.1.2")
    assert ro2["status"] == "sem_orcamento"
    # planilha de vínculos: baixa, preenche o RO 7.1.2 no projeto e reenvia
    r = client.get("/api/po/vinculos/modelo")
    assert r.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert "ROs do PO" in wb.sheetnames
    ws = wb["Vínculos"]
    linha = next(i for i in range(5, ws.max_row + 1) if ws.cell(i, 1).value == orc and ws.cell(i, 3).value == "Projeto")
    ws.cell(linha, 7).value = "7.1.2"
    b = io.BytesIO()
    wb.save(b)
    sim = client.post("/api/po/vinculos/importar?simular=true", files={"arquivo": ("v.xlsx", b.getvalue())}).json()
    assert sim["projetos_alterados"] == 1 and sim["mudancas"][0]["entra"] == ["7.1.2"] and not sim["erros"]
    assert client.post("/api/po/vinculos/importar?simular=false", files={"arquivo": ("v.xlsx", b.getvalue())}).status_code == 200
    ro2 = next(r for d in client.get("/api/po/alinhamento").json()["diretrizes"] for e in d["res"] for r in e["ros"] if r["codigo"] == "7.1.2")
    assert ro2["status"] == "com_orcamento" and ro2["orcamentos"][0]["vinculo"] == "app"
    # RO inexistente é recusado
    ws.cell(linha, 7).value = "9.9.9"
    b = io.BytesIO()
    wb.save(b)
    assert client.post("/api/po/vinculos/importar?simular=true", files={"arquivo": ("v.xlsx", b.getvalue())}).json()["erros"]
    assert client.post("/api/po/vinculos/importar?simular=false", files={"arquivo": ("v.xlsx", b.getvalue())}).status_code == 422
