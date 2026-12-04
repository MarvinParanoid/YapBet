import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { member, mockApi, renderApp } from '../test/harness';
import { Board } from './Board';

const seasons = [
  { season_id: '2026-Q4', starts_at: '2026-10-01T00:00:00Z', ends_at: '2027-01-01T00:00:00Z', status: 'CURRENT' },
  { season_id: '2026-Q3', starts_at: '2026-07-01T00:00:00Z', ends_at: '2026-10-01T00:00:00Z', status: 'FINALISED' },
];
const season = seasons[0];

describe('Community Board tab (listSeasons, getResultsBoard, getForecastingBoard)', () => {
  it('shows the results board with signed exact amounts, shared ranks, unlisted members and the privacy hint', async () => {
    const calls = mockApi({
      'GET /communities/c1/seasons': () => ({ data: seasons }),
      'GET /communities/c1/leaderboards/results': () => ({
        finalised: false, season,
        rows: [
          { rank: 1, shared_rank: true, member: member('m1', 'Alice'), figures: { net: '2500000', staked: '5000000', items: 3, corrections: '0' } },
          { rank: 1, shared_rank: true, member: member('m2', 'Bob'), figures: { net: '2500000', staked: '1000000', items: 1, corrections: '0' } },
          { rank: 3, shared_rank: false, member: member('m3', 'Carol'), figures: { net: '-1500000', staked: '1500000', items: 2, corrections: '250000' } },
        ],
        unlisted: [member('m4', 'Dave')],
      }),
    });
    renderApp(<Board cid="c1" />);
    const rows = await screen.findAllByTestId('board-row');
    expect(rows).toHaveLength(3);
    expect(rows[0]?.textContent).toContain('Alice');
    expect(rows[0]?.textContent).toContain('+2.5 YAP');
    expect(rows[2]?.textContent).toContain('−1.5 YAP');
    expect(rows[2]?.textContent).toContain('Corrections');
    expect(rows[1]?.textContent).not.toContain('Corrections');
    expect(rows[0]?.textContent).toMatch(/tied/); // screen-reader text for the shared rank
    expect(screen.getByText(/Not listed yet \(1\)/)).toBeTruthy();
    expect(screen.getByTestId('board-privacy').textContent).toMatch(/hidden names count only after a season is final/);
    // the default season is the current one; no explicit season is requested until the member picks another
    expect(calls.find((c) => c.path.endsWith('/leaderboards/results'))?.path).toBe('/communities/c1/leaderboards/results');
  });

  it('forecasting: exact mean, localised, status, tier, versus the group, stake-free count and unlisted "n of 10"', async () => {
    mockApi({
      'GET /communities/c1/seasons': () => ({ data: seasons }),
      'GET /communities/c1/leaderboards/forecasting': () => ({
        finalised: false, season,
        rows: [{ rank: 1, shared_rank: false, member: member('m1', 'Alice'), figures: { n: 22, stake_free_n: 4, status: 'ESTABLISHED', tier: 'SHARP', mean: { num: 187, den: 1000 }, mean_display: '0.187', vs_group: { num: -1, den: 8 }, vs_group_n: 20 } }],
        unlisted: [{ member: member('m2', 'Bob'), n: 6 }],
      }),
    });
    renderApp(<Board cid="c1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Forecasting' }));
    const row = await screen.findByTestId('board-row');
    expect(row.textContent).toContain('0.187');
    expect(row.textContent).toContain('Established');
    expect(row.textContent).toContain('Sharp');
    expect(row.textContent).toContain('−0.125');
    expect(row.textContent).toContain('4 without a stake');
    expect(screen.getByText(/Not listed yet \(1\)/)).toBeTruthy();
    fireEvent.click(screen.getByText(/Not listed yet/));
    expect(screen.getByText('6 of 10 scored forecasts')).toBeTruthy();
  });

  it('picking another season requests that season', async () => {
    const calls = mockApi({
      'GET /communities/c1/seasons': () => ({ data: seasons }),
      'GET /communities/c1/leaderboards/results': () => ({ finalised: true, season: seasons[1], rows: [], unlisted: [] }),
    });
    renderApp(<Board cid="c1" />);
    fireEvent.change(await screen.findByLabelText('Season'), { target: { value: '2026-Q3' } });
    await waitFor(() => expect(calls.some((c) => c.path === '/communities/c1/leaderboards/results' && c.body === undefined)).toBe(true));
    await screen.findByText('Nothing on this board yet.');
  });
});
