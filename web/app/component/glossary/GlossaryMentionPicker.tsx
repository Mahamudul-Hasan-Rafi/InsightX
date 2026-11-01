"use client";

/**
 * component/glossary/GlossaryMentionPicker.tsx
 *
 * M8 — Tools Glossary. Opened from the "@" button in the chat composer
 * (web/app/insight/page.tsx). A plain popover — NOT an inline "@"-while-typing
 * autocomplete — the person clicks a dedicated button, picks a term from the
 * dropdown, and it's attached to the message as a removable chip. This keeps
 * the composer a plain <textarea> instead of needing a contenteditable rich
 * text editor to track inline mention chips at arbitrary cursor positions.
 *
 * Selected terms are excluded from the list (already attached, no reason to
 * offer them again) — see the `excludeIds` prop.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import useSWR from "swr";
import { get } from "@/lib/utils/fetch.utils";
import Spinner from "@/app/component/common/Spinner";
import { getGlossaryTerms } from "@/config/url.config";
import type {
  GlossaryTerm,
  GlossaryTermListResult,
} from "@/lib/types/interface/features/glossary.interface";

interface GlossaryMentionPickerProps {
  /** Scopes the term list to ONE datasource — the active conversation's —
   *  rather than offering every term across every connected datasource.
   *  See api/app/db/models/glossary.py's module docstring for why terms
   *  are datasource-scoped now. */
  datasourceId: string;
  excludeIds: string[];
  onSelect: (term: GlossaryTerm) => void;
  onClose: () => void;
}

export default function GlossaryMentionPicker({
  datasourceId,
  excludeIds,
  onSelect,
  onClose,
}: GlossaryMentionPickerProps) {
  const { data, isLoading } = useSWR<GlossaryTermListResult>(
    getGlossaryTerms(datasourceId),
    get,
  );
  const [query, setQuery] = useState("");
  const rootRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);

  // Close on outside click or Escape — standard popover behavior.
  useEffect(() => {
    function handleClick(e: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(e.target as Node))
        onClose();
    }
    function handleKey(e: KeyboardEvent) {
      if (e.key === "Escape") onClose();
    }
    // "click", not "mousedown". mousedown fires BEFORE the trigger button's own
    // click, so opening the picker and clicking the same button ran: mousedown
    // -> onClose() (state false), then click -> toggle reads false -> true. The
    // picker reopened instantly and the button could never dismiss it. On
    // "click" the trigger's stopPropagation keeps this handler from firing for
    // its own button, while every other outside click still closes normally.
    document.addEventListener("click", handleClick);
    document.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("click", handleClick);
      document.removeEventListener("keydown", handleKey);
    };
  }, [onClose]);

  useEffect(() => {
    searchRef.current?.focus();
  }, []);

  const excludeSet = useMemo(() => new Set(excludeIds), [excludeIds]);

  const filtered = useMemo(() => {
    const all = (data?.items ?? []).filter((t) => !excludeSet.has(t.id));
    const q = query.trim().toLowerCase();
    if (!q) return all;
    return all.filter(
      (t) =>
        t.keyword.toLowerCase().includes(q) ||
        (t.long_form ?? "").toLowerCase().includes(q) ||
        t.description.toLowerCase().includes(q),
    );
  }, [data, excludeSet, query]);
  const hasOwnTerms = (data?.items ?? []).some((t) => !t.is_builtin);

  return (
    <div
      ref={rootRef}
      style={{
        position: "absolute",
        bottom: "100%",
        left: 0,
        marginBottom: 8,
        // A flat 340px overflowed the composer on any phone narrower than
        // ~372px, pushing the whole page into horizontal scroll. Cap it to
        // the viewport (minus the composer gutters) instead.
        width: "min(340px, calc(100vw - 32px))",
        // dvh so a short landscape phone doesn't get a popup taller than the
        // space above the composer it's anchored to.
        maxHeight: "min(320px, 50dvh)",
        background: "var(--surface)",
        border: "1px solid var(--border-soft)",
        borderRadius: 12,
        boxShadow: "var(--shadow-pop)",
        display: "flex",
        flexDirection: "column",
        overflow: "hidden",
        zIndex: 40,
      }}
    >
      <div
        style={{ padding: 10, borderBottom: "1px solid var(--border-soft)" }}
      >
        <input
          ref={searchRef}
          className="annot-input"
          style={{ width: "100%" }}
          placeholder="Search glossary terms…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") onClose();
          }}
        />
      </div>
      <div style={{ overflowY: "auto", flex: 1 }}>
        {isLoading && (
          <div
            style={{
              padding: 16,
              fontSize: 12.5,
              color: "var(--text-faint)",
              display: "flex",
              alignItems: "center",
            }}
          >
            <Spinner size={12} />
            Loading…
          </div>
        )}
        {!isLoading && filtered.length === 0 && query && (
          <div
            style={{ padding: 16, fontSize: 12.5, color: "var(--text-faint)" }}
          >
            No matching terms.
          </div>
        )}
        {/* Built-ins are always listed, so they cannot be what says this is empty. */}
        {!isLoading && !query && !hasOwnTerms && (
          <div
            style={{ padding: 16, fontSize: 12.5, color: "var(--text-faint)" }}
          >
            No glossary terms for this data source yet — add some on the Glossary page.
          </div>
        )}
        {filtered.map((term) => (
          <button
            key={term.id}
            onClick={() => onSelect(term)}
            style={{
              display: "block",
              width: "100%",
              textAlign: "left",
              padding: "10px 12px",
              background: "transparent",
              border: "none",
              borderBottom: "1px solid var(--border-soft)",
              cursor: "pointer",
            }}
            className="glossary-mention-item"
          >
            <div className="row" style={{ gap: 6, alignItems: "baseline" }}>
              <span style={{ fontSize: 13.5, fontWeight: 600 }}>
                {term.keyword}
              </span>
              {term.long_form && (
                <span style={{ fontSize: 11.5, color: "var(--text-faint)" }}>
                  {term.long_form}
                </span>
              )}
              {/* Built-in (global) entries such as @schema-exploration come
                  from the backend's builtin_terms.py, not from this
                  datasource's glossary — marked so the person can tell a
                  MODE apart from a business definition. */}
              {term.is_builtin && (
                <span className="pill pill-slate" style={{ fontSize: 10 }}>
                  {term.category ?? "Built-in"}
                </span>
              )}
            </div>
            <p
              style={{
                margin: "3px 0 0",
                fontSize: 12,
                color: "var(--text-muted)",
                overflow: "hidden",
                textOverflow: "ellipsis",
                display: "-webkit-box",
                WebkitLineClamp: 2,
                WebkitBoxOrient: "vertical",
              }}
            >
              {term.description}
            </p>
          </button>
        ))}
      </div>
    </div>
  );
}
