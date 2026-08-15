'use client';

/**
 * component/insight/InsightViewer.tsx
 *
 * Renders one saved report insight. Two tabs:
 *   Report   — the PDF, embedded via <iframe> (native browser rendering, no
 *              PDF.js dependency); plus a per-tab Download button.
 *   History  — the M5 version timeline + side-by-side diff + restore.
 *
 * Share (M6) is a MODAL rather than a third tab, because Story 115259 describes
 * it as a modal and Story 115260's embed snippet lives on an "Embed" tab
 * inside that modal.
 *
 * Rename is inline in the header (M5's PATCH endpoint). Renaming does NOT
 * bump the version — the PDF content is unchanged. Saving a fresh PDF from
 * the current conversation is what POST .../versions is for; that flow
 * lives in the composer's SaveInsightModal.
 */
import { useEffect, useRef, useState } from 'react';
import useSWR from 'swr';
import useSWRMutation from 'swr/mutation';

import Icon from '@/app/component/common/Icon';
import Spinner from '@/app/component/common/Spinner';
import ConfirmModal from '@/app/component/modal/ConfirmModal';
import { del, get, patch } from '@/lib/utils/fetch.utils';
import { toast } from '@/lib/utils/toast.utils';
import { deleteInsight, getInsight, patchInsight } from '@/config/url.config';
import type {
  InsightDetail,
  InsightRenamePayload,
} from '@/lib/types/interface/features/insight.interface';

import ShareModal from './ShareModal';
import VersionTimeline from './VersionTimeline';

interface InsightViewerProps {
  insightId: string;
  onClose: () => void;
  onDeleted?: (insightId: string) => void;
}

