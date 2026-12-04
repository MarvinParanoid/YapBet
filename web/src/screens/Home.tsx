import { useState, type FormEvent } from 'react';
import { WELCOME_FLAG } from './Auth';
import { useAuth } from '../api/auth';
import { keys, useCreateCommunity, useMyCommunities, useNotifications, useMarkNotificationsRead, useTasks, useBalance } from '../api/hooks';
import { useI18n } from '../i18n';
import { fmtRel, ts } from '../lib/format';
import { serverNow } from '../lib/serverTime';
import { CommunityBadge, Dialog, Empty, ErrorNote, Pill, Skeleton, Yap, hueOf } from '../ui/components';
import { Link, go, type HomeTab } from '../ui/router';
import { useErrorText } from '../ui/useErrorText';
import { useQueryClient } from '@tanstack/react-query';
import type { Schemas } from '../api/client';
import { useDisclosure } from './Economy';

function refPath(ref: Schemas['ItemRef'] | null | undefined, cid: string | null | undefined): string | null {
  if (!ref || !cid) return cid ? `/c/${cid}` : null;
  if (ref.type === 'MARKET') return `/c/${cid}/m/${ref.id}`;
  if (ref.type === 'CHALLENGE') return `/c/${cid}/ch/${ref.id}`;
  return `/c/${cid}`;
}

function WelcomeCard() {
  const { t } = useI18n();
  const disclosure = useDisclosure();
  const [shown, setShown] = useState(() => {
    try {
      return sessionStorage.getItem(WELCOME_FLAG) === '1';
    } catch {
      return false;
    }
  });
  if (!shown) return null;
  return (
    <section className="card accent stack-sm" aria-labelledby="wc" data-testid="welcome-card">
      <h2 id="wc">{t.auth.welcomeTitle}</h2>
      <p>{disclosure.loaded ? disclosure.what : t.auth.welcomeBody}</p>
      <div className="row">
        <Link to="/rules" className="btn">{t.auth.welcomeRules}</Link>
        <button className="btn primary" onClick={() => { try { sessionStorage.removeItem(WELCOME_FLAG); } catch { /* ignore */ } setShown(false); }}>{t.auth.welcomeOk}</button>
      </div>
    </section>
  );
}

function NewCommunity({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t, lang } = useI18n();
  const err = useErrorText();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [rules, setRules] = useState('');
  const create = useCreateCommunity();
  const submit = (e: FormEvent): void => {
    e.preventDefault();
    const house_rules = rules.split('\n').map((x) => x.trim()).filter(Boolean);
    create.mutate({ name: name.trim(), description: description.trim(), house_rules, locale: lang }, { onSuccess: (c) => { onClose(); go(`/c/${c.community_id}`); } });
  };
  return (
    <Dialog open={open} onClose={onClose} title={t.community.newTitle}>
      <form className="stack" onSubmit={submit}>
        <div className="field"><label htmlFor="cn">{t.community.name}</label><input id="cn" value={name} onChange={(e) => setName(e.target.value)} maxLength={80} required /></div>
        <div className="field"><label htmlFor="cd">{t.community.description}</label><textarea id="cd" value={description} onChange={(e) => setDescription(e.target.value)} /></div>
        <div className="field"><label htmlFor="cr">{t.community.houseRulesLabel}</label><textarea id="cr" value={rules} onChange={(e) => setRules(e.target.value)} /></div>
        {create.error && <ErrorNote text={err(create.error)} />}
        <button className="btn primary" type="submit" disabled={create.isPending || !name.trim()}>{create.isPending ? t.common.saving : t.common.create}</button>
      </form>
    </Dialog>
  );
}

