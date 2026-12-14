export type Line = {
  date_of_service: string;
  cpt: string;
  modifier: string | null;
  units: number;
  billed: number;
  allowed: number;
  deductible: number;
  coinsurance: number;
  copay: number;
  paid: number;
  adjustment_codes: string[];
};

export type Eob = {
  payer_name: string;
  claim_number: string;
  patient_name: string;
  member_id: string;
  patient_account: string;
  provider_name: string;
  provider_npi: string;
  check_number: string;
  payment_date: string;
  lines: Line[];
  total_billed: number;
  total_allowed: number;
  total_paid: number;
  total_patient_responsibility: number;
};

export type Issue = { field: string; rule: string; message: string };

export type DocSummary = {
  id: string;
  filename: string;
  status: string;
  method: string | null;
  layout: string | null;
  payer: string | null;
  total_paid: number | null;
  issues: number;
  updated_at: string;
};

export type Doc = DocSummary & {
  text_source: string | null;
  ocr_confidence: number | null;
  extraction: Eob | null;
  issues: Issue[];
  steps: string[];
  file_purged: boolean;
};

export type Answer = {
  answer: string | null;
  abstained: boolean;
  note?: string;
  sources: { n: number; title: string; section: string; excerpt: string; similarity: number }[];
};

export class ApiError extends Error {
  constructor(public status: number, public detail: unknown) {
    super(typeof detail === "string" ? detail : `HTTP ${status}`);
  }
}

function headers(): Record<string, string> {
  return { "X-User": localStorage.getItem("reviewer") || "reviewer" };
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`/api${path}`, { ...init, headers: { ...headers(), ...(init.headers || {}) } });
  const body = res.headers.get("content-type")?.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new ApiError(res.status, (body as { detail?: unknown })?.detail ?? body);
  return body as T;
}

export const api = {
  list: (status?: string) => call<{ documents: DocSummary[] }>(`/documents${status ? `?status=${status}` : ""}`),
  get: (id: string) => call<Doc>(`/documents/${id}`),
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return call<DocSummary & { duplicate: boolean }>("/documents", { method: "POST", body: form });
  },
  approve: (id: string) => call<Doc>(`/documents/${id}/approve`, { method: "POST" }),
  review: (id: string, eob: Eob, note: string) =>
    call<Doc>(`/documents/${id}/review`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ eob, note }),
    }),
  ask: (question: string) =>
    call<Answer>("/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    }),
};
