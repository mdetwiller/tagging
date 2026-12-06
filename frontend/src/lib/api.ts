import type {
  AcceptProposalRequest,
  Agreement,
  AllCorrections,
  BulkHighlightsPage,
  BulkOverview,
  BulkState,
  CodeCompletion,
  CodeEdit,
  CodeOut,
  CodeRevision,
  CodeVersion,
  Codebook,
  CodebookVersion,
  DriftResult,
  DriftSpend,
  EmbedResult,
  EmbeddingStatus,
  FamilyNote,
  HighlightHistory,
  HighlightReviewStatus,
  HighlightStatusResult,
  ImportResult,
  JudgmentRequest,
  NewCode,
  Proposal,
  ProposalOutliers,
  ReviewData,
  Row,
  RunOverview,
  RunStarted,
  RunStatus,
  ScoreStarted,
  SpotCheck,
  VersionChange,
} from "./types";

// Fixed: the backend's CORS allows only http://localhost:5176, and there is no Vite proxy.
export const BASE = "http://localhost:8010";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    headers: init?.body && !(init.body instanceof FormData) ? { "content-type": "application/json" } : undefined,
    ...init,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status} ${path}: ${text}`);
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

/** The backend's `detail` from an api error, falling back to the whole message. */
export function errorDetail(err: unknown): string {
  const message = err instanceof Error ? err.message : String(err);
  const brace = message.indexOf("{");
  if (brace >= 0) {
    try {
      const body = JSON.parse(message.slice(brace));
      if (typeof body.detail === "string") return body.detail;
      if (typeof body.detail?.message === "string") return body.detail.message;
      if (Array.isArray(body.detail)) {
        return body.detail
          .map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc ?? []).slice(1).join(".")}: ${d.msg ?? ""}`)
          .join("; ");
      }
    } catch {
      // Not JSON; show the raw message.
    }
  }
  return message;
}

/** The HTTP status at the start of an api error message, or null. */
export function errorStatus(err: unknown): number | null {
  const match = err instanceof Error ? /^(\d{3}) /.exec(err.message) : null;
  return match ? Number(match[1]) : null;
}

