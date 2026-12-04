import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { ApiError, type Schemas } from '../api/client';
import { keys, useCommunity, useMembers } from '../api/hooks';
import { etag, useOp } from '../api/ops';
import { useI18n } from '../i18n';
import { Who, ErrorNote, Pill } from '../ui/components';
import { ConfirmButton, ReasonForm } from '../ui/flows';
import { go } from '../ui/router';
import { useErrorText } from '../ui/useErrorText';

type Member = Schemas['Member'];

/** Role changes, removal, ownership transfer, closing and leaving (If-Match: "v<version>", api.md OC-2). */
export function useCommunityOps(cid: string) {
  const c = useCommunity(cid);
  const qc = useQueryClient();
  const version = c.data?.version ?? 0;
  const h = { 'If-Match': etag(version) };
  const inv = () => [keys.community(cid), keys.members(cid), keys.communities];
  const refetchOnConflict = (e: unknown): void => {
    if (e instanceof ApiError && e.code === 'VERSION_CONFLICT') void qc.invalidateQueries({ queryKey: keys.community(cid) });
  };
  const role = useOp<{ id: string; role: 'ADMIN' | 'MEMBER' }>((v) => ({ method: 'PUT', path: '/communities/{community_id}/members/{member_id}/role', pathParams: { community_id: cid, member_id: v.id }, headers: h, body: { role: v.role } }), inv);
  const remove = useOp<{ id: string; reason: string }>((v) => ({ path: '/communities/{community_id}/members/{member_id}/removal', pathParams: { community_id: cid, member_id: v.id }, headers: h, body: { reason: v.reason } }), inv);
  const transfer = useOp<string>((id) => ({ path: '/communities/{community_id}/ownership-transfer', pathParams: { community_id: cid }, headers: h, body: { new_owner_member_id: id } }), inv);
  const close = useOp<{ name: string }>((v) => ({ path: '/communities/{community_id}/closure', pathParams: { community_id: cid }, headers: h, body: { confirm_name: v.name } }), inv);
  const leave = useOp<void>(() => ({ path: '/communities/{community_id}/leave', pathParams: { community_id: cid } }), inv, () => go('/'));
  for (const m of [role, remove, transfer, close]) if (m.error) refetchOnConflict(m.error);
  return { community: c.data, role, remove, transfer, close, leave };
}

export function MemberAdmin({ cid, m }: { cid: string; m: Member }) {
  const { t } = useI18n();
  const { community, role, remove } = useCommunityOps(cid);
  const [open, setOpen] = useState(false);
  const mine = community?.my_membership.role;
  const canAdmin = mine === 'OWNER' || mine === 'ADMIN';
  if (!canAdmin || m.member.is_me || m.role === 'OWNER') return null;
  const next = m.role === 'ADMIN' ? 'MEMBER' : 'ADMIN';
  return (
    <div className="stack-sm" style={{ width: '100%' }}>
      <button type="button" className="btn small ghost" aria-expanded={open} onClick={() => setOpen(!open)}>{t.settingsUi.roles}</button>
      {open && (
        <div className="stack-sm">
          {mine === 'OWNER' && <ConfirmButton label={next === 'ADMIN' ? t.settingsUi.makeAdmin : t.settingsUi.makeMember} pending={role.isPending} error={role.error} onRun={() => role.mutate({ id: m.member.member_id, role: next })} />}
          <ReasonForm danger label={t.settingsUi.removeReason} cta={t.settingsUi.removeCta} pending={remove.isPending} error={remove.error} onSubmit={(reason) => remove.mutate({ id: m.member.member_id, reason })} />
        </div>
      )}
    </div>
  );
}

export function DangerZone({ cid }: { cid: string }) {
  const { t } = useI18n();
  const err = useErrorText();
  const { community, transfer, close, leave } = useCommunityOps(cid);
  const members = useMembers(cid);
  const [target, setTarget] = useState('');
  const [name, setName] = useState('');
  if (!community) return null;
  const owner = community.my_membership.role === 'OWNER';
  return (
    <section className="card stack" aria-label={t.settingsUi.close}>
      {owner ? (
        <>
          <div className="stack-sm">
            <h2>{t.settingsUi.transfer}</h2>
            <select aria-label={t.settingsUi.transfer} value={target} onChange={(e) => setTarget(e.target.value)}><option value="">{t.create.pick}</option>{(members.data ?? []).filter((m) => !m.member.is_me).map((m) => <option key={m.member.member_id} value={m.member.member_id}>{m.member.display_name}</option>)}</select>
            <ConfirmButton label={t.settingsUi.transferCta} pending={transfer.isPending} error={transfer.error} onRun={() => target && transfer.mutate(target)} />
          </div>
          <div className="stack-sm">
            <h2>{t.settingsUi.close}</h2>
            <p className="small muted">{t.settingsUi.closeLead}</p>
            <input aria-label={t.community.name} value={name} onChange={(e) => setName(e.target.value)} />
            {close.error ? <ErrorNote text={err(close.error)} /> : null}
            {close.isSuccess && <Pill>{t.settingsUi.closeProgress}</Pill>}
            <button className="btn danger" disabled={close.isPending || name !== community.name} onClick={() => close.mutate({ name })}>{t.settingsUi.closeCta}</button>
          </div>
        </>
      ) : (
        <ConfirmButton danger label={t.settingsUi.leave} pending={leave.isPending} error={leave.error} onRun={() => leave.mutate()} />
      )}
    </section>
  );
}

export { Who };
