import { useState } from 'react';
import { HIDDEN_MIN_MEMBERS } from '../state/logic';
import { useApp } from '../state/store';
import type { ErrorCode, Visibility } from '../state/types';
import { DAY, looksProhibited } from '../state/util';
import { Avatar, Empty, Seg, useName, VisibilityPill } from '../ui/components';
import { fmtDate, fromLocalInput, toLocalInput } from '../ui/format';
import { go, Link } from '../ui/router';

export function CreateMarket({ cid }: { cid: string }) {
  const { s, t, tr, run, pending, lang } = useApp();
  const name = useName();
  const c = s.communities[cid];
  const [question, setQuestion] = useState('');
  const [criteria, setCriteria] = useState('');
  const [source, setSource] = useState('');
  const [closeAt, setCloseAt] = useState(toLocalInput(s.now + 4 * DAY));
  const [resolveBy, setResolveBy] = useState(toLocalInput(s.now + 6 * DAY));
  const [resolverId, setResolverId] = useState(s.actingAs);
  const [reviewerId, setReviewerId] = useState('');
  const [subjectId, setSubjectId] = useState('');
  const [ambiguity, setAmbiguity] = useState<'invalid' | 'resolver'>('invalid');
  const [visibility, setVisibility] = useState<Visibility>(c && c.members.length >= HIDDEN_MIN_MEMBERS ? c.settings.defaultVisibility : 'open');
  const [checks, setChecks] = useState([false, false, false]);
  const [err, setErr] = useState<ErrorCode | null>(null);
  const [touched, setTouched] = useState(false);

  if (!c || !c.members.includes(s.actingAs)) {
    return (
      <div className="content single">
        <main id="main" tabIndex={-1}>
          <Empty action={<Link className="btn" to="/">{t.common.goHome}</Link>}>{t.predict.notMember}</Empty>
        </main>
      </div>
    );
  }
  const hiddenAllowed = c.members.length >= HIDDEN_MIN_MEMBERS;
  const prohibited = looksProhibited(`${question} ${criteria}`);
  const allChecked = checks.every(Boolean);
  const missingQ = touched && !question.trim();
  const missingC = touched && !criteria.trim();

  const publish = async (): Promise<void> => {
    setTouched(true);
    const e = await run(
      {
        type: 'CREATE_MARKET',
        draft: {
          communityId: cid, question, criteria, source, ambiguity, resolverId, reviewerId: reviewerId || null, subjectId: subjectId || null,
          closeAt: fromLocalInput(closeAt), resolveBy: fromLocalInput(resolveBy), visibility,
        },
      },
      t.create.published,
    );
    setErr(e);
    // reduce() assigns ids from the action sequence: the new market is m<seq + 1>
    if (!e) go(`/c/${cid}/m/m${s.seq + 1}`);
  };

  return (
    <div className="content">
      <main id="main" tabIndex={-1} className="stack">
        <Link to={`/c/${cid}`} className="small">← {tr(c.name)}</Link>
        <h1>{t.create.title}</h1>
        <form className="stack" onSubmit={(e) => { e.preventDefault(); void publish(); }} noValidate>
          <div className="card stack">
            <h2>{t.create2.essentials}</h2>
            <div className="field">
              <label htmlFor="q">{t.create.question} *</label>
              <textarea id="q" rows={2} value={question} onChange={(e) => setQuestion(e.target.value)} placeholder={t.create.questionPh} aria-describedby="q-h q-e" aria-invalid={missingQ || prohibited} aria-required="true" />
              <span id="q-h" className="hint">{t.create.questionHint}</span>
              {missingQ && <span id="q-e" className="err">{t.errors.MISSING_FIELDS}</span>}
              {prohibited && <span className="err" role="alert">{t.errors.PROHIBITED_TOPIC}</span>}
            </div>
            <div className="field">
              <label htmlFor="cr">{t.create.criteria} *</label>
              <textarea id="cr" rows={3} value={criteria} onChange={(e) => setCriteria(e.target.value)} placeholder={t.create.criteriaPh} aria-describedby="cr-h" aria-invalid={missingC} aria-required="true" />
              <span id="cr-h" className="hint">{t.create.criteriaHint}</span>
              {missingC && <span className="err">{t.errors.MISSING_FIELDS}</span>}
            </div>
            <div className="field">
              <label htmlFor="src">{t.create.source}</label>
              <input id="src" type="text" value={source} onChange={(e) => setSource(e.target.value)} placeholder={t.create.sourcePh} />
            </div>
          </div>

          <div className="card stack">
            <h2>{t.create2.when}</h2>
            <div className="row" style={{ alignItems: 'flex-start' }}>
              <div className="field" style={{ flex: '1 1 200px' }}>
                <label htmlFor="close">{t.create.closeAt}</label>
                <input id="close" type="datetime-local" value={closeAt} onChange={(e) => setCloseAt(e.target.value)} />
              </div>
              </div>
            <div className="field">
              <label htmlFor="resolver">{t.create.resolver}</label>
              <select id="resolver" value={resolverId} onChange={(e) => setResolverId(e.target.value)} aria-describedby="res-h">
                {c.members.map((id) => <option key={id} value={id}>{name(id)}</option>)}
              </select>
              <span id="res-h" className="hint">{t.create.resolverHint}</span>
            </div>
          </div>

          <details className="card">
            <summary><b>{t.create2.advanced}</b> <span className="small muted">· {visibility === 'open' ? t.visibility.open : t.visibility.hidden[s.proto.hiddenTerm]}</span></summary>
            <p className="small muted" style={{ margin: '6px 0 12px' }}>{t.create2.advancedHint}</p>
            <div className="stack">
              <div className="row" style={{ alignItems: 'flex-start' }}>
              <div className="field" style={{ flex: '1 1 200px' }}>
                <label htmlFor="rby">{t.create.resolveBy}</label>
                <input id="rby" type="datetime-local" value={resolveBy} onChange={(e) => setResolveBy(e.target.value)} />
              </div>
              </div>
            <div className="field">
              <label htmlFor="reviewer">{t.create.reviewer}</label>
              <select id="reviewer" value={reviewerId} onChange={(e) => setReviewerId(e.target.value)}>
                <option value="">{t.create.reviewerAuto}</option>
                {c.members.filter((id) => id !== resolverId).map((id) => <option key={id} value={id}>{name(id)}</option>)}
              </select>
            </div>
            <div className="field">
              <span className="label">{t.create.ambiguity}</span>
              <Seg<'invalid' | 'resolver'> label={t.create.ambiguity} value={ambiguity} onChange={setAmbiguity}
                options={[{ value: 'invalid', label: t.market.ambiguityInvalid }, { value: 'resolver', label: t.market.ambiguityResolver }]} />
            </div>
            <fieldset className="stack-sm">
              <legend>{t.create.visibility}</legend>
              <label className="check">
                <input type="radio" name="vis" checked={visibility === 'open'} onChange={() => setVisibility('open')} />
                <span><b>{t.visibility.open}</b> — {t.visibility.openHint}</span>
              </label>
              <label className="check">
                <input type="radio" name="vis" checked={visibility === 'hidden'} disabled={!hiddenAllowed} onChange={() => setVisibility('hidden')} aria-describedby="hid-h" />
                <span>
                  <b>{t.visibility.hidden[s.proto.hiddenTerm]}</b> — {t.visibility.hiddenHint}
                  {!hiddenAllowed && <span id="hid-h" className="pill warn" style={{ marginLeft: 6 }}>{t.create.hiddenUnavailable}</span>}
                </span>
              </label>
            </fieldset>
            <div className="field">
              <label htmlFor="subj">{t.create.subject}</label>
              <select id="subj" value={subjectId} onChange={(e) => setSubjectId(e.target.value)} aria-describedby="subj-h">
                <option value="">{t.create.subjectNone}</option>
                {c.members.map((id) => <option key={id} value={id}>{name(id)}</option>)}
              </select>
              {subjectId && <span id="subj-h" className="note small">{t.create.subjectHint}</span>}
            </div>
            </div>
          </details>

          <fieldset className="card stack-sm">
            <legend>{t.create.checklist}</legend>
            {[t.create.check1, t.create.check2, t.create.check3].map((label, i) => (
              <label key={i} className="check">
                <input type="checkbox" checked={checks[i]} onChange={(e) => setChecks(checks.map((x, j) => (j === i ? e.target.checked : x)))} />
                <span>{label}</span>
              </label>
            ))}
          </fieldset>
          {err && <p className="err" role="alert">{t.errors[err]}</p>}
          <button type="submit" className="btn" disabled={pending || !allChecked}>{pending ? t.common.saving : t.create.publish}</button>
        </form>
      </main>
      <aside className="rail" aria-label={t.create.preview}>
        <section className="card stack-sm">
          <span className="kicker">{t.create.preview}</span>
          <p className="question">{question || t.create.questionPh}</p>
          <div className="row"><VisibilityPill v={visibility} /></div>
          <p className="small">{criteria || t.create.criteriaPh}</p>
          <dl className="kv small">
            <dt>{t.market.resolver}</dt>
            <dd className="who"><Avatar id={resolverId} />{name(resolverId)}</dd>
            <dt>{t.time.closes}</dt>
            <dd className="num">{fromLocalInput(closeAt) ? fmtDate(fromLocalInput(closeAt), lang) : '—'}</dd>
          </dl>
        </section>
      </aside>
    </div>
  );
}
