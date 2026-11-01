"use client";

/**
 * web/app/glossary/page.tsx
 *
 * M8 — Tools Glossary (partial implementation — see
 * api/app/db/models/glossary.py's module docstring for exactly what's in
 * and out of scope for this pass).
 */

import { useState } from "react";
import useSWR, { mutate } from "swr";
import useSWRMutation from "swr/mutation";
import Icon from "@/app/component/common/Icon";
import Spinner from "@/app/component/common/Spinner";
import GlossaryTermModal from "@/app/component/glossary/GlossaryTermModal";
import ConfirmModal from "@/app/component/modal/ConfirmModal";
import { del, get } from "@/lib/utils/fetch.utils";
import { toast } from "@/lib/utils/toast.utils";
import { deleteGlossaryTerm, getGlossaryTerms } from "@/config/url.config";
import type {
  GlossaryTerm,
  GlossaryTermListResult,
} from "@/lib/types/interface/features/glossary.interface";

// Deterministic category -> pill colour, so any free-text category (not just
// the four in the original mockup) still gets a consistent, visually
// distinct badge without hardcoding an exhaustive enum.
const CATEGORY_TINTS = [
  "pill-red",
  "pill-blue",
  "pill-amber",
  "pill-slate",
] as const;
function categoryTint(category: string | null): string {
  if (!category) return "pill";
  let hash = 0;
  for (let i = 0; i < category.length; i++)
    hash = (hash * 31 + category.charCodeAt(i)) >>> 0;
  return CATEGORY_TINTS[hash % CATEGORY_TINTS.length];
}

