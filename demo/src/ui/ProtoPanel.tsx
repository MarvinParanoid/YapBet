import { useApp } from '../state/store';
import type { HiddenTerm, Lang, PoolDisplay, ProbabilityMode, ProtoSettings, Theme, VerifyDetail, ChallengeAcceptFlow } from '../state/types';
import { DAY, HOUR } from '../state/util';
import { Dialog, displayName, Seg } from './components';
import { fmtDate } from './format';
import { go } from './router';

export function ProtoPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { s, t, set, reset, toast, lang } = useApp();
  const p = s.proto;
  const patch = (x: Partial<ProtoSettings>): void => set({ type: 'PROTO', patch: x });
  const members = Object.values(s.members);

  return (
    <Dialog open={open} onClose={onClose} title={t.proto.title} drawer>
      <p className="small muted">{t.proto.hint}</p>
      <p className="proto-note">{t.proto.mockNote}</p>

      <div className="field">
        <label htmlFor="acting">{t.proto.actingAs}</label>
        <select id="acting" value={s.actingAs} onChange={(e) => set({ type: 'ACT_AS', memberId: e.target.value })}>
          {members.map((m) => (
            <option key={m.id} value={m.id}>
              {displayName(m, s.proto.lang)}
              {m.id === s.me ? ' ★' : ''}
            </option>
          ))}
        </select>
        <span className="hint">{t.proto.actingHint}</span>
      </div>

      <div className="field">
        <span className="label">{t.proto.clock}</span>
        <span className="num">{fmtDate(s.now, lang)}</span>
        <div className="row" role="group" aria-label={t.proto.advance}>
          <button type="button" className="btn ghost small" onClick={() => set({ type: 'TICK', ms: HOUR })}>{t.proto.hour}</button>
          <button type="button" className="btn ghost small" onClick={() => set({ type: 'TICK', ms: 6 * HOUR })}>{t.proto.sixHours}</button>
          <button type="button" className="btn ghost small" onClick={() => set({ type: 'TICK', ms: DAY })}>{t.proto.day}</button>
          <button type="button" className="btn ghost small" onClick={() => set({ type: 'TICK', ms: 3 * DAY })}>{t.proto.threeDays}</button>
        </div>
      </div>

      <h3>{t.proto.experiments}</h3>
      <div className="field">
        <span className="label">{t.proto.probabilityMode}</span>
        <Seg<ProbabilityMode> label={t.proto.probabilityMode} value={p.probabilityMode} onChange={(v) => patch({ probabilityMode: v })}
          options={(['required', 'optional', 'separate'] as const).map((v) => ({ value: v, label: t.proto.probabilityModes[v] }))} />
      </div>
      <div className="field">
        <span className="label">{t.proto.poolDisplay}</span>
        <Seg<PoolDisplay> label={t.proto.poolDisplay} value={p.poolDisplay} onChange={(v) => patch({ poolDisplay: v })}
          options={(['share', 'multiplier', 'both'] as const).map((v) => ({ value: v, label: t.proto.poolDisplays[v] }))} />
      </div>
      <div className="field">
        <span className="label">{t.proto.hiddenTerm}</span>
        <Seg<HiddenTerm> label={t.proto.hiddenTerm} value={p.hiddenTerm} onChange={(v) => patch({ hiddenTerm: v })}
          options={(['hidden_identity', 'names_hidden', 'totals_only'] as const).map((v) => ({ value: v, label: t.visibility.hidden[v] }))} />
      </div>
      <div className="field">
        <span className="label">{t.proto.verifyDetail}</span>
        <Seg<VerifyDetail> label={t.proto.verifyDetail} value={p.verifyDetail} onChange={(v) => patch({ verifyDetail: v })}
          options={(['simple', 'technical'] as const).map((v) => ({ value: v, label: t.proto.verifyDetails[v] }))} />
      </div>
      <div className="field">
        <span className="label">{t.proto.challengeAccept}</span>
        <Seg<ChallengeAcceptFlow> label={t.proto.challengeAccept} value={p.challengeAccept} onChange={(v) => patch({ challengeAccept: v })}
          options={(['direct', 'review'] as const).map((v) => ({ value: v, label: t.proto.challengeAccepts[v] }))} />
      </div>

      <h3>{t.proto.display}</h3>
      <div className="field">
        <span className="label">{t.proto.language}</span>
        <Seg<Lang> label={t.proto.language} value={p.lang} onChange={(v) => patch({ lang: v })}
          options={[{ value: 'en', label: 'English' }, { value: 'ru', label: 'Русский' }]} />
      </div>
      <div className="field">
        <span className="label">{t.proto.theme}</span>
        <Seg<Theme> label={t.proto.theme} value={p.theme} onChange={(v) => patch({ theme: v })}
          options={(['system', 'light', 'dark'] as const).map((v) => ({ value: v, label: t.proto.themes[v] }))} />
      </div>
      <label className="check">
        <input type="checkbox" checked={p.pseudoLong} onChange={(e) => patch({ pseudoLong: e.target.checked })} />
        <span>{t.proto.pseudo}</span>
      </label>

      <h3>{t.proto.states}</h3>
      <label className="check">
        <input type="checkbox" checked={p.latency} onChange={(e) => patch({ latency: e.target.checked })} />
        <span>{t.proto.latency}</span>
      </label>
      <label className="check">
        <input type="checkbox" checked={p.failNext} onChange={(e) => patch({ failNext: e.target.checked })} />
        <span>{t.proto.failNext}</span>
      </label>
      <label className="check">
        <input type="checkbox" checked={p.showLoading} onChange={(e) => patch({ showLoading: e.target.checked })} />
        <span>{t.proto.loading}</span>
      </label>

      <h3>{t.proto.reset}</h3>
      <div className="row">
        <button type="button" className="btn ghost small" onClick={() => { reset('established'); toast('info', t.proto.resetDone); onClose(); }}>
          {t.proto.resetEstablished}
        </button>
        <button type="button" className="btn ghost small" onClick={() => { reset('fresh'); toast('info', t.proto.resetDone); onClose(); }}>
          {t.proto.resetFresh}
        </button>
      </div>
      <button type="button" className="btn link" onClick={() => { go('/design'); onClose(); }}>
        {t.proto.openDesign}
      </button>
    </Dialog>
  );
}
