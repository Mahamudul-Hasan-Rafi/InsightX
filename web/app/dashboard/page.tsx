import Link from 'next/link';
import Icon from '@/app/component/Icon';
import BarChart from '@/app/component/BarChart';
import { getDashStats, getFrequentQueries, getTokenUsage } from '@/lib/api';
import { SAMPLE_CHAT } from '@/lib/dummy-data';
import type { DashStat } from '@/lib/types';

function StatCard({ s }: { s: DashStat }) {
  const hasDelta = s.delta.startsWith('+') || s.delta.startsWith('−') || s.delta.startsWith('-');
  return (
    <div className="card stat-card">
      <div className="stat-top">
        <div className="stat-ic"><Icon name={s.icon} /></div>
      </div>
      <div className="stat-val">{s.value}</div>
      <div className="stat-label">{s.label}</div>
      <div className={'stat-delta ' + (s.up ? 'up' : 'down')}>
        {hasDelta && <Icon name={s.up ? 'arrowUp' : 'arrowDown'} size={12} />}
        {s.delta}
      </div>
    </div>
  );
}

function RichText({ text }: { text: string }) {
  const parts = text.split(/(\*\*[^*]+\*\*)/g).filter(Boolean);
  return (
    <span>
      {parts.map((p, i) =>
        p.startsWith('**') && p.endsWith('**')
          ? <strong key={i}>{p.slice(2, -2)}</strong>
          : <span key={i}>{p}</span>
      )}
    </span>
  );
}

export default async function DashboardPage() {
  const [stats, queries, tokenUsage] = await Promise.all([
    getDashStats(),
    getFrequentQueries(),
    getTokenUsage(),
  ]);

  const maxTok  = Math.max(...tokenUsage.map(t => t.v));
  const totalTok = tokenUsage.reduce((a, t) => a + t.v, 0);
  const aiMsg    = SAMPLE_CHAT.messages.find(m => m.role === 'assistant');
  const lastInsight = aiMsg?.role === 'assistant' ? aiMsg.insight : null;

  return (
    <div className="page-inner wide fade-up">
      <div className="between" style={{ marginBottom: 22 }}>
        <div>
          <div className="eyebrow">Overview</div>
          <h1 className="section-title" style={{ marginTop: 4 }}>Dashboard</h1>
        </div>
        <Link href="/insight" className="btn btn-primary">
          <Icon name="plus" size={15} /> New insight
        </Link>
      </div>

      {/* Stat cards */}
      <div className="stat-grid" style={{ marginBottom: 18 }}>
        {stats.map((s, i) => <StatCard key={i} s={s} />)}
      </div>

      {/* Main grid: frequent queries + token usage */}
      <div className="dash-grid">
        <div className="card">
          <div className="card-head">
            <Icon name="history" size={17} style={{ color: 'var(--accent-text)' }} />
            <div><h3>Frequently used queries</h3></div>
            <span className="pill pill-blue" style={{ marginLeft: 'auto' }}>Last 30 days</span>
          </div>
          <div>
            {queries.map((q, i) => (
              <Link href="/insight" className="freq-item" key={i}>
                <div className="freq-ic"><Icon name={q.icon} /></div>
                <div className="freq-text">{q.text}</div>
                <div className="freq-runs">{q.runs} runs</div>
                <Icon name="chevronR" size={15} style={{ color: 'var(--text-faint)' }} />
              </Link>
            ))}
          </div>
        </div>

        <div className="card usage-chart">
          <div className="between">
            <div>
              <h3 style={{ margin: 0, fontSize: 14.5 }}>Token usage</h3>
              <div className="faint" style={{ fontSize: 12, marginTop: 2 }}>
                {totalTok.toLocaleString()}K this week
              </div>
            </div>
            <span className="pill pill-green dot">+8.1%</span>
          </div>
          <div className="usage-bars">
            {tokenUsage.map((t, i) => (
              <div className="usage-bar-col" key={i}>
                <div
                  className="usage-bar"
                  style={{ height: `${(t.v / maxTok) * 100}%` }}
                />
                <small>{t.d}</small>
              </div>
            ))}
          </div>
          <div className="between" style={{ marginTop: 18, paddingTop: 14, borderTop: '1px solid var(--border-soft)' }}>
            <div className="faint" style={{ fontSize: 12 }}>Monthly budget</div>
            <div style={{ fontSize: 12.5, fontWeight: 700 }}>
              4.82M <span className="faint">/ 7.8M</span>
            </div>
          </div>
          <div className="annot-bar" style={{ width: '100%', height: 7, marginTop: 8 }}>
            <i style={{ width: '62%' }} />
          </div>
        </div>
      </div>

      {/* Last insight preview */}
      {lastInsight && (
        <div className="card" style={{ marginTop: 18 }}>
          <div className="card-head">
            <Icon name="sparkle" size={17} style={{ color: 'var(--accent-text)' }} />
            <div>
              <h3>Last insight</h3>
              <div className="sub">Generated 12 minutes ago · Core Banking</div>
            </div>
            <Link href="/insight?chat=c1" className="btn btn-ghost btn-sm" style={{ marginLeft: 'auto' }}>
              Open in chat <Icon name="chevronR" size={14} />
            </Link>
          </div>
          <div className="last-insight-preview">
            <div className="q">
              <Icon name="message" size={16} />
              Which branches had the strongest deposit growth in Q1 2026?
            </div>
            <div className="insight-narrative" style={{ fontSize: 13.5, marginBottom: 14 }}>
              <RichText text={lastInsight.narrative} />
            </div>
            {lastInsight.chart && <BarChart data={lastInsight.chart} unit="%" />}
          </div>
        </div>
      )}
    </div>
  );
}
