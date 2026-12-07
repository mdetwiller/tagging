import { useCallback, useEffect, useState } from "react";
import { api, errorDetail, errorStatus } from "./api";
import type { RunStatus } from "./types";

const POLL_MS = 2000;

/** The newest run (loaded on mount), polled while it runs. Only one run can run at a time, so
 * the sample button, "Find more" and bulk tagging hand their new or resumed run to this hook. */
export function useRun(onFinished: () => void) {
  const [run, setRun] = useState<RunStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.latestRun().then(setRun, (err) => {
      if (errorStatus(err) !== 404) setError(errorDetail(err));
    });
  }, []);

  const runId = run?.id;
  const running = run?.status === "running";
  useEffect(() => {
    if (runId === undefined || !running) return;
    let cancelled = false;
    const timer = setInterval(() => {
      api.getRun(runId).then(
        (next) => {
          if (cancelled) return;
          setRun(next);
          setError(null);
          if (next.status !== "running") onFinished();
        },
        (err) => {
          if (!cancelled) setError(errorDetail(err));
        }
      );
    }, POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [runId, running, onFinished]);

  /** Starts a sample run (no code), a find-more run, (rescoreSample) a rerun of the code's
   * current sample, or (sample) a fresh sample for that code only; throws the api error (e.g. a 409). */
  const start = useCallback(async (codeId?: number, rescoreSample = false, sample = false) => {
    const { run_id } = await api.startRun(codeId, rescoreSample, sample);
    setRun(await api.getRun(run_id));
  }, []);

  /** Starts a bulk run for the code; throws the api error (e.g. a 409 while locked). */
  const startBulk = useCallback(async (codeId: number) => {
    const { run_id } = await api.startBulk(codeId);
    setRun(await api.getRun(run_id));
  }, []);

  /** Loads the newest run, for one started elsewhere (the rerun after accepting a proposal). */
  const refresh = useCallback(async () => {
    try {
      setRun(await api.latestRun());
    } catch (err) {
      if (errorStatus(err) !== 404) setError(errorDetail(err));
    }
  }, []);

  /** Resumes an interrupted bulk run on the same row; throws the api error. */
  const resume = useCallback(async (runId: number) => {
    await api.resumeRun(runId);
    setRun(await api.getRun(runId));
  }, []);

  return { run, error, start, startBulk, resume, refresh };
}
