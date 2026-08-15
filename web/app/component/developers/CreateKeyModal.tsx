'use client';

/**
 * web/app/component/developers/CreateKeyModal.tsx
 *
 * M11 — API Specifications, SDK & Widgets (Feature 107135, User Story 116901).
 *
 * Two-step modal: configure the key, then show the secret EXACTLY ONCE.
 *
 * The second step is the whole reason this is a modal rather than an inline
 * form. The backend stores only a SHA-256 hash, so the raw key exists in
 * exactly one HTTP response and nowhere else — not in the list endpoint, not
 * in the database, not recoverable by support. The UI has to make that
 * unmistakable at the moment it matters, because the failure mode (closing the
 * dialog without copying) is silent and unrecoverable.
 */

import { useState } from 'react';
import { createPortal } from 'react-dom';
import useSWR from 'swr';
import Icon from '@/app/component/common/Icon';
import Spinner from '@/app/component/common/Spinner';
import { get, post } from '@/lib/utils/fetch.utils';
import { toast } from '@/lib/utils/toast.utils';
import { getApiKeyScopes, postApiKey } from '@/config/url.config';
import type {
  ApiKeyCreatePayload,
  ApiKeyCreatedRecord,
  ApiKeyScopesResult,
  KeyEnvironment,
} from '@/lib/types/interface/features/apiKey.interface';

interface Props {
  onClose: () => void;
  /** Called once a key has been created, so the parent can refresh its list. */
  onCreated: () => void;
}

