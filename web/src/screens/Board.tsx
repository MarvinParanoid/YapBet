import { useState } from 'react';
import { useForecastingBoard, useResultsBoard, useSeasons } from '../api/hooks';
import type { Schemas } from '../api/client';
import { useI18n } from '../i18n';
import { localeOf } from '../lib/format';
import { fmtSignedRational, localiseDecimal } from '../lib/money';
import { Empty, ErrorNote, Pill, Seg, Skeleton, Who, Yap } from '../ui/components';
import { useErrorText } from '../ui/useErrorText';

type Kind = 'results' | 'forecasting';

/** Community "Board" tab: results and forecasting boards for a season (D122 P0; reputation.md §2, §4-§6). Read-only. */
export function Board({ cid }: { cid: string }) {
  const { t } = useI18n();
  const err = useErrorText();
  const seasons = useSeasons(cid);
  const [season, setSeason] = useState<string | undefined>(undefined);
  const [kind, setKind] = useState<Kind>('results');
  if (seasons.isPending) return <Skeleton />;
  if (seasons.error) return <ErrorNote text={err(seasons.error)} onRetry={() => void seasons.refetch()} />;
  const list = seasons.data;
  const shown = season ?? list.find((s) => s.status === 'CURRENT')?.season_id ?? list[0]?.season_id;
  return (
    <div className="stack-sm" data-testid="board">
      <div className="row" style={{ flexWrap: 'wrap' }}>
        <Seg<Kind> label={t.community.boards} value={kind} onChange={setKind} options={[{ value: 'results', label: t.board.results }, { value: 'forecasting', label: t.board.forecasting }]} />
        <div className="field" style={{ minWidth: 180 }}>
          <label htmlFor="season">{t.board.season}</label>
          <select id="season" value={shown ?? ''} onChange={(e) => setSeason(e.target.value)}>
            {list.map((s) => <option key={s.season_id} value={s.season_id}>{s.season_id} · {t.board.seasonStatus[s.status] ?? s.status}</option>)}
          </select>
        </div>
      </div>
      {kind === 'results' ? <ResultsView cid={cid} season={season} /> : <ForecastingView cid={cid} season={season} />}
      <p className="small muted" data-testid="board-privacy">{t.board.privacy}</p>
    </div>
  );
}

function Rank({ rank, shared }: { rank: number; shared: boolean }) {
  const { t } = useI18n();
  return <span className="num" style={{ minWidth: 44 }}>{rank}{shared && <span className="sr-only"> {t.board.tied}</span>}{shared && <span aria-hidden="true">=</span>}</span>;
}

function ResultsView({ cid, season }: { cid: string; season: string | undefined }) {
  const { t } = useI18n();
  const err = useErrorText();
  const q = useResultsBoard(cid, season, true);
  if (q.isPending) return <Skeleton />;
  if (q.error) return <ErrorNote text={err(q.error)} onRetry={() => void q.refetch()} />;
  const b = q.data;
  return (
    <section className="stack-sm" aria-label={t.board.ariaResults}>
      <p className="small muted">{t.board.resultsLead}</p>
      {b.rows.length === 0 ? <Empty>{t.board.none}</Empty> : (
        <ol className="list" style={{ listStyle: 'none', padding: 0 }}>
          {b.rows.map((r) => (
            <li key={r.member.member_id} className="item" data-testid="board-row" style={{ alignItems: 'flex-start' }}>
              <Rank rank={r.rank} shared={r.shared_rank} />
              <div className="grow stack-sm">
                <Who m={r.member} />
                <dl className="facts small">
                  <dt>{t.board.net}</dt><dd><Yap v={r.figures.net} signed coin={false} /></dd>
                  <dt>{t.board.staked}</dt><dd><Yap v={r.figures.staked} coin={false} /></dd>
                  <dt>{t.board.items}</dt><dd className="num">{r.figures.items}</dd>
                  {r.figures.corrections !== '0' && (<><dt>{t.board.corrections}</dt><dd><Yap v={r.figures.corrections} coin={false} /></dd></>)}
                </dl>
              </div>
            </li>
          ))}
        </ol>
      )}
      {b.unlisted.length > 0 && (
        <details className="disclosure">
          <summary>{t.board.unlisted} ({b.unlisted.length})</summary>
          <ul className="list" style={{ listStyle: 'none', padding: 0 }}>{b.unlisted.map((m) => <li key={m.member_id} className="row" style={{ gap: 8 }}><Who m={m} /><span className="small muted">{t.board.unlistedNoItems}</span></li>)}</ul>
        </details>
      )}
    </section>
  );
}

type FRow = Schemas['ForecastingBoard']['rows'][number];

function ForecastingRow({ r }: { r: FRow }) {
  const { t, lang } = useI18n();
  const loc = localeOf(lang);
  const f = r.figures;
  return (
    <li className="item" data-testid="board-row" style={{ alignItems: 'flex-start' }}>
      <Rank rank={r.rank} shared={r.shared_rank} />
      <div className="grow stack-sm">
        <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
          <Who m={r.member} />
          <Pill tone={f.status === 'ESTABLISHED' ? 'acid' : ''}>{t.board.statusLabel[f.status] ?? f.status}</Pill>
          {f.tier && <Pill>{t.board.tier[f.tier] ?? f.tier}</Pill>}
        </div>
        <dl className="facts small">
          <dt>{t.board.mean}</dt><dd className="num">{f.mean_display ? localiseDecimal(f.mean_display, loc) : '–'} <span className="muted">({t.board.meanHint})</span></dd>
          <dt>{t.board.forecasts}</dt><dd className="num">{f.n}{f.stake_free_n > 0 && <span className="muted"> · {f.stake_free_n} {t.board.noStake}</span>}</dd>
          {f.vs_group && (<><dt>{t.board.vsGroup}</dt><dd className="num">{fmtSignedRational(f.vs_group, loc)} <span className="muted">({t.board.vsGroupHint})</span></dd></>)}
        </dl>
      </div>
    </li>
  );
}

function ForecastingView({ cid, season }: { cid: string; season: string | undefined }) {
  const { t } = useI18n();
  const err = useErrorText();
  const q = useForecastingBoard(cid, season, true);
  if (q.isPending) return <Skeleton />;
  if (q.error) return <ErrorNote text={err(q.error)} onRetry={() => void q.refetch()} />;
  const b = q.data;
  return (
    <section className="stack-sm" aria-label={t.board.ariaForecasting}>
      <p className="small muted">{t.board.forecastingLead}</p>
      {b.rows.length === 0 ? <Empty>{t.board.none}</Empty> : <ol className="list" style={{ listStyle: 'none', padding: 0 }}>{b.rows.map((r) => <ForecastingRow key={r.member.member_id} r={r} />)}</ol>}
      {b.unlisted.length > 0 && (
        <details className="disclosure">
          <summary>{t.board.unlisted} ({b.unlisted.length})</summary>
          <ul className="list" style={{ listStyle: 'none', padding: 0 }}>{b.unlisted.map((u) => <li key={u.member.member_id} className="row" style={{ gap: 8 }}><Who m={u.member} /><span className="small muted">{t.board.unlistedN(u.n)}</span></li>)}</ul>
        </details>
      )}
    </section>
  );
}
