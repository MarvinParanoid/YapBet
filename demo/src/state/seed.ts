/**
 * Fictional demo data. All people, communities and questions are invented for the prototype; any resemblance
 * to real people is coincidental. The seed is built by replaying timed actions through validate()/reduce(),
 * so balances, receipts and the community log are consistent with the rules by construction.
 */
import type { Side } from '../domain/pool';
import { advance, balance, reduce, validate, type Action, type MarketDraft } from './logic';
import { demoAddress, demoDepositCode, yap } from './money';
import type { AppState, Community, Member, ProtoSettings, Text } from './types';
import { DAY, DEMO_START, HOUR, MIN, prng, SEASON_START } from './util';
import { PODLIVA_MEMBERS, podlivaEvents, PODLIVA_ID } from './seedPodliva';
import { centExact, type SeedBet } from './seedTuning';

/** Stakes Alex may use in seeded Lighthouse history (1–10 YAP in 0.5 steps). */
const ME_STAKES = Array.from({ length: 19 }, (_, i) => (i + 2) * 500_000);

/** The M0.4.1 seed was written in points; one old point is shown as 0.1 YAP (a 1 000-point allowance ≈ the 100 YAP grant). */
const P = 100_000;
/** Teaser figures the seed is tuned to (checked by tests): Alex's available YAP at the demo start. */
export const TEASER_BALANCE = yap('420.69');

export const ME = 'u-me';

const MEMBERS: Member[] = [
  { id: ME, name: 'Alex Rivera', nameRu: 'Алекс Ривера', hue: 18 },
  { id: 'u-mira', name: 'Mira Kovač', hue: 330 },
  { id: 'u-dmitri', name: 'Dmitri Lebedev', hue: 210 },
  { id: 'u-olya', name: 'Olya Sun', hue: 45 },
  { id: 'u-sam', name: 'Sam Okafor', hue: 150 },
  { id: 'u-priya', name: 'Priya Nair', hue: 280 },
  { id: 'u-ilya', name: 'Ilya Brandt', hue: 100 },
  { id: 'u-kenji', name: 'Kenji Mori', hue: 190 },
  { id: 'u-zoe', name: 'Zoe Park', hue: 0 },
  { id: 'u-lena', name: 'Lena Hart', hue: 260 },
  { id: 'u-tomas', name: 'Tomás Ruiz', hue: 30 },
  { id: 'u-ana', name: 'Ana Lindqvist', hue: 170 },
  { id: 'u-nika', name: 'Nika Belova', hue: 310 },
  { id: 'u-rafe', name: 'Rafe Doyle', hue: 75 },
  { id: 'u-oskar', name: 'Oskar Holm', hue: 220 },
  ...PODLIVA_MEMBERS,
];

const L = (en: string, ru: string): Text => ({ en, ru });

const HUES: Record<string, number> = { [PODLIVA_ID]: 32, 'c-lighthouse': 245, 'c-owls': 285, 'c-padel': 165, 'c-allot': 25 };

function community(
  id: string, name: Text, tagline: Text, members: string[], admins: string[], houseRules: Text[],
  settings: Partial<Community['settings']>, inviteCode: string,
): Community {
  return {
    id, hue: HUES[id] ?? 200, name, tagline, members: [], admins, houseRules, inviteCode, createdAt: SEASON_START - 7 * DAY,
    joinedAt: {},
    settings: {
      stakeCap: yap(25), minStake: yap('0.01'), disputeWindowHours: 48, allowResolverPositions: true, defaultVisibility: 'open',
      allowChallenges: true, ...settings,
    },
    // members are added through JOIN actions (join times; the first join credits the welcome grant)
    ...{ _initialMembers: members },
  } as Community & { _initialMembers: string[] };
}

const HOUSE_RULES_DEV: Text[] = [
  L('Markets about work outcomes, not about people.', 'Рынки — про результаты работы, а не про людей.'),
  L('Anyone with a position may dispute within 48 hours.', 'Любой участник с позицией может оспорить решение в течение 48 часов.'),
  L('YAP here is test-network YAP: bragging rights, no money value.', 'YAP здесь тестовые: только ради хвастовства, денег не стоят.'),
];

export const DEFAULT_PROTO: ProtoSettings = {
  lang: 'en', pseudoLong: false, theme: 'system', probabilityMode: 'optional', poolDisplay: 'both',
  hiddenTerm: 'names_hidden', verifyDetail: 'simple', challengeAccept: 'review', latency: false, failNext: false,
  showLoading: false,
};

