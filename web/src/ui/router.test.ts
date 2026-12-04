import { describe, expect, it } from 'vitest';
import { parse } from './router';

describe('router.parse', () => {
  it('parses auth and shell routes', () => {
    expect(parse('/')).toEqual({ name: 'home', tab: 'waiting' });
    expect(parse('/', '?tab=notifications')).toEqual({ name: 'home', tab: 'notifications' });
    expect(parse('/login/verify').name).toBe('loginVerify');
    expect(parse('/auth/verify').name).toBe('authLink');
    expect(parse('/balance').name).toBe('balance');
    expect(parse('/i/ABC')).toEqual({ name: 'invite', code: 'ABC' });
  });
  it('parses community routes', () => {
    expect(parse('/c/1')).toEqual({ name: 'community', cid: '1', tab: 'markets' });
    expect(parse('/c/1/challenges')).toEqual({ name: 'community', cid: '1', tab: 'challenges' });
    expect(parse('/c/1/m/2')).toEqual({ name: 'market', cid: '1', mid: '2' });
    expect(parse('/c/1/new', '?kind=challenge&opponent=x')).toEqual({ name: 'create', cid: '1', kind: 'challenge', opponent: 'x' });
    expect(parse('/c/1/board').name).toBe('community');
    expect(parse('/nope').name).toBe('notFound');
  });
});
