'use client';

/**
 * component/insight/SaveInsightModal.tsx
 *
 * M4 — "Save as Insight" now generates a whole-conversation PDF report
 * (see api/app/db/models/insight.py's module docstring), not a
 * single-query snapshot. This modal is just the title prompt + loading
 * state — the actual work (LLM synthesis + PDF assembly) happens
 * synchronously on the backend, which can take a real moment for a longer
 * conversation, so the loading copy sets that expectation explicitly
 * rather than looking stuck.
 */

import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import useSWRMutation from 'swr/mutation';
import Icon from '@/app/component/common/Icon';
import { post } from '@/lib/utils/fetch.utils';
import { toast } from '@/lib/utils/toast.utils';
import { postInsight } from '@/config/url.config';
import type {
  InsightDetail,
  InsightGeneratePayload,
} from '@/lib/types/interface/features/insight.interface';

interface SaveInsightModalProps {
  conversationId: string;
  defaultTitle: string;
  onClose: () => void;
  onSaved?: (insight: InsightDetail) => void;
}

export default function SaveInsightModal({
  conversationId,
  defaultTitle,
  onClose,
  onSaved,
}: SaveInsightModalProps) {
  const [mounted, setMounted] = useState(false);
  const [title, setTitle] = useState(defaultTitle.slice(0, 120));

  const { trigger: triggerGenerate, isMutating: generating } = useSWRMutation(
    postInsight,
    (url: string, { arg }: { arg: InsightGeneratePayload }) =>
      post<InsightDetail, InsightGeneratePayload>(url, arg),
  );

  useEffect(() => { setMounted(true); }, []);
  if (!mounted) return null;

  async function handleGenerate() {
    const trimmed = title.trim();
    if (!trimmed) {
      toast.error('Give this report a title before generating it.');
      return;
    }
    try {
      const saved = await triggerGenerate({ conversation_id: conversationId, title: trimmed });
      toast.success('Report generated.');
      onSaved?.(saved);
      onClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Failed to generate report');
    }
  }

  return createPortal(
    <div className="overlay" onClick={generating ? undefined : onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()} style={{ maxWidth: 440 }}>
        <div className="modal-head">
          <h2>Save as insight</h2>
          <button className="icon-btn x" onClick={onClose} disabled={generating}>
            <Icon name="x" />
          </button>
        </div>
        <div style={{ padding: '20px 24px 24px' }}>
          <p style={{ fontSize: 13, color: 'var(--text-muted)', margin: '0 0 16px', lineHeight: 1.5 }}>
            Generates a PDF report summarising this entire conversation — an AI-written
            narrative of the findings, plus the data behind each question.
          </p>
          <label
            htmlFor="insight-title"
            style={{ display: 'block', fontSize: 12.5, color: 'var(--text-muted)', marginBottom: 6 }}
          >
            Report title
          </label>
          <input
            id="insight-title"
            className="annot-input"
            style={{ width: '100%', marginBottom: 18 }}
            value={title}
            maxLength={255}
            placeholder="e.g. Q2 loan portfolio review"
            autoFocus
            disabled={generating}
            onChange={(e) => setTitle(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && !generating) handleGenerate(); }}
          />
          {generating && (
            <div
              className="row"
              style={{ gap: 8, alignItems: 'center', marginBottom: 18, fontSize: 12.5, color: 'var(--text-faint)' }}
            >
              <span className="dots"><i /><i /><i /></span>
              Generating your report — this can take a moment for longer conversations…
            </div>
          )}
          <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
            <button className="btn btn-ghost" onClick={onClose} disabled={generating}>
              Cancel
            </button>
            <button className="btn btn-primary" onClick={handleGenerate} disabled={generating}>
              {generating ? 'Generating…' : 'Generate report'}
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