interface Ev { at: number; actor: string; action: Action; key?: string }

const HISTORY_QUESTIONS: [string, string][] = [
  ['Will the staging database upgrade finish over the weekend?', 'Обновление staging-базы закончится за выходные?'],
  ['Will the October sprint close with zero carried-over tickets?', 'Октябрьский спринт закроется без перенесённых задач?'],
  ['Will the design review happen before Thursday?', 'Дизайн-ревью состоится до четверга?'],
  ['Will the new laptop batch arrive this month?', 'Новая партия ноутбуков придёт в этом месяце?'],
  ['Will the on-call week pass without a night page?', 'Неделя дежурства пройдёт без ночных вызовов?'],
  ['Will the search latency target (p95 < 300 ms) be met by Friday?', 'Цель по задержке поиска (p95 < 300 мс) будет достигнута к пятнице?'],
  ['Will the team lunch poll pick ramen again?', 'Опрос про обед снова выберет рамен?'],
  ['Will the API deprecation notice go out on time?', 'Уведомление о выводе API выйдет вовремя?'],
  ['Will the flaky checkout test be fixed this week?', 'Нестабильный тест оформления заказа починят на этой неделе?'],
  ['Will the hackathon get more than 6 project submissions?', 'На хакатон подадут больше 6 проектов?'],
  ['Will the mobile release pass store review on the first try?', 'Мобильный релиз пройдёт ревью стора с первой попытки?'],
  ['Will the quarterly planning doc be finished before the offsite?', 'Документ квартального планирования будет готов до выезда?'],
  ['Will the error budget stay positive through November?', 'Бюджет ошибок останется положительным весь ноябрь?'],
  ['Will the new hire’s first PR merge in week one?', 'Первый PR нового коллеги смёржат на первой неделе?'],
  ['Will the coffee machine repair take longer than 3 days?', 'Ремонт кофемашины займёт больше 3 дней?'],
  ['Will the data export job run under one hour?', 'Задача экспорта данных уложится в час?'],
  ['Will the internal wiki migration finish in November?', 'Миграция внутренней вики завершится в ноябре?'],
  ['Will the incident retro be held within 5 days?', 'Разбор инцидента проведут в течение 5 дней?'],
  ['Will the load test reach 2 000 requests per second?', 'Нагрузочный тест достигнет 2 000 запросов в секунду?'],
  ['Will the team photo actually happen this quarter?', 'Командное фото в этом квартале всё-таки сделают?'],
  ['Will the dependency upgrade land without a rollback?', 'Обновление зависимостей пройдёт без отката?'],
  ['Will the support queue drop below 20 tickets by Friday?', 'Очередь поддержки опустится ниже 20 тикетов к пятнице?'],
  ['Will the feature-flag cleanup remove at least 30 flags?', 'Чистка фичефлагов уберёт хотя бы 30 флагов?'],
  ['Will the security audit report arrive before the deadline?', 'Отчёт аудита безопасности придёт до дедлайна?'],
  ['Will the team agree on a new standup time this week?', 'Команда договорится о новом времени стендапа на этой неделе?'],
  ['Will the docs site rebuild pass on the first run?', 'Сборка сайта документации пройдёт с первого раза?'],
  ['Will the November retro produce fewer than five action items?', 'Ноябрьское ретро даст меньше пяти задач?'],
];

/** Lighthouse members with a participation rate and a forecasting noise (lower = sharper). */
const HISTORY_PEOPLE: [string, number, number][] = [
  ['u-dmitri', 0.97, 0.16], ['u-mira', 0.9, 0.2], ['u-olya', 0.8, 0.3], ['u-sam', 0.72, 0.42],
  ['u-priya', 0.62, 0.24], [ME, 0.58, 0.26], ['u-ilya', 0.2, 0.3],
];

