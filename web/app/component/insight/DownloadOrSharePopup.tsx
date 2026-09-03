'use client';

/**
 * component/insight/DownloadOrSharePopup.tsx
 *
 * Small 2-option popover used by the download button on every result table
 * and every chart/visualization in the chat view: "Download" (saves
 * locally — CSV for tables, PNG for charts) or "Save to Shared files"
 * (uploads to MinIO via the artifacts endpoints, so it shows up in the
 * sidebar's Shared Files drawer). Nothing is saved anywhere unless the
 * person explicitly picks the second option — see the parent callers for
 * why (saving used to happen automatically; that's been removed).
 */

import { useEffect, useRef, useState } from 'react';
import Icon from '@/app/component/common/Icon';

interface DownloadOrSharePopupProps {
  /** Label for the local-download option, e.g. "Download CSV" / "Download image". */
  downloadLabel: string;
  onDownload: () => void;
  onSaveToShared: () => Promise<void>;
  onClose: () => void;
}

export default function DownloadOrSharePopup({
  downloadLabel,
  onDownload,
  onSaveToShared,
  onClose,
}: DownloadOrSharePopupProps) {
  const [saving, setSaving] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function handleClick(e: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) onClose();
    }
    function handleKey(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose();
    }
    // 'click', not 'mousedown'. mousedown fires BEFORE the trigger
    // button's own click, so opening the popover and then clicking the
    // same button ran: mousedown -> onClose() (state false), then click
    // -> toggle reads false -> true. The popover reopened instantly and
    // the button could never dismiss it. On 'click' the trigger's
    // stopPropagation keeps this handler from firing at all for its own
    // button, while every other outside click still closes normally.
    document.addEventListener('click', handleClick);
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('click', handleClick);
      document.removeEventListener('keydown', handleKey);
    };
  }, [onClose]);

  async function handleSaveClick() {
    setSaving(true);
    try {
      await onSaveToShared();
    } finally {
      setSaving(false);
      onClose();
    }
  }

  return (
    <div
      ref={rootRef}
      style={{
        position: 'absolute',
        top: '100%',
        right: 0,
        marginTop: 6,
        // Cap to the viewport so the popup can't push the page sideways when
        // its anchor sits near the right edge on a narrow screen.
        width: 'min(210px, calc(100vw - 32px))',
        background: 'var(--surface)',
        border: '1px solid var(--border-soft)',
        borderRadius: 10,
        boxShadow: 'var(--shadow-pop)',
        overflow: 'hidden',
        zIndex: 40,
      }}
    >
      <button
        onClick={() => { onDownload(); onClose(); }}
        style={popupItemStyle}
      >
        <Icon name="download" size={14} /> {downloadLabel}
      </button>
      <button
        onClick={handleSaveClick}
        disabled={saving}
        style={{ ...popupItemStyle, borderTop: '1px solid var(--border-soft)' }}
      >
        <Icon name="doc" size={14} /> {saving ? 'Saving…' : 'Save to Shared files'}
      </button>
    </div>
  );
}

const popupItemStyle: React.CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 8,
  width: '100%',
  padding: '9px 12px',
  background: 'transparent',
  border: 'none',
  cursor: 'pointer',
  fontSize: 12.5,
  textAlign: 'left',
  color: 'var(--text)',
};
