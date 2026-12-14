import { useCallback, useEffect, useState } from "react";
import { Answer, api, ApiError, Doc, DocSummary, Eob, Issue, Line } from "./api";

const STATUSES = ["", "needs_review", "extracted", "approved", "queued", "processing", "failed"];
const STATUS_LABEL: Record<string, string> = {
  needs_review: "Needs review",
  extracted: "Ready to post",
  approved: "Approved",
  queued: "Queued",
  processing: "Processing",
  failed: "Failed",
};

export default function App() {
  const [tab, setTab] = useState<"documents" | "ask">("documents");
  const [reviewer, setReviewer] = useState(localStorage.getItem("reviewer") || "");
  useEffect(() => localStorage.setItem("reviewer", reviewer), [reviewer]);

  return (
    <div className="app">
      <header>
        <h1>EOB review</h1>
        <nav aria-label="Sections">
          <button aria-pressed={tab === "documents"} onClick={() => setTab("documents")}>Documents</button>
          <button aria-pressed={tab === "ask"} onClick={() => setTab("ask")}>Policy assistant</button>
        </nav>
        <label className="reviewer">
          Reviewer
          <input value={reviewer} onChange={(e) => setReviewer(e.target.value)} placeholder="your name" />
        </label>
      </header>
      <main>{tab === "documents" ? <Documents /> : <Ask />}</main>
    </div>
  );
}

function Documents() {
  const [status, setStatus] = useState("");
  const [docs, setDocs] = useState<DocSummary[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [message, setMessage] = useState("");

  const refresh = useCallback(() => api.list(status).then((r) => setDocs(r.documents)), [status]);
  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 3000);
    return () => clearInterval(t);
  }, [refresh]);

  async function onUpload(files: FileList | null) {
    if (!files) return;
    const results = await Promise.allSettled([...files].map((f) => api.upload(f)));
    const ok = results.filter((r) => r.status === "fulfilled").length;
    const dup = results.filter((r) => r.status === "fulfilled" && r.value.duplicate).length;
    setMessage(`${ok} of ${files.length} uploaded${dup ? `, ${dup} already in the system` : ""}`);
    refresh();
  }

  return (
    <div className="split">
      <section className="list" aria-label="Documents">
        <div className="toolbar">
          <label className="upload">
            Upload EOB PDFs
            <input type="file" accept="application/pdf" multiple onChange={(e) => onUpload(e.target.files)} />
          </label>
          <label>
            Status
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              {STATUSES.map((s) => (
                <option key={s} value={s}>{s ? STATUS_LABEL[s] : "All"}</option>
              ))}
            </select>
          </label>
        </div>
        {message && <p role="status">{message}</p>}
        <table>
          <thead>
            <tr><th>File</th><th>Payer</th><th>Status</th><th>Method</th><th>Issues</th><th className="num">Paid</th></tr>
          </thead>
          <tbody>
            {docs.map((d) => (
              <tr key={d.id} className={d.id === selected ? "selected" : ""} onClick={() => setSelected(d.id)}>
                <td><button className="link" onClick={() => setSelected(d.id)}>{d.filename}</button></td>
                <td>{d.payer ?? "-"}</td>
                <td><span className={`badge ${d.status}`}>{STATUS_LABEL[d.status] ?? d.status}</span></td>
                <td>{d.method ?? "-"}</td>
                <td>{d.issues || ""}</td>
                <td className="num">{d.total_paid != null ? d.total_paid.toFixed(2) : "-"}</td>
              </tr>
            ))}
            {docs.length === 0 && <tr><td colSpan={6}>No documents.</td></tr>}
          </tbody>
        </table>
      </section>
      {selected && <Review key={selected} id={selected} onDone={refresh} />}
    </div>
  );
}

const EMPTY_LINE: Line = {
  date_of_service: "", cpt: "", modifier: null, units: 1, billed: 0, allowed: 0,
  deductible: 0, coinsurance: 0, copay: 0, paid: 0, adjustment_codes: [],
};
const EMPTY: Eob = {
  payer_name: "", claim_number: "", patient_name: "", member_id: "", patient_account: "", provider_name: "",
  provider_npi: "", check_number: "", payment_date: "", lines: [{ ...EMPTY_LINE }], total_billed: 0,
  total_allowed: 0, total_paid: 0, total_patient_responsibility: 0,
};
const HEADER: [keyof Eob, string][] = [
  ["payer_name", "Payer"], ["claim_number", "Claim number"], ["patient_name", "Patient"], ["member_id", "Member ID"],
  ["patient_account", "Patient account"], ["provider_name", "Provider"], ["provider_npi", "Provider NPI"],
  ["check_number", "Check / EFT"], ["payment_date", "Payment date"],
];
const TOTALS: [keyof Eob, string][] = [
  ["total_billed", "Total billed"], ["total_allowed", "Total allowed"], ["total_paid", "Total paid"],
  ["total_patient_responsibility", "Patient responsibility"],
];
const LINE_COLS: [keyof Line, string, "text" | "number"][] = [
  ["date_of_service", "Service date", "text"], ["cpt", "CPT", "text"], ["modifier", "Mod", "text"],
  ["units", "Units", "number"], ["billed", "Billed", "number"], ["allowed", "Allowed", "number"],
  ["deductible", "Deductible", "number"], ["coinsurance", "Coinsurance", "number"], ["copay", "Copay", "number"],
  ["paid", "Paid", "number"], ["adjustment_codes", "Codes", "text"],
];

