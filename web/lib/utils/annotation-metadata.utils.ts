import type {
  NormalizedTableMetadata,
  NormalizedColumnMetadata,
} from "@/lib/types/interface/features/annotation.interface";

const COMMON = ["business_description", "synonyms", "semantic_role", "extended_annotation"] as const;
export const TABLE_METADATA_FIELDS = [...COMMON, "grain", "business_domains"] as const;
export const COLUMN_METADATA_FIELDS = [...COMMON, "unit", "temporal_role", "value_semantics"] as const;
export type MetadataField = typeof TABLE_METADATA_FIELDS[number] | typeof COLUMN_METADATA_FIELDS[number];
export type MetadataDraft = Record<MetadataField, string>;
type Metadata = NormalizedTableMetadata & NormalizedColumnMetadata;

export function annotationMetadataDraft(metadata: Metadata = {}): MetadataDraft {
  const draft = {} as MetadataDraft;
  for (const field of new Set([...TABLE_METADATA_FIELDS, ...COLUMN_METADATA_FIELDS])) {
    const value = metadata[field];
    draft[field] = value == null ? "" : Array.isArray(value) ? value.join("\n")
      : typeof value === "object" ? JSON.stringify(value, null, 2) : value;
  }
  return draft;
}

/**
 * Merge AI-suggested metadata (the `metadata` object of a "Generate with AI"
 * event) into a draft. Values are converted exactly as annotationMetadataDraft
 * converts stored ones (lists → one per line, objects → pretty JSON), so a
 * suggestion is indistinguishable from typed text once it lands.
 *
 * Without `overwrite` a field the user already has text in is left alone —
 * the server only asks for fields that were empty when it READ them, but the
 * user may have typed into one since. Returns the merged draft and the names
 * of the fields actually filled.
 */
export function mergeSuggestedMetadata(
  draft: MetadataDraft,
  suggested: Record<string, unknown> | undefined,
  overwrite: boolean,
): { draft: MetadataDraft; filled: MetadataField[] } {
  const next = { ...draft };
  const filled: MetadataField[] = [];
  const converted = annotationMetadataDraft((suggested ?? {}) as Metadata);
  for (const [field, value] of Object.entries(converted) as [MetadataField, string][]) {
    if (!suggested || !(field in suggested) || !value.trim()) continue;
    if (!overwrite && next[field]?.trim()) continue;
    next[field] = value;
    filled.push(field);
  }
  return { draft: next, filled };
}

export function parseValueSemantics(raw: string): Record<string, unknown> | null {
  if (!raw.trim()) return null;
  let value: unknown;
  try { value = JSON.parse(raw); } catch { throw new Error("Value semantics must be valid JSON."); }
  if (value === null || Array.isArray(value) || typeof value !== "object") {
    throw new Error("Value semantics must be a JSON object, or leave the field empty.");
  }
  const semantics = value as Record<string, unknown>;
  for (const key of ["valid_values", "known_invalid_values"]) {
    if (key in semantics && (!Array.isArray(semantics[key]) ||
      semantics[key].some((v: unknown) => v !== null && typeof v === "object"))) {
      throw new Error(`${key} must be a list of strings, numbers, booleans or null.`);
    }
  }
  for (const [key, kind] of [["sentinel_values", "string"], ["boolean_encoding", "boolean"]]) {
    if (!(key in semantics)) continue;
    const map = semantics[key];
    if (!map || typeof map !== "object" || Array.isArray(map) ||
      Object.values(map).some(v => typeof v !== kind)) {
      throw new Error(`${key} must map codes to ${kind} values.`);
    }
  }
  if ("code_domain" in semantics && (typeof semantics.code_domain !== "string" || !semantics.code_domain.trim())) {
    throw new Error("code_domain must be a nonblank string.");
  }
  // JSON.parse accepts overflowing numeric literals as Infinity; JSONB does not.
  function finite(node: unknown): boolean {
    if (typeof node === "number") return Number.isFinite(node);
    if (node && typeof node === "object") return Object.values(node).every(finite);
    return true;
  }
  if (!finite(semantics)) throw new Error("Value semantics must contain finite numbers.");
  return semantics;
}

/** Preserve omitted fields; intentionally clearing an edited field sends null. */
export function annotationMetadataPatch(draft: MetadataDraft, stored: Metadata | undefined, kind: "table"): NormalizedTableMetadata;
export function annotationMetadataPatch(draft: MetadataDraft, stored: Metadata | undefined, kind: "column"): NormalizedColumnMetadata;
export function annotationMetadataPatch(draft: MetadataDraft, stored: Metadata = {}, kind: "table" | "column"): Metadata {
  const initial = annotationMetadataDraft(stored);
  const patch: Record<string, unknown> = {};
  for (const field of kind === "table" ? TABLE_METADATA_FIELDS : COLUMN_METADATA_FIELDS) {
    if (draft[field] === initial[field]) continue;
    const value = draft[field].trim();
    patch[field] = field === "value_semantics" ? parseValueSemantics(value)
      : field === "synonyms" || field === "business_domains"
        ? value.split(/\r?\n/).map(s => s.trim()).filter(Boolean).length
          ? value.split(/\r?\n/).map(s => s.trim()).filter(Boolean) : null
        : value || null;
  }
  return patch;
}