export function Home({ tab }: { tab: HomeTab }) {
  const { t } = useI18n();
  const { session } = useAuth();
  const err = useErrorText();
  const communities = useMyCommunities();
  const [creating, setCreating] = useState(false);
  const tabs: { id: HomeTab; label: string }[] = [
    { id: 'waiting', label: t.home.waiting },
    { id: 'activity', label: t.home.myActivity },
    { id: 'notifications', label: t.notif.title },
  ];
  return (
    <div className="stack">
      <WelcomeCard />
      <div className="row between">
        <h1>{t.home.title}</h1>
        <button className="btn small" onClick={() => setCreating(true)}>{t.home.newCommunity}</button>
      </div>
      <NewCommunity open={creating} onClose={() => setCreating(false)} />
      {communities.isPending ? <Skeleton /> : communities.error ? <ErrorNote text={err(communities.error)} onRetry={() => void communities.refetch()} /> : communities.data.length === 0 ? (
        <Empty action={<button className="btn primary" onClick={() => setCreating(true)}>{t.home.newCommunity}</button>}>{t.home.empty}</Empty>
      ) : (
        <ul className="list">
          {communities.data.map((c) => (
            <li key={c.community_id}>
              <Link to={`/c/${c.community_id}`} className="item">
                <CommunityBadge name={c.name} hue={hueOf(c.community_id)} />
                <span className="grow"><span className="title">{c.name}</span><br /><span className="small muted">{t.common.members(c.active_member_count)}</span></span>
                {c.status === 'CLOSED' && <Pill tone="void">{t.community.closedPill}</Pill>}
              </Link>
            </li>
          ))}
        </ul>
      )}
      <nav className="tabs" aria-label={t.home.sections}>
        {tabs.map((x) => <Link key={x.id} to={x.id === 'waiting' ? '/' : `/?tab=${x.id}`} aria-current={x.id === tab ? 'page' : undefined}>{x.label}</Link>)}
      </nav>
      {tab === 'waiting' && <Waiting />}
      {tab === 'activity' && <MyActivity />}
      {tab === 'notifications' && <Notifications />}
      <p className="sr-only">{session?.user.display_name}</p>
    </div>
  );
}

function Waiting() {
  const { t, lang } = useI18n();
  const q = useTasks();
  if (q.isPending) return <Skeleton />;
  if (q.items.length === 0) return <Empty>{t.home.waitingNone}</Empty>;
  return (
    <ul className="list">
      {q.items.map((k, i) => {
        const path = refPath(k.ref, k.community_id);
        const body = (
          <>
            <span className="grow"><span className="title">{t.tasks.kinds[k.kind] ?? k.kind}</span><br /><span className="small muted">{k.title}</span></span>
            {k.due_at && <span className="small muted">{t.tasks.due} {fmtRel(ts(k.due_at), serverNow(), lang)}</span>}
          </>
        );
        return <li key={i}>{path ? <Link to={path} className="item">{body}</Link> : <div className="item">{body}</div>}</li>;
      })}
    </ul>
  );
}

function MyActivity() {
  const { t } = useI18n();
  const bal = useBalance();
  return (
    <div className="stack-sm">
      <div className="card row between">
        <span className="muted">{t.balance.available}</span>
        {bal.data ? <Yap v={bal.data.balance.available} /> : <Skeleton lines={1} />}
      </div>
      <p className="small muted">{t.home.activityHint}</p>
    </div>
  );
}

function Notifications() {
  const { t, lang } = useI18n();
  const q = useNotifications();
  const qc = useQueryClient();
  const mark = useMarkNotificationsRead();
  if (q.isPending) return <Skeleton />;
  const unread = q.items.filter((n) => !n.read_at);
  return (
    <div className="stack-sm">
      {unread.length > 0 && (
        <button className="btn small ghost" style={{ alignSelf: 'flex-start' }} disabled={mark.isPending} onClick={() => mark.mutate({ notification_ids: unread.map((n) => n.notification_id) }, { onSuccess: () => void qc.invalidateQueries({ queryKey: keys.notifications }) })}>{t.notif.markAll}</button>
      )}
      {q.items.length === 0 ? <Empty>{t.notif.none}</Empty> : (
        <ul className="list">
          {q.items.map((n) => {
            const path = refPath(n.ref, n.community_id);
            const body = (
              <>
                <span className="grow"><span className="title">{t.notif.kinds[n.kind] ?? t.notif.generic}</span><br /><span className="small muted">{fmtRel(ts(n.created_at), serverNow(), lang)}</span></span>
                {!n.read_at && <Pill tone="acid">{t.notif.unread}</Pill>}
              </>
            );
            return <li key={n.notification_id}>{path ? <Link to={path} className="item">{body}</Link> : <div className="item">{body}</div>}</li>;
          })}
        </ul>
      )}
      {q.hasNextPage && <button className="btn small" onClick={() => void q.fetchNextPage()}>{t.common.more}</button>}
    </div>
  );
}
