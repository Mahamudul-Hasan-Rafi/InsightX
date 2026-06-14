import Icon from '@/app/component/Icon';
import { getGlossary } from '@/lib/api';

const CAT_COLOR: Record<string, string> = {
  Risk:     'pill-red',
  Deposits: 'pill-blue',
  Accounts: 'pill-amber',
  Segments: 'pill-purple',
};

export default async function GlossaryPage() {
  const glossary = await getGlossary();

  return (
    <div className="page-inner fade-up">
      <div className="between" style={{ marginBottom: 8 }}>
        <div>
          <div className="eyebrow">Shared vocabulary</div>
          <h1 className="section-title" style={{ marginTop: 4 }}>Glossary</h1>
        </div>
        <button className="btn btn-primary">
          <Icon name="plus" size={15} /> Add keyword
        </button>
      </div>
      <p className="muted" style={{ margin: '0 0 24px', fontSize: 14, maxWidth: 620 }}>
        Define how InsightX should interpret banking terms when they appear in a question.
        These rules keep generated insights consistent across every officer.
      </p>

      <div className="gloss-grid">
        {glossary.map((g, i) => (
          <div className="card gloss-card" key={i}>
            <div className="gc-head">
              <b>{g.term}</b>
              {g.full && <span className="full">{g.full}</span>}
              <span className={`pill ${CAT_COLOR[g.cat] ?? 'pill'}`} style={{ marginLeft: 'auto' }}>
                {g.cat}
              </span>
            </div>
            <div className="behavior">{g.behavior}</div>
            <div className="gc-foot">
              <span className="faint" style={{ fontSize: 11.5, fontWeight: 600, display: 'inline-flex', alignItems: 'center', gap: 5 }}>
                <Icon name="sparkle" size={13} /> Applied in chat
              </span>
              <button className="btn btn-subtle btn-sm" style={{ marginLeft: 'auto' }}>
                <Icon name="edit" size={13} /> Edit
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