function Review({ id, onDone }: { id: string; onDone: () => void }) {
  const [doc, setDoc] = useState<Doc | null>(null);
  const [eob, setEob] = useState<Eob>(EMPTY);
  const [issues, setIssues] = useState<Issue[]>([]);
  const [note, setNote] = useState("");
  const [result, setResult] = useState("");

  useEffect(() => {
    api.get(id).then((d) => {
      setDoc(d);
      setEob(d.extraction ?? EMPTY);
      setIssues(d.issues);
    });
  }, [id]);

  if (!doc) return <section className="review">Loading...</section>;
  const final = doc.status === "approved";
  const flagged = (field: string) => issues.some((i) => i.field === field || i.field.startsWith(`${field}.`));

  function setLine(i: number, key: keyof Line, raw: string, kind: "text" | "number") {
    const lines = eob.lines.map((ln, j) => {
      if (j !== i) return ln;
      let v: unknown = kind === "number" ? Number(raw) : raw;
      if (key === "adjustment_codes") v = raw.split(/[ ,]+/).filter(Boolean);
      if (key === "modifier") v = raw || null;
      return { ...ln, [key]: v };
    });
    setEob({ ...eob, lines });
  }

  async function save() {
    try {
      const d = await api.review(id, eob, note);
      setDoc(d);
      setIssues([]);
      setResult("Approved for posting.");
      onDone();
    } catch (e) {
      if (e instanceof ApiError && e.status === 422) {
        const detail = e.detail as { issues?: Issue[]; message?: string };
        setIssues(detail.issues ?? []);
        setResult(detail.message ?? "Not valid yet.");
      } else setResult(String(e));
    }
  }

  async function approve() {
    setDoc(await api.approve(id));
    setResult("Approved for posting.");
    onDone();
  }

  return (
    <section className="review" aria-label="Review">
      <div className="doc-head">
        <h2>{doc.filename}</h2>
        <span className={`badge ${doc.status}`}>{STATUS_LABEL[doc.status] ?? doc.status}</span>
        <span className="muted">
          {doc.text_source === "ocr" ? `OCR, confidence ${doc.ocr_confidence}` : "text layer"} · {doc.method ?? "no method"}
        </span>
      </div>
      <div className="review-body">
        {doc.file_purged ? (
          <p className="muted">The file was deleted under the retention policy.</p>
        ) : (
          <div className="preview">
            <img alt={`Page 1 of ${doc.filename}`} src={`/api/documents/${id}/preview.png`} />
            <a href={`/api/documents/${id}/file`} target="_blank" rel="noreferrer">Open the PDF</a>
          </div>
        )}
        <div className="form">
          <details>
            <summary>What the pipeline did</summary>
            <ol>{doc.steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
          </details>
          {issues.length > 0 && (
            <div className="issues" role="alert">
              <strong>Fails {issues.length} business rule{issues.length > 1 ? "s" : ""}</strong>
              <ul>{issues.map((i, k) => <li key={k}><code>{i.field}</code> {i.message}</li>)}</ul>
            </div>
          )}
          <fieldset disabled={final}>
            <div className="grid">
              {HEADER.map(([k, label]) => (
                <label key={k} className={flagged(k) ? "flag" : ""}>
                  {label}
                  <input value={String(eob[k] ?? "")} onChange={(e) => setEob({ ...eob, [k]: e.target.value })} />
                </label>
              ))}
            </div>
            <table className="lines">
              <thead><tr>{LINE_COLS.map(([, l]) => <th key={l}>{l}</th>)}</tr></thead>
              <tbody>
                {eob.lines.map((ln, i) => (
                  <tr key={i}>
                    {LINE_COLS.map(([k, l, kind]) => (
                      <td key={k} className={flagged(`lines[${i}].${k}`) ? "flag" : ""}>
                        <input
                          aria-label={`Line ${i + 1} ${l}`}
                          value={k === "adjustment_codes" ? ln.adjustment_codes.join(" ") : String(ln[k] ?? "")}
                          onChange={(e) => setLine(i, k, e.target.value, kind)}
                        />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            <button type="button" className="secondary" onClick={() => setEob({ ...eob, lines: [...eob.lines, { ...EMPTY_LINE }] })}>
              Add line
            </button>
            <div className="grid">
              {TOTALS.map(([k, label]) => (
                <label key={k} className={flagged(k) ? "flag" : ""}>
                  {label}
                  <input type="number" step="0.01" value={Number(eob[k])}
                    onChange={(e) => setEob({ ...eob, [k]: Number(e.target.value) })} />
                </label>
              ))}
            </div>
            <label>
              Note for the audit log
              <input value={note} onChange={(e) => setNote(e.target.value)} />
            </label>
            <div className="actions">
              {doc.status === "extracted" && <button type="button" onClick={approve}>Approve as extracted</button>}
              <button type="button" onClick={save}>Save and approve</button>
            </div>
          </fieldset>
          {result && <p role="status">{result}</p>}
        </div>
      </div>
    </section>
  );
}

function Ask() {
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [a, setA] = useState<Answer | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      setA(await api.ask(q));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="ask" aria-label="Policy assistant">
      <form onSubmit={submit}>
        <label>
          Ask about payer rules, denial codes or our SOPs
          <textarea value={q} onChange={(e) => setQ(e.target.value)} rows={3} />
        </label>
        <button disabled={busy || !q.trim()}>{busy ? "Searching..." : "Ask"}</button>
      </form>
      {a && (
        <div className="answer">
          <p>{a.answer ?? a.note}</p>
          {a.sources.length > 0 && (
            <ol>
              {a.sources.map((s) => (
                <li key={s.n}>
                  <strong>{s.title}</strong>{s.section && ` › ${s.section}`}
                  <span className="muted"> (similarity {s.similarity.toFixed(2)})</span>
                  <p className="excerpt">{s.excerpt}</p>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </section>
  );
}
