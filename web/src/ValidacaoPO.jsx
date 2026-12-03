import React, { useEffect, useState } from "react";
import { api, fmt } from "./api.js";

const ROTULO = {
  cc_inexistente: "Centro de custo sem projeto", sem_cc: "Bloco sem centro de custo", extinto: "Ação extinta", contingenciado: "Contingenciado",
  origem: "Origem diferente", sem_valor: "Sem valor em 2027", vinculo_a_criar: "Vínculo a criar", ro_sem_orcamento: "RO sem orçamento",
  vinculo_fora_do_po: "Vínculo que o PO não confirma", orcamento_sem_ro: "Orçamento fora do PO", app_sem_cc: "Projeto sem centro de custo",
};
const COR = { erro: "vazio", aviso: "kpi", info: "cg" };

export function ValidacaoPO() {
  const [v, setV] = useState(null);
  const [arqs, setArqs] = useState([]);
  const [files, setFiles] = useState([]);
  const [sim, setSim] = useState(null);
  const [filtro, setFiltro] = useState("");
  const [ver, setVer] = useState("problemas");
  const [erro, setErro] = useState("");
  const [msg, setMsg] = useState("");
  const [ocupado, setOcupado] = useState(false);

  const carregar = () => Promise.all([api("/po/validacao"), api("/po/arquivos")]).then(([a, b]) => { setV(a); setArqs(b); }).catch((e) => setErro(e.message));
  useEffect(() => { carregar(); }, []);

  const enviar = async (simular) => {
    setErro(""); setMsg("");
    if (!files.length) return setErro("Escolha ao menos uma planilha do detalhamento do PO.");
    if (!simular && !window.confirm("Gravar estas planilhas? Os blocos de orçamento das diretrizes enviadas substituem os anteriores.")) return;
    setOcupado(true);
    try {
      const f = new FormData(); files.forEach((a) => f.append("arquivos", a));
      const resp = await fetch(`/api/po/importar?simular=${simular}`, { method: "POST", body: f, credentials: "same-origin" });
      const j = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Não foi possível ler as planilhas.");
      setSim(j);
      if (!simular) { setMsg(`${j.arquivos.length} planilha(s) gravada(s) e conferida(s) com os orçamentos.`); setFiles([]); setSim(null); await carregar(); }
    } catch (e) { setErro(e.message); } finally { setOcupado(false); }
  };

  const aplicar = async () => {
    if (!window.confirm(`Criar ${v.sugestoes} vínculo(s) entre projetos e ROs, a partir dos centros de custo declarados no PO? Nada é removido.`)) return;
    setErro(""); setMsg("");
    try { const j = await api("/po/aplicar-vinculos", { method: "POST" }); setMsg(`${j.criados.length} vínculo(s) criado(s).`); await carregar(); } catch (e) { setErro(e.message); }
  };

  const probs = (v?.problemas || []).filter((p) => !filtro || p.gravidade === filtro || p.tipo === filtro);
  return (
    <>
      <h2>Validação do PO com os orçamentos</h2>
      <div className="nota">Envie as planilhas do detalhamento do PO (uma por diretriz, pode enviar várias de uma vez). O app guarda a cópia de cada arquivo e confere, pelo <strong>centro de custo (código PCO)</strong>, os orçamentos que cada RO declara com os projetos do plano: centros de custo que não existem, origens diferentes, ações extintas ou contingenciadas, ROs sem orçamento e orçamentos que nenhum RO declara. Reenviar uma diretriz substitui os dados dela.</div>
      {msg && <p className="ok">{msg}</p>}{erro && <p className="erro" role="alert">{erro}</p>}
      <section className="cartao">
        <label>Planilhas do PO (.xlsx)<input type="file" accept=".xlsx" multiple onChange={(e) => { setFiles([...e.target.files]); setSim(null); }} /></label>
        <div className="acoes"><button onClick={() => enviar(true)} disabled={!files.length || ocupado}>Conferir antes de gravar</button>
          <button className="primario" onClick={() => enviar(false)} disabled={!files.length || ocupado || !sim}>Gravar</button></div>
        {sim && <div className="rolagem"><table className="tab"><thead><tr><th>Arquivo</th><th>Diretriz</th><th className="n">ROs</th><th className="n">Blocos</th><th className="n">Com centro de custo</th><th className="n">Sem centro de custo</th><th className="n">ROs novos</th></tr></thead>
          <tbody>{sim.arquivos.map((a) => <tr key={a.arquivo}><td>{a.arquivo}</td><td>{a.diretrizes.join(", ")}</td><td className="n">{a.ros}</td><td className="n">{a.blocos}</td><td className="n">{a.com_cc}</td><td className="n">{a.sem_cc}</td><td className="n">{a.catalogo_novos}</td></tr>)}</tbody></table></div>}
      </section>

      {arqs.length > 0 && <section className="cartao"><h3>Planilhas carregadas</h3>
        <div className="rolagem"><table className="tab"><thead><tr><th>Diretriz</th><th>Arquivo</th><th className="n">ROs</th><th className="n">Blocos</th><th>Enviado em</th><th>Por</th></tr></thead>
          <tbody>{arqs.map((a) => <tr key={a.diretriz + a.arquivo}><td>{a.diretriz}</td><td>{a.arquivo}</td><td className="n">{a.ros}</td><td className="n">{a.blocos}</td><td>{a.importado_em}</td><td>{a.importado_por}</td></tr>)}</tbody></table></div></section>}

      {v && !v.carregado && <p className="mudo">Nenhuma planilha do PO carregada ainda.</p>}
      {v?.carregado && (
        <section className="cartao">
          <div className="acoes" style={{ justifyContent: "space-between" }}>
            <div><span className="chip vazio">{v.erros} erro(s)</span> <span className="chip kpi">{v.avisos} aviso(s)</span> <span className="chip cg">{v.sugestoes} vínculo(s) sugerido(s)</span> <span className="chip">{v.ros} ROs, {v.blocos} blocos</span></div>
            {v.sugestoes > 0 && <button className="primario" onClick={aplicar}>Criar os {v.sugestoes} vínculos sugeridos</button>}
          </div>
          <div className="acoes">
            <button className={ver === "problemas" ? "on" : ""} onClick={() => setVer("problemas")}>Apontamentos</button>
            <button className={ver === "blocos" ? "on" : ""} onClick={() => setVer("blocos")}>Orçamentos declarados no PO</button>
            <button className={ver === "sem_ro" ? "on" : ""} onClick={() => setVer("sem_ro")}>Orçamentos fora do PO ({v.sem_ro.length})</button>
          </div>
          {ver === "problemas" && <>
            <label>Filtrar <select value={filtro} onChange={(e) => setFiltro(e.target.value)}>
              <option value="">Todos</option><option value="erro">Só erros</option><option value="aviso">Só avisos</option><option value="info">Só sugestões</option>
              {Object.keys(v.contagem).sort().map((t) => <option key={t} value={t}>{ROTULO[t] || t} ({v.contagem[t]})</option>)}</select></label>
            {probs.length === 0 ? <p className="ok">Nada a apontar neste filtro.</p> :
              <div className="rolagem"><table className="tab"><thead><tr><th>Gravidade</th><th>Tipo</th><th>RO</th><th>Orçamento</th><th>O que acontece</th></tr></thead>
                <tbody>{probs.map((p, i) => <tr key={i}><td><span className={"chip " + COR[p.gravidade]}>{p.gravidade}</span></td><td>{ROTULO[p.tipo] || p.tipo}</td><td>{p.ro}</td><td>{p.orcamento}</td><td>{p.texto}</td></tr>)}</tbody></table></div>}
          </>}
          {ver === "blocos" && <div className="rolagem"><table className="tab"><thead><tr><th>RO</th><th>Bloco</th><th>Origem no PO</th><th>Financiador</th><th>Programa</th><th>Centro de custo</th><th>Orçamento no app</th><th>Projeto</th><th>Origem no app</th><th className="n">Plano 2027</th><th>Vínculo</th></tr></thead>
            <tbody>{v.linhas.map((l) => <tr key={l.ro + l.bloco}><td>{l.ro}</td><td>{l.bloco}</td><td>{l.origem}</td><td>{l.financiador}</td><td>{l.programa}</td><td>{l.cc_codigo}{l.cc_papel ? ` (${l.cc_papel})` : ""}</td><td>{l.orc_app}</td><td>{l.projeto}</td><td>{l.origem_app}</td><td className="n">{l.plano == null ? "" : l.situacao_app === "contingenciado" ? "contingenciado" : fmt(l.plano)}</td><td>{l.orc_app ? (l.vinculado ? "feito" : "a criar") : ""}</td></tr>)}</tbody></table></div>}
          {ver === "sem_ro" && (v.sem_ro.length === 0 ? <p className="ok">Todo orçamento com valor em 2027 aparece em algum RO do PO.</p> :
            <div className="rolagem"><table className="tab"><thead><tr><th>Orçamento</th><th>Projeto</th><th>Gerente</th><th>Centro de custo</th><th className="n">Plano 2027</th></tr></thead>
              <tbody>{v.sem_ro.map((o) => <tr key={o.orcamento}><td>{o.orcamento}</td><td>{o.projeto}</td><td>{o.gerente}</td><td>{o.centro_custo}</td><td className="n">{fmt(o.plano)}</td></tr>)}</tbody></table></div>)}
        </section>)}
    </>
  );
}
