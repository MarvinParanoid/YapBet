import { useState } from 'react';
import { useApp } from '../state/store';
import type { Lang } from '../state/types';
import { Avatar, Logo, Seg } from '../ui/components';
import { go } from '../ui/router';

export function Welcome() {
  const { s, t, set, run } = useApp();
  const [name, setName] = useState(s.members[s.me]?.name ?? '');
  const [adult, setAdult] = useState(false);
  const [tried, setTried] = useState(false);

  const start = async (): Promise<void> => {
    setTried(true);
    if (!adult) return;
    const err = await run({ type: 'ONBOARD', name });
    if (!err) go(s.invitations.length && !Object.values(s.communities).some((c) => c.members.includes(s.me)) ? `/join/${s.communities[s.invitations[0] ?? '']?.inviteCode ?? ''}` : '/');
  };

  return (
    <main id="main" tabIndex={-1} className="welcome stack">
      <div className="row between">
        <span className="brand">
          <Logo size={34} />
          YapBet
        </span>
        <Seg<Lang> label={t.welcome.langLabel} value={s.proto.lang} onChange={(v) => set({ type: 'PROTO', patch: { lang: v } })}
          options={[{ value: 'en', label: 'EN' }, { value: 'ru', label: 'RU' }]} />
      </div>
      <span className="badge-proto">{t.app.badge}</span>
      <h1>
        {t.welcome.title.split(' ').map((w, i, a) => (i === a.length - 1 ? <mark key={i}>{w}</mark> : `${w} `))}
      </h1>
      <p style={{ fontSize: '1.05rem' }}>{t.welcome.lead}</p>
      <div className="card row" aria-hidden="true" style={{ gap: 14 }}>
        <span className="stackav">
          {['u-mira', 'u-dmitri', 'u-olya', 'u-sam', 'u-priya'].map((id) => <Avatar key={id} id={id} />)}
        </span>
        <div className="stack-sm" style={{ flex: '1 1 220px', gap: 6 }}>
          <span className="question" style={{ fontSize: '1rem' }}>{t.design.sample}</span>
          <div className="split"><span className="y" style={{ width: '72%' }} /><span className="n" style={{ width: '28%' }} /><span className="caret" style={{ left: '64%' }} /></div>
        </div>
      </div>
      <section className="card stack-sm" aria-labelledby="how">
        <h2 id="how">{t.welcome.how}</h2>
        <ol className="steps">
          <li>{t.welcome.step1}</li>
          <li>{t.welcome.step2}</li>
          <li>{t.welcome.step3}</li>
        </ol>
      </section>
      <p className="note warn">{t.welcome.playMoney}</p>
      <form
        className="card stack"
        onSubmit={(e) => {
          e.preventDefault();
          void start();
        }}
        noValidate
      >
        <div className="field">
          <label htmlFor="name">{t.welcome.nameLabel}</label>
          <input id="name" type="text" value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" aria-describedby="name-hint" />
          <span id="name-hint" className="hint">{t.welcome.nameHint}</span>
        </div>
        <div className="field">
          <label className="check">
            <input type="checkbox" checked={adult} onChange={(e) => setAdult(e.target.checked)} aria-describedby="adult-hint adult-err" aria-invalid={tried && !adult} />
            <span>{t.welcome.adult}</span>
          </label>
          <span id="adult-hint" className="hint">{t.welcome.adultHint}</span>
          {tried && !adult && <span id="adult-err" className="err" role="alert">{t.welcome.needAdult}</span>}
        </div>
        <button type="submit" className="btn">{t.welcome.start}</button>
      </form>
    </main>
  );
}
