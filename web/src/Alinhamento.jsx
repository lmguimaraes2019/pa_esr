import React, { useEffect, useMemo, useState } from "react";
import { api, fmt, mi } from "./api.js";

const ROT_STATUS = { com_orcamento: "Com orçamento", so_declarado: "Declarado no PO, sem projeto", sem_orcamento: "Sem orçamento" };
const ROT_VINC = { app: "App", po: "PO", ambos: "App e PO" };

/** Planilha simples para os gestores ligarem projetos e entregas aos ROs do PO: baixa, preenche e envia de volta. */
export function VinculosPlanilha({ onFeito }) {
  const [r, setR] = useState(null);
  const [arq, setArq] = useState(null);
  const [erro, setErro] = useState("");
  const [msg, setMsg] = useState("");
  const [ocupado, setOcupado] = useState(false);
  const enviar = async (simular) => {
    setErro(""); setMsg(""); setOcupado(true);
    try {
      const f = new FormData(); f.append("arquivo", arq);
      const resp = await fetch(`/api/po/vinculos/importar?simular=${simular}`, { method: "POST", body: f, credentials: "same-origin" });
      const j = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(typeof j.detail === "string" ? j.detail : "Não foi possível ler a planilha.");
      if (simular) setR(j); else { setR(null); setArq(null); setMsg(`Vínculos gravados: ${j.projetos_alterados} projeto(s) e ${j.entregas_alteradas} entrega(s) alterados.`); onFeito && onFeito(); }
    } catch (e) { setErro(e.message); } finally { setOcupado(false); }
  };
  return (
    <section className="cartao">
      <h3>Planilha de vínculos para os gestores</h3>
      <p className="mudo">Baixe a planilha com os seus projetos e entregas, preencha na coluna amarela os ROs do PO a que cada um serve (ex.: 7.1.1; 7.1.3) e envie de volta. O app mostra o que muda antes de gravar. A coluna "Sugestão do PO" traz os ROs que o PO já declara para o centro de custo do projeto.</p>
      <div className="acoes"><a className="botao" href="/api/po/vinculos/modelo">Baixar planilha</a>
        <input type="file" accept=".xlsx" onChange={(e) => { setArq(e.target.files[0] || null); setR(null); setMsg(""); }} />
        <button onClick={() => enviar(true)} disabled={!arq || ocupado}>Conferir</button>
        <button className="primario" onClick={() => enviar(false)} disabled={!arq || ocupado || !r || r.erros.length > 0}>Gravar</button></div>
      {msg && <p className="ok">{msg}</p>}{erro && <p className="erro" role="alert">{erro}</p>}
      {r && <>
        <p>{r.projetos_alterados} projeto(s) e {r.entregas_alteradas} entrega(s) com mudança em {r.linhas} linha(s) lidas.</p>
        {r.erros.length > 0 && <div className="nota aviso">{r.erros.map((e, i) => <div key={i}>{e}</div>)}</div>}
        {r.mudancas.length > 0 && <div className="rolagem"><table className="tab"><thead><tr><th>Linha</th><th>Orçamento</th><th>Nível</th><th>Entram</th><th>Saem</th></tr></thead>
          <tbody>{r.mudancas.map((m, i) => <tr key={i}><td>{m.linha}</td><td>{m.orcamento}</td><td>{m.nivel}</td><td>{m.entra.join("; ")}</td><td>{m.sai.join("; ")}</td></tr>)}</tbody></table></div>}
      </>}
    </section>
  );
}

