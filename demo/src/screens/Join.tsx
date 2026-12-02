import { marketStatus } from '../state/logic';
import { useApp } from '../state/store';
import { Avatar, CommunityBadge, displayName, Empty } from '../ui/components';
import { go, Link } from '../ui/router';
import { MarketRow } from './parts';

export function Join({ code }: { code: string }) {
  const { s, t, tr, run, pending, lang } = useApp();
  const c = Object.values(s.communities).find((x) => x.inviteCode.toLowerCase() === code.toLowerCase());
  if (!c) {
    return (
      <div className="content single">
        <main id="main" tabIndex={-1} className="stack">
          <Empty action={<Link className="btn" to="/">{t.common.goHome}</Link>}>{t.home.codeUnknown}</Empty>
        </main>
      </div>
    );
  }
  const member = c.members.includes(s.actingAs);
  const sample = Object.values(s.markets).filter((m) => m.communityId === c.id && !m.archived && marketStatus(s, m) === 'open').slice(0, 2);

  const join = async (): Promise<void> => {
    if (!s.onboarded && s.actingAs === s.me) {
      go('/welcome');
      return;
    }
    const err = await run({ type: 'JOIN', communityId: c.id }, t.join.joined(tr(c.name)));
    if (!err) go(`/c/${c.id}`);
  };

  return (
    <div className="content single">
      <main id="main" tabIndex={-1} className="stack">
        <span className="kicker">{t.join.title}</span>
        <div className="chead">
          <CommunityBadge c={c} size="lg" />
          <div className="stack-sm" style={{ gap: 4 }}>
            <h1>{tr(c.name)}</h1>
            <p className="muted">{tr(c.tagline)}</p>
          </div>
        </div>
        <section className="card stack-sm" aria-labelledby="jm">
          <h2 id="jm">{t.join.members} · <span className="num">{c.members.length}</span></h2>
          <div className="row">
            {c.members.map((id) => (
              <span key={id} className="who small">
                <Avatar id={id} />
                {displayName(s.members[id], lang).split(' ')[0]}
              </span>
            ))}
          </div>
        </section>
        <section className="card stack-sm" aria-labelledby="jr">
          <h2 id="jr">{t.join.rules}</h2>
          <ul>
            {c.houseRules.map((r, i) => <li key={i}>{tr(r)}</li>)}
          </ul>
        </section>
        {sample.length > 0 && (
          <section aria-labelledby="js">
            <h2 id="js" className="section-title">{t.join.sample}</h2>
            <ul className="mlist">
              {sample.map((m) => <MarketRow key={m.id} m={m} />)}
            </ul>
          </section>
        )}
        <section className="card stack-sm">
          <p><strong>{t.join.allowance}</strong></p>
          <p className="small muted">{t.join.allowanceNote}</p>
          {member ? (
            <div className="row">
              <span>{t.join.already}</span>
              <Link className="btn" to={`/c/${c.id}`}>{t.join.open}</Link>
            </div>
          ) : (
            <button type="button" className="btn" onClick={() => void join()} disabled={pending}>
              {pending ? t.common.saving : t.join.join}
            </button>
          )}
        </section>
      </main>
    </div>
  );
}
