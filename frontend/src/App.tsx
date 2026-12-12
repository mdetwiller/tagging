import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, errorDetail, errorStatus, UNAUTHORIZED_EVENT } from "./lib/api";
import { clearSignIn, readTester, readToken, saveSignIn, type Tester } from "./lib/storage";
import type { BulkOverview, Codebook, CodeOut, DriftSpend, EmbeddingStatus, Proposal, RunOverview } from "./lib/types";
import { useRun } from "./lib/useRun";
import { useActivityPings } from "./lib/activity";
import SetupPanel from "./components/SetupPanel";
import RunControls from "./components/RunControls";
import CodeList from "./components/CodeList";
import ReviewPane from "./components/ReviewPane";
import GettingStarted from "./components/GettingStarted";
import AccessCode from "./components/AccessCode";
import type { DriftState } from "./components/ProposalPanel";

function findCode(codes: CodeOut[], id: number | null): CodeOut | null {
  if (id === null) return null;
  for (const code of codes) {
    if (code.id === id) return code;
    const child = code.children.find((c) => c.id === id);
    if (child) return child;
  }
  return null;
}

export default function App() {
  // undefined until GET /health answers; a backend that can't be reached is treated as local, so
  // the workspace shows its usual load errors.
  const [hosted, setHosted] = useState<boolean | undefined>(undefined);
  const [tester, setTester] = useState<Tester | null>(() => (readToken() ? readTester() : null));

  useEffect(() => {
    api.health().then(
      (h) => {
        // A local backend never signs anyone in, so a leftover sign-in must not scope keys.
        if (!h.hosted) {
          clearSignIn();
          setTester(null);
        }
        setHosted(h.hosted);
      },
      () => setHosted(false)
    );
    const onUnauthorized = () => setTester(null);
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, []);

  // Keeps the stored label current; a stale token comes back 401, which signs out.
  useEffect(() => {
    if (!hosted) return;
    const token = readToken();
    if (!token) return;
    api.me().then(
      (me) => {
        if (readToken() !== token) return;
        saveSignIn(token, me);
        setTester((prev) => (prev?.id === me.id && prev.label === me.label ? prev : me));
      },
      () => undefined
    );
  }, [hosted]);

  const signOut = useCallback(() => {
    clearSignIn();
    setTester(null);
  }, []);

  if (hosted === undefined) return null;
  if (hosted && !tester) return <AccessCode onSignedIn={setTester} />;
  return <Workspace key={hosted && tester ? tester.id : "local"} tester={hosted ? tester : null} onSignOut={signOut} />;
}

interface WorkspaceProps {
  /** The signed-in tester in hosted mode; null locally. */
  tester: Tester | null;
  onSignOut: () => void;
}

function Workspace({ tester, onSignOut }: WorkspaceProps) {
  const hosted = tester !== null;
  useActivityPings(hosted);
  const [exportError, setExportError] = useState<string | null>(null);
  // undefined while loading; null when no codebook has been imported.
  const [codebook, setCodebook] = useState<Codebook | null | undefined>(undefined);
  const [embedding, setEmbedding] = useState<EmbeddingStatus | null>(null);
  const [selectedCodeId, setSelectedCodeId] = useState<number | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [runsFinished, setRunsFinished] = useState(0);
  const onRunFinished = useCallback(() => setRunsFinished((n) => n + 1), []);
  const { run, error: runError, start: startRun, startBulk, resume: resumeBulk, refresh: refreshRun } = useRun(onRunFinished);
  const [overview, setOverview] = useState<RunOverview | null>(null);
  const [bulkOverview, setBulkOverview] = useState<BulkOverview | null>(null);
  // The code whose corrections list the code list's flag or tray asked for, numbered per click.
  const [correctionsOpen, setCorrectionsOpen] = useState<{ codeId: number; seq: number } | null>(null);
  const [judgmentsChanged, setJudgmentsChanged] = useState(0);
  const onJudgmentsChanged = useCallback(() => setJudgmentsChanged((n) => n + 1), []);

  // Drift proposals by code id, newest first. Only codes whose proposals have been fetched have
  // an entry; each fetch is numbered so an older response can't overwrite a newer one.
  const [proposals, setProposals] = useState<Record<number, Proposal[]>>({});
  const proposalRequests = useRef<Record<number, number>>({});
  const [driftStates, setDriftStates] = useState<Record<number, DriftState>>({});
  const drafting = useRef(new Set<number>());
  const [spend, setSpend] = useState<DriftSpend | null>(null);

  const refreshProposals = useCallback((codeId: number): Promise<void> => {
    const request = (proposalRequests.current[codeId] ?? 0) + 1;
    proposalRequests.current[codeId] = request;
    return api.proposals(codeId).then(
      (list) => {
        if (proposalRequests.current[codeId] === request) setProposals((prev) => ({ ...prev, [codeId]: list }));
      },
      // One code's proposals failing to load is not a backend outage; the code just shows none.
      (err) => console.warn(`Could not load proposals for code ${codeId}: ${errorDetail(err)}`)
    );
  }, []);

  const onProposalUpdated = useCallback((proposal: Proposal) => {
    setProposals((prev) => {
      const list = prev[proposal.code_id];
      if (!list) return prev;
      return { ...prev, [proposal.code_id]: list.map((p) => (p.id === proposal.id ? proposal : p)) };
    });
  }, []);

  const refreshSpend = useCallback(() => {
    api.driftSpend().then(setSpend, (err) => setLoadError(errorDetail(err)));
  }, []);

  // The drift check, run only by "Check for drift" (never by leaving a code): fire-and-forget,
  // at most one in flight per code, so a double click can't draft twice. Its outcome shows in
  // that code's review view.
  const onSessionEnd = useCallback(
    (codeId: number, judgments: number, rewrite = false) => {
      if (drafting.current.has(codeId)) return;
      drafting.current.add(codeId);
      setDriftStates((prev) => ({ ...prev, [codeId]: { kind: "drafting", rewrite } }));
      const settle = (state: DriftState | null) =>
        setDriftStates((prev) => {
          const next = { ...prev };
          if (state) next[codeId] = state;
          else delete next[codeId];
          return next;
        });
      api
        .drift(codeId, judgments, rewrite)
        .then(
          (result) =>
            settle(
              !("id" in result)
                ? { kind: "no_disagreement" }
                : result.status === "no_change"
                  ? { kind: "no_change", reason: result.rationale }
                  : null
            ),
          (err) => settle({ kind: "error", message: errorDetail(err) })
        )
        .finally(() => {
          drafting.current.delete(codeId);
          refreshProposals(codeId);
          refreshSpend();
        });
    },
    [refreshProposals, refreshSpend]
  );

  const refreshCodebook = useCallback(async () => {
    try {
      setCodebook(await api.currentCodebook());
    } catch (err) {
      if (errorStatus(err) === 404) setCodebook(null);
      else setLoadError(errorDetail(err));
    }
  }, []);

  const refreshEmbedding = useCallback(async () => {
    try {
      setEmbedding(await api.embeddingStatus());
    } catch (err) {
      setLoadError(errorDetail(err));
    }
  }, []);

  const refreshAll = useCallback(async () => {
    await Promise.all([refreshCodebook(), refreshEmbedding()]);
  }, [refreshCodebook, refreshEmbedding]);

  useEffect(() => {
    api.currentCodebook().then(setCodebook, (err) => {
      if (errorStatus(err) === 404) setCodebook(null);
      else setLoadError(errorDetail(err));
    });
    api.embeddingStatus().then(setEmbedding, (err) => setLoadError(errorDetail(err)));
  }, []);

  useEffect(() => {
    api.runsOverview().then(setOverview, (err) => setLoadError(errorDetail(err)));
  }, [runsFinished]);

  // Only the newest overview request may set it, so a slow older response can't overwrite it.
  const bulkOverviewRequest = useRef(0);
  const refreshBulkOverview = useCallback(() => {
    const request = ++bulkOverviewRequest.current;
    api.bulkOverview().then(
      (o) => {
        if (request === bulkOverviewRequest.current) setBulkOverview(o);
      },
      (err) => setLoadError(errorDetail(err))
    );
  }, []);

  // Runs, verdicts (corrections) and edits (stale, reopened) all change it.
  useEffect(() => {
    refreshBulkOverview();
  }, [refreshBulkOverview, runsFinished, judgmentsChanged, codebook]);

  // Getting started: shown by itself only before any work (see showGettingStarted), or on request
  // from Researcher setup. Opening a code or starting the sample puts it away for this page load.
  const [gettingStartedDismissed, setGettingStartedDismissed] = useState(false);
  const [gettingStartedForced, setGettingStartedForced] = useState(false);
  const leaveGettingStarted = useCallback(() => {
    setGettingStartedDismissed(true);
    setGettingStartedForced(false);
  }, []);
  const [researcherOpen, setResearcherOpen] = useState(false);

  const selectCode = useCallback((codeId: number) => {
    leaveGettingStarted();
    setSelectedCodeId(codeId);
    setCorrectionsOpen(null);
  }, [leaveGettingStarted]);
  const openCorrections = useCallback((codeId: number) => {
    leaveGettingStarted();
    setSelectedCodeId(codeId);
    setCorrectionsOpen((prev) => ({ codeId, seq: (prev?.seq ?? 0) + 1 }));
  }, [leaveGettingStarted]);

  useEffect(() => {
    refreshSpend();
  }, [refreshSpend]);

  // Every code's proposals once per set of codes; later fetches are per code.
  const codeIdsKey = useMemo(
    () => (codebook ? codebook.codes.flatMap((c) => [c, ...c.children]).map((c) => c.id).join(",") : ""),
    [codebook]
  );
  useEffect(() => {
    if (codeIdsKey === "") return;
    for (const id of codeIdsKey.split(",").map(Number)) refreshProposals(id);
  }, [codeIdsKey, refreshProposals]);

  const onProposalDecided = useCallback(
    async (codeId: number) => {
      await Promise.all([refreshAll(), refreshProposals(codeId), refreshRun()]);
    },
    [refreshAll, refreshProposals, refreshRun]
  );

  const startSample = useCallback(() => startRun(), [startRun]);

  const setupIncomplete =
    codebook === null || (embedding !== null && embedding.highlights_embedded < embedding.highlights_total);
  // With no codebook there is nothing for a tester to do, so the researcher tools open themselves.
  if (codebook === null && !researcherOpen) setResearcherOpen(true);
  const selected = codebook ? findCode(codebook.codes, selectedCodeId) : null;
  const codeNames = useMemo(
    () =>
      Object.fromEntries(
        (codebook ? codebook.codes.flatMap((c) => [c, ...c.children]) : []).map((c) => [c.id, c.name])
      ) as Record<number, string>,
    [codebook]
  );
  // Never over existing work: no verdicts on this codebook, and no sample or find-more run for
  // any of its codes (a running all-codes sample counts, though the overview lists it only once done).
  const noWorkYet = useMemo(() => {
    if (!codebook || overview === null || codebook.human_judgments > 0) return false;
    const runningSample =
      run?.status === "running" && run.summary?.kind === "sample" && run.summary.code_id == null;
    if (runningSample) return false;
    return !codebook.codes
      .flatMap((c) => [c, ...c.children])
      .some((c) => overview.samples[String(c.id)] || overview.find_more[String(c.id)]);
  }, [codebook, overview, run]);
  const showGettingStarted = codebook && (gettingStartedForced || (noWorkYet && !gettingStartedDismissed));
  const activeCodes = useMemo(
    () => (codebook ? codebook.codes.flatMap((c) => [c, ...c.children]).filter((c) => c.status === "ACTIVE") : []),
    [codebook]
  );

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="app-header">
          <h1>Tagging</h1>
          <button
            className="link export-link"
            onClick={() => {
              setExportError(null);
              api.downloadExport().catch((err) => setExportError(errorDetail(err)));
            }}
          >
            Export
          </button>
        </div>
        {exportError && <p className="error">Export failed: {exportError}</p>}
        {loadError && <p className="error">Could not reach the backend: {loadError}</p>}
        <RunControls run={run} pollError={runError} codeNames={codeNames} />
        {codebook === undefined && <p className="muted">Loading codebook…</p>}
        {codebook && (
          <CodeList
            codebook={codebook}
            selectedCodeId={selectedCodeId}
            onSelect={selectCode}
            onEdited={refreshAll}
            bulkOverview={bulkOverview}
            onOpenCorrections={openCorrections}
          />
        )}
        {hosted ? (
          <div className="tester-line">
            <span>{tester.label}</span>
            <button className="link" onClick={onSignOut}>
              Sign out
            </button>
          </div>
        ) : (
          <div className="researcher">
            <button
              className="link researcher-toggle"
              aria-expanded={researcherOpen}
              onClick={() => setResearcherOpen((o) => !o)}
            >
              Researcher setup
            </button>
            {researcherOpen && (
              <>
                <SetupPanel
                  codebook={codebook ?? null}
                  embedding={embedding}
                  onChanged={refreshAll}
                  onClose={setupIncomplete ? null : () => setResearcherOpen(false)}
                />
                {spend && (
                  <p className="muted drift-spend">
                    Drift tokens today: {spend.today_tokens.toLocaleString()} of {spend.cap_tokens.toLocaleString()}
                  </p>
                )}
                {codebook && (
                  <button
                    className="link"
                    onClick={() => {
                      setGettingStartedForced(true);
                      setSelectedCodeId(null);
                    }}
                  >
                    Show Getting started
                  </button>
                )}
              </>
            )}
          </div>
        )}
      </aside>
      <main className="main">
        {showGettingStarted ? (
          <GettingStarted
            codebook={codebook}
            sampleSize={overview?.sample_size ?? null}
            running={run?.status === "running"}
            onChanged={refreshAll}
            onStartSample={startSample}
            onStarted={leaveGettingStarted}
          />
        ) : selected && codebook ? (
          <ReviewPane
            key={selected.id}
            codeId={selected.id}
            codebook={codebook}
            activeCodes={activeCodes}
            refreshKey={runsFinished}
            run={run}
            onStartRun={startRun}
            onStartBulk={startBulk}
            onResumeBulk={resumeBulk}
            overview={bulkOverview?.[String(selected.id)]}
            onEdited={refreshAll}
            onChanged={onJudgmentsChanged}
            onSessionEnd={onSessionEnd}
            proposals={proposals[selected.id]}
            drift={driftStates[selected.id]}
            onProposalUpdated={onProposalUpdated}
            onProposalsRefresh={refreshProposals}
            onProposalDecided={onProposalDecided}
            onBulkChanged={refreshBulkOverview}
            correctionsSeq={correctionsOpen?.codeId === selected.id ? correctionsOpen.seq : 0}
          />
        ) : (
          <p className="placeholder">{hosted && codebook === null ? "This workspace has no codebook yet" : "Select a code"}</p>
        )}
      </main>
    </div>
  );
}
