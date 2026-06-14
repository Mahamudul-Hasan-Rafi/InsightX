'use client';

import { useState } from 'react';
import Icon from '@/app/component/Icon';
import DBLogo from '@/app/component/DBLogo';
import { DB_TYPES, CONNECTED, TABLES, TABLE_COLUMNS, RELATIONSHIPS } from '@/lib/dummy-data';
import type { DbType, ConnectedSource, TableInfo } from '@/lib/types';

/* ─── Credential Modal ─── */
function CredentialModal({ db, onClose }: { db: DbType; onClose: () => void }) {
  const [testing, setTesting] = useState(false);
  const [tested,  setTested]  = useState(false);

  const test = () => {
    setTesting(true);
    // TODO: replace with real test-connection API call
    setTimeout(() => { setTesting(false); setTested(true); }, 1300);
  };

  return (
    <div className="overlay" onClick={onClose}>
      <div className="modal" onClick={e => e.stopPropagation()} style={{ maxWidth: 520 }}>
        <div className="modal-head">
          <DBLogo slug={db.id} size={38} radius={10} letter={db.letter} color={db.color} />
          <div><h2>Connect {db.name}</h2></div>
          <button className="icon-btn x" onClick={onClose}><Icon name="x" /></button>
        </div>
        <div className="modal-body">
          <div className="grid" style={{ gap: 14 }}>
            <div className="field">
              <label>Connection name</label>
              <input className="input" placeholder={db.name === 'Oracle DB' ? 'e.g. Core Banking' : `e.g. ${db.name}`} />
            </div>
            <div className="row">
              <div className="field" style={{ flex: 2 }}>
                <label>Host</label>
                <input className="input mono" placeholder="db.bank.internal" />
              </div>
              <div className="field" style={{ flex: 1 }}>
                <label>Port</label>
                <input className="input mono" defaultValue={db.port} />
              </div>
            </div>
            <div className="field">
              <label>{db.id === 'oracle' ? 'Service name / SID' : 'Database'}</label>
              <input className="input mono" placeholder={db.id === 'oracle' ? 'COREPDB' : 'analytics'} />
            </div>
            <div className="row">
              <div className="field" style={{ flex: 1 }}>
                <label>Username</label>
                <input className="input" placeholder="readonly_svc" />
              </div>
              <div className="field" style={{ flex: 1 }}>
                <label>Password</label>
                <input className="input" type="password" placeholder="••••••••••" />
              </div>
            </div>
            <label style={{ display: 'flex', alignItems: 'center', gap: 9, cursor: 'pointer', fontSize: 13, color: 'var(--text-muted)', fontWeight: 500 }}>
              <input type="checkbox" defaultChecked /> Use SSL / TLS encrypted connection
            </label>
            {tested && (
              <div className="pill pill-green" style={{ alignSelf: 'flex-start', padding: '6px 12px' }}>
                <Icon name="check" size={14} /> Connection successful · 24 tables found
              </div>
            )}
          </div>
        </div>
        <div className="modal-foot">
          <button className="btn btn-ghost" onClick={test} disabled={testing}>
            <Icon name="plug" size={14} /> {testing ? 'Testing…' : 'Test connection'}
          </button>
          <button className="btn btn-primary" onClick={onClose}>
            <Icon name="check" size={14} /> Connect
          </button>
        </div>
      </div>
    </div>
  );
}