export default function GlossaryPage() {
  // No datasource_id filter here — the admin page always shows every term
  // across every connected datasource; only the chat composer's "@" picker
  // (GlossaryMentionPicker) scopes the list to one datasource.
  const { data, isLoading } = useSWR<GlossaryTermListResult>(
    getGlossaryTerms(),
    get,
  );
  const [modalTerm, setModalTerm] = useState<GlossaryTerm | null | undefined>(
    undefined,
  );
  const [deletingId, setDeletingId] = useState<string | null>(null);
  // The term awaiting delete confirmation.
  const [pendingDelete, setPendingDelete] = useState<GlossaryTerm | null>(null);

  const terms = data?.items ?? [];
  // Built-ins (@schema-exploration) are always listed, so they cannot be what
  // tells a new tenant the glossary is empty.
  const hasOwnTerms = terms.some((t) => !t.is_builtin);

  // Keyed on a constant string, not the target URL — the term being deleted
  // varies per row (same convention as component/modal/Modals.tsx's
  // ArtifactsDrawer triggerDelete, and Sidebar.tsx's triggerDeleteInsight).
  const { trigger: triggerDelete } = useSWRMutation(
    "glossary-term-delete",
    (_key: string, { arg }: { arg: string }) => del(deleteGlossaryTerm(arg)),
  );

  async function doDelete(term: GlossaryTerm) {
    setPendingDelete(null);
    setDeletingId(term.id);
    try {
      await triggerDelete(term.id);
      // Optimistic cache update (no full refetch) — same pattern as
      // ArtifactsDrawer.handleDelete.
      mutate<GlossaryTermListResult>(
        getGlossaryTerms(),
        (prev) =>
          prev && {
            ...prev,
            items: prev.items.filter((t) => t.id !== term.id),
            total: prev.total - 1,
          },
        { revalidate: false },
      );
      toast.success("Term deleted.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Failed to delete term");
    } finally {
      setDeletingId(null);
    }
  }

  function handleSaved(saved: GlossaryTerm) {
    // Optimistic cache update: insert (create) or replace (edit) the saved
    // term in place, re-sorted by keyword — avoids waiting on a full
    // revalidation round trip just to see the term you just saved.
    mutate<GlossaryTermListResult>(
      getGlossaryTerms(),
      (prev) => {
        if (!prev) return prev;
        const withoutSaved = prev.items.filter((t) => t.id !== saved.id);
        const items = [...withoutSaved, saved].sort((a, b) =>
          a.keyword.localeCompare(b.keyword),
        );
        return {
          ...prev,
          items,
          total:
            withoutSaved.length === prev.items.length
              ? prev.total + 1
              : prev.total,
        };
      },
      { revalidate: false },
    );
  }

  return (
    <div className="page-inner fade-up">
      <div className="between" style={{ marginBottom: 8 }}>
        <div>
          <div className="eyebrow">Shared vocabulary</div>
          <h1 className="section-title" style={{ marginTop: 4 }}>
            Glossary
          </h1>
        </div>
        <button className="btn btn-primary" onClick={() => setModalTerm(null)}>
          <Icon name="plus" size={15} /> Add keyword
        </button>
      </div>
      <p
        className="muted"
        style={{ margin: "0 0 24px", fontSize: 14, maxWidth: 620 }}
      >
        Define how InsightX should interpret banking terms when they appear in a
        question. These rules keep generated insights consistent across every
        officer.
      </p>

      {isLoading ? (
        <div
          className="muted"
          style={{ padding: 20, fontSize: 13, display: "flex", alignItems: "center" }}
        >
          <Spinner size={13} />
          Loading…
        </div>
      ) : (
        <>
        {!hasOwnTerms && (
          <div className="empty-state" style={{ marginBottom: 24 }}>
            <div className="es-ic">
              <Icon name="glossary" size={22} />
            </div>
            <h3>No keywords yet</h3>
            <p>
              Add your first keyword to control how InsightX interprets banking
              terms and ensures consistent insights across all officers.
            </p>
          </div>
        )}
        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fill, minmax(360px, 1fr))",
            gap: 16,
          }}
        >
          {terms.map((term) => (
            <div
              key={term.id}
              style={{
                background: "var(--surface)",
                border: "1px solid var(--border-soft)",
                borderRadius: 14,
                padding: 20,
                display: "flex",
                flexDirection: "column",
                gap: 10,
                opacity: deletingId === term.id ? 0.5 : 1,
              }}
            >
              <div
                className="row"
                style={{
                  alignItems: "flex-start",
                  justifyContent: "space-between",
                  gap: 8,
                }}
              >
                <div
                  className="row"
                  style={{ alignItems: "baseline", gap: 8, flexWrap: "wrap" }}
                >
                  <span style={{ fontSize: 17, fontWeight: 700 }}>
                    {term.keyword}
                  </span>
                  {term.long_form && (
                    <span style={{ fontSize: 13, color: "var(--text-faint)" }}>
                      {term.long_form}
                    </span>
                  )}
                </div>
                {term.category && (
                  <span
                    className={`pill ${categoryTint(term.category)}`}
                    style={{ flexShrink: 0 }}
                  >
                    {term.category}
                  </span>
                )}
              </div>

              <p
                style={{
                  fontSize: 14,
                  color: "var(--text-muted)",
                  margin: 0,
                  lineHeight: 1.5,
                }}
              >
                {term.description}
              </p>

              <div
                className="row"
                style={{
                  justifyContent: "space-between",
                  alignItems: "center",
                  marginTop: 8,
                  gap: 8,
                }}
              >
                <div
                  className="row"
                  style={{
                    gap: 10,
                    alignItems: "center",
                    minWidth: 0,
                    flexWrap: "wrap",
                  }}
                >
                  {/* Schema reference — bottom left of the card, per the datasource-scoping
                      change: every term now belongs to exactly one registered datasource. */}
                  {term.datasource_name && (
                    <span
                      className="pill"
                      style={{ fontSize: 11, flexShrink: 0 }}
                      title={`${term.datasource_name}${term.schema_name ? ` · ${term.schema_name}` : ""}`}
                    >
                      <Icon name="database" size={10} />
                      {term.datasource_name}
                      {term.schema_name ? ` · ${term.schema_name}` : ""}
                    </span>
                  )}
                  {/* Built-in (global) entry — defined in code
                      (api/app/modules/glossary/builtin_terms.py), listed on
                      every datasource, read-only. */}
                  {term.is_builtin && (
                    <span
                      className="pill pill-slate"
                      style={{ fontSize: 11, flexShrink: 0 }}
                      title="Built into InsightX — available on every data source and not editable"
                    >
                      <Icon name="lock" size={10} />
                      Built-in · all data sources
                    </span>
                  )}
                  {term.applied_in_chat && (
                    <span
                      className="row"
                      style={{
                        gap: 5,
                        fontSize: 12.5,
                        color: "var(--text-faint)",
                        alignItems: "center",
                      }}
                    >
                      <Icon name="sparkle" size={13} /> Applied in chat
                    </span>
                  )}
                </div>
                {/* Built-ins have no row to edit or delete (the backend 404s
                    their non-UUID id anyway) — hide the actions entirely. */}
                {!term.is_builtin && (
                  <div className="row" style={{ gap: 6, flexShrink: 0 }}>
                    <button
                      className="btn btn-subtle btn-sm"
                      onClick={() => setModalTerm(term)}
                      disabled={deletingId === term.id}
                    >
                      <Icon name="edit" size={13} /> Edit
                    </button>
                    <button
                      className="icon-btn"
                      title="Delete term"
                      onClick={() => setPendingDelete(term)}
                      disabled={deletingId === term.id}
                    >
                      <Icon name="trash" size={14} />
                    </button>
                  </div>
                )}
              </div>
            </div>
          ))}
        </div>
        </>
      )}

      {modalTerm !== undefined && (
        <GlossaryTermModal
          term={modalTerm}
          onClose={() => setModalTerm(undefined)}
          onSaved={handleSaved}
        />
      )}

      {pendingDelete && (
        <ConfirmModal
          title="Delete glossary term"
          message={
            <>
              <strong>{pendingDelete.keyword}</strong> will be removed from the
              glossary and will no longer be available as chat context. This
              cannot be undone.
            </>
          }
          confirmLabel="Delete"
          onConfirm={() => doDelete(pendingDelete)}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  );
}
