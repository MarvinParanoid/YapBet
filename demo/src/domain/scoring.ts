/**
 * Forecasting score (D-M6): Brier score of the last forecast before close, binary form (p − o)²,
 * 0 = perfect, 0.25 = always saying 50 %, 1 = confidently wrong. Lower is better.
 * Board thresholds follow P-4 (provisional): appear from 10 scored forecasts, "provisional" below 20.
 */
import type { Side } from './pool';

export function brier(probabilityYesPct: number, outcome: Side): number {
  const p = probabilityYesPct / 100;
  const o = outcome === 'yes' ? 1 : 0;
  return (p - o) ** 2;
}

export const BOARD_MIN_FORECASTS = 10;
export const BOARD_PROVISIONAL_BELOW = 20;

export type BoardStatus = 'unranked' | 'provisional' | 'ranked';

export function boardStatus(n: number): BoardStatus {
  if (n < BOARD_MIN_FORECASTS) return 'unranked';
  if (n < BOARD_PROVISIONAL_BELOW) return 'provisional';
  return 'ranked';
}

/** Coarse tier labels instead of exact positions (P-4). */
export function brierTier(meanBrier: number): 'sharp' | 'solid' | 'coinflip' | 'rough' {
  if (meanBrier < 0.12) return 'sharp';
  if (meanBrier < 0.2) return 'solid';
  if (meanBrier < 0.27) return 'coinflip';
  return 'rough';
}