export const api = {
  importCodebook: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<ImportResult>("/codebooks/import", { method: "POST", body: form });
  },
  currentCodebook: () => request<Codebook>("/codebooks/current"),
  addCode: (body: NewCode) => request<CodeOut>("/codes", { method: "POST", body: JSON.stringify(body) }),
  versions: () => request<CodebookVersion[]>("/codebook_versions"),
  saveVersion: (name: string) =>
    request<CodebookVersion>("/codebook_versions", { method: "POST", body: JSON.stringify({ name }) }),
  versionDiff: (id: number) => request<VersionChange[]>(`/codebook_versions/${id}/diff`),
  restoreVersion: (id: number) =>
    request<{ saved_version_id: number; changed_codes: number }>(`/codebook_versions/${id}/restore`, {
      method: "POST",
    }),
  editCode: (id: number, changes: CodeEdit) =>
    request<CodeOut>(`/codes/${id}`, { method: "PATCH", body: JSON.stringify(changes) }),
  codeRevisions: (id: number) => request<CodeRevision[]>(`/codes/${id}/revisions`),
  /** The code's versions, oldest first. */
  codeVersions: (id: number) => request<CodeVersion[]>(`/codes/${id}/versions`),
  /** The researcher's own verdicts on a highlight for the code, oldest first. */
  highlightHistory: (codeId: number, highlightId: number) =>
    request<HighlightHistory>(`/codes/${codeId}/highlights/${highlightId}/history`),
  familyNote: (id: number) => request<FamilyNote>(`/codes/${id}/note`),
  /** `baseUpdatedAt` is the `updated_at` the text was based on; a newer note gives a 409. */
  saveFamilyNote: (id: number, text: string, baseUpdatedAt: string | null) =>
    request<FamilyNote>(`/codes/${id}/note`, {
      method: "PUT",
      body: JSON.stringify({ text, base_updated_at: baseUpdatedAt }),
    }),

  embeddingStatus: () => request<EmbeddingStatus>("/embeddings/status"),
  embed: () => request<EmbedResult>("/embeddings", { method: "POST", body: JSON.stringify({ confirm: true }) }),

  /** No code: an all-codes sample run. With a code: find more; `rescoreSample` reruns the code's
   * current sample; `sample` draws a fresh one-code sample. */
  startRun: (codeId?: number, rescoreSample = false, sample = false) =>
    request<RunStarted>("/runs", {
      method: "POST",
      body: JSON.stringify(
        codeId === undefined
          ? {}
          : rescoreSample
            ? { code_id: codeId, rescore_sample: true }
            : sample
              ? { code_id: codeId, sample: true }
              : { code_id: codeId }
      ),
    }),
  latestRun: () => request<RunStatus>("/runs/latest"),
  runsOverview: () => request<RunOverview>("/runs/overview"),
  getRun: (id: number) => request<RunStatus>(`/runs/${id}`),
  /** Asks Jev about the code for every highlight with no verdict; 409 unless unlocked, or when
   * the code already has a current bulk run. */
  startBulk: (codeId: number) =>
    request<RunStarted>("/runs", { method: "POST", body: JSON.stringify({ code_id: codeId, bulk: true }) }),
  /** Stops a running bulk run after its current batch; it may still end "done". */
  cancelRun: (runId: number) => request<RunStarted>(`/runs/${runId}/cancel`, { method: "POST" }),
  /** Restarts an interrupted bulk run, asking only what it has not answered. */
  resumeRun: (runId: number) => request<RunStarted>(`/runs/${runId}/resume`, { method: "POST" }),

  bulkState: (codeId: number) => request<BulkState>(`/codes/${codeId}/bulk`),
  bulkOverview: () => request<BulkOverview>("/bulk/overview"),
  bulkHighlights: (codeId: number, page: number) =>
    request<BulkHighlightsPage>(`/codes/${codeId}/bulk/highlights?page=${page}`),
  /** The code's corrections as review rows, newest verdict first. */
  bulkCorrections: (codeId: number) => request<{ rows: Row[] }>(`/codes/${codeId}/bulk/corrections`),
  /** Corrections of every complete code that has any, grouped by code. */
  allCorrections: () => request<AllCorrections>("/bulk/corrections"),
  spotCheck: (codeId: number) => request<SpotCheck>(`/codes/${codeId}/bulk/spot_check`),
  /** Leave `spotCheckIds` empty when no spot-check was done. */
  markComplete: (codeId: number, note: string | null, spotCheckIds: number[]) =>
    request<CodeCompletion>(`/codes/${codeId}/complete`, {
      method: "POST",
      body: JSON.stringify({ note, spot_check_ids: spotCheckIds }),
    }),
  reopenCode: (codeId: number) => request<CodeCompletion>(`/codes/${codeId}/reopen`, { method: "POST" }),
  dismissFlag: (codeId: number) => request<CodeCompletion>(`/codes/${codeId}/flag/dismiss`, { method: "POST" }),

  review: (codeId: number) => request<ReviewData>(`/codes/${codeId}/review`),
  agreement: (codeId: number) => request<Agreement>(`/codes/${codeId}/agreement`),
  judge: (body: JudgmentRequest) =>
    request<{ written: number }>("/judgments", { method: "POST", body: JSON.stringify(body) }),
  /** Starring also accepts the highlight for the code; unstarring keeps the accept. */
  star: (codeId: number, highlightId: number, starred: boolean) =>
    request<{ highlight_id: number; code_id: number; starred: boolean }>("/stars", {
      method: "POST",
      body: JSON.stringify({ code_id: codeId, highlight_id: highlightId, starred }),
    }),
  setFacilitator: (highlightIds: number[], facilitator: boolean) =>
    request<{ changed: number; facilitator: boolean }>("/facilitator", {
      method: "POST",
      body: JSON.stringify({ highlight_ids: highlightIds, facilitator }),
    }),
  setHighlightStatus: (highlightIds: number[], status: HighlightReviewStatus) =>
    request<HighlightStatusResult>("/highlight_status", {
      method: "POST",
      body: JSON.stringify({ highlight_ids: highlightIds, status }),
    }),

  /** Drafts a drift proposal (a paid OpenAI call, capped per day), or returns the open one. */
  drift: (codeId: number, sessionJudgments: number) =>
    request<DriftResult>(`/codes/${codeId}/drift`, {
      method: "POST",
      body: JSON.stringify({ session_judgments: sessionJudgments }),
    }),
  proposals: (codeId: number) => request<Proposal[]>(`/codes/${codeId}/proposals`),
  driftSpend: () => request<DriftSpend>("/drift/spend"),
  /** "Test with Jev": starts scoring in the background; poll `proposal(id)`. */
  scoreProposal: (id: number) => request<ScoreStarted>(`/proposals/${id}/score`, { method: "POST" }),
  proposal: (id: number) => request<Proposal>(`/proposals/${id}`),
  /** After "Test with Jev": the judged highlights still wrong and newly wrong. */
  proposalOutliers: (id: number) => request<ProposalOutliers>(`/proposals/${id}/outliers`),
  /** The proposal's disagreements as review rows with the current verdict, in the proposal's order. */
  proposalDisagreements: (id: number) => request<{ rows: Row[] }>(`/proposals/${id}/disagreements`),
  acceptProposal: (id: number, body: AcceptProposalRequest) =>
    request<Proposal>(`/proposals/${id}/accept`, { method: "POST", body: JSON.stringify(body) }),
  dismissProposal: (id: number) => request<Proposal>(`/proposals/${id}/dismiss`, { method: "POST" }),
  rollbackProposal: (id: number) => request<Proposal>(`/proposals/${id}/rollback`, { method: "POST" }),

  exportUrl: () => `${BASE}/export`,
};
