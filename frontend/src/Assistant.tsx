import { useEffect, useRef, useState, type FormEvent } from "react";

type Row = Record<string, unknown>;
type Evidence = {
  tool: "inventory" | "history" | "consumption";
  warehouse_id: number;
  data: { items: Row[]; warehouse?: { name: string }; warehouse_name?: string };
};
type Reply = {
  status: "answered" | "clarification_required";
  answer: string;
  evidence: Evidence[];
  model_requests: number;
  routes?: { model: string; tier: string; source: string; calls: number }[];
};
type Props = {
  warehouses: { id: string; label: string }[];
  selected: string;
  compact?: boolean;
};
const columns = {
  inventory: ["name", "quantity", "low_stock_threshold", "reference_value", "sku"],
  history: ["product_name", "movement_type", "quantity_change", "balance_after", "occurred_at", "sku"],
  consumption: ["name", "outbound_quantity", "outbound_operations", "current_stock", "sku"],
};
const label = (key: string) => key === "sku" ? "SKU" : key.replaceAll("_", " ");
const examples = [
  ["Low stock", "Which products are below their low-stock thresholds?"],
  ["Recent movements", "Show the ten most recent stock movements."],
  ["30-day usage", "Which products were issued most often in the past 30 days?"],
];

function Lookup({ evidence }: { evidence: Evidence }) {
  const { tool, data, warehouse_id } = evidence;
  const name = data.warehouse?.name ?? data.warehouse_name ?? "Warehouse " + warehouse_id;
  return <details className="ia-lookup">
    <summary>{name} · {tool} · {data.items.length} {data.items.length === 1 ? "row" : "rows"} shown</summary>
    {data.items.length > 0 && <div className="ia-scroll" tabIndex={0}>
      <table aria-label={tool + " evidence"}>
        <thead><tr>{columns[tool].map(key =>
          <th key={key}>{label(key)}</th>)}</tr></thead>
        <tbody>{data.items.map((row, index) =>
          <tr key={index}>{columns[tool].map(key =>
            <td key={key} data-label={label(key)}>{String(row[key] ?? "—")}</td>)}</tr>)}</tbody>
      </table>
    </div>}
    <details><summary>Full query result</summary><pre>{JSON.stringify(data, null, 2)}</pre></details>
  </details>;
}

export function Assistant({ warehouses, selected, compact = false }: Props) {
  const [warehouse, setWarehouse] = useState(selected);
  const [question, setQuestion] = useState("");
  const [reply, setReply] = useState<Reply>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const active = useRef<AbortController | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  useEffect(() => () => active.current?.abort(), []);

  function clear() {
    setReply(undefined);
    setError("");
  }
  function cancel() {
    active.current?.abort();
    active.current = null;
    setBusy(false);
  }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!question.trim() || active.current) return;
    const request = new AbortController();
    active.current = request;
    clear();
    setBusy(true);
    try {
      const response = await fetch("/api/assistant", {
        method: "POST", credentials: "same-origin", signal: request.signal,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: question.trim(), warehouse_id: warehouse ? Number(warehouse) : null }),
      });
      const data = await response.json();
      if (request.signal.aborted) return;
      if (!response.ok) {
        const detail = typeof data.detail === "string" ? data.detail : data.detail?.message;
        setError(detail || "Unable to answer. Check the warehouse and try again.");
      } else if (typeof data.answer === "string" && Array.isArray(data.evidence)) {
        setReply(data);
      } else {
        setError("Unexpected response. Please try again.");
      }
    } catch {
      if (!request.signal.aborted) setError("The service is unavailable. Please try again.");
    } finally {
      if (active.current === request) {
        active.current = null;
        setBusy(false);
      }
    }
  }

  return <section className={"ia-panel" + (compact ? " ia-compact" : "")} aria-label="Inventory assistant">
    <header>
      <div><span className="ia-symbol" aria-hidden="true">✦</span>
        {compact ? <strong>Inventory assistant</strong> : <h1>Inventory assistant</h1>}
      </div>
      {compact
        ? <a href={"/assistant" + (warehouse ? "?warehouse_id=" + warehouse : "")}>Open workspace ↗</a>
        : <span className="ia-tag">Read only</span>}
    </header>
    <form onSubmit={submit} aria-busy={busy}>
      {!compact && <>
        <p>Ask about current stock, movements or warehouse procedures. Each question starts a new lookup.</p>
        <label htmlFor="ia-warehouse">Warehouse</label>
        <select id="ia-warehouse" value={warehouse} disabled={busy}
          onChange={e => { setWarehouse(e.target.value); clear(); }}>
          <option value="">Use the warehouse in my question</option>
          {warehouses.map(w => <option value={w.id} key={w.id}>{w.label}</option>)}
        </select>
      </>}
      <div className="ia-compose">
        <textarea ref={input} rows={compact ? 1 : 3} aria-label="Your question"
          placeholder="Which products are running low?" value={question}
          maxLength={2000} readOnly={busy} required
          onChange={e => { setQuestion(e.target.value); clear(); }}
          onKeyDown={e => {
            if ((e.ctrlKey || e.metaKey) && e.key === "Enter") e.currentTarget.form?.requestSubmit();
          }} />
        {busy ? <button type="button" onClick={cancel}>Stop waiting</button> :
          <button type="submit" disabled={!question.trim()}>Ask ↗</button>}
      </div>
      {!compact && <div className="ia-examples">
        {examples.map(([label, prompt]) =>
          <button key={label} type="button" disabled={busy}
            onClick={() => { clear(); setQuestion(prompt); input.current?.focus(); }}>{label}</button>)}
      </div>}
    </form>
    {busy && <p role="status">Checking your question…</p>}
    {error && <p role="alert">{error}</p>}
    {reply && <article aria-live="polite">
      <strong>{reply.status === "clarification_required" ? "Clarification needed" : "Answer"}</strong>
      <p>{reply.answer}</p>
      <small>{reply.model_requests} model {reply.model_requests === 1 ? "request" : "requests"} · {reply.evidence.length} database {reply.evidence.length === 1 ? "lookup" : "lookups"}</small>
      {!!reply.routes?.length && <details className="ia-lookup">
        <summary>Model routing · {[...new Set(reply.routes.map(r => r.model))].join(" → ")}</summary>
        <ol className="ia-routes">
          {reply.routes.map((route, index) => <li key={index}>
            <strong>{route.model}</strong> · {route.tier} · {route.source}
            {" · "}{route.calls} provider {route.calls === 1 ? "call" : "calls"}
          </li>)}
        </ol>
      </details>}
      {reply.evidence.map((item, i) => <Lookup evidence={item} key={i} />)}
    </article>}
    {!compact && <footer>Need to record an issue? <a href="/inventory/outbound">Preview and confirm stock issue ↗</a></footer>}
  </section>;
}