/* ─── Table list for a connected source ─── */
function TableListView({ source, onBack, onTable }: { source: ConnectedSource; onBack: () => void; onTable: (t: TableInfo) => void }) {
  return (
    <div className="page-inner fade-up">
      <button className="back-link" onClick={onBack}><Icon name="chevronL" /> Data sources</button>
      <div className="between" style={{ margin: '6px 0 22px' }}>
        <div className="row" style={{ alignItems: 'center', gap: 14 }}>
          <DBLogo slug={source.slug} size={44} radius={12} letter={source.letter} color={source.color} />
          <div>
            <h1 className="section-title">{source.name}</h1>
            <div className="faint mono" style={{ fontSize: 12.5, marginTop: 3 }}>{source.host}</div>
          </div>
        </div>
        <div className="row" style={{ alignItems: 'center' }}>
          <span className="pill pill-green dot">Connected</span>
          <button className="btn btn-ghost btn-sm">
            <Icon name="refresh" size={14} /> Sync now
          </button>
        </div>
      </div>

      <div className="between" style={{ marginBottom: 14 }}>
        <h3 style={{ margin: 0, fontSize: 15 }}>{TABLES.length} tables</h3>
        <div className="pill"><Icon name="filter" size={13} /> Annotation status</div>
      </div>

      <div className="tables-grid">
        {TABLES.map((t, i) => (
          <div className="card table-card" key={i} onClick={() => onTable(t)}>
            <div className="table-ic"><Icon name="table" /></div>
            <div className="tc-meta">
              <b>{t.name}</b>
              <p>{t.desc}</p>
              <div className="row" style={{ gap: 12, marginTop: 7, alignItems: 'center' }}>
                <span className="faint" style={{ fontSize: 11.5, fontWeight: 600 }}>
                  {t.rows} rows · {t.cols} cols
                </span>
              </div>
            </div>
            <div style={{ textAlign: 'right', flexShrink: 0 }}>
              <div className="faint" style={{ fontSize: 11, fontWeight: 700, marginBottom: 5 }}>
                {t.annotated === t.cols
                  ? <span style={{ color: 'var(--success)' }}>Complete</span>
                  : `${t.annotated}/${t.cols}`}
              </div>
              <div className="annot-bar">
                <i style={{
                  width: `${(t.annotated / t.cols) * 100}%`,
                  background: t.annotated === t.cols ? 'var(--success)' : 'var(--warn)',
                }} />
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

/* ─── Column annotation + relationships ─── */
function AnnotateView({ source, table, onBack }: { source: ConnectedSource; table: TableInfo; onBack: () => void }) {
  const [tab, setTab] = useState<'columns' | 'rel'>('columns');

  return (
    <div className="page-inner fade-up">
      <button className="back-link" onClick={onBack}><Icon name="chevronL" /> {source.name}</button>
      <div className="between" style={{ margin: '6px 0 20px' }}>
        <div className="row" style={{ alignItems: 'center', gap: 13 }}>
          <div className="table-ic" style={{ width: 44, height: 44 }}><Icon name="table" size={22} /></div>
          <div>
            <h1 className="section-title mono" style={{ fontWeight: 700 }}>{table.name}</h1>
            <div className="faint" style={{ fontSize: 12.5, marginTop: 3 }}>{table.desc} · {table.rows} rows</div>
          </div>
        </div>
        <button className="btn btn-primary">
          <Icon name="check" size={14} /> Save annotations
        </button>
      </div>

      <div className="card card-pad" style={{ marginBottom: 18, display: 'flex', gap: 13, alignItems: 'flex-start' }}>
        <Icon name="sparkle" size={18} style={{ color: 'var(--accent-text)', marginTop: 2, flexShrink: 0 }} />
        <div style={{ flex: 1 }}>
          <b style={{ fontSize: 13.5 }}>Table description</b>
          <p className="muted" style={{ margin: '4px 0 0', fontSize: 13, lineHeight: 1.5 }}>
            Annotations teach InsightX what each column means, so generated SQL is accurate.
            Describe columns in plain language and define how tables relate.
          </p>
        </div>
      </div>

      <div className="tabs">
        <button className={'tab' + (tab === 'columns' ? ' active' : '')} onClick={() => setTab('columns')}>
          Columns ({TABLE_COLUMNS.length})
        </button>
        <button className={'tab' + (tab === 'rel' ? ' active' : '')} onClick={() => setTab('rel')}>
          Relationships ({RELATIONSHIPS.length})
        </button>
      </div>

      {tab === 'columns' ? (
        <div className="card">
          <table className="tbl">
            <thead><tr>
              <th style={{ width: 200 }}>Column</th>
              <th style={{ width: 130 }}>Type</th>
              <th>Annotation</th>
              <th style={{ width: 60 }}></th>
            </tr></thead>
            <tbody>
              {TABLE_COLUMNS.map((c, i) => (
                <tr key={i} className="col-annot-row">
                  <td>
                    <div className="row" style={{ alignItems: 'center', gap: 8 }}>
                      <span className="mono" style={{ fontWeight: 600, fontSize: 12.5 }}>{c.name}</span>
                      {c.key && <span className={'col-key ' + c.key.toLowerCase()}>{c.key}</span>}
                    </div>
                  </td>
                  <td className="mono faint" style={{ fontSize: 12 }}>{c.type}</td>
                  <td>
                    <input className="annot-input" defaultValue={c.note} placeholder="Describe this column…" />
                  </td>
                  <td>
                    {c.annotated
                      ? <span style={{ color: 'var(--success)', display: 'grid', placeItems: 'center' }}><Icon name="check" size={16} /></span>
                      : <span className="pill pill-amber" style={{ fontSize: 10 }}>Empty</span>
                    }
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="card">
          <div className="card-head">
            <h3>Defined relationships</h3>
            <button className="btn btn-ghost btn-sm" style={{ marginLeft: 'auto' }}>
              <Icon name="plus" size={13} /> Add
            </button>
          </div>
          {RELATIONSHIPS.map((r, i) => (
            <div className="rel-row" key={i}>
              <Icon name="link" size={16} style={{ color: 'var(--accent-text)' }} />
              <span className="mono">{r.from}</span>
              <Icon name="chevronR" size={14} className="rel-arrow" />
              <span className="mono">{r.to}</span>
              <span className="pill pill-blue" style={{ marginLeft: 'auto' }}>{r.type}</span>
              <button className="icon-btn"><Icon name="trash" size={15} /></button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/* ─── Main Data Source page ─── */
export default function DataSourcePage() {
  const [credDb,  setCredDb]  = useState<DbType | null>(null);
  const [source,  setSource]  = useState<ConnectedSource | null>(null);
  const [table,   setTable]   = useState<TableInfo | null>(null);

  if (source && table) {
    return <AnnotateView source={source} table={table} onBack={() => setTable(null)} />;
  }
  if (source) {
    return <TableListView source={source} onBack={() => setSource(null)} onTable={setTable} />;
  }

  return (
    <div className="page-inner fade-up">
      <div className="eyebrow">Connections</div>
      <h1 className="section-title" style={{ margin: '4px 0 4px' }}>Data Source</h1>
      <p className="muted" style={{ margin: '0 0 24px', fontSize: 14 }}>
        Connect a database to start generating insights. InsightX connects to one source at a time.
      </p>

      <h3 style={{ fontSize: 14, margin: '0 0 13px', color: 'var(--text-muted)' }}>Add a connection</h3>
      <div className="conn-cards">
        {DB_TYPES.map(db => (
          <div className="card conn-card" key={db.id} onClick={() => setCredDb(db)}>
            <div className="between" style={{ alignItems: 'flex-start' }}>
              <DBLogo slug={db.id} size={46} radius={12} letter={db.letter} color={db.color} />
              <span className="pill">{db.tag}</span>
            </div>
            <h3>{db.name}</h3>
            <p className="blurb">{db.blurb}</p>
            <div className="conn-cta">Enter credentials <Icon name="chevronR" /></div>
          </div>
        ))}
      </div>

      <h3 style={{ fontSize: 14, margin: '34px 0 13px', color: 'var(--text-muted)' }}>
        Connected sources{' '}
        <span className="pill" style={{ marginLeft: 6 }}>{CONNECTED.length}</span>
      </h3>
      <div className="card">
        {CONNECTED.map(c => (
          <div
            className="connected-row"
            key={c.id}
            onClick={() => c.status === 'connected' && setSource(c)}
          >
            <DBLogo slug={c.slug} size={38} radius={10} letter={c.letter} color={c.color} />
            <div className="connected-meta">
              <b>{c.name}</b>
              <div className="host">{c.host}</div>
            </div>
            <div style={{ textAlign: 'right' }}>
              <div className="faint" style={{ fontSize: 11.5, fontWeight: 600 }}>{c.tables} tables</div>
              <div className="faint" style={{ fontSize: 11, marginTop: 2 }}>{c.lastSync}</div>
            </div>
            {c.status === 'connected'
              ? <span className="pill pill-green dot">Connected</span>
              : <span className="pill pill-amber dot">Syncing</span>}
            <Icon name="chevronR" size={16} style={{ color: 'var(--text-faint)' }} />
          </div>
        ))}
      </div>

      {credDb && <CredentialModal db={credDb} onClose={() => setCredDb(null)} />}
    </div>
  );
}