function historyEvents(meJoined: boolean): Ev[] {
  const rnd = prng(42);
  const evs: Ev[] = [];
  const slot = 2.2 * DAY;
  HISTORY_QUESTIONS.forEach(([en, ru], k) => {
    const t0 = SEASON_START + 2 * DAY + k * slot;
    const truth: Side = rnd() < 0.5 ? 'yes' : 'no';
    const people = HISTORY_PEOPLE.filter(([id]) => meJoined || id !== ME);
    const resolverIdx = k % people.length;
    const resolver = people[resolverIdx]?.[0] ?? 'u-mira';
    const marketId = `h${k}`;
    const creator = people[(resolverIdx + 1) % people.length]?.[0] ?? 'u-mira';
    const draft: MarketDraft = {
      communityId: 'c-lighthouse', question: '', criteria: '', source: '', ambiguity: 'invalid', resolverId: resolver,
      reviewerId: null, subjectId: null, closeAt: t0 + 1.5 * DAY, resolveBy: t0 + 2 * DAY, visibility: 'open',
    };
    // the market id is assigned by reduce(); `key` maps it back in buildState
    evs.push({ at: t0, actor: creator, key: marketId, action: { type: 'CREATE_MARKET', draft: { ...draft, question: en, criteria: 'History', source: '' } } });
    const bets: (SeedBet & { p: number; j: number })[] = [];
    people.forEach(([id, rate, noise], j) => {
      if (id === resolver || rnd() > rate) return;
      const signal = truth === 'yes' ? 0.72 : 0.28;
      const p = Math.round(100 * Math.min(0.97, Math.max(0.03, signal + (rnd() - 0.5) * 2 * noise)));
      const contrarian = rnd() < 0.12;
      const side: Side = (p >= 50) !== contrarian ? 'yes' : 'no';
      const amount = P * ([10, 20, 25, 40, 50, 75, 100][Math.floor(rnd() * 7)] ?? 25);
      bets.push({ member: id, side, amount, p, j });
    });
    // Alex's payouts stay in whole cents (see seedTuning.ts); without a fitting stake Alex skips this market
    const tuned = centExact(bets, truth, ME, ME_STAKES) ?? bets.filter((b) => b.member !== ME);
    tuned.forEach((b) => {
      const src = bets.find((x) => x.member === b.member);
      const j = src?.j ?? 0;
      evs.push({ at: t0 + (j + 1) * 2 * HOUR, actor: b.member, action: { type: 'PLACE', marketId, side: b.side, stake: b.amount, probability: src?.p ?? 50, reason: '' } });
    });
    evs.push({ at: t0 + 1.5 * DAY + HOUR, actor: resolver, action: {
      type: 'PROPOSE', marketId, outcome: truth, evidence: [{ kind: 'note', label: 'Checked the tracker' }], eventTime: null, note: '',
    } });
    void ru;
  });
  return evs;
}

export function buildState(opts: { meJoined: boolean; proto?: ProtoSettings }): AppState {
  if (!opts.meJoined) return build(opts, 0);
  // Two passes: the first measures Alex's balance, the second sizes the last top-up deposit so that the
  // demo starts at exactly TEASER_BALANCE. An earlier deposit only adds funds, so no other outcome changes.
  const probe = yap(100);
  const first = build(opts, probe);
  const topUp = probe + (TEASER_BALANCE - balance(first, ME));
  if (topUp < yap('0.01')) throw new Error('seed: teaser balance below the earlier history');
  return build(opts, topUp);
}

