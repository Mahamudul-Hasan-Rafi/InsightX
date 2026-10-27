"use client";

/*
 * MetadataAccordion — a collapsible inline card around
 * StructuredAnnotationEditor, used for the table's and each column's
 * structured metadata in the annotation view.
 *
 * Why an accordion and not a modal: annotators work across several columns at
 * once and compare them, so every card can stay open at the same time. The
 * header stays informative while collapsed — a "N of M filled" chip and small
 * previews of the key values (role, unit, first synonym) — so the state of a
 * column is readable without opening it.
 *
 * Controlled (open / onToggle) so the page can offer "Expand all / Collapse
 * all" across columns. MetadataToggleChip is the compact trigger placed in a
 * column row; the card itself renders in a full-width row underneath.
 */

import { type ReactNode } from "react";

import Icon from "@/app/component/common/Icon";
import { linesToChips } from "@/app/component/common/ChipInput";
import StructuredAnnotationEditor, { metadataFields } from "@/app/component/datasource/StructuredAnnotationEditor";
import type { MetadataDraft } from "@/lib/utils/annotation-metadata.utils";

/** How many of this kind's fields hold a value. */
export function metadataFilled(kind: "table" | "column", draft: MetadataDraft): { filled: number; total: number } {
  const fields = metadataFields(kind);
  return { filled: fields.filter((f) => (draft[f] ?? "").trim()).length, total: fields.length };
}

/** "3 of 7 filled" — neutral until complete. */
function FillChip({ kind, draft }: { kind: "table" | "column"; draft: MetadataDraft }) {
  const { filled, total } = metadataFilled(kind, draft);
  return <span className={`fill-chip${filled === total ? " full" : ""}`}>{filled} of {total} filled</span>;
}

/** Short previews of the most telling values, shown while collapsed. */
function previews(draft: MetadataDraft): string[] {
  const out: string[] = [];
  if (draft.semantic_role.trim()) out.push(draft.semantic_role.trim());
  if (draft.unit?.trim()) out.push(draft.unit.trim());
  const firstSynonym = linesToChips(draft.synonyms)[0];
  if (firstSynonym) out.push(`“${firstSynonym}”`);
  return out.slice(0, 3);
}

export default function MetadataAccordion({
  kind,
  title,
  draft,
  onChange,
  disabled,
  open,
  onToggle,
  aside,
}: {
  kind: "table" | "column";
  title: ReactNode;
  draft: MetadataDraft;
  onChange: (patch: Partial<MetadataDraft>) => void;
  disabled: boolean;
  open: boolean;
  onToggle: () => void;
  /** Optional element at the right end of the header. */
  aside?: ReactNode;
}) {
  return (
    <div className={`accordion${open ? " open" : ""}`}>
      <button type="button" className="accordion-head" aria-expanded={open} onClick={onToggle}>
        <Icon name="chevronR" size={14} className="chev" />
        <Icon name="doc" size={15} style={{ color: "var(--text-faint)", flexShrink: 0 }} />
        <span className="accordion-title">{title}</span>
        <span className="accordion-meta">
          <FillChip kind={kind} draft={draft} />
          {!open && previews(draft).map((p) => (
            <span key={p} className="preview-chip">{p}</span>
          ))}
        </span>
        {aside && <span style={{ marginLeft: "auto" }}>{aside}</span>}
      </button>
      {open && (
        <div className="accordion-body">
          <StructuredAnnotationEditor kind={kind} draft={draft} onChange={onChange} disabled={disabled} />
        </div>
      )}
    </div>
  );
}

/** Compact trigger for a column row: "Metadata · 3" with a chevron. */
export function MetadataToggleChip({
  draft,
  open,
  onToggle,
}: {
  draft: MetadataDraft;
  open: boolean;
  onToggle: () => void;
}) {
  const { filled } = metadataFilled("column", draft);
  return (
    <button
      type="button"
      className={`chip-option${open ? " on" : ""}`}
      aria-expanded={open}
      onClick={onToggle}
      style={{ marginTop: 8, display: "inline-flex", alignItems: "center", gap: 5 }}
      title={open ? "Hide structured metadata" : "Show structured metadata"}
    >
      <Icon name={open ? "chevronD" : "chevronR"} size={11} />
      Metadata{filled ? ` · ${filled}` : ""}
    </button>
  );
}