export default function CreateKeyModal({ onClose, onCreated }: Props) {
  const [name, setName] = useState('');
  const [environment, setEnvironment] = useState<KeyEnvironment>('live');
  const [saving, setSaving] = useState(false);
  const [copied, setCopied] = useState(false);
  // Non-null = the key has been created and we are on the reveal step.
  const [created, setCreated] = useState<ApiKeyCreatedRecord | null>(null);

  // Scope vocabulary comes from the server so this form can't offer something
  // the backend would reject.
  const { data: scopesData } = useSWR<ApiKeyScopesResult>(getApiKeyScopes, get);
  const scopeOptions = scopesData?.scopes ?? [];

  // null = the user hasn't touched the checkboxes, so every scope is selected.
  // The common case is a key that can do everything the external API offers,
  // and an all-unchecked form that refuses to submit is a worse first
  // impression than a sensible default.
  //
  // Derived rather than synced from an effect on purpose: the scope list
  // arrives asynchronously, and "seed state once the data lands" is exactly
  // the cascading-render pattern react-hooks/set-state-in-effect exists to
  // catch. Deriving it needs no effect and cannot get out of step.
  const [scopeOverride, setScopeOverride] = useState<string[] | null>(null);
  const selectedScopes = scopeOverride ?? scopeOptions.map((s) => s.scope);

  function toggleScope(scope: string) {
    setScopeOverride(
      selectedScopes.includes(scope)
        ? selectedScopes.filter((s) => s !== scope)
        : [...selectedScopes, scope],
    );
  }

  async function handleCreate() {
    if (!name.trim() || selectedScopes.length === 0) return;
    setSaving(true);
    try {
      const result = await post<ApiKeyCreatedRecord, ApiKeyCreatePayload>(
        postApiKey,
        { name: name.trim(), scopes: selectedScopes, environment },
      );
      setCreated(result);
      onCreated();
    } catch (exc) {
      toast.error(exc instanceof Error ? exc.message : 'Could not create the key.');
    } finally {
      setSaving(false);
    }
  }

  async function handleCopy() {
    if (!created) return;
    try {
      await navigator.clipboard.writeText(created.api_key);
      setCopied(true);
      setTimeout(() => setCopied(false), 2500);
    } catch {
      toast.error('Could not copy — select the key and copy it manually.');
    }
  }

  // Portal target only exists in the browser. A render-time check rather than
  // a `mounted` state flag set in an effect — same reason as the scope
  // derivation above, and this component only ever renders after a click, so
  // there is no hydration mismatch to guard against.
  if (typeof document === 'undefined') return null;

  const canSubmit = !!name.trim() && selectedScopes.length > 0 && !saving;

  return createPortal(
    <div className="overlay" onClick={created ? undefined : onClose}>
      <div
        className="modal"
        onClick={(e) => e.stopPropagation()}
        style={{ maxWidth: 520 }}
      >
        <div className="modal-head">
          <Icon name="key" size={18} style={{ color: 'var(--accent-text)' }} />
          <h2>{created ? 'Copy your secret key' : 'Create API key'}</h2>
          {/* No dismiss affordance on the reveal step — closing loses the key
              permanently, so it has to be a deliberate acknowledgement below. */}
          {!created && (
            <button className="icon-btn x" onClick={onClose} style={{ marginLeft: 'auto' }}>
              <Icon name="x" />
            </button>
          )}
        </div>

        {created ? (
          <div style={{ padding: '20px 24px 24px' }}>
            <div
              className="card card-pad row"
              style={{
                gap: 12,
                alignItems: 'flex-start',
                marginBottom: 16,
                background: 'var(--warn-soft)',
                border: 'none',
              }}
            >
              <Icon
                name="shield"
                size={17}
                style={{ color: 'var(--warn)', marginTop: 1, flexShrink: 0 }}
              />
              <div style={{ fontSize: 13, lineHeight: 1.5 }}>
                <b>This is the only time this key will be shown.</b> InsightX
                stores a hash of it, not the key itself — it cannot be recovered
                or re-displayed. If you lose it, revoke this key and create
                another.
              </div>
            </div>

            <div
              className="mono"
              style={{
                fontSize: 12.5,
                wordBreak: 'break-all',
                background: 'var(--surface-2)',
                borderRadius: 'var(--r-md)',
                padding: '14px 16px',
                marginBottom: 14,
                userSelect: 'all',
              }}
            >
              {created.api_key}
            </div>

            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
              <button className="btn btn-subtle" onClick={handleCopy}>
                <Icon name={copied ? 'check' : 'copy'} size={14} />{' '}
                {copied ? 'Copied' : 'Copy key'}
              </button>
              <button className="btn btn-primary" onClick={onClose}>
                I&apos;ve saved it
              </button>
            </div>
          </div>
        ) : (
          <div style={{ padding: '20px 24px 24px' }}>
            <div className="field" style={{ marginBottom: 16 }}>
              <label>Name</label>
              <input
                className="input"
                placeholder="e.g. Reporting service"
                value={name}
                autoFocus
                onChange={(e) => setName(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && canSubmit) handleCreate();
                }}
              />
              <small className="faint" style={{ fontSize: 11.5 }}>
                Shown in the key list and in the audit trail for every call this
                key makes.
              </small>
            </div>

            <div className="field" style={{ marginBottom: 16 }}>
              <label>Environment</label>
              <select
                className="select"
                value={environment}
                onChange={(e) => setEnvironment(e.target.value as KeyEnvironment)}
              >
                <option value="live">Live — ix_live_…</option>
                <option value="test">Test — ix_test_…</option>
              </select>
              <small className="faint" style={{ fontSize: 11.5 }}>
                Only changes the key&apos;s visible prefix, so production and
                staging keys are distinguishable at a glance. Both reach the same
                data.
              </small>
            </div>

            <div className="field" style={{ marginBottom: 20 }}>
              <label>Scopes</label>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 4 }}>
                {scopeOptions.length === 0 && (
                  <span
                    className="faint"
                    style={{ fontSize: 12.5, display: 'inline-flex', alignItems: 'center' }}
                  >
                    <Spinner size={11} />
                    Loading scopes…
                  </span>
                )}
                {scopeOptions.map((s) => (
                  <label
                    key={s.scope}
                    style={{
                      display: 'flex', alignItems: 'center', gap: 9,
                      fontSize: 13, cursor: 'pointer',
                    }}
                  >
                    <input
                      type="checkbox"
                      checked={selectedScopes.includes(s.scope)}
                      onChange={() => toggleScope(s.scope)}
                      style={{ width: 15, height: 15, cursor: 'pointer' }}
                    />
                    <span>{s.label}</span>
                    <span className="mono faint" style={{ fontSize: 11 }}>{s.scope}</span>
                  </label>
                ))}
              </div>
            </div>

            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
              <button className="btn btn-ghost" onClick={onClose}>Cancel</button>
              <button
                className="btn btn-primary"
                onClick={handleCreate}
                disabled={!canSubmit}
              >
                {saving ? 'Creating…' : 'Create key'}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>,
    document.body,
  );
}