function CartaoRO({ ro, aberto, alternar, irProjeto }) {
  return (
    <div className={"al-ro " + ro.status}>
      <button className="al-ro-h" onClick={alternar} aria-expanded={aberto}>
        <span className="al-id">{ro.codigo}</span>
        <span className="al-en">{ro.descricao}</span>
        <span className="al-meta">
          {ro.responsavel && <span className="chip">{ro.responsavel}</span>}
          <span className={"chip al-" + ro.status}>{ROT_STATUS[ro.status]}</span>
          {ro.orcamentos.length > 0 && <span className="chip cg">{ro.orcamentos.length} orçamento(s)</span>}
          {ro.entregas.length > 0 && <span className="chip po">{ro.entregas.length} entrega(s)</span>}
          {ro.sem_cc > 0 && <span className="chip kpi">{ro.sem_cc} bloco(s) sem centro de custo</span>}
        </span>
      </button>
      {aberto && (
        <div className="al-det">
          <dl>
            {ro.objetivo && <><dt>Para quê</dt><dd>{ro.objetivo}</dd></>}
            {ro.meta && <><dt>Métrica</dt><dd>{ro.meta}</dd></>}
            {ro.indicador && <><dt>Indicador do CG</dt><dd>{ro.indicador}</dd></>}
            {ro.conclusao && <><dt>Conclusão</dt><dd>{ro.conclusao}</dd></>}
            {ro.fomento && <><dt>Fomento</dt><dd>{ro.fomento}</dd></>}
          </dl>
          <h4>Orçamentos ligados</h4>
          {ro.orcamentos.length === 0 ? <p className="mudo">Nenhum projeto do app está ligado a este RO.</p> :
            <div className="rolagem"><table className="tab"><thead><tr><th>Orçamento</th><th>Projeto</th><th>Gerente</th><th>Origem</th><th>Situação</th><th className="n">Plano 2027</th><th>Vínculo</th></tr></thead>
              <tbody>{ro.orcamentos.map((o) => <tr key={o.orcamento}><td><button className="link" onClick={() => irProjeto(o.orcamento)}>{o.orcamento}</button></td><td>{o.projeto}</td><td>{o.gerente}</td><td>{o.origem}</td><td>{o.situacao}</td>
                <td className="n">{o.plano == null ? "contingenciado" : fmt(o.plano)}</td><td>{ROT_VINC[o.vinculo]}</td></tr>)}</tbody></table></div>}
          {ro.blocos.length > 0 && <>
            <h4>Orçamentos declarados no PO</h4>
            <div className="rolagem"><table className="tab"><thead><tr><th>Bloco</th><th>Origem</th><th>Financiador</th><th>Termo aditivo</th><th>Situação do recurso</th><th>Programa</th><th>Centro de custo</th></tr></thead>
              <tbody>{ro.blocos.map((b) => <tr key={b.bloco}><td>{b.bloco}</td><td>{b.origem}</td><td>{b.financiador}</td><td>{b.termo_aditivo}</td><td>{b.situacao}</td><td>{b.programa}</td><td>{b.cc_codigo ? `${b.cc_codigo}${b.cc_papel ? ` (${b.cc_papel})` : ""}` : (b.cc_papel || "sem centro de custo")}</td></tr>)}</tbody></table></div></>}
          <h4>Entregas ligadas</h4>
          {ro.entregas.length === 0 ? <p className="mudo">Nenhuma entrega de projeto está ligada a este RO.</p> :
            <ul className="al-ent">{ro.entregas.map((e) => <li key={e.id}><strong>{e.orcamento}</strong> · {e.descricao}{e.meta ? ` (meta: ${e.meta})` : ""}</li>)}</ul>}
        </div>)}
    </div>
  );
}

