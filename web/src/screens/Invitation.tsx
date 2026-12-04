import { useQuery } from '@tanstack/react-query';
import { rememberReturn, useAuth } from '../api/auth';
import { client, unwrapData } from '../api/client';
import { keys, useAction } from '../api/hooks';
import { useI18n } from '../i18n';
import { ErrorNote, Skeleton } from '../ui/components';
import { Link, go } from '../ui/router';
import { useToast } from '../ui/toasts';
import { useErrorText } from '../ui/useErrorText';

/** Invitation landing: the preview advertises no YAP or grant (SEC-I3). Joining needs a session. */
export function Invitation({ code }: { code: string }) {
  const { t, yap } = useI18n();
  const { toast } = useToast();
  const err = useErrorText();
  const { status } = useAuth();
  const q = useQuery({ queryKey: ['invitation', code], queryFn: () => unwrapData(client.GET('/invitations/{code}', { params: { path: { code } } })), retry: false });
  const join = useAction({
    run: (v: { version: number }, key) => unwrapData(client.POST('/invitations/{code}/join', { params: { path: { code }, header: { 'Idempotency-Key': key } }, body: { house_rules_version: v.version } })),
    invalidate: () => [keys.communities, keys.balance],
    onSuccess: (r) => {
      if (r.welcome_grant?.status === 'CREDITED') toast('ok', t.grantUi.joinedToast(yap(r.welcome_grant.amount)));
      go(`/c/${r.community.community_id}`, { replace: true });
    },
  });
  if (q.isPending) return <Skeleton />;
  if (q.error) return <ErrorNote text={err(q.error)} />;
  const p = q.data;
  const signIn = (): void => {
    rememberReturn(`/i/${code}`);
    go('/login');
  };
  return (
    <div className="stack">
      <div className="stack-sm">
        <span className="kicker">{t.app.name}</span>
        <h1>{p.community_name}</h1>
        {p.description && <p className="muted pre">{p.description}</p>}
        <p className="small muted">{t.common.members(p.active_member_count)}{p.invited_by ? ` · ${p.invited_by}` : ''}</p>
      </div>
      {p.house_rules.length > 0 && (
        <section className="card stack-sm" aria-labelledby="hr">
          <h2 id="hr">{t.community.houseRules}</h2>
          <ol>{p.house_rules.map((r, i) => <li key={i}>{r}</li>)}</ol>
        </section>
      )}
      {join.error && <ErrorNote text={err(join.error)} />}
      {status === 'in' ? (
        <button className="btn primary" disabled={join.isPending} onClick={() => join.mutate({ version: p.house_rules_version })}>{join.isPending ? t.common.saving : t.invite.join}</button>
      ) : (
        <button className="btn primary" onClick={signIn}>{t.invite.signIn}</button>
      )}
      <p className="small muted"><Link to="/rules">{t.auth.readRules}</Link></p>
    </div>
  );
}
