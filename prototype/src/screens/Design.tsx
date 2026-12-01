import { useApp } from '../state/store';
import { Link } from '../ui/router';

export function Design() {
  const { t } = useApp();
  return (
    <div className="content single">
      <main id="main" tabIndex={-1} className="stack">
        <Link to="/" className="small">← {t.common.goHome}</Link>
        <h1>{t.design.title}</h1>
        <p>{t.design.intro}</p>
        <p className="note info">{t.design.social}</p>
        <div className="directions">
          <section className="stack-sm" aria-labelledby="da">
            <h2 id="da">{t.design.a}</h2>
            <div className="specimen a">
              <span style={{ font: '600 0.7rem var(--font-sans)', letterSpacing: '0.08em', textTransform: 'uppercase', color: '#625d52' }}>Lighthouse Dev Team</span>
              <span style={{ font: '600 1.1rem/1.25 var(--font-serif)' }}>{t.design.sample}</span>
              <div style={{ display: 'flex', height: 12, border: '1px solid #b9b09b', borderRadius: 3 }}>
                <span style={{ width: '72%', background: '#0a6658' }} />
                <span style={{ width: '28%', background: '#a23b26' }} />
              </div>
              <span style={{ font: '500 0.8rem var(--font-mono)' }}>72% YES · 28% NO of the pool · ▾ 64%</span>
              <span style={{ justifySelf: 'start', transform: 'rotate(-3deg)', border: '3px double #0a6658', color: '#0a6658', borderRadius: 6, padding: '1px 8px', font: '700 0.75rem var(--font-mono)', letterSpacing: '0.12em' }}>SETTLED · YES</span>
            </div>
            <p className="small">{t.design.aText}</p>
          </section>
          <section className="stack-sm" aria-labelledby="db">
            <h2 id="db">{t.design.b}</h2>
            <div className="specimen b">
              <span style={{ background: '#f0c8ff', borderRadius: 16, padding: '8px 12px', justifySelf: 'start', fontWeight: 700 }}>🌱 {t.design.sample}</span>
              <span style={{ background: '#ffffff', borderRadius: 16, padding: '8px 12px', justifySelf: 'end' }}>👍 YES · 72%</span>
              <span style={{ background: '#ffe3ef', borderRadius: 16, padding: '8px 12px', justifySelf: 'start' }}>👎 NO · 28%</span>
            </div>
            <p className="small">{t.design.bText}</p>
          </section>
          <section className="stack-sm" aria-labelledby="dc">
            <h2 id="dc">{t.design.c}</h2>
            <div className="specimen c">
              <span style={{ color: '#5df59b', fontSize: '0.75rem' }}>▲ LIVE · LIGHTHOUSE</span>
              <span style={{ fontSize: '1rem', color: '#e6fff0' }}>{t.design.sample.toUpperCase()}</span>
              <span style={{ fontSize: '1.6rem', color: '#5df59b' }}>72.0 <small style={{ color: '#ff5e7a' }}>/ 28.0</small></span>
              <span style={{ fontSize: '0.7rem', color: '#7d8b99' }}>VOL 210 · Δ +4.2 · 00:41:07</span>
            </div>
            <p className="small">{t.design.cText}</p>
          </section>
        </div>
      </main>
    </div>
  );
}
