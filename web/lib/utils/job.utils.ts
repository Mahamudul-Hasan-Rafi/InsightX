/**
 * web/lib/utils/job.utils.ts
 *
 * Client half of the backend's 202-plus-polling pattern (app/core/async_jobs.py).
 *
 * WHY THIS EXISTS
 * ───────────────
 * Schema Discovery and code-domain indexing used to run inside their own HTTP
 * request, so the browser had to hold a connection open for the whole run.
 * There is no good value for that wait: 20s (the default) aborted every run,
 * and the 15- and 10-minute overrides that replaced it still capped a run the
 * server would have finished — while occupying one of the browser's few
 * per-origin connections for the duration.
 *
 * Those endpoints now return 202 with a job id. `pollJob` turns that id back
 * into the same promise-of-a-result the caller had before, so a call site keeps
 * its existing success and error handling and only its first two lines change:
 *
 *     const { job_id } = await startRun({ schema_name: schema });
 *     const result = await pollJob<Result>(id => jobUrl(ds, id), job_id, setLine);
 *     // ...everything downstream unchanged
 *
 * Each poll is a small GET on the DEFAULT 20s client timeout — that ceiling now
 * applies to one status read rather than to the whole run, which is the entire
 * point of the restructure.
 */
import { get } from "@/lib/utils/fetch.utils";

/** 202 body from a start endpoint. */
export interface JobAccepted {
  job_id: string;
  status: string;
  /** True when an identical run was already in flight and was handed back. */
  reused: boolean;
}

export type JobState = "queued" | "running" | "succeeded" | "failed";

/** Mirrors app/core/async_jobs.py::JobStatus. */
export interface JobStatus<TResult> {
  job_id: string;
  job_type: string;
  datasource_id: string;
  schema_name: string;
  status: JobState;
  /** Short human line for display only — never parsed. */
  progress: string | null;
  /** The summary the endpoint used to return synchronously. */
  result: TResult | null;
  error: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  terminal: boolean;
}

export interface PollJobOptions {
  /** Gap between status reads. Default 2.5s. */
  intervalMs?: number;
  /**
   * Runaway guard, NOT an expected duration — the whole point here is that a
   * run has no deadline. Reaching it means the job is still going; the message
   * says exactly that rather than claiming failure, because the server may
   * well finish it after we stop watching. Default 2 hours.
   */
  ceilingMs?: number;
  /**
   * Consecutive failed status reads to absorb before giving up. A redeploy or
   * a brief network blip must not throw away a run that is still going on the
   * server. Default 5 (so ~12s of unreachability at the default interval).
   */
  tolerateErrors?: number;
}

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/**
 * Poll a job until it reaches a terminal state.
 *
 * Resolves with the job's `result` on success. Rejects with the job's `error`
 * on failure, so a caller's existing `catch` reports the server's reason
 * unchanged.
 */
export async function pollJob<TResult>(
  urlFor: (jobId: string) => string,
  jobId: string,
  onProgress?: (line: string | null) => void,
  options: PollJobOptions = {},
): Promise<TResult> {
  const {
    intervalMs = 2_500,
    ceilingMs = 2 * 60 * 60 * 1000,
    tolerateErrors = 5,
  } = options;

  const startedAt = Date.now();
  let consecutiveErrors = 0;

  for (;;) {
    let job: JobStatus<TResult>;
    try {
      job = await get<JobStatus<TResult>>(urlFor(jobId));
      consecutiveErrors = 0;
    } catch (exc) {
      // Keep waiting through a transient failure: the run itself is server-side
      // and unaffected by our inability to read its status for a few seconds.
      consecutiveErrors += 1;
      if (consecutiveErrors > tolerateErrors) {
        const why = exc instanceof Error ? exc.message : "unknown error";
        throw new Error(
          `Lost contact with the server while this run was in progress (${why}). ` +
            `It may still be running — reload to pick it up.`,
        );
      }
      await sleep(intervalMs);
      continue;
    }

    onProgress?.(job.progress);

    if (job.status === "succeeded") {
      // A succeeded job always carries a result; the cast documents that the
      // null in the type is only there for the non-terminal states.
      return job.result as TResult;
    }
    if (job.status === "failed") {
      throw new Error(job.error || "The run failed. See server logs for details.");
    }

    if (Date.now() - startedAt > ceilingMs) {
      throw new Error(
        "This run is taking unusually long and is no longer being watched. " +
          "It is probably still going on the server — reload this tab to check.",
      );
    }

    await sleep(intervalMs);
  }
}