/** Visão dos líderes do PO: a estratégia (diretriz, RE, RO) como eixo, com os projetos orçamentários e as entregas conectados. */
export function Alinhamento({ irProjeto }) {
  const [d, setD] = useState(null);
  const [erro, setErro] = useState("");
  const [busca, setBusca] = useState("");
  const [status, setStatus] = useState("");
  const [dir, setDir] = useState("");
  const [abertos, setAbertos] = useState({});
  const [aba, setAba] = useState("estrategia");
  const carregar = () => api("/po/alinhamento").then(setD).catch((e) => setErro(e.message));
  useEffect(() => { carregar(); }, []);

  const q = busca.trim().toLowerCase();
  const filtrado = useMemo(() => {
    if (!d) return [];
    return d.diretrizes.filter((x) => !dir || x.codigo === dir).map((x) => ({
      ...x, res: x.res.map((r) => ({ ...r, ros: r.ros.filter((ro) => (!status || ro.status === status || (status === "com_entregas" && ro.entregas.length > 0)) &&
        (!q || [ro.codigo, ro.descricao, ro.responsavel, ro.indicador, ...ro.orcamentos.flatMap((o) => [o.orcamento, o.projeto, o.gerente])].join(" ").toLowerCase().includes(q))) }))
        .filter((r) => r.ros.length > 0),
    })).filter((x) => x.res.length > 0);
  }, [d, q, status, dir]);

  if (erro) return <p className="erro">{erro}</p>;
  if (!d) return <p>Carregando…</p>;
  const k = d.kpis;
  const chip = (v, rot, n) => <button key={v} className={"chip" + (status === v ? " on" : "")} aria-pressed={status === v} onClick={() => setStatus(status === v ? "" : v)}>{rot}{n != null && <i> {n}</i>}</button>;
  return (
    <>
      <div className="cab"><div><h2>Alinhamento estratégico</h2>
        <p className="mudo">Diretriz, RE e RO do PO 2027, com os projetos orçamentários e as entregas ligados a cada RO. Os vínculos vêm do app (feitos pelos gestores) e do detalhamento do PO (pelo centro de custo). Contingenciados aparecem sem valor e fora dos totais.</p></div></div>
      {!d.po_carregado && <div className="nota aviso">O detalhamento do PO ainda não foi carregado. Envie as planilhas em Administração &gt; Validação do PO para ver também os orçamentos declarados pelos ROs.</div>}
      <section className="kpis">
        <div className="kpi"><span>ROs no PO</span><strong>{k.ros}</strong></div>
        <div className="kpi"><span>ROs com orçamento</span><strong>{k.ros_com_orcamento}</strong><small>{k.ros_so_declarado} só declarados no PO</small></div>
        <div className="kpi"><span>ROs sem orçamento</span><strong>{k.ros_sem_orcamento}</strong></div>
        <div className="kpi"><span>ROs com entregas</span><strong>{k.ros_com_entregas}</strong></div>
        <div className="kpi f27"><span>Orçamentos ligados</span><strong>{k.orcamentos_ligados}</strong><small>{mi(k.valor_ligado)} em 2027</small></div>
        <div className="kpi"><span>Orçamentos sem RO</span><strong>{k.orcamentos_sem_ro}</strong><small>{mi(k.valor_sem_ro)} em 2027</small></div>
      </section>
      <nav className="subnav" aria-label="Visões">
        {[["estrategia", "Estratégia"], ["sem_ro", `Orçamentos sem RO (${k.orcamentos_sem_ro})`], ["planilha", "Planilha de vínculos"]].map(([v, t]) => <button key={v} className={aba === v ? "on" : ""} onClick={() => setAba(v)}>{t}</button>)}
      </nav>
      {aba === "planilha" && <VinculosPlanilha onFeito={carregar} />}
      {aba === "sem_ro" && (d.sem_ro.length === 0 ? <p className="ok">Todo orçamento com valor em 2027 está ligado a algum RO.</p> :
        <div className="rolagem"><table className="tab"><thead><tr><th>Orçamento</th><th>Projeto</th><th>Gerente</th><th>Gerência</th><th>Origem</th><th>Situação</th><th className="n">Plano 2027</th></tr></thead>
          <tbody>{d.sem_ro.map((o) => <tr key={o.orcamento}><td><button className="link" onClick={() => irProjeto(o.orcamento)}>{o.orcamento}</button></td><td>{o.projeto}</td><td>{o.gerente}</td><td>{o.gerencia}</td><td>{o.origem}</td><td>{o.situacao}</td><td className="n">{o.plano == null ? "contingenciado" : fmt(o.plano)}</td></tr>)}</tbody></table></div>)}
      {aba === "estrategia" && (
        <div className="al-grid">
          <aside className="cartao al-lado" aria-label="Por diretriz">
            <div className="al-lab">Por diretriz</div>
            {d.diretrizes.map((x) => (
              <button key={x.codigo} className={"al-bar" + (dir === x.codigo ? " on" : "")} aria-pressed={dir === x.codigo} onClick={() => setDir(dir === x.codigo ? "" : x.codigo)} title={x.descricao}>
                <span className="t">D{x.codigo}</span>
                <span className="al-trilha"><span style={{ width: x.n_ros ? `${(100 * x.n_com_orcamento) / x.n_ros}%` : 0 }} /></span>
                <span className="n">{x.n_com_orcamento}/{x.n_ros}</span>
              </button>))}
            <p className="mudo">Barra: ROs com orçamento sobre o total de ROs da diretriz.</p>
          </aside>
          <div>
            <div className="cartao al-filtros">
              <input type="search" placeholder="Buscar por RO, enunciado, responsável, projeto ou gerente" value={busca} onChange={(e) => setBusca(e.target.value)} />
              <div className="acoes">
                {chip("com_orcamento", "Com orçamento")}{chip("so_declarado", "Só declarado no PO")}{chip("sem_orcamento", "Sem orçamento")}{chip("com_entregas", "Com entregas")}
                <button type="button" onClick={() => setAbertos(Object.fromEntries(filtrado.flatMap((x) => x.res.flatMap((r) => r.ros.map((ro) => [ro.codigo, true])))))}>Abrir todos</button>
                <button type="button" onClick={() => setAbertos({})}>Fechar todos</button>
              </div>
            </div>
            {filtrado.length === 0 && <p className="mudo">Nenhum RO neste filtro.</p>}
            {filtrado.map((x) => (
              <section key={x.codigo} className="al-dir">
                <h3>Diretriz {x.codigo} · {x.descricao}</h3>
                <p className="mudo">{x.n_com_orcamento} de {x.n_ros} ROs com orçamento · {x.n_orcamentos} orçamentos ligados · {fmt(x.valor)} em 2027 (cada orçamento conta uma vez)</p>
                {x.res.map((r) => (
                  <div key={r.codigo} className="al-re">
                    <h4>RE {r.codigo} · {r.descricao}</h4>
                    <p className="mudo">{r.lider} · {r.n_com_orcamento}/{r.n_ros} ROs com orçamento · {r.n_entregas} entrega(s) · {fmt(r.valor)}
                      {r.orcamentos_re.length > 0 && <> · ligados direto ao RE: {r.orcamentos_re.map((o) => o.orcamento).join(", ")}</>}</p>
                    {r.ros.map((ro) => <CartaoRO key={ro.codigo} ro={ro} aberto={!!abertos[ro.codigo]} alternar={() => setAbertos({ ...abertos, [ro.codigo]: !abertos[ro.codigo] })} irProjeto={irProjeto} />)}
                  </div>))}
              </section>))}
          </div>
        </div>)}
    </>
  );
}