type Tab = 'report' | 'history';

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const mb = bytes / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${(bytes / 1024).toFixed(0)} KB`;
}

export default function InsightViewer({ insightId, onClose, onDeleted }: InsightViewerProps) {
  const {
    data: insight,
    isLoading: loading,
    error,
    mutate: refreshInsight,
  } = useSWR<InsightDetail>(getInsight(insightId), get, { shouldRetryOnError: false });

  const [tab, setTab] = useState<Tab>('report');
  const [showShare, setShowShare] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  // Inline rename
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState('');
  const titleInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to load report');
      onClose();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [error]);

  useEffect(() => {
    if (editingTitle) titleInputRef.current?.select();
  }, [editingTitle]);

  const { trigger: triggerDelete, isMutating: deleting } = useSWRMutation(
    insight ? deleteInsight(insight.id) : null,
    (url: string) => del(url),
  );

  // Keyed on a constant string — the PATCH URL varies per invocation.
  const { trigger: triggerRename, isMutating: renaming } = useSWRMutation<
    InsightDetail, Error, string, { id: string; payload: InsightRenamePayload }
  >(
    'insight-rename',
    (_key, { arg }) => patch<InsightDetail, InsightRenamePayload>(patchInsight(arg.id), arg.payload),
  );

  async function doDelete() {
    if (!insight) return;
    setConfirmDelete(false);
    try {
      await triggerDelete();
      toast.success('Report deleted.');
      onDeleted?.(insight.id);
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Failed to delete report');
    }
  }

  async function handleRenameCommit() {
    if (!insight) return;
    const trimmed = titleDraft.trim();
    if (!trimmed || trimmed === insight.title) {
      // No-op cancel — collapse the input without a network call.
      setEditingTitle(false);
      return;
    }
    try {
      const updated = await triggerRename({ id: insight.id, payload: { title: trimmed } });
      // Optimistic-write into SWR's cache, then revalidate — mirrors the
      // SettingsModal pattern.
      await refreshInsight(updated, { revalidate: false });
      toast.success('Report renamed.');
      setEditingTitle(false);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Rename failed');
    }
  }

  function handleDownload() {
    if (!insight) return;
    const a = document.createElement('a');
    a.href = insight.pdf_download_url;
    a.download = insight.pdf_filename;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.click();
  }

  if (loading || !insight) {
    return (
      <div className="insight-body fade-up" style={{ padding: 24 }}>
        <div className="pill pill-blue">
          <Spinner size={11} style={{ margin: 0 }} />
          Loading report…
        </div>
      </div>
    );
  }

  return (
    <div className="insight-body fade-up">
      {/* ── Header ──────────────────────────────────────────────────────── */}
      <div className="row" style={{ alignItems: 'flex-start', gap: 12, marginBottom: 12 }}>
        <button className="icon-btn" onClick={onClose} title="Back to chat">
          <Icon name="chevronL" size={18} />
        </button>
        <div style={{ flex: 1, minWidth: 0 }}>
          {editingTitle ? (
            <input
              ref={titleInputRef}
              className="annot-input"
              value={titleDraft}
              onChange={(e) => setTitleDraft(e.target.value)}
              onBlur={handleRenameCommit}
              onKeyDown={(e) => {
                if (e.key === 'Enter') handleRenameCommit();
                if (e.key === 'Escape') setEditingTitle(false);
              }}
              disabled={renaming}
              maxLength={255}
              style={{ width: '100%', maxWidth: 480, fontSize: 18, fontWeight: 700 }}
              autoFocus
            />
          ) : (
            <h2
              style={{ margin: 0, fontSize: 19, display: 'flex', alignItems: 'center', gap: 8 }}
            >
              <Icon name="star" size={17} />
              {insight.title}
              <button
                className="icon-btn"
                title="Rename report"
                onClick={() => {
                  setTitleDraft(insight.title);
                  setEditingTitle(true);
                }}
                style={{ marginLeft: 4 }}
              >
                <Icon name="edit" size={14} />
              </button>
            </h2>
          )}
          <div className="row" style={{ gap: 10, marginTop: 6, flexWrap: 'wrap' }}>
            {insight.datasource_name && (
              <span className="pill pill-blue">
                <Icon name="database" size={11} /> {insight.datasource_name}
              </span>
            )}
            <span className="pill">v{insight.current_version}</span>
            <span style={{ fontSize: 12, color: 'var(--text-faint)' }}>
              {formatBytes(insight.pdf_size_bytes)} · Updated{' '}
              {new Date(insight.updated_at).toLocaleString()}
            </span>
          </div>
        </div>
        <div className="toolbar" style={{ gap: 6 }}>
          <button className="btn btn-subtle btn-sm" onClick={() => setShowShare(true)}>
            <Icon name="link" size={13} /> Share
          </button>
          <button className="btn btn-subtle btn-sm" onClick={handleDownload}>
            <Icon name="download" size={13} /> Download PDF
          </button>
          <button className="btn btn-subtle btn-sm" onClick={() => setConfirmDelete(true)} disabled={deleting}>
            <Icon name="trash" size={13} /> Delete
          </button>
        </div>
      </div>

      {/* ── Tabs ────────────────────────────────────────────────────────── */}
      <div
        className="row"
        style={{ gap: 4, borderBottom: '1px solid var(--border-soft)', marginBottom: 16 }}
      >
        {(['report', 'history'] as Tab[]).map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            style={{
              background: 'transparent',
              border: 'none',
              borderBottom:
                tab === t ? '2px solid var(--accent)' : '2px solid transparent',
              padding: '9px 12px',
              fontSize: 13,
              fontWeight: tab === t ? 700 : 500,
              color: tab === t ? 'var(--text)' : 'var(--text-muted)',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              gap: 6,
            }}
          >
            <Icon name={t === 'report' ? 'doc' : 'history'} size={13} />
            {t === 'report' ? 'Report' : 'History'}
          </button>
        ))}
      </div>

      {/* ── Tab body ────────────────────────────────────────────────────── */}
      {tab === 'history' ? (
        <VersionTimeline
          insightId={insight.id}
          currentVersion={insight.current_version}
          onRestored={() => refreshInsight()}
        />
      ) : (
        <div
          style={{
            border: '1px solid var(--border-soft)',
            borderRadius: 12,
            overflow: 'hidden',
            height: '75vh',
            minHeight: 480,
          }}
        >
          <iframe
            src={insight.pdf_download_url}
            title={insight.title}
            style={{ width: '100%', height: '100%', border: 'none' }}
          />
        </div>
      )}

      {showShare && (
        <ShareModal
          insightId={insight.id}
          insightTitle={insight.title}
          onClose={() => setShowShare(false)}
        />
      )}

      {confirmDelete && (
        <ConfirmModal
          title="Delete report"
          message={
            <>
              <strong>{insight.title}</strong> will be deleted, along with every
              version&apos;s PDF. This cannot be undone.
            </>
          }
          confirmLabel="Delete report"
          onConfirm={doDelete}
          onCancel={() => setConfirmDelete(false)}
        />
      )}
    </div>
  );
}
