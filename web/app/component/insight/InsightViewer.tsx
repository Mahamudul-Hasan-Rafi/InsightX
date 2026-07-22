'use client';

/**
 * component/insight/InsightViewer.tsx
 *
 * M4 — "Save as Insight" now generates a whole-conversation PDF report (see
 * api/app/db/models/insight.py's module docstring). This viewer is
 * deliberately simple: title/meta, an embedded PDF (native browser
 * rendering via <iframe> — no PDF.js or similar dependency needed), a
 * Download button, and Delete. No more re-run/chart/table/SQL block — a
 * report is a finished document, not a live, re-executable query.
 */
import { useState } from 'react';
import { useEffect } from 'react';
import useSWR from 'swr';
import useSWRMutation from 'swr/mutation';
import Icon from '@/app/component/common/Icon';
import { del, get } from '@/lib/utils/fetch.utils';
import { toast } from '@/lib/utils/toast.utils';
import { deleteInsight, getInsight } from '@/config/url.config';
import type { InsightDetail } from '@/lib/types/interface/features/insight.interface';

interface InsightViewerProps {
  insightId: string;
  onClose: () => void;
  onDeleted?: (insightId: string) => void;
}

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
  } = useSWR<InsightDetail>(getInsight(insightId), get, { shouldRetryOnError: false });

  const [downloadUrl, setDownloadUrl] = useState<string | null>(null);

  useEffect(() => {
    if (error) {
      toast.error(error instanceof Error ? error.message : 'Failed to load report');
      onClose();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [error]);

  const { trigger: triggerDelete, isMutating: deleting } = useSWRMutation(
    insight ? deleteInsight(insight.id) : null,
    (url: string) => del(url),
  );

  async function handleDelete() {
    if (!insight) return;
    if (!window.confirm(`Delete "${insight.title}"? This cannot be undone.`)) return;
    try {
      await triggerDelete();
      toast.success('Report deleted.');
      onDeleted?.(insight.id);
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Failed to delete report');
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
        <div className="pill pill-blue">Loading report…</div>
      </div>
    );
  }

  return (
    <div className="insight-body fade-up">
      {/* Header */}
      <div className="row" style={{ alignItems: 'flex-start', gap: 12, marginBottom: 12 }}>
        <button className="icon-btn" onClick={onClose} title="Back to chat">
          <Icon name="chevronL" size={18} />
        </button>
        <div style={{ flex: 1, minWidth: 0 }}>
          <h2 style={{ margin: 0, fontSize: 19, display: 'flex', alignItems: 'center', gap: 8 }}>
            <Icon name="star" size={17} />
            {insight.title}
          </h2>
          <div className="row" style={{ gap: 10, marginTop: 6, flexWrap: 'wrap' }}>
            {insight.datasource_name && (
              <span className="pill pill-blue">
                <Icon name="database" size={11} /> {insight.datasource_name}
              </span>
            )}
            <span style={{ fontSize: 12, color: 'var(--text-faint)' }}>
              {formatBytes(insight.pdf_size_bytes)} · Generated {new Date(insight.created_at).toLocaleString()}
            </span>
            <span style={{ fontSize: 12, color: "var(--text-faint)" }}>
              {formatBytes(insight.pdf_size_bytes)}
            </span>
          </div>
        </div>
        <div className="toolbar" style={{ gap: 6 }}>
          <button className="btn btn-subtle btn-sm" onClick={handleDownload}>
            <Icon name="download" size={13} /> Download PDF
          </button>
          <button className="btn btn-subtle btn-sm" onClick={handleDelete} disabled={deleting}>
            <Icon name="trash" size={13} /> Delete
          </button>
        </div>
      </div>

      {/* PDF viewer — native browser rendering, no extra dependency */}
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
    </div>
  );
}
