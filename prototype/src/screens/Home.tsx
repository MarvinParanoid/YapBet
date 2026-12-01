import { useState } from 'react';
import { balance, marketStatus } from '../state/logic';
import { tasksFor, type Task } from '../state/selectors';
import { useApp } from '../state/store';
import { AvatarStack, CommunityBadge, Empty, Pts } from '../ui/components';
import { fmtRel } from '../ui/format';
import { go, Link } from '../ui/router';

export function TaskList({ tasks }: { tasks: Task[] }) {
  const { s, t, tr, lang } = useApp();
  if (!tasks.length) return <p className="small muted">{t.home.waitingEmpty}</p>;
  return (
    <ul className="stack-sm" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
      {tasks.map((k) => {
        const isCh = k.kind === 'accept_challenge' || k.kind === 'respond_challenge' || k.kind === 'propose_challenge' || k.kind === 'arbitrate';
        const href = isCh ? `/c/${k.communityId}/ch/${k.refId}` : `/c/${k.communityId}/m/${k.refId}`;
        const title = isCh ? s.challenges[k.refId]?.claim : s.markets[k.refId]?.question;
        return (
          <li key={`${k.kind}-${k.refId}`} className="card tight flat">
            <span className="kicker">{t.tasks[k.kind]}</span>
            <div>
              <Link to={href}>{title ? tr(title) : k.refId}</Link>
            </div>
            {k.due && <span className="small muted">{fmtRel(k.due, s.now, lang)}</span>}
          </li>
        );
      })}
    </ul>
  );
}

export function Home() {
  const { s, t, tr } = useApp();
  const [code, setCode] = useState('');
  const [codeErr, setCodeErr] = useState(false);
  const mine = Object.values(s.communities).filter((c) => c.members.includes(s.actingAs));
  const invites = s.actingAs === s.me ? s.invitations.map((id) => s.communities[id]).filter((c) => c !== undefined) : [];
  const tasks = tasksFor(s, s.actingAs);

  const openCode = (): void => {
    const c = Object.values(s.communities).find((x) => x.inviteCode.toLowerCase() === code.trim().toLowerCase());
    if (!c) {
      setCodeErr(true);
      return;
    }
    go(`/join/${c.inviteCode}`);
  };

  return (
    <div className="content">
      <main id="main" tabIndex={-1} className="stack">
        <h1>{t.home.title}</h1>
        {invites.length > 0 && (
          <section className="stack-sm" aria-labelledby="inv">
            <h2 id="inv">{t.home.invitations}</h2>
            {invites.map((c) => (
              <div key={c.id} className="card accent row between">
                <div className="chead">
                  <CommunityBadge c={c} size="lg" />
                  <div>
                    <span className="kicker">{t.home.invitedTo}</span>
                    <div className="question">{tr(c.name)}</div>
                    <span className="small muted who"><AvatarStack ids={c.members} size="sm" max={5} /> {t.common.members(c.members.length)}</span>
                  </div>
                </div>
                <Link className="btn" to={`/join/${c.inviteCode}`}>{t.home.openInvite}</Link>
              </div>
            ))}
          </section>
        )}
        {mine.length === 0 ? (
          <Empty>
            <strong>{t.home.noCommunities}</strong>
            <br />
            {t.home.noCommunitiesHint}
          </Empty>
        ) : (
          <ul className="stack-sm" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
            {mine.map((c) => {
              const open = Object.values(s.markets).filter((m) => m.communityId === c.id && !m.archived && marketStatus(s, m) === 'open').length;
              return (
                <li key={c.id} className="card row between">
                  <div className="chead">
                    <CommunityBadge c={c} size="lg" />
                    <div className="stack-sm" style={{ gap: 4 }}>
                      <Link className="question" to={`/c/${c.id}`}>{tr(c.name)}</Link>
                      <span className="small muted">{tr(c.tagline)}</span>
                      <span className="small muted who">
                        <AvatarStack ids={c.members} size="sm" max={5} /> {t.common.members(c.members.length)} · {t.home.openMarkets(open)}
                      </span>
                    </div>
                  </div>
                  <div style={{ textAlign: 'right' }}>
                    <span className="kicker">{t.home.balanceIn}</span>
                    <div className="big-figure" style={{ fontSize: '1.15rem' }}><Pts n={balance(s, c.id, s.actingAs)} /></div>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
        <form className="card stack-sm" onSubmit={(e) => { e.preventDefault(); openCode(); }} noValidate>
          <div className="field">
            <label htmlFor="code">{t.home.code}</label>
            <div className="row" style={{ flexWrap: 'nowrap' }}>
              <input id="code" type="text" value={code} onChange={(e) => { setCode(e.target.value); setCodeErr(false); }} placeholder={t.home.codeHint} aria-invalid={codeErr} aria-describedby="code-err" autoCapitalize="characters" />
              <button type="submit" className="btn ghost">{t.home.openInvite}</button>
            </div>
            {codeErr && <span id="code-err" className="err" role="alert">{t.home.codeUnknown}</span>}
          </div>
        </form>
      </main>
      <aside className="rail" aria-labelledby="waiting">
        <section className="card">
          <h2 id="waiting" className="section-title">{t.home.waiting}</h2>
          <TaskList tasks={tasks} />
        </section>
      </aside>
    </div>
  );
}
