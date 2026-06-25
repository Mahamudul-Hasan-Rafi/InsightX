'use client';

import { useState, useEffect, useRef, Suspense } from 'react';
import { useSearchParams, useRouter } from 'next/navigation';
import Icon from '@/app/component/Icon';
import BarChart from '@/app/component/BarChart';
import LineChart from '@/app/component/LineChart';
import SqlBlock from '@/app/component/SqlBlock';
import { useAuth } from '@/app/component/AuthProvider';
import { SAMPLE_CHAT, SUGGESTIONS } from '@/lib/dummy-data';
import type { Message, InsightData } from '@/lib/types';

function timeGreeting(): string {
  const h = new Date().getHours();
  if (h < 12) return 'Good morning';
  if (h < 17) return 'Good afternoon';
  return 'Good evening';
}

/* ── inline rich text: **bold** → <strong> ── */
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

/* ── a single AI response card ── */
function InsightResult({ insight, onFollowup }: { insight: InsightData; onFollowup: (t: string) => void }) {
  return (
    <div className="insight-body fade-up">
      <div className="insight-narrative">
        <RichText text={insight.narrative} />
      </div>

      {insight.chart && (
        <div className="insight-card">
          <div className="insight-card-head">
            <Icon name={insight.chartType === 'line' ? 'line' : 'chart'} />
            {insight.chartTitle}
            <div className="toolbar">
              <button className="icon-btn" title="Download"><Icon name="download" size={15} /></button>
            </div>
          </div>
          {insight.chartType === 'line'
            ? <div style={{ padding: '14px 8px 4px' }}>
                <LineChart data={insight.chart.map(c => ({ v: c.value }))} height={150} />
              </div>
            : <BarChart data={insight.chart} unit="%" />
          }
        </div>
      )}

      {insight.table && (
        <div className="insight-card">
          <div className="insight-card-head">
            <Icon name="table" /> Result set
            <span className="pill" style={{ marginLeft: 8 }}>{insight.table.rows.length} rows</span>
            <div className="toolbar">
              <button className="icon-btn" title="Export"><Icon name="download" size={15} /></button>
            </div>
          </div>
          <div className="insight-table">
            <table>
              <thead>
                <tr>{insight.table.cols.map((c, i) => <th key={i}>{c}</th>)}</tr>
              </thead>
              <tbody>
                {insight.table.rows.map((row, i) => (
                  <tr key={i}>{row.map((cell, j) => <td key={j}>{cell}</td>)}</tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {insight.sql && <SqlBlock sql={insight.sql} />}

      {insight.meta && (
        <div className="insight-meta">
          <span><Icon name="table" /> {insight.meta.rows} rows</span>
          <span><Icon name="clock" /> {(insight.meta.ms / 1000).toFixed(1)}s</span>
          <span><Icon name="coins" /> {insight.meta.tokens.toLocaleString()} tokens</span>
          <span style={{ marginLeft: 'auto', display: 'flex', gap: 4 }}>
            <button className="btn btn-subtle btn-sm"><Icon name="pin" size={13} /> Save</button>
            <button className="btn btn-subtle btn-sm"><Icon name="refresh" size={13} /> Re-run</button>
          </span>
        </div>
      )}

      {insight.followups && (
        <div className="followups">
          <div className="fu-label">Suggested follow-ups</div>
          <div className="fu-chips">
            {insight.followups.map((f, i) => (
              <button className="fu-chip" key={i} onClick={() => onFollowup(f)}>
                <Icon name="sparkle" /> {f}
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

/* ── chat view (reads ?chat= search param) ── */
function InsightChat() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const { user } = useAuth();
  const displayName = user?.name ?? user?.username ?? 'User';
  const chatId = searchParams.get('chat');

  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState('');
  const [thinking, setThinking] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    // TODO: replace with getConversation(chatId) API call
    setMessages(chatId === 'c1' ? SAMPLE_CHAT.messages : []);
    setThinking(false);
  }, [chatId]);

  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
  }, [messages, thinking]);

  const send = (text?: string) => {
    const q = (text ?? input).trim();
    if (!q || thinking) return;

    if (!chatId) router.push('/insight?chat=new-1', { scroll: false });

    setMessages(m => [...m, { role: 'user', text: q }]);
    setInput('');
    if (taRef.current) taRef.current.style.height = 'auto';
    setThinking(true);

    // TODO: replace with sendInsightQuery() API call
    setTimeout(() => {
      setThinking(false);
      const aiMsg = SAMPLE_CHAT.messages.find(m => m.role === 'assistant');
      if (aiMsg?.role === 'assistant') {
        setMessages(m => [...m, aiMsg]);
      }
    }, 1500);
  };

  const handleKey = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
  };

  const handleChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    setInput(e.target.value);
    e.target.style.height = 'auto';
    e.target.style.height = Math.min(e.target.scrollHeight, 160) + 'px';
  };

  const empty = messages.length === 0 && !thinking;

  return (
    <div className="insight-page">
      <div className="chat-scroll" ref={scrollRef}>
        {empty ? (
          <div className="chat-empty fade-up">
            <div className="hi">
              <div className="spark"><Icon name="sparkle" size={22} /></div>
              <div>
                <h2>{timeGreeting()}, {displayName}</h2>
              </div>
            </div>
            <p className="lead">
              Ask anything about your connected banking data in plain language.
              InsightX writes the query, runs it, and explains the result.
            </p>
            <div className="suggest-grid">
              {SUGGESTIONS.map((s, i) => (
                <button className="suggest-card" key={i} onClick={() => send(s.text)}>
                  <span className="si"><Icon name={s.icon} /></span>
                  {s.text}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="chat-col">
            {messages.map((m, i) =>
              m.role === 'user' ? (
                <div className="msg-user fade-up" key={i}>
                  <div className="bubble">{m.text}</div>
                </div>
              ) : (
                <div className="msg-assistant" key={i}>
                  <div className="msg-avatar"><Icon name="sparkle" size={17} /></div>
                  <InsightResult insight={m.insight} onFollowup={send} />
                </div>
              )
            )}
            {thinking && (
              <div className="msg-assistant fade-in">
                <div className="msg-avatar"><Icon name="sparkle" size={17} /></div>
                <div className="thinking">
                  Analyzing your data
                  <span className="dots"><i /><i /><i /></span>
                </div>
              </div>
            )}
          </div>
        )}
      </div>

      <div className="composer-wrap">
        <div className="composer">
          <div className="composer-box">
            <textarea
              ref={taRef}
              value={input}
              onChange={handleChange}
              onKeyDown={handleKey}
              rows={1}
              placeholder="Ask about deposits, loans, customers, transactions…"
            />
            <div className="composer-bar">
              <button className="source-chip">
                <span className="dot-g" />
                Core Banking · Oracle
                <Icon name="chevronD" />
              </button>
              <button
                className="composer-send"
                disabled={!input.trim() || thinking}
                onClick={() => send()}
              >
                <Icon name="send" size={17} />
              </button>
            </div>
          </div>
          <p className="composer-hint">
            InsightX reads your annotated schema &amp; glossary. Always verify figures before reporting.
          </p>
        </div>
      </div>
    </div>
  );
}

export default function InsightPage() {
  return (
    <Suspense fallback={<div className="insight-page"><div className="chat-scroll" /></div>}>
      <InsightChat />
    </Suspense>
  );
}
