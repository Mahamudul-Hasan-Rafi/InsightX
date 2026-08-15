/**
 * useDatasources — the ONE way to read the datasource list.
 *
 * WHY THIS HOOK EXISTS (it is not just tidiness — it fixes a real crash):
 *
 * SWR keys its global cache by the SERIALIZED KEY ALONE. The fetcher is not
 * part of cache identity. So two components subscribing to the same URL with
 * different fetchers do not get their own entries — they FIGHT over one, and
 * whichever fetched last decides what shape the other one reads.
 *
 * That is exactly what happened here. `GET /api/v1/datasources` returns the
 * envelope `{ data: [...], count: n }` (DatasourceListResponse). Three
 * components subscribed to `getDatasources`:
 *
 *   - datasource/page.tsx      unwrapped it   → cached a DatasourceRecord[]
 *   - insight/page.tsx         did not        → cached a { data, count }
 *   - GlossaryTermModal.tsx    did not        → cached a { data, count }
 *
 * Navigating /insight → /datasource (e.g. clicking a schema-drift
 * notification, which is a client-side router.push and therefore PRESERVES
 * the cache) handed the datasource page an OBJECT where it expected an ARRAY,
 * synchronously, with isLoading already false. The deep-link effect then did
 * `datasources.find(...)` and threw "datasources.find is not a function",
 * taking down the whole page.
 *
 * It also explains why the crash looked so selective: `.length` on an object
 * is `undefined`, so the list's `=== 0` / `> 0` branches were both false and
 * simply rendered nothing until revalidation. `.find()` was the only call
 * that actually required the value to BE an array.
 *
 * Centralising the key and the fetcher here makes the mismatch
 * unrepresentable rather than merely fixed once — there is no second fetcher
 * left to disagree with.
 */
import useSWR, { type SWRConfiguration } from "swr";

import { getDatasources } from "@/config/url.config";
import { get } from "@/lib/utils/fetch.utils";
import type {
  DatasourceListResponse,
  DatasourceRecord,
} from "@/lib/types/interface/features/datasource.interface";

/**
 * Unwraps the envelope and hard-guarantees an array.
 *
 * The Array.isArray check is deliberate belt-and-braces: a browser still
 * holding a cache entry written by a PREVIOUS bundle (mid-deploy, or an open
 * tab across a release) would otherwise reintroduce the exact crash this hook
 * exists to remove. Degrading to [] is always safe — the list simply looks
 * empty for the few hundred ms until revalidation lands.
 */
function toDatasourceArray(payload: unknown): DatasourceRecord[] {
  if (Array.isArray(payload)) return payload as DatasourceRecord[];
  const data = (payload as DatasourceListResponse | undefined)?.data;
  return Array.isArray(data) ? data : [];
}

async function fetchDatasources(url: string): Promise<DatasourceRecord[]> {
  return toDatasourceArray(await get<DatasourceListResponse>(url));
}

export interface UseDatasourcesOptions extends SWRConfiguration<DatasourceRecord[]> {
  /**
   * Only return datasources whose last connection test succeeded.
   *
   * The chat source picker and the glossary term modal both want this — a
   * term or a query scoped to a broken connection has no schema worth
   * referencing yet. The datasource management page wants the opposite: it
   * must show failed connections precisely so they can be fixed.
   */
  connectedOnly?: boolean;
}

export function useDatasources(options: UseDatasourcesOptions = {}) {
  const { connectedOnly = false, ...swrConfig } = options;

  const { data, error, isLoading, mutate } = useSWR<DatasourceRecord[]>(
    getDatasources,
    fetchDatasources,
    swrConfig,
  );

  // `data ?? []` alone would not be enough — see toDatasourceArray's note
  // about cache entries surviving a deploy. Re-guarding here costs nothing.
  const all = toDatasourceArray(data);
  const datasources = connectedOnly
    ? all.filter((d) => d.last_test_status === "success")
    : all;

  return { datasources, error, isLoading, mutate };
}
