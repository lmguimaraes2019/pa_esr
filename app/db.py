"""Banco SQLite: esquema, conexão e transações."""
import sqlite3
from contextlib import contextmanager

from . import config

MESES = [f"m{i:02d}" for i in range(1, 13)]
NOMES_MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho",
               "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]

_COLS_MESES = ",\n    ".join(f"{m} REAL NOT NULL DEFAULT 0" for m in MESES)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nome TEXT NOT NULL,
    senha_hash TEXT NOT NULL,
    perfil TEXT NOT NULL CHECK (perfil IN ('admin','gestor')),
    gerente TEXT,
    ativo INTEGER NOT NULL DEFAULT 1,
    trocar_senha INTEGER NOT NULL DEFAULT 0,
    criado_em TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS projetos (
    orcamento TEXT PRIMARY KEY,
    n_projeto TEXT NOT NULL DEFAULT '',
    descricao TEXT NOT NULL,
    origem TEXT NOT NULL,
    gerente TEXT NOT NULL,
    diretoria TEXT NOT NULL DEFAULT 'ESR',
    original_2026 REAL NOT NULL DEFAULT 0,
    novo INTEGER NOT NULL DEFAULT 0,
    natureza TEXT NOT NULL DEFAULT '',             -- em desuso: virou valor da finalidade
    finalidade TEXT NOT NULL DEFAULT 'caixa',      -- caixa, headcount, sustentacao, investimento, crescimento, capacitacao ou gestao
    tipo TEXT NOT NULL DEFAULT 'despesa',
    origem_2027 TEXT NOT NULL DEFAULT '',
    gerente_2026 TEXT NOT NULL DEFAULT ''     -- gestor de 2026; a coluna "gerente" passa a ser o gestor vigente em 2027
);

CREATE TABLE IF NOT EXISTS user_gerentes (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    gerente TEXT NOT NULL,
    PRIMARY KEY (user_id, gerente)
);

CREATE TABLE IF NOT EXISTS user_projetos (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    orcamento TEXT NOT NULL REFERENCES projetos(orcamento) ON DELETE CASCADE,
    PRIMARY KEY (user_id, orcamento)
);

