/**
 * useCodeLookups — the ONE way to read declared lookup tables and the live
 * table options they are declared from (migration 0026).
 *
 * Both keys are read from more than one component — the Code Annotations tab
 * (declare form + cards) and the schema browser (the "Lookup" badge and the
 * Data sub-tab, which exists only for declared tables). SWR caches by the KEY
 * alone, so two fetchers for one URL would fight over one entry (see
 * useDatasources.ts for the crash that rule came from). Owning key + fetcher
 * here makes that unrepresentable.
 */
import useSWR from "swr";

import { getCodeLookupSources, getCodeLookupTableOptions } from "@/config/url.config";
import { get } from "@/lib/utils/fetch.utils";
import type {
  CodeLookupSource,
  TableOption,
  TableOptionsResult,
} from "@/lib/types/interface/features/codeDomain.interface";

async function fetchSources(url: string): Promise<CodeLookupSource[]> {
  const data = await get<CodeLookupSource[]>(url);
  return Array.isArray(data) ? data : [];
}

async function fetchTableOptions(url: string): Promise<TableOption[]> {
  const data = await get<TableOptionsResult>(url);
  return Array.isArray(data?.tables) ? data.tables : [];
}

/** Declared lookup tables of one schema. Pass null ids to skip the fetch. */
export function useCodeLookupSources(datasourceId: string | null, schema: string | null) {
  const key = datasourceId && schema ? getCodeLookupSources(datasourceId, schema) : null;
  const { data, error, isLoading, mutate } = useSWR<CodeLookupSource[]>(key, fetchSources);
  const sources = Array.isArray(data) ? data : [];
  /** The declaration for one table (case-insensitive), or undefined. */
  const findByTable = (table: string) =>
    sources.find((s) => s.table_name.toUpperCase() === table.toUpperCase());
  return { sources, error, isLoading, mutate, findByTable, loaded: data !== undefined };
}

/**
 * Live tables a lookup may be declared on. Fetched only when `enabled` (the
 * declare form is open) — it is one data-dictionary query against the
 * TARGET database, not worth paying on every tab visit.
 */
export function useCodeLookupTableOptions(datasourceId: string, schema: string, enabled: boolean) {
  const { data, error, isLoading } = useSWR<TableOption[]>(
    enabled ? getCodeLookupTableOptions(datasourceId, schema) : null,
    fetchTableOptions,
    { revalidateOnFocus: false },
  );
  return { tables: Array.isArray(data) ? data : [], error, isLoading };
}
