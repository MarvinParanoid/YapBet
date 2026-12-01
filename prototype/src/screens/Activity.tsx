import { positionOf } from '../state/logic';
import { myChallenges, myMarkets } from '../state/selectors';
import { useApp } from '../state/store';
import { Empty } from '../ui/components';
import { ChallengeCard } from './Community';
import { MarketRow } from './parts';

export function Activity() {
  const { s, t } = useApp();
  const markets = myMarkets(s, s.actingAs);
  const predictions = markets.filter((m) => positionOf(m, s.actingAs));
  const roles = markets.filter((m) => !positionOf(m, s.actingAs));
  const challenges = myChallenges(s, s.actingAs);
  return (
    <div className="content single">
      <main id="main" tabIndex={-1} className="stack">
        <h1>{t.activity.title}</h1>
        {markets.length === 0 && challenges.length === 0 ? (
          <Empty>{t.activity.empty}</Empty>
        ) : (
          <>
            <section aria-labelledby="ap">
              <h2 id="ap" className="section-title">{t.activity.predictions} <span className="num muted small">{predictions.length}</span></h2>
              <ul className="mlist">{predictions.map((m) => <MarketRow key={m.id} m={m} />)}</ul>
            </section>
            <section aria-labelledby="ac">
              <h2 id="ac" className="section-title">{t.activity.challenges} <span className="num muted small">{challenges.length}</span></h2>
              {challenges.length ? <ul className="mlist">{challenges.map((c) => <ChallengeCard key={c.id} ch={c} />)}</ul> : <p className="small muted">{t.challenge.empty}</p>}
            </section>
            {roles.length > 0 && (
              <section aria-labelledby="ar">
                <h2 id="ar" className="section-title">{t.activity.roles}</h2>
                <ul className="mlist">{roles.map((m) => <MarketRow key={m.id} m={m} />)}</ul>
              </section>
            )}
          </>
        )}
      </main>
    </div>
  );
}