CREATE TABLE IF NOT EXISTS contas (
    codigo TEXT PRIMARY KEY,
    descricao TEXT NOT NULL,
    grupo TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS linhas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ciclo INTEGER NOT NULL,
    orcamento TEXT NOT NULL REFERENCES projetos(orcamento),
    edt TEXT NOT NULL,
    tarefa TEXT NOT NULL,
    conta_codigo TEXT NOT NULL REFERENCES contas(codigo),
    {_COLS_MESES},
    base_id INTEGER,
    editada INTEGER NOT NULL DEFAULT 0,
    obs TEXT NOT NULL DEFAULT '',
    atualizado_por TEXT NOT NULL DEFAULT '',
    atualizado_em TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_linhas_ciclo_orc ON linhas (ciclo, orcamento);

CREATE TABLE IF NOT EXISTS receitas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ciclo INTEGER NOT NULL,
    orcamento TEXT NOT NULL REFERENCES projetos(orcamento),
    fonte TEXT NOT NULL,
    descricao TEXT NOT NULL DEFAULT '',
    {_COLS_MESES},
    base_id INTEGER,
    obs TEXT NOT NULL DEFAULT '',
    tipo TEXT NOT NULL DEFAULT 'receita',
    ano INTEGER NOT NULL DEFAULT 2027,
    cliente TEXT NOT NULL DEFAULT '',
    origem_cliente TEXT NOT NULL DEFAULT '',
    gestor_cliente TEXT NOT NULL DEFAULT '',
    atualizado_por TEXT NOT NULL DEFAULT '',
    atualizado_em TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_receitas_ciclo_orc ON receitas (ciclo, orcamento);

CREATE TABLE IF NOT EXISTS exposicao_cambial (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    orcamento TEXT NOT NULL REFERENCES projetos(orcamento),
    sc_andamento TEXT NOT NULL DEFAULT '',
    diretoria TEXT NOT NULL DEFAULT 'DSS',
    gerencia TEXT NOT NULL DEFAULT 'ESR',
    ponto_focal TEXT NOT NULL DEFAULT '',
    tipo TEXT NOT NULL DEFAULT '',
    processo TEXT NOT NULL DEFAULT '',
    descricao TEXT NOT NULL DEFAULT '',
    fabricante TEXT NOT NULL DEFAULT '',
    canal TEXT NOT NULL DEFAULT '',
    moeda TEXT NOT NULL DEFAULT 'USD' CHECK (moeda IN ('USD','EUR','GBP')),
    valor REAL NOT NULL DEFAULT 0,
    pais_origem TEXT NOT NULL DEFAULT '',
    trimestre INTEGER NOT NULL DEFAULT 1 CHECK (trimestre BETWEEN 1 AND 4),
    conecta TEXT NOT NULL DEFAULT '',
    previsao_sc TEXT NOT NULL DEFAULT '',
    atualizado_por TEXT NOT NULL DEFAULT '',
    atualizado_em TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS eventos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    orcamento TEXT NOT NULL REFERENCES projetos(orcamento),
    nome TEXT NOT NULL DEFAULT '',
    local TEXT NOT NULL DEFAULT '',
    tipo TEXT NOT NULL DEFAULT 'nac' CHECK (tipo IN ('nac','int')),
    mes INTEGER NOT NULL DEFAULT 1,
    n_pessoas INTEGER NOT NULL DEFAULT 1,
    dias INTEGER NOT NULL DEFAULT 1,
    pernoites INTEGER,
    inscricao REAL,
    moeda TEXT NOT NULL DEFAULT 'BRL' CHECK (moeda IN ('BRL','USD')),
    origem TEXT NOT NULL DEFAULT '',
    destino TEXT NOT NULL DEFAULT '',
    pessoas TEXT NOT NULL DEFAULT '[]',
    justificativa TEXT NOT NULL DEFAULT '',
    edt TEXT NOT NULL DEFAULT '',
    tarefa TEXT NOT NULL DEFAULT '',
    site TEXT NOT NULL DEFAULT '',
    atualizado_por TEXT NOT NULL DEFAULT '',
    atualizado_em TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS headcount (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    orcamento TEXT NOT NULL REFERENCES projetos(orcamento),
    funcao TEXT NOT NULL DEFAULT '',
    cargo TEXT NOT NULL DEFAULT '',
    trajetoria TEXT NOT NULL,
    nivel TEXT NOT NULL,
    grupo TEXT NOT NULL,
    posicao REAL NOT NULL DEFAULT 50,
    mes_inicio INTEGER NOT NULL DEFAULT 1,
    quantidade INTEGER NOT NULL DEFAULT 1,
    justificativa TEXT NOT NULL DEFAULT '',
    edt TEXT NOT NULL DEFAULT '',
    tarefa TEXT NOT NULL DEFAULT '',
    criado_por TEXT NOT NULL DEFAULT '',
    atualizado_por TEXT NOT NULL DEFAULT '',
    atualizado_em TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS hc_parametros (chave TEXT PRIMARY KEY, valor REAL NOT NULL);

-- conexão estratégica: direcionadores (diretriz), resultados estratégicos (RE), resultados operacionais do PO (po) e indicadores do Contrato de Gestão (cg)
CREATE TABLE IF NOT EXISTS estrategia (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL CHECK (tipo IN ('diretriz','re','po','cg')),
    codigo TEXT NOT NULL,
    descricao TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '',
    objetivo TEXT NOT NULL DEFAULT '',
    indicador TEXT NOT NULL DEFAULT '',      -- RO: código do indicador do CG (QIM) a que contribui
    conclusao TEXT NOT NULL DEFAULT '',
    responsavel TEXT NOT NULL DEFAULT '',
    fomento TEXT NOT NULL DEFAULT '',
    lider TEXT NOT NULL DEFAULT '',
    UNIQUE (tipo, codigo)
);

-- vínculo do orçamento (projeto) com a estratégia: um ou mais itens de qualquer nível
CREATE TABLE IF NOT EXISTS projeto_estrategia (
    orcamento TEXT NOT NULL REFERENCES projetos(orcamento),
    estrategia_id INTEGER NOT NULL REFERENCES estrategia(id),
    PRIMARY KEY (orcamento, estrategia_id)
);

-- orçamentos que cada RO do PO declara (um bloco por orçamento, até cinco por RO), lidos das planilhas do detalhamento do PO
CREATE TABLE IF NOT EXISTS po_orcamentos (
    ro TEXT NOT NULL,                  -- código do RO, ex. 7.1.1
    bloco INTEGER NOT NULL,            -- 1 a 5 (o 1 é o orçamento principal)
    diretriz TEXT NOT NULL DEFAULT '',
    re TEXT NOT NULL DEFAULT '',
    origem TEXT NOT NULL DEFAULT '',
    financiador TEXT NOT NULL DEFAULT '',
    termo_aditivo TEXT NOT NULL DEFAULT '',
    situacao TEXT NOT NULL DEFAULT '',
    ploa TEXT NOT NULL DEFAULT '',
    pac TEXT NOT NULL DEFAULT '',
    programa TEXT NOT NULL DEFAULT '',
    cc_papel TEXT NOT NULL DEFAULT '',   -- PO, PS ou Ainda sem CC
    cc_codigo TEXT NOT NULL DEFAULT '',
    arquivo TEXT NOT NULL DEFAULT '',
    importado_em TEXT NOT NULL DEFAULT (datetime('now')),
    importado_por TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (ro, bloco)
);

-- entregas previstas de cada projeto em 2027, com prazo, KPI próprio e vínculo com o PO e o CG
CREATE TABLE IF NOT EXISTS entregas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    orcamento TEXT NOT NULL REFERENCES projetos(orcamento),
    descricao TEXT NOT NULL,
    mes INTEGER NOT NULL DEFAULT 0,
    kpi TEXT NOT NULL DEFAULT '',
    meta TEXT NOT NULL DEFAULT '',
    ordem INTEGER NOT NULL DEFAULT 0,
    criado_por TEXT NOT NULL DEFAULT '',
    atualizado_por TEXT NOT NULL DEFAULT '',
    atualizado_em TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS entrega_estrategia (
    entrega_id INTEGER NOT NULL REFERENCES entregas(id) ON DELETE CASCADE,
    estrategia_id INTEGER NOT NULL REFERENCES estrategia(id),
    PRIMARY KEY (entrega_id, estrategia_id)
);

CREATE TABLE IF NOT EXISTS conclusoes (
    login TEXT PRIMARY KEY,
    concluido_em TEXT NOT NULL DEFAULT (datetime('now')),
    obs TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS meta (chave TEXT PRIMARY KEY, valor TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS fontes_financiamento (
    codigo TEXT PRIMARY KEY,
    nome TEXT NOT NULL,
    ordem INTEGER NOT NULL DEFAULT 0,
    sistema INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS execucao (
    orcamento TEXT NOT NULL,
    edt TEXT NOT NULL,
    tarefa TEXT NOT NULL,
    conta_codigo TEXT NOT NULL DEFAULT '',
    realizado REAL NOT NULL DEFAULT 0,
    empenhado REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (orcamento, edt, tarefa, conta_codigo)
);

CREATE TABLE IF NOT EXISTS lancamentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL,                 -- Realizado ou Empenhado (base do Protheus 2026)
    orcamento TEXT NOT NULL,
    centro_custo TEXT NOT NULL DEFAULT '',
    diretoria TEXT NOT NULL DEFAULT '',
    gerente TEXT NOT NULL DEFAULT '',
    edt TEXT NOT NULL DEFAULT '',
    tarefa TEXT NOT NULL DEFAULT '',
    emissao TEXT NOT NULL DEFAULT '',
    digitacao TEXT NOT NULL DEFAULT '',
    vencimento TEXT NOT NULL DEFAULT '',
    baixa TEXT NOT NULL DEFAULT '',
    sc TEXT NOT NULL DEFAULT '',
    nota_fiscal TEXT NOT NULL DEFAULT '',
    fornecedor TEXT NOT NULL DEFAULT '',
    valor REAL NOT NULL DEFAULT 0,
    grupo TEXT NOT NULL DEFAULT '',
    conta_codigo TEXT NOT NULL DEFAULT '',
    conta_desc TEXT NOT NULL DEFAULT '',
    produto TEXT NOT NULL DEFAULT '',
    solicitante TEXT NOT NULL DEFAULT '',
    contrato TEXT NOT NULL DEFAULT '',
    obs TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_lanc_orc ON lancamentos (orcamento);

CREATE TABLE IF NOT EXISTS premissas (
    chave TEXT PRIMARY KEY,
    valor REAL NOT NULL,
    descricao TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS viagem_tarifas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo TEXT NOT NULL CHECK (tipo IN ('nac','int')),
    origem TEXT NOT NULL,
    destino TEXT NOT NULL,
    passagem REAL NOT NULL DEFAULT 0,        -- ida e volta, valor de 2027 (editável)
    hospedagem REAL NOT NULL DEFAULT 0,      -- por pernoite
    bagagem REAL NOT NULL DEFAULT 0,         -- por viagem (só nacionais)
    aux_transporte REAL NOT NULL DEFAULT 0,  -- por viagem
    ajuda_custo REAL NOT NULL DEFAULT 0,     -- por dia
    seguro REAL NOT NULL DEFAULT 0,          -- por viagem (só internacionais)
    ref_passagem REAL NOT NULL DEFAULT 0,    -- valores de 2026, apenas referência
    ref_hospedagem REAL NOT NULL DEFAULT 0,
    ref_bagagem REAL NOT NULL DEFAULT 0,
    ref_aux_transporte REAL NOT NULL DEFAULT 0,
    ref_ajuda_custo REAL NOT NULL DEFAULT 0,
    ref_seguro REAL NOT NULL DEFAULT 0,
    UNIQUE (tipo, origem, destino)
);

CREATE TABLE IF NOT EXISTS viagens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ciclo INTEGER NOT NULL,
    tipo TEXT NOT NULL CHECK (tipo IN ('nac','int')),
    mes INTEGER NOT NULL CHECK (mes BETWEEN 1 AND 12),
    origem TEXT NOT NULL,
    destino TEXT NOT NULL,
    n_viagens INTEGER NOT NULL DEFAULT 1,
    dias INTEGER NOT NULL DEFAULT 1,
    pernoites INTEGER,                       -- vazio = dias - 1
    objetivo TEXT NOT NULL DEFAULT '',
    area TEXT NOT NULL DEFAULT '',
    orcamento TEXT,                          -- projeto que paga a viagem
    edt TEXT,                                -- tarefa do orçamento que recebe o valor
    tarefa TEXT,
    base_id INTEGER,
    evento_id INTEGER,                       -- viagem criada a partir de um evento (a página Eventos é a dona dos dados)
    atualizado_por TEXT NOT NULL DEFAULT '',
    atualizado_em TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_viagens_ciclo ON viagens (ciclo, tipo);

CREATE TABLE IF NOT EXISTS auditoria (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    em TEXT NOT NULL DEFAULT (datetime('now')),
    usuario TEXT NOT NULL,
    acao TEXT NOT NULL,
    orcamento TEXT,
    linha_id INTEGER,
    detalhe TEXT NOT NULL DEFAULT ''
);
"""

PREMISSAS_PADRAO = [
    ("reajuste_pessoal", 0.0, "Reajuste de 2027 sobre a folha de pessoal (percentual, ex.: 5 para 5%)"),
    ("reajuste_geral", 0.0, "Reajuste de 2027 sobre os demais grupos de despesa (percentual)"),
    ("viagens_bagagem_vezes", 1.0, "Quantas vezes a franquia de bagagem entra no custo da viagem (a planilha de 2026 contou 2 no consolidado)"),
    ("dolar", 5.5, "Câmbio USD/BRL usado nas calculadoras (a planilha de parcerias usa 5,50)"),
    ("euro", 6.4, "Câmbio EUR/BRL usado para converter a exposição cambial em euro para reais"),
    ("teto_pro_rnp", 317520000.0, "Teto de despesa do PRO-RNP 2027 em reais (Diretrizes: 5% acima de 2026); 0 desativa o comparativo"),
    ("libra", 7.3, "Câmbio GBP/BRL usado para converter a exposição cambial em libra para reais"),
]


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def tx():
    """Transação: confirma ao sair sem erro, desfaz se houver exceção."""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrar_estrategia() -> None:
    """A primeira versão da tabela só aceitava 'po' e 'cg'. Recria com a hierarquia completa, preservando os ids (as entregas apontam para eles)."""
    conn = connect()
    try:
        r = conn.execute("SELECT sql FROM sqlite_master WHERE name='estrategia'").fetchone()
        if not r or "'diretriz'" in r[0]:
            return
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("PRAGMA legacy_alter_table = ON")      # sem isso o SQLite reescreve as chaves estrangeiras para estrategia_v1
        conn.executescript("ALTER TABLE estrategia RENAME TO estrategia_v1;")
        conn.executescript(SCHEMA)      # cria a tabela nova (as demais já existem)
        conn.execute("INSERT INTO estrategia (id, tipo, codigo, descricao, meta) SELECT id, tipo, codigo, descricao, meta FROM estrategia_v1")
        conn.executescript("DROP TABLE estrategia_v1;")
        conn.commit()
    finally:
        conn.close()


def _reparar_referencias_v1() -> None:
    """Bases que passaram pela migração antiga ficaram com chaves estrangeiras apontando para a tabela estrategia_v1 (já apagada),
    o que quebrava qualquer DELETE em projetos. Recria as tabelas afetadas apontando para 'estrategia', preservando os dados."""
    conn = connect()
    try:
        ruins = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE '%estrategia_v1%'")]
        if not ruins:
            return
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("PRAGMA legacy_alter_table = ON")
        for t in ruins:
            conn.executescript(f"ALTER TABLE {t} RENAME TO {t}__velha;")
        conn.executescript(SCHEMA)      # recria as tabelas corretas
        for t in ruins:
            conn.execute(f"INSERT OR IGNORE INTO {t} SELECT * FROM {t}__velha")
            conn.executescript(f"DROP TABLE {t}__velha;")
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    _migrar_estrategia()
    _reparar_referencias_v1()
    with tx() as c:
        nova = not c.execute("SELECT 1 FROM sqlite_master WHERE name='user_gerentes'").fetchone()
        antiga = c.execute("SELECT sql FROM sqlite_master WHERE name='exposicao_cambial'").fetchone()
        recriar = bool(antiga) and "GBP" not in antiga[0]      # migração: a exposição cambial passa a aceitar libra
        if recriar:
            c.execute("ALTER TABLE exposicao_cambial RENAME TO exposicao_cambial_old")
        c.executescript(SCHEMA)
        if recriar:
            c.execute("INSERT INTO exposicao_cambial SELECT * FROM exposicao_cambial_old")
            c.execute("DROP TABLE exposicao_cambial_old")
        if nova:      # migração: o gerente único de cada usuário vira a primeira entrada da lista
            c.execute("INSERT OR IGNORE INTO user_gerentes (user_id, gerente) "
                      "SELECT id, gerente FROM users WHERE gerente IS NOT NULL AND gerente <> ''")
        if "novo" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: orçamentos criados no app
            c.execute("ALTER TABLE projetos ADD COLUMN novo INTEGER NOT NULL DEFAULT 0")
        if "tipo" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: orçamento de despesa ou de receita
            c.execute("ALTER TABLE projetos ADD COLUMN tipo TEXT NOT NULL DEFAULT 'despesa'")
        if "extinto" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: ação extinta, que não existirá no PA 2027
            c.execute("ALTER TABLE projetos ADD COLUMN extinto INTEGER NOT NULL DEFAULT 0")
            c.execute("ALTER TABLE projetos ADD COLUMN extinto_em TEXT NOT NULL DEFAULT ''")
            c.execute("ALTER TABLE projetos ADD COLUMN extinto_por TEXT NOT NULL DEFAULT ''")
        if "contingenciado" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: orçamento não liberado para execução
            c.execute("ALTER TABLE projetos ADD COLUMN contingenciado INTEGER NOT NULL DEFAULT 0")
        if "centro_custo" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: centro de custo do PCO, digitado pelo administrador ou pelo PMO
            c.execute("ALTER TABLE projetos ADD COLUMN centro_custo TEXT NOT NULL DEFAULT ''")
        if "fora_contabilidade" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: projeto que não entra na contabilidade nem nos relatórios
            c.execute("ALTER TABLE projetos ADD COLUMN fora_contabilidade INTEGER NOT NULL DEFAULT 0")
            import unicodedata
            for r in c.execute("SELECT orcamento, descricao FROM projetos").fetchall():      # o projeto da Diretoria Executiva (DSS-RA-GESTAO DA AREA) sai de saída
                d = "".join(ch for ch in unicodedata.normalize("NFD", r["descricao"] or "") if unicodedata.category(ch) != "Mn").lower()
                if "dss" in d and "gestao da area" in d:
                    c.execute("UPDATE projetos SET fora_contabilidade=1 WHERE orcamento=?", (r["orcamento"],))
        for col, ddl in (("previsao_2026", "REAL"), ("previsao_em", "TEXT NOT NULL DEFAULT ''"), ("previsao_por", "TEXT NOT NULL DEFAULT ''")):      # migração: previsão do gestor para o valor executado até 31/12/2026
            if col not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:
                c.execute(f"ALTER TABLE projetos ADD COLUMN {col} {ddl}")
        from .fontes import FONTES
        for i, k in enumerate(("fomento", "intercompany", "receita", "tbd")):      # fontes de base: o nome pode ser editado, mas não saem
            c.execute("INSERT OR IGNORE INTO fontes_financiamento (codigo, nome, ordem, sistema) VALUES (?,?,?,1)", (k, FONTES[k], i))
        for col, ddl in (("recurso_situacao", "TEXT NOT NULL DEFAULT ''"), ("recurso_1q", "INTEGER NOT NULL DEFAULT 0")):      # Associação: contrato assinado ou caixa; recebimento no 1º quadrimestre
            if col not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:
                c.execute(f"ALTER TABLE projetos ADD COLUMN {col} {ddl}")
        if "centro_receita" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: centro de custo aponta para um centro de receita
            c.execute("ALTER TABLE projetos ADD COLUMN centro_receita TEXT NOT NULL DEFAULT ''")
        if "asrnp_conv" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: Associação CONV (NF-e/fatura) x AsRNP (contrato)
            c.execute("ALTER TABLE projetos ADD COLUMN asrnp_conv INTEGER NOT NULL DEFAULT 0")
        if "memoria" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: memória de cálculo obrigatória (Diretrizes 2027)
            c.execute("ALTER TABLE projetos ADD COLUMN memoria TEXT NOT NULL DEFAULT ''")
        if "detalhe" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: descrição do projeto escrita pelo gestor
            c.execute("ALTER TABLE projetos ADD COLUMN detalhe TEXT NOT NULL DEFAULT ''")
        if "gerente_2026" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: gestor de 2027 editável, o de 2026 fica guardado
            c.execute("ALTER TABLE projetos ADD COLUMN gerente_2026 TEXT NOT NULL DEFAULT ''")
        c.execute("UPDATE projetos SET gerente_2026=gerente WHERE gerente_2026='' AND novo=0")
        if "origem_2027" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:   # migração: origem de recursos só do plano 2027
            c.execute("ALTER TABLE projetos ADD COLUMN origem_2027 TEXT NOT NULL DEFAULT ''")
        cols = {r[1] for r in c.execute("PRAGMA table_info(linhas)")}
        if "fonte" not in cols:      # migração: origem da linha ('manual' ou 'viagens')
            c.execute("ALTER TABLE linhas ADD COLUMN fonte TEXT NOT NULL DEFAULT 'manual'")
        for tabela in ("eventos", "headcount"):      # migração: tarefa do orçamento que recebe o valor
            tc = {r[1] for r in c.execute(f"PRAGMA table_info({tabela})")}
            for col in ("edt", "tarefa"):
                if col not in tc:
                    c.execute(f"ALTER TABLE {tabela} ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        if "finalidade" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: finalidade do orçamento
            c.execute("ALTER TABLE projetos ADD COLUMN finalidade TEXT NOT NULL DEFAULT 'caixa'")
            c.execute("UPDATE projetos SET finalidade='headcount' WHERE UPPER(descricao) LIKE '%PESSOAL%'")      # sugestão inicial pelo nome
        if "natureza" not in {r[1] for r in c.execute("PRAGMA table_info(projetos)")}:      # migração: natureza do gasto
            c.execute("ALTER TABLE projetos ADD COLUMN natureza TEXT NOT NULL DEFAULT ''")
        c.execute("UPDATE projetos SET finalidade=natureza WHERE natureza<>''")      # a natureza foi unificada na finalidade
        c.execute("UPDATE projetos SET natureza='' WHERE natureza<>''")
        if "viajante" not in {r[1] for r in c.execute("PRAGMA table_info(viagens)")}:      # migração: viajante interno ou externo (muda o auxílio transporte)
            c.execute("ALTER TABLE viagens ADD COLUMN viajante TEXT NOT NULL DEFAULT 'interno'")
        if "aux_transporte_ext" not in {r[1] for r in c.execute("PRAGMA table_info(viagem_tarifas)")}:
            c.execute("ALTER TABLE viagem_tarifas ADD COLUMN aux_transporte_ext REAL NOT NULL DEFAULT 0")
        if "evento_id" not in {r[1] for r in c.execute("PRAGMA table_info(viagens)")}:      # migração: viagens vindas de eventos
            c.execute("ALTER TABLE viagens ADD COLUMN evento_id INTEGER")
        if "rnp" not in {r[1] for r in c.execute("PRAGMA table_info(eventos)")}:      # migração: evento promovido pela RNP
            c.execute("ALTER TABLE eventos ADD COLUMN rnp INTEGER NOT NULL DEFAULT 0")
        if "site" not in {r[1] for r in c.execute("PRAGMA table_info(eventos)")}:      # migração: site do evento
            c.execute("ALTER TABLE eventos ADD COLUMN site TEXT NOT NULL DEFAULT ''")
        pf = {r[1] for r in c.execute("PRAGMA table_info(projetos)")}      # migração: fonte de financiamento do projeto
        for col in ("financiamento", "financiamento_obs"):
            if col not in pf:
                c.execute(f"ALTER TABLE projetos ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        rc = {r[1] for r in c.execute("PRAGMA table_info(receitas)")}      # migração: transferência intercompany
        for col, ddl in (("tipo", "TEXT NOT NULL DEFAULT 'receita'"), ("ano", "INTEGER NOT NULL DEFAULT 2027"), ("cliente", "TEXT NOT NULL DEFAULT ''"),
                         ("origem_cliente", "TEXT NOT NULL DEFAULT ''"), ("gestor_cliente", "TEXT NOT NULL DEFAULT ''")):
            if col not in rc:
                c.execute(f"ALTER TABLE receitas ADD COLUMN {col} {ddl}")
        hc = {r[1] for r in c.execute("PRAGMA table_info(headcount)")}      # migração: equipamentos do catálogo de computação pessoal
        for col in ("computador", "monitor", "periferico"):
            if col not in hc:
                c.execute(f"ALTER TABLE headcount ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        for tabela in ("eventos", "viagens"):      # migração: gerências que participam do evento / fazem a viagem (lista em JSON)
            if "gerencias" not in {r[1] for r in c.execute(f"PRAGMA table_info({tabela})")}:
                c.execute(f"ALTER TABLE {tabela} ADD COLUMN gerencias TEXT NOT NULL DEFAULT '[]'")
        for col in ("orcamento_equip", "edt_equip", "tarefa_equip"):      # migração: projeto (e tarefa) que custeia os equipamentos, se for outro que o da posição
            if col not in hc:
                c.execute(f"ALTER TABLE headcount ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        if "criado_por" not in {r[1] for r in c.execute("PRAGMA table_info(headcount)")}:      # migração: quem lançou a posição
            c.execute("ALTER TABLE headcount ADD COLUMN criado_por TEXT NOT NULL DEFAULT ''")
            c.execute("UPDATE headcount SET criado_por = atualizado_por")
        for tab in ("viagens", "eventos"):      # migração: quem lançou (para lançar nos projetos da Diretoria sem ver o que os outros lançaram)
            if "criado_por" not in {r[1] for r in c.execute(f"PRAGMA table_info({tab})")}:
                c.execute(f"ALTER TABLE {tab} ADD COLUMN criado_por TEXT NOT NULL DEFAULT ''")
                c.execute(f"UPDATE {tab} SET criado_por = atualizado_por")
        if "gerencia" not in {r[1] for r in c.execute("PRAGMA table_info(headcount)")}:      # migração: gerência a que a posição fica vinculada
            c.execute("ALTER TABLE headcount ADD COLUMN gerencia TEXT NOT NULL DEFAULT ''")
            c.execute("UPDATE headcount SET gerencia = COALESCE((SELECT gerencia FROM users WHERE login = headcount.criado_por), '')")
        pc = {r[1] for r in c.execute("PRAGMA table_info(projetos)")}      # migração: projeto replicado para 2027
        for col in ("replicado_de", "replicado_para", "replicado_nome", "replicado_origem", "replicado_em", "replicado_por"):
            if col not in pc:
                c.execute(f"ALTER TABLE projetos ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        uc = {r[1] for r in c.execute("PRAGMA table_info(users)")}      # migração: gerência e cargo do usuário
        for col in ("gerencia", "cargo"):
            if col not in uc:
                c.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        semear_receitas(c)
        if config.SEMEAR_PO:
            from .estrategia import carregar_po_completo, semear_po
            semear_po(c)
            carregar_po_completo(c)      # uma vez: 12 diretrizes, 30 REs e 146 ROs; os vínculos já feitos continuam valendo
        for chave, valor, desc in PREMISSAS_PADRAO:
            c.execute("INSERT OR IGNORE INTO premissas (chave, valor, descricao) VALUES (?,?,?)",
                      (chave, valor, desc))
        if not c.execute("SELECT 1 FROM meta WHERE chave='premissas_focus_2027'").fetchone():      # uma vez: premissas pelo Focus (só se ainda estão no valor inicial)
            c.execute("UPDATE premissas SET valor=5.45 WHERE chave='dolar' AND valor=5.5")
            c.execute("UPDATE premissas SET valor=5.0 WHERE chave='reajuste_geral' AND valor=0")
            c.execute("INSERT INTO meta (chave, valor) VALUES ('premissas_focus_2027', '1')")
        if c.execute("SELECT 1 FROM viagem_tarifas LIMIT 1").fetchone() and not c.execute("SELECT 1 FROM meta WHERE chave='tarifas_2027'").fetchone():      # uma vez: tarifas de viagens 2027 (planilha nova do PMO)
            import json
            for t in json.loads((config.ROOT / "app" / "assets" / "tarifas_2027.json").read_text(encoding="utf-8")):
                c.execute("UPDATE viagem_tarifas SET passagem=?, hospedagem=?, bagagem=?, aux_transporte=?, ajuda_custo=?, seguro=? WHERE tipo=? AND origem=? AND destino=?",
                          (t["passagem"], t["hospedagem"], t["bagagem"], t["aux_transporte"], t["ajuda_custo"], t["seguro"], t["tipo"], t["origem"], t["destino"]))
            if c.execute("SELECT 1 FROM viagens LIMIT 1").fetchone():
                from . import sync
                sync.sincronizar_todos(c, "sistema (tarifas 2027)")
            c.execute("INSERT INTO meta (chave, valor) VALUES ('tarifas_2027', '1')")
        if not c.execute("SELECT 1 FROM meta WHERE chave='viagens_de_eventos'").fetchone():      # uma vez: eventos já cadastrados ganham a viagem na aba Viagens
            if c.execute("SELECT 1 FROM eventos LIMIT 1").fetchone():
                from . import sync
                sync.sincronizar_todos(c, "sistema")
            c.execute("INSERT INTO meta (chave, valor) VALUES ('viagens_de_eventos', '1')")
        liberar_linhas_orfas(c, usuario="sistema (limpeza)")      # a cada partida: linhas travadas sem viagem, evento ou headcount por trás viram linhas normais


def semear_receitas(c: sqlite3.Connection) -> bool:
    """Previsão de receita 2026 do Growth (R$ 500 mil por mês, aba 'Previsão Receita 2026' do consolidado) e a cópia de 2027.
    Roda uma única vez, quando o projeto existe."""
    if c.execute("SELECT 1 FROM meta WHERE chave='receitas_semeadas'").fetchone():
        return False
    p = c.execute("SELECT orcamento FROM projetos WHERE descricao LIKE '%ASSOCIACAO-GROWTH%' ORDER BY orcamento LIMIT 1").fetchone()
    if not p:
        return False
    cols = ", ".join(MESES)
    marks = ", ".join("?" for _ in MESES)
    base = c.execute(
        f"INSERT INTO receitas (ciclo, orcamento, fonte, descricao, {cols}, atualizado_por) VALUES (2026,?,?,?,{marks},?)",
        (p[0], "Growth", "Previsão de receita 2026", *[500000.0] * 12, "carga inicial")).lastrowid
    c.execute(
        f"INSERT INTO receitas (ciclo, orcamento, fonte, descricao, {cols}, base_id, atualizado_por) VALUES (2027,?,?,?,{marks},?,?)",
        (p[0], "Growth", "Previsão de receita 2026", *[500000.0] * 12, base, "carga inicial"))
    c.execute("INSERT INTO meta (chave, valor) VALUES ('receitas_semeadas', '1')")
    return True


def liberar_linhas_orfas(c: sqlite3.Connection, orcamento: str | None = None, usuario: str = "sistema") -> int:
    """Linhas marcadas como vindas de Viagens, Eventos ou Headcount, mas sem nenhum item dessas páginas por trás (a viagem ou o
    evento foi excluído, ou o projeto deixou de ser a fonte pagadora), ficam travadas sem motivo. Aqui elas passam a linhas
    normais (manuais): o valor é mantido para o gestor decidir, e agora elas podem ser editadas ou excluídas."""
    filtro, args = (" AND orcamento=?", (orcamento,)) if orcamento else ("", ())
    base = (config.CICLO_PLANO, *args)
    n = c.execute("UPDATE linhas SET fonte='manual', editada=1 WHERE ciclo=? AND fonte='viagens'" + filtro +
                  " AND NOT EXISTS (SELECT 1 FROM viagens v WHERE v.ciclo=linhas.ciclo AND v.orcamento=linhas.orcamento AND v.edt=linhas.edt AND v.tarefa=linhas.tarefa)", base).rowcount
    n += c.execute("UPDATE linhas SET fonte='manual', editada=1 WHERE ciclo=? AND fonte='eventos'" + filtro +
                   " AND NOT EXISTS (SELECT 1 FROM eventos e WHERE e.orcamento=linhas.orcamento)", base).rowcount
    n += c.execute("UPDATE linhas SET fonte='manual', editada=1 WHERE ciclo=? AND fonte='headcount'" + filtro +
                   " AND NOT EXISTS (SELECT 1 FROM headcount h WHERE h.orcamento=linhas.orcamento OR h.orcamento_equip=linhas.orcamento)", base).rowcount
    if n:
        audit(c, usuario, "liberou linhas travadas sem origem", orcamento, detalhe=f"{n} linha(s) de Viagens, Eventos ou Headcount sem item de origem viraram linhas normais")
    return n


def audit(c: sqlite3.Connection, usuario: str, acao: str, orcamento: str | None = None,
          linha_id: int | None = None, detalhe: str = "") -> None:
    c.execute("INSERT INTO auditoria (usuario, acao, orcamento, linha_id, detalhe) VALUES (?,?,?,?,?)",
              (usuario, acao, orcamento, linha_id, detalhe))