function build(opts: { meJoined: boolean; proto?: ProtoSettings }, topUp: number): AppState {
  const { meJoined } = opts;
  const communities = [
    community(PODLIVA_ID, L('Podlivychi', 'Подливычи'), L('Sprint #42. Days without incident: 0.', 'Спринт №42. Дней без инцидентов: 0.'),
      [ME, ...PODLIVA_MEMBERS.map((m) => m.id)], ['u-petrovich', ME],
      [
        L('Markets about tasks and prod, not about anyone’s private life.', 'Рынки — про задачи и прод, а не про личную жизнь.'),
        L('Staking on your own bugs is allowed. You still have to fix them.', 'Ставить на свои баги можно. Чинить их всё равно придётся.'),
        L('YAP here is test-network YAP: no money value. All people here are fictional.', 'YAP здесь тестовые и денег не стоят. Все участники вымышлены.'),
      ], {}, 'PODLIVA-42'),
    community('c-lighthouse', L('Lighthouse Dev Team', 'Команда «Маяк»'), L('Six engineers, one product, many opinions.', 'Шесть инженеров, один продукт, много мнений.'),
      [ME, 'u-mira', 'u-dmitri', 'u-olya', 'u-sam', 'u-priya', 'u-ilya'], ['u-mira', ME], HOUSE_RULES_DEV, {}, 'LIGHT-4K'),
    community('c-owls', L('Night Owls Book Club', 'Книжный клуб «Совы»'), L('We read slowly and argue quickly.', 'Читаем медленно, спорим быстро.'),
      [ME, 'u-lena', 'u-tomas', 'u-ana', 'u-nika'], ['u-lena'],
      [L('No spoilers in market questions.', 'Никаких спойлеров в вопросах.'), L('Hidden Identity by default: we like surprises.', 'По умолчанию — скрытые имена: мы любим сюрпризы.')],
      { stakeCap: yap(10), defaultVisibility: 'hidden', allowResolverPositions: false }, 'OWLS-9P'),
    community('c-padel', L('Thursday Padel', 'Падел по четвергам'), L('Three players, endless rematches.', 'Трое игроков, бесконечные реванши.'),
      [ME, 'u-kenji', 'u-zoe'], ['u-kenji'], [L('Challenges settle by mutual confirmation.', 'Вызовы закрываются взаимным подтверждением.')],
      { stakeCap: yap(30) }, 'PADEL-3T'),
    community('c-allot', L('Allotment No. 9', 'Огород №9'), L('Tomatoes, compost and bold predictions.', 'Помидоры, компост и смелые прогнозы.'),
      ['u-rafe', 'u-oskar', 'u-priya', 'u-zoe', 'u-ana', 'u-tomas'], ['u-rafe'],
      [L('Weather markets resolve by the city weather service.', 'Рынки о погоде решаются по данным городской метеослужбы.')], { stakeCap: yap(15) }, 'GARDEN-7Q'),
  ];

  let s: AppState = {
    version: 4, now: SEASON_START - 7 * DAY, me: ME, actingAs: ME, onboarded: false,
    members: Object.fromEntries(MEMBERS.map((m) => [m.id, m])),
    communities: Object.fromEntries(communities.map((c) => [c.id, { ...c, members: [] }])),
    invitations: ['c-allot'], markets: {}, challenges: {}, ledger: [], log: [], receipts: [], seq: 0,
    wallet: {
      reserveAddress: demoAddress('yapbet-reserve-demo'), depositCode: demoDepositCode('alex-rivera-demo'),
      withdrawalAddress: demoAddress('alex-rivera-wallet-demo'), addressVerified: false, height: 182_400,
    },
    proto: opts.proto ?? DEFAULT_PROTO,
  };

  const run = (actor: string, action: Action): void => {
    s = { ...s, actingAs: actor };
    const err = validate(s, action);
    if (err) throw new Error(`seed: ${action.type} by ${actor} failed: ${err}`);
    s = reduce(s, action);
  };
  const at = (t: number): void => {
    if (t > s.now) s = advance(s, t - s.now);
  };

  for (const c of communities) {
    const initial = (c as Community & { _initialMembers: string[] })._initialMembers;
    for (const m of initial) {
      if (m === ME && (!meJoined || c.id === 'c-allot')) continue;
      run(m, { type: 'JOIN', communityId: c.id });
    }
  }
  if (!meJoined) s = { ...s, invitations: ['c-allot', 'c-lighthouse'] };

  // Actions below are scheduled and then replayed in time order (the clock only moves forward).
  const queue: { t: number; n: number; fn: () => void }[] = [];
  const sched = (t: number, fn: () => void): void => {
    queue.push({ t, n: queue.length, fn });
  };

  // ------------------------------------------------------------------ Alex's wallet (simulated chain movements)
  if (meJoined) {
    sched(SEASON_START + 2 * DAY + 3 * HOUR, () => run(ME, { type: 'DEPOSIT', amount: yap(250) }));
    sched(SEASON_START + 50 * DAY + 5 * HOUR, () => run(ME, { type: 'WITHDRAW', amount: yap(40) }));
    sched(SEASON_START + 50 * DAY + 6 * HOUR, () => undefined); // lets the clock move so the withdrawal is final
    sched(DEMO_START - 2 * DAY - 2 * HOUR, () => run(ME, { type: 'DEPOSIT', amount: topUp }));
  }

  // ------------------------------------------------------------------ Podlivychi (teaser community)
  const podIds = new Map<string, string>();
  for (const e of podlivaEvents(meJoined)) {
    sched(e.at, () => {
      if (e.action.type === 'CREATE_MARKET') {
        run(e.actor, e.action);
        if (e.key) podIds.set(e.key, e.action.draft.id ?? `m${s.seq}`);
        const id = e.key ? podIds.get(e.key) : undefined;
        const m = id ? s.markets[id] : undefined;
        if (m && id && e.text) s = { ...s, markets: { ...s.markets, [id]: { ...m, ...e.text } } };
        return;
      }
      if (e.action.type === 'CREATE_CHALLENGE') {
        run(e.actor, e.action);
        const id = e.action.draft.id ?? '';
        const ch = s.challenges[id];
        if (ch && e.challengeText) s = { ...s, challenges: { ...s.challenges, [id]: { ...ch, ...e.challengeText } } };
        return;
      }
      if (e.action.type === 'JOIN' || e.action.type === 'DEPOSIT') {
        run(e.actor, e.action);
        return;
      }
      const a = e.action as Extract<Action, { marketId: string }>;
      const real = podIds.get(a.marketId) ?? a.marketId;
      run(e.actor, { ...a, marketId: real } as Action);
      const m = s.markets[real];
      if (e.commentText && m) {
        const comments = m.comments.map((c, i) => (i === m.comments.length - 1 ? { ...c, text: e.commentText ?? c.text } : c));
        s = { ...s, markets: { ...s.markets, [real]: { ...m, comments } } };
      }
    });
  }

  // ------------------------------------------------------------------ season history (Lighthouse)
  const idMap = new Map<string, string>();
  for (const e of historyEvents(meJoined)) {
    sched(e.at, () => {
      if (e.action.type === 'CREATE_MARKET') {
        run(e.actor, e.action);
        if (e.key) idMap.set(e.key, `m${s.seq}`);
        return;
      }
      const a = e.action as Extract<Action, { marketId: string }>;
      const real = idMap.get(a.marketId);
      if (real) run(e.actor, { ...a, marketId: real } as Action);
    });
  }

  // ------------------------------------------------------------------ current markets
  const ids: Record<string, string> = {};
  const idOf = (key: string): string => ids[key] ?? key;
  const mk = (actor: string, t: number, d: Partial<MarketDraft> & Pick<MarketDraft, 'communityId' | 'question' | 'criteria' | 'resolverId' | 'closeAt'>, q: Text, crit: Text, src: Text): string => {
    const key = `key${queue.length}`;
    sched(t, () => {
      run(actor, {
        type: 'CREATE_MARKET',
        draft: {
          source: '', ambiguity: 'invalid', reviewerId: null, subjectId: null, resolveBy: d.closeAt + 2 * DAY, visibility: 'open', ...d,
        },
      });
      const id = d.id ?? `m${s.seq}`;
      ids[key] = id;
      const m = s.markets[id];
      if (m) s = { ...s, markets: { ...s.markets, [id]: { ...m, question: q, criteria: crit, source: src } } };
    });
    return key;
  };
  const place = (actor: string, t: number, key: string, side: Side, pts: number, p: number | null, reason = ''): void => {
    sched(t, () => run(actor, { type: 'PLACE', marketId: idOf(key), side, stake: pts * P, probability: p, reason }));
  };
  const me = (fn: () => void): void => {
    if (meJoined) fn();
  };
  const resolverMe = meJoined ? ME : 'u-mira';

  const tRelease = DEMO_START - 9 * DAY;
  const release = mk('u-dmitri', tRelease, { id: 'release', communityId: 'c-lighthouse', question: 'x', criteria: 'x', resolverId: 'u-dmitri', closeAt: DEMO_START - 3 * DAY - 10 * HOUR, resolveBy: DEMO_START + DAY },
    L('Will release 4.2 reach all customers by Friday 4 December?', 'Релиз 4.2 дойдёт до всех клиентов к пятнице, 4 декабря?'),
    L('YES if the rollout dashboard shows 100 % of customers on 4.2 at any time before 23:59 on 4 December. Partial rollouts count as NO.', 'ДА, если дашборд раскатки показывает 100 % клиентов на 4.2 в любой момент до 23:59 4 декабря. Частичная раскатка — НЕТ.'),
    L('Rollout dashboard', 'Дашборд раскатки'));
  place('u-olya', tRelease + 2 * HOUR, release, 'yes', 60, 70);
  place('u-sam', tRelease + 5 * HOUR, release, 'yes', 30, 65);
  me(() => place(ME, tRelease + 1 * DAY, release, 'no', 80, 30, 'The 4.1 rollout stalled at 92 % for two days.'));
  place('u-priya', tRelease + 2 * DAY, release, 'no', 40, 40);

  const tCi = DEMO_START - 8 * DAY;
  const ci = mk('u-olya', tCi, { id: 'ci', communityId: 'c-lighthouse', question: 'x', criteria: 'x', resolverId: resolverMe, closeAt: DEMO_START - 10 * HOUR },
    L('Will the main CI pipeline stay under 10 minutes every day last week?', 'Основной CI-пайплайн каждый день прошлой недели укладывался в 10 минут?'),
    L('YES if the daily median duration of the main pipeline is below 10:00 on each day from Monday 30 Nov to Sunday 6 Dec.', 'ДА, если дневная медиана основного пайплайна ниже 10:00 в каждый день с понедельника 30 ноября по воскресенье 6 декабря.'),
    L('CI analytics page', 'Страница аналитики CI'));
  place('u-dmitri', tCi + 3 * HOUR, ci, 'yes', 50, 75);
  place('u-olya', tCi + 4 * HOUR, ci, 'no', 70, 30, 'Tuesday’s dependency cache miss.');
  place('u-mira', tCi + 1 * DAY, ci, 'yes', 40, 60);
  place('u-sam', tCi + 2 * DAY, ci, 'no', 25, 45);

  const tPlant = DEMO_START - 12 * DAY;
  const plant = mk('u-sam', tPlant, { id: 'plant', communityId: 'c-lighthouse', question: 'x', criteria: 'x', resolverId: resolverMe, closeAt: DEMO_START - 1 * DAY },
    L('Will the office ficus survive until the December retro?', 'Офисный фикус доживёт до декабрьского ретро?'),
    L('YES if the ficus still has green leaves on the day of the retro (Sunday 6 December). Judged by the resolver in person.', 'ДА, если в день ретро (воскресенье, 6 декабря) у фикуса ещё есть зелёные листья. Оценивает решающий лично.'),
    L('A look at the windowsill', 'Взгляд на подоконник'));
  place('u-sam', tPlant + HOUR, plant, 'yes', 30, 80, 'Someone finally bought plant food.');
  place('u-priya', tPlant + 3 * HOUR, plant, 'yes', 20, 70);
  place('u-ilya', tPlant + 2 * DAY, plant, 'yes', 15, 90);

  const tMeetup = DEMO_START - 6 * DAY;
  const meetup = mk('u-priya', tMeetup, { id: 'meetup', communityId: 'c-lighthouse', question: 'x', criteria: 'x', resolverId: 'u-priya', closeAt: DEMO_START + 10 * DAY },
    L('Will Priya’s talk be accepted for the Riga frontend meetup in January?', 'Доклад Прии примут на фронтенд-митап в Риге в январе?'),
    L('YES if the organisers confirm the talk in writing before 31 December. NO if they reject it or do not reply.', 'ДА, если организаторы письменно подтвердят доклад до 31 декабря. НЕТ, если откажут или не ответят.'),
    L('Organisers’ email', 'Письмо организаторов'));
  place('u-mira', tMeetup + HOUR, meetup, 'yes', 50, 70);
  place('u-dmitri', tMeetup + 2 * HOUR, meetup, 'no', 30, 45);

  const tMig = DEMO_START - 3 * DAY;
  const migration = mk('u-mira', tMig, { id: 'migration', communityId: 'c-lighthouse', question: 'x', criteria: 'x', resolverId: 'u-mira', closeAt: new Date(2026, 11, 11, 18, 0).getTime(), reviewerId: 'u-ilya' },
    L('Will the billing migration be fully switched over before 15 December?', 'Биллинг полностью переключат на новую систему до 15 декабря?'),
    L('YES if the old billing service receives no production traffic for 24 hours, ending before 00:00 on 15 December. Feature flags at 100 % count; a rollback within that window means NO.', 'ДА, если старый биллинг не получает продового трафика 24 часа подряд, и эти сутки заканчиваются до 00:00 15 декабря. Фичефлаги на 100 % считаются; откат в эти сутки — НЕТ.'),
    L('Traffic dashboard for billing-v1', 'Дашборд трафика billing-v1'));
  place('u-dmitri', tMig + 2 * HOUR, migration, 'yes', 100, 70, 'Last two services moved on Friday.');
  place('u-olya', tMig + 5 * HOUR, migration, 'no', 50, 35, 'The invoicing edge cases are not done.');
  place('u-sam', tMig + 1 * DAY, migration, 'yes', 40, 60);
  place('u-priya', tMig + 2 * DAY, migration, 'no', 80, 30);

  const tDemo = DEMO_START - 2 * DAY;
  const demo = mk('u-olya', tDemo, { id: 'demo', communityId: 'c-lighthouse', question: 'x', criteria: 'x', resolverId: 'u-ilya', closeAt: new Date(2026, 11, 11, 15, 0).getTime(), visibility: 'hidden' },
    L('Will Friday’s demo run without anyone asking “can you see my screen?”', 'Пятничное демо пройдёт без единого «вы видите мой экран?»'),
    L('YES if the phrase (or an obvious variant) is not said by any presenter during the demo call. The resolver listens to the recording.', 'ДА, если ни один докладчик не произнесёт эту фразу (или очевидный вариант) во время демо. Решающий слушает запись.'),
    L('Demo recording', 'Запись демо'));
  place('u-mira', tDemo + HOUR, demo, 'no', 40, 25);
  place('u-dmitri', tDemo + 3 * HOUR, demo, 'no', 30, 35);
  place('u-olya', tDemo + 5 * HOUR, demo, 'yes', 20, 55, 'New rule: share before you speak.');
  place('u-sam', tDemo + 1 * DAY, demo, 'no', 60, 15);
  place('u-priya', tDemo + 1 * DAY + 2 * HOUR, demo, 'yes', 25, 50);

  // a few fictional comments so feeds show conversation
  const comment = (actor: string, t: number, key: string, text: string): void => {
    sched(t, () => run(actor, { type: 'COMMENT', marketId: idOf(key), text }));
  };
  comment('u-olya', tMig + 6 * HOUR, migration, 'Invoicing still calls the old service for refunds. That is the whole bet.');
  comment('u-dmitri', tMig + 7 * HOUR, migration, 'Refunds move on Wednesday. Bookmark this.');
  comment('u-sam', tMig + 1 * DAY + HOUR, migration, 'I put 4 YAP on Dmitri being right for once.');
  comment('u-priya', tRelease + 2 * DAY + HOUR, release, 'Is 99.4 % "all customers"? Asking for the criteria.');
  comment('u-mira', tDemo + 2 * HOUR, demo, 'I have a sticky note on my monitor. It says SHARE FIRST.');

  // proposed resolution in its dispute window (flow F)
  sched(DEMO_START - 22 * HOUR, () => run('u-dmitri', {
    type: 'PROPOSE', marketId: idOf(release), outcome: 'yes', eventTime: null, note: 'Dashboard hit 100 % on Friday afternoon.',
    evidence: [{ kind: 'image', label: 'rollout-dashboard-fri.png' }, { kind: 'link', label: 'Rollout channel message', url: 'https://example.invalid/rollout' }],
  }));

  // book club: Hidden Identity with too few predictors to show aggregates
  const tBook = DEMO_START - 4 * DAY;
  const book = mk('u-lena', tBook, { id: 'master', communityId: 'c-owls', question: 'x', criteria: 'x', resolverId: 'u-lena', closeAt: new Date(2027, 0, 11, 20, 0).getTime(), visibility: 'hidden' },
    L('Will at least four of us finish “The Master and Margarita” before the 12 January meeting?', 'Хотя бы четверо из нас дочитают «Мастера и Маргариту» до встречи 12 января?'),
    L('Each member confirms “finished” in the club chat before the meeting starts. Audiobooks count.', 'Каждый подтверждает «дочитал(а)» в чате клуба до начала встречи. Аудиокниги считаются.'),
    L('Club chat', 'Чат клуба'));
  place('u-tomas', tBook + 3 * HOUR, book, 'no', 40, 35);
  place('u-ana', tBook + 1 * DAY, book, 'yes', 30, 60);

  // padel: small community (Hidden Identity unavailable) and a settled challenge
  let pastCh = '';
  me(() => sched(DEMO_START - 20 * DAY, () => {
    run('u-kenji', { type: 'CREATE_CHALLENGE', draft: {
      id: 'tournament', communityId: 'c-padel', opponentId: ME, claim: 'Kenji wins the November mini-tournament', criteria: 'Final standings posted by the club.',
      side: 'yes', a: 100 * P, c: 100 * P, acceptDeadline: DEMO_START - 18 * DAY, closeAt: DEMO_START - 12 * DAY, arbiterId: 'u-zoe', probability: 55,
    } });
    pastCh = 'tournament';
  }));
  me(() => sched(DEMO_START - 19 * DAY, () => run(ME, { type: 'ACCEPT_CHALLENGE', challengeId: pastCh, amount: 100 * P, probability: 40 })));
  me(() => sched(DEMO_START - 11 * DAY, () => {
    run('u-kenji', { type: 'PROPOSE_CHALLENGE', challengeId: pastCh, outcome: 'no', evidence: [{ kind: 'link', label: 'Club standings', url: 'https://example.invalid/standings' }] });
    run(ME, { type: 'RESPOND_CHALLENGE', challengeId: pastCh, response: 'confirmed' });
    const s2 = s.challenges[pastCh];
    if (s2) s = { ...s, challenges: { ...s.challenges, [pastCh]: { ...s2, claim: L('Kenji wins the November mini-tournament', 'Кэндзи выиграет ноябрьский мини-турнир'), criteria: L('Final standings posted by the club.', 'Итоговая таблица клуба.') } } };
  }));
  const padel = mk('u-zoe', DEMO_START - 2 * DAY, { id: 'court', communityId: 'c-padel', question: 'x', criteria: 'x', resolverId: 'u-zoe', closeAt: new Date(2026, 11, 10, 12, 0).getTime() },
    L('Will we get the 20:00 court slot from January?', 'Получим ли мы корт на 20:00 с января?'),
    L('YES if the club confirms a recurring 20:00 Thursday booking for January.', 'ДА, если клуб подтвердит постоянную бронь на четверг 20:00 на январь.'),
    L('Club booking email', 'Письмо клуба о брони'));
  place('u-kenji', DEMO_START - 1 * DAY, padel, 'yes', 50, 65);
  comment('u-zoe', DEMO_START - 2 * DAY + HOUR, padel, 'The club said “probably”. That is not a yes.');

  // allotment (invitation preview)
  const tomato = mk('u-rafe', DEMO_START - 5 * DAY, { id: 'tomato', communityId: 'c-allot', question: 'x', criteria: 'x', resolverId: 'u-rafe', closeAt: new Date(2027, 4, 1, 12, 0).getTime() },
    L('Will the first tomato on plot 9 ripen before 1 July?', 'Первый помидор на участке 9 созреет до 1 июля?'),
    L('YES if a fully red tomato is photographed on plot 9 before 1 July.', 'ДА, если до 1 июля на участке 9 сфотографируют полностью красный помидор.'),
    L('Photo in the allotment chat', 'Фото в чате огорода'));
  place('u-oskar', DEMO_START - 4 * DAY, tomato, 'yes', 40, 60);
  place('u-ana', DEMO_START - 3 * DAY, tomato, 'no', 25, 40);
  place('u-zoe', DEMO_START - 2 * DAY, tomato, 'yes', 30, 55);

  // open challenge from Sam awaiting the user's acceptance (flow C, partial matching)
  me(() => sched(DEMO_START - 1 * HOUR, () => {
    run('u-sam', { type: 'CREATE_CHALLENGE', draft: {
      id: 'coffee', communityId: 'c-lighthouse', opponentId: ME, claim: 'The new coffee machine will be installed before Christmas',
      criteria: 'Installed and making coffee in the kitchen before 24 December.', side: 'yes', a: 150 * P, c: 60 * P,
      acceptDeadline: new Date(2026, 11, 9, 18, 0).getTime(), closeAt: new Date(2026, 11, 24, 0, 0).getTime(), arbiterId: 'u-ilya', probability: 70,
    } });
    const id = 'coffee';
    const ch = s.challenges[id];
    if (ch) s = { ...s, challenges: { ...s.challenges, [id]: { ...ch,
      claim: L('The new coffee machine will be installed before Christmas', 'Новую кофемашину установят до Рождества'),
      criteria: L('Installed and making coffee in the office kitchen before 24 December.', 'Установлена и варит кофе на офисной кухне до 24 декабря.') } } };
  }));

  for (const e of [...queue].sort((x, y) => x.t - y.t || x.n - y.n)) {
    at(e.t);
    e.fn();
  }
  at(DEMO_START);
  for (const [key, id] of podIds) {
    const m = s.markets[id];
    if (m && key.startsWith('hist')) s = { ...s, markets: { ...s.markets, [id]: { ...m, archived: true } } };
  }
  for (const id of idMap.values()) {
    const m = s.markets[id];
    if (m) s = { ...s, markets: { ...s.markets, [id]: { ...m, archived: true, criteria: L('Resolved from the team tracker.', 'Решено по трекеру команды.') } } };
  }
  HISTORY_QUESTIONS.forEach(([en, ru], k) => {
    const id = idMap.get(`h${k}`);
    const m = id ? s.markets[id] : undefined;
    if (m && id) s = { ...s, markets: { ...s.markets, [id]: { ...m, question: L(en, ru) } } };
  });

  s = { ...s, actingAs: ME, seq: s.seq + 100 };
  void MIN;
  return s;
}

export function initialState(proto?: ProtoSettings): AppState {
  return buildState({ meJoined: true, proto });
}

export function freshUserState(proto?: ProtoSettings): AppState {
  return buildState({ meJoined: false, proto });
}
