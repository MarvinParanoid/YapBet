/**
 * «Подливычи» (Podlivychi) — the fictional IT community used for the YapBet teaser. Every person is invented; the
 * market content is deliberately absurd corporate humour. Markets about colleagues' jobs or bonuses are teaser
 * content only and do NOT change the accepted market policy (D6: such markets are not allowed in the product).
 *
 * The numbers are tuned so the replayed state shows the teaser figures exactly, through the ordinary rules:
 * 69 settled markets and 404 predictions this season, 1 337 YAP in open markets, Sprint 42, 0 days without
 * incident (in the tagline). `seed.test` checks them.
 */
import type { Side } from '../domain/pool';
import type { Action, MarketDraft } from './logic';
import { yap } from './money';
import { centExact } from './seedTuning';
import type { Challenge, Market, Member, Text } from './types';
import { DAY, DEMO_START, HOUR, prng, SEASON_START } from './util';

export const PODLIVA_ID = 'c-podliva';
export const TEASER_TARGETS = { settledMarkets: 69, predictions: 404, openPool: yap(1337) };

const ME = 'u-me';
const L = (en: string, ru: string): Text => ({ en, ru });

export const PODLIVA_MEMBERS: Member[] = [
  { id: 'u-petrovich', name: 'Ivan Petrovich', nameRu: 'Иван Петрович', hue: 210 },
  { id: 'u-gosha', name: 'Gosha Kostylev', nameRu: 'Гоша Костылёв', hue: 28 },
  { id: 'u-valera', name: 'Valera Deploev', nameRu: 'Валера Деплоев', hue: 140 },
  { id: 'u-lyokha', name: 'Lyokha Hotfixov', nameRu: 'Лёха Хотфиксов', hue: 0 },
  { id: 'u-marina', name: 'Marina Daylikova', nameRu: 'Марина Дейликова', hue: 320 },
  { id: 'u-sveta', name: 'Sveta Backlogova', nameRu: 'Света Бэклогова', hue: 265 },
  { id: 'u-dima', name: 'Dima Merzhev', nameRu: 'Дима Мерджев', hue: 190 },
  { id: 'u-katya', name: 'Katya Prodova', nameRu: 'Катя Продова', hue: 50 },
  { id: 'u-oleg', name: 'Oleg Legasi', nameRu: 'Олег Легаси', hue: 95 },
  { id: 'u-tasya', name: 'Tasya Tiketova', nameRu: 'Тася Тикетова', hue: 300 },
  { id: 'u-stas', name: 'Stas Refaktorov', nameRu: 'Стас Рефакторов', hue: 170 },
];

export interface PodEv {
  at: number;
  actor: string;
  action: Action;
  key?: string;
  text?: Pick<Market, 'question' | 'criteria' | 'source'>;
  challengeText?: Pick<Challenge, 'claim' | 'criteria'>;
  commentText?: Text;
}

type Bet = [member: string, side: Side, stakeYap: string, probability: number];

interface Cur {
  id: string;
  resolver: string;
  created: number;
  close: number;
  resolveBy?: number;
  q: Text;
  crit: Text;
  src: Text;
  bets: Bet[];
}

const d = (month: number, day: number, h = 18, y = 2026): number => new Date(y, month - 1, day, h, 0).getTime();

const CURRENT: Cur[] = [
  {
    id: 'sprint42', resolver: 'u-petrovich', created: DEMO_START - 7 * DAY, close: d(12, 11, 18),
    q: L('Will we soil ourselves in Sprint #42?', 'Оподливимся ли в спринте №42?'),
    crit: L('YES if any committed Sprint #42 task is not done at the sprint demo, or prod goes down during the demo. Moving a task to Sprint #43 also counts as YES.',
      'ДА, если на демо спринта №42 хотя бы одна обязательная задача не закрыта или прод падает во время демо. Перенос задачи в спринт №43 — тоже ДА.'),
    src: L('Sprint board and the demo call', 'Доска спринта и созвон с демо'),
    bets: [['u-gosha', 'yes', '20', 80], ['u-valera', 'yes', '15', 75], ['u-sveta', 'no', '20', 40], ['u-katya', 'yes', '15', 70], ['u-oleg', 'no', '10', 45]],
  },
  {
    id: 'kef', resolver: 'u-marina', created: DEMO_START - 6 * DAY, close: d(12, 28, 12),
    q: L('Quarterly bonus coefficient: 0.75 or 1.0?', 'Какой будет квартальный кэф: 0.75 или 1.0?'),
    crit: L('YES if 1.0 is announced, NO if 0.75. Any other number cancels the market and everyone gets their YAP back.',
      'ДА — если объявят 1.0, НЕТ — если 0.75. Любой другой кэф отменяет рынок, YAP возвращаются всем.'),
    src: L('The all-hands slide', 'Слайд с общего собрания'),
    bets: [['u-gosha', 'yes', '25', 55], ['u-dima', 'no', '20', 35], ['u-tasya', 'yes', '10', 50], ['u-oleg', 'no', '25', 30], ['u-stas', 'yes', '5', 60], ['u-katya', 'no', '15', 40], ['u-lyokha', 'no', '12.5', 30]],
  },
  {
    id: 'moroz', resolver: 'u-petrovich', created: DEMO_START - 6 * DAY + 3 * HOUR, close: d(3, 31, 18, 2027),
    q: L('Whose project gets put on ice first — Gosha’s or Valera’s?', 'Кого раньше отправят на мороз — Гошу или Валеру?'),
    crit: L('YES if Gosha’s project is frozen first, NO if Valera’s. If both survive until 31 March, the market is cancelled. Gosha and Valera do not predict.',
      'ДА, если проект Гоши заморозят раньше проекта Валеры; НЕТ — если наоборот. Если оба доживут до 31 марта — рынок отменяется. Гоша и Валера не участвуют.'),
    src: L('The roadmap page', 'Страница роадмапа'),
    bets: [['u-lyokha', 'yes', '7', 55], ['u-sveta', 'no', '13', 45], ['u-dima', 'yes', '9', 60], ['u-katya', 'no', '11', 40], ['u-tasya', 'yes', '6', 50], ['u-oleg', 'no', '20', 40], ['u-marina', 'yes', '15', 55], ['u-stas', 'no', '12.5', 45]],
  },
  {
    id: 'claude', resolver: 'u-dima', created: DEMO_START - 5 * DAY, close: d(12, 11, 18),
    q: L('Will Claude fix the bug it wrote itself?', 'Починит ли Claude баг, который сам создал?'),
    crit: L('YES if Claude’s pull request fixing bug #404 is merged before Friday 18:00 with green tests. If a human fixes it by hand, NO.',
      'ДА, если PR от Claude с фиксом бага #404 смёржен до пятницы 18:00 и тесты зелёные. Если баг починит человек руками — НЕТ.'),
    src: L('Bug #404 and the main branch', 'Баг #404 и ветка main'),
    bets: [['u-lyokha', 'yes', '25', 65], ['u-valera', 'no', '25', 20], ['u-stas', 'yes', '10', 55], ['u-oleg', 'no', '20', 25], ['u-sveta', 'no', '15', 30], ['u-gosha', 'yes', '5', 50], ['u-tasya', 'yes', '20', 60], ['u-katya', 'no', '20', 35], ['u-marina', 'yes', '15', 55]],
  },
  {
    id: 'prod', resolver: 'u-lyokha', created: DEMO_START - 4 * DAY, close: d(12, 11, 18), resolveBy: d(12, 14, 12),
    q: L('Will prod survive until Monday?', 'Проживёт ли прод до понедельника?'),
    crit: L('YES if there is no P1 incident between Friday 18:00 and Monday 10:00. The Friday deploy is not cancelled.',
      'ДА, если с пятницы 18:00 до понедельника 10:00 не было ни одного инцидента P1. Пятничный деплой не отменяется.'),
    src: L('Incident channel', 'Канал инцидентов'),
    bets: [['u-valera', 'yes', '25', 60], ['u-katya', 'no', '25', 25], ['u-oleg', 'no', '20', 30], ['u-dima', 'yes', '15', 55], ['u-tasya', 'no', '10', 35], ['u-marina', 'yes', '10', 50], ['u-stas', 'no', '10', 40], ['u-gosha', 'yes', '22', 60]],
  },
  {
    id: 'week', resolver: 'u-katya', created: DEMO_START - 4 * DAY + 2 * HOUR, close: d(12, 31, 18),
    q: L('Will Podlivychi go 7 days without an incident?', 'Продержатся ли Подливычи 7 дней без инцидентов?'),
    crit: L('YES if the “Days without incident” counter reaches 7 before 31 December. It currently shows 0.',
      'ДА, если счётчик «Дней без инцидентов» дойдёт до 7 до 31 декабря. Сейчас на нём 0.'),
    src: L('The counter on the office wall', 'Счётчик на стене в офисе'),
    bets: [['u-petrovich', 'yes', '5', 30], ['u-lyokha', 'no', '25', 10], ['u-valera', 'no', '20', 15], ['u-sveta', 'no', '15', 20], ['u-dima', 'no', '10', 20], ['u-gosha', 'yes', '2', 35], ['u-marina', 'no', '12', 25], ['u-stas', 'no', '10', 25], ['u-oleg', 'no', '15', 20]],
  },
  {
    id: 'kostyl', resolver: 'u-oleg', created: DEMO_START - 3 * DAY, close: d(12, 31, 18, 2027), resolveBy: d(1, 3, 18, 2028),
    q: L('Will the temporary workaround survive 2027?', 'Переживёт ли временный костыль 2027 год?'),
    crit: L('YES if temporary_fix_final_v2.py is still in main on 1 January 2028. Its comment says “TODO: remove before release”.',
      'ДА, если файл temporary_fix_final_v2.py всё ещё в main на 1 января 2028. Комментарий «TODO: убрать до релиза» прилагается.'),
    src: L('The main branch', 'Ветка main'),
    bets: [['u-gosha', 'yes', '25', 95], ['u-stas', 'yes', '20', 90], ['u-katya', 'yes', '15', 85], ['u-dima', 'no', '5', 20], ['u-petrovich', 'no', '10', 30], ['u-valera', 'yes', '25', 92], ['u-marina', 'yes', '10', 88], ['u-tasya', 'yes', '8', 80]],
  },
  {
    id: 'meeting', resolver: 'u-marina', created: DEMO_START - 3 * DAY + 4 * HOUR, close: d(12, 18, 18),
    q: L('Will the meeting about having fewer meetings actually happen?', 'Состоится ли встреча об уменьшении количества встреч?'),
    crit: L('YES if “Meeting optimisation” takes place before 18 December with at least 3 people. Rescheduled means NO.',
      'ДА, если встреча «Оптимизация встреч» пройдёт до 18 декабря и на ней будет хотя бы 3 человека. Перенос — НЕТ.'),
    src: L('Shared calendar', 'Общий календарь'),
    bets: [['u-petrovich', 'yes', '25', 70], ['u-sveta', 'no', '20', 30], ['u-lyokha', 'no', '25', 20], ['u-oleg', 'no', '15', 25], ['u-stas', 'yes', '5', 50], ['u-tasya', 'no', '18', 35], ['u-gosha', 'no', '10', 30]],
  },
  {
    id: 'chairs', resolver: 'u-petrovich', created: DEMO_START - 2 * DAY, close: d(12, 31, 18),
    q: L('Can Stas keep sitting on two chairs until the end of the quarter?', 'Сможет ли Стас усидеть на двух стульях до конца квартала?'),
    crit: L('YES if on 31 December Stas is still in both teams at once (backend and, “temporarily”, mobile). Stas does not predict.',
      'ДА, если 31 декабря Стас всё ещё одновременно в двух командах (бэкенд и «временно» мобилка). Стас не участвует.'),
    src: L('Team pages', 'Страницы команд'),
    bets: [['u-marina', 'yes', '15', 60], ['u-dima', 'no', '25', 35], ['u-gosha', 'yes', '20', 65], ['u-oleg', 'no', '10', 40], ['u-katya', 'yes', '15', 55], ['u-lyokha', 'no', '13', 40], ['u-tasya', 'yes', '12', 60]],
  },
  {
    id: 'limits', resolver: 'u-tasya', created: DEMO_START - 2 * DAY + 3 * HOUR, close: d(12, 18, 18),
    q: L('Who hits the Claude usage limit first — Lyokha or Dima?', 'Кто первым исчерпает лимиты Claude — Лёха или Дима?'),
    crit: L('YES if Lyokha is first to post a “usage limit reached” screenshot, NO if Dima is. Within the same minute: cancelled. Lyokha and Dima do not predict.',
      'ДА, если Лёха первым покажет скриншот «usage limit reached», НЕТ — если Дима. В одну минуту — отмена. Лёха и Дима не участвуют.'),
    src: L('Team chat', 'Рабочий чат'),
    bets: [['u-gosha', 'yes', '15', 65], ['u-valera', 'no', '25', 40], ['u-sveta', 'yes', '10', 60], ['u-katya', 'yes', '20', 70], ['u-oleg', 'no', '12', 45], ['u-petrovich', 'yes', '25', 75], ['u-marina', 'no', '10', 40], ['u-stas', 'yes', '8', 60]],
  },
  {
    id: 'twohours', resolver: 'u-sveta', created: DEMO_START - 1 * DAY - 20 * HOUR, close: d(12, 14, 10),
    q: L('Will the two-hour task take more than a week?', 'Будет ли задача на два часа делаться больше недели?'),
    crit: L('YES if PODL-1337 (“it’s like two hours”) is not closed by Monday 14 December, 10:00. Estimated last Monday.',
      'ДА, если задача PODL-1337 («там на два часа») не закрыта к понедельнику, 14 декабря, 10:00. Оценку дали в прошлый понедельник.'),
    src: L('Task tracker', 'Трекер задач'),
    // the last stake is sized so the open markets hold exactly 1 337 YAP (see TEASER_TARGETS)
    bets: [['u-petrovich', 'no', '25', 30], ['u-gosha', 'yes', '25', 85], ['u-valera', 'yes', '20', 80], ['u-lyokha', 'yes', '25', 90], ['u-dima', 'yes', '15', 75], ['u-oleg', 'yes', '10', 70], ['u-tasya', 'yes', '5', 65], ['u-katya', 'no', '4', 25], ['u-stas', 'yes', '25', 80], ['u-marina', 'yes', 'FILL', 85]],
  },
];

/** Settled yesterday-ish: Alex backed NO and received a payout (screenshot 5). */
const HANDS: Cur = {
  id: 'hands', resolver: 'u-tasya', created: d(12, 4, 9), close: d(12, 4, 19),
  q: L('Will anyone write code by hand today?', 'Напишет ли сегодня кто-нибудь код руками?'),
  crit: L('YES if a commit written without an AI assistant lands in main before 19:00 (author’s word of honour).',
    'ДА, если до 19:00 в main попадёт коммит, написанный без ИИ-ассистента (под честное слово автора).'),
  src: L('git log main', 'git log main'),
  bets: [[ME, 'no', '8', 20], ['u-gosha', 'yes', '5', 60], ['u-dima', 'no', '10', 15], ['u-valera', 'yes', '7', 55], ['u-sveta', 'no', '4', 30], ['u-lyokha', 'yes', '6', 50], ['u-katya', 'no', '8', 25]],
};

const HISTORY_TEMPLATES: [string, string][] = [
  ['Will Sprint #{n} close with nothing carried over?', 'Закроем ли спринт №{n} без переносов?'],
  ['Will the Sprint #{n} retro fit into an hour?', 'Уложится ли ретро спринта №{n} в час?'],
  ['Will someone say “works on my machine” at demo #{n}?', 'Скажет ли кто-нибудь «у меня локально работает» на демо №{n}?'],
  ['Will staging break during Sprint #{n}?', 'Сломается ли staging в спринте №{n}?'],
  ['Will there be a Friday deploy in Sprint #{n}?', 'Будет ли пятничный деплой в спринте №{n}?'],
  ['Will the flaky test get fixed in Sprint #{n}?', 'Починят ли флаки-тест в спринте №{n}?'],
];

/** Stakes Alex may use in seeded history (0.5–10 YAP in 0.5 steps). */
const ME_STAKES = Array.from({ length: 20 }, (_, i) => (i + 1) * 500_000);

const EVERYONE = [ME, ...PODLIVA_MEMBERS.map((m) => m.id)];

function currentPredictionCount(meJoined: boolean): number {
  return [...CURRENT, HANDS].reduce((n, c) => n + c.bets.filter(([who]) => meJoined || who !== ME).length, 0);
}

function openPoolWithoutFiller(): number {
  let total = 0;
  for (const c of CURRENT) for (const [, , st] of c.bets) if (st !== 'FILL') total += yap(st);
  return total;
}

export function podlivaEvents(meJoined: boolean): PodEv[] {
  const evs: PodEv[] = [];
  const create = (c: Cur, actor: string): void => {
    const draft: MarketDraft = {
      id: c.id, communityId: PODLIVA_ID, question: typeof c.q === 'string' ? c.q : c.q.en, criteria: 'x', source: '',
      ambiguity: 'invalid', resolverId: c.resolver, reviewerId: null, subjectId: null, closeAt: c.close,
      resolveBy: c.resolveBy ?? c.close + 2 * DAY, visibility: 'open',
    };
    evs.push({ at: c.created, actor, key: c.id, action: { type: 'CREATE_MARKET', draft }, text: { question: c.q, criteria: c.crit, source: c.src } });
  };

  // members fund their YapBet balance from their own (fictional) wallets early in the season
  PODLIVA_MEMBERS.forEach((m, i) => evs.push({ at: SEASON_START + 2 * HOUR + i * 7 * 60_000, actor: m.id, action: { type: 'DEPOSIT', amount: yap(300 + 25 * (i % 4)) } }));

  // ---------------------------------------------------------------- season history (archived, settled)
  const settledVisible = 1;
  const historyMarkets = TEASER_TARGETS.settledMarkets - settledVisible;
  const historyPredictions = TEASER_TARGETS.predictions - currentPredictionCount(meJoined);
  const rnd = prng(4242);
  const span = DEMO_START - 6 * DAY - (SEASON_START + DAY);
  const people = EVERYONE.filter((id) => meJoined || id !== ME);
  let remaining = historyPredictions;
  for (let k = 0; k < historyMarkets; k++) {
    const left = historyMarkets - k;
    const n = Math.round(remaining / left);
    remaining -= n;
    const t0 = SEASON_START + DAY + Math.floor((k * span) / historyMarkets);
    const [en, ru] = HISTORY_TEMPLATES[k % HISTORY_TEMPLATES.length] ?? ['', ''];
    const sprint = String(30 + Math.floor(k / HISTORY_TEMPLATES.length));
    const resolver = PODLIVA_MEMBERS[k % PODLIVA_MEMBERS.length]?.id ?? 'u-petrovich';
    const creator = PODLIVA_MEMBERS[(k + 3) % PODLIVA_MEMBERS.length]?.id ?? 'u-petrovich';
    const key = `hist${k}`;
    const draft: MarketDraft = {
      communityId: PODLIVA_ID, question: en.replace('{n}', sprint), criteria: 'x', source: '', ambiguity: 'invalid',
      resolverId: resolver, reviewerId: null, subjectId: null, closeAt: t0 + 1.5 * DAY, resolveBy: t0 + 2 * DAY, visibility: 'open',
    };
    evs.push({ at: t0, actor: creator, key, action: { type: 'CREATE_MARKET', draft }, text: {
      question: L(en.replace('{n}', sprint), ru.replace('{n}', sprint)),
      criteria: L('Resolved from the sprint board.', 'Решено по доске спринта.'), source: L('Sprint board', 'Доска спринта'),
    } });
    const truth: Side = rnd() < 0.55 ? 'yes' : 'no';
    const pool = people.filter((id) => id !== resolver);
    // deterministic shuffle, then the first n predict
    const order = pool.map((id) => ({ id, r: rnd() })).sort((a, b) => a.r - b.r).map((x) => x.id);
    const chosen = order.slice(0, n);
    const bets = chosen.map((id, j) => {
      const sharp = id === 'u-sveta' || id === 'u-petrovich' || id === ME ? 0.18 : 0.32;
      const signal = truth === 'yes' ? 0.7 : 0.3;
      let p = Math.round(100 * Math.min(0.97, Math.max(0.03, signal + (rnd() - 0.5) * 2 * sharp)));
      // make sure both sides appear so most markets settle with a winner
      const side: Side = j === 0 ? 'yes' : j === 1 ? 'no' : p >= 50 ? 'yes' : 'no';
      if ((side === 'yes') !== (p >= 50)) p = 100 - p;
      const amount = yap(['0.5', '1', '2', '2.5', '5', '7.5', '10'][Math.floor(rnd() * 7)] ?? '1');
      return { member: id, side, amount, p };
    });
    // Alex's payouts stay in whole cents so his wallet history reads naturally (see seedTuning.ts)
    let tuned = centExact(bets, truth, ME, ME_STAKES);
    if (!tuned) {
      const spare = order.slice(n).find((id) => id !== ME) ?? order.find((id) => !chosen.includes(id) && id !== ME);
      tuned = bets.map((b) => (b.member === ME && spare ? { ...b, member: spare } : b));
    }
    tuned.forEach((b, j) => {
      const p = bets[j]?.p ?? 50;
      evs.push({ at: t0 + (j + 1) * HOUR, actor: b.member, action: { type: 'PLACE', marketId: key, side: b.side, stake: b.amount, probability: p, reason: '' } });
    });
    evs.push({ at: t0 + 1.5 * DAY + HOUR, actor: resolver, action: {
      type: 'PROPOSE', marketId: key, outcome: truth, evidence: [{ kind: 'link', label: 'Sprint board' }], eventTime: null, note: '',
    } });
  }

  // ---------------------------------------------------------------- the visible settled market (Alex got a payout)
  create(HANDS, 'u-gosha');
  HANDS.bets.forEach(([who, side, st, p], j) => {
    if (who === ME && !meJoined) return;
    evs.push({ at: HANDS.created + (j + 1) * 40 * 60_000, actor: who, action: { type: 'PLACE', marketId: HANDS.id, side, stake: yap(st), probability: p, reason: '' } });
  });
  evs.push({ at: HANDS.close + 30 * 60_000, actor: HANDS.resolver, action: {
    type: 'PROPOSE', marketId: HANDS.id, outcome: 'no', eventTime: null, note: '',
    evidence: [{ kind: 'link', label: 'git log main --since=09:00', url: 'https://example.invalid/git-log' }],
  } });

  // ---------------------------------------------------------------- open markets
  const filler = TEASER_TARGETS.openPool - openPoolWithoutFiller();
  if (filler < yap('0.01') || filler > yap(25)) throw new Error(`seed: Podlivychi filler stake out of range (${filler})`);
  CURRENT.forEach((c, i) => {
    create(c, PODLIVA_MEMBERS[(i + 4) % PODLIVA_MEMBERS.length]?.id ?? 'u-petrovich');
    c.bets.forEach(([who, side, st, p], j) => {
      const stake = st === 'FILL' ? filler : yap(st);
      evs.push({ at: c.created + (j + 1) * 50 * 60_000, actor: who, action: { type: 'PLACE', marketId: c.id, side, stake, probability: p, reason: '' } });
    });
  });

  // comments (bilingual seed text)
  const comment = (at: number, actor: string, marketId: string, text: Text): void => {
    evs.push({ at, actor, action: { type: 'COMMENT', marketId, text: typeof text === 'string' ? text : text.en }, commentText: text });
  };
  comment(DEMO_START - 6 * DAY, 'u-sveta', 'sprint42', L('I already moved two tasks to #43. Does that count?', 'Я уже перенесла две задачи в №43. Это считается?'));
  comment(DEMO_START - 6 * DAY + HOUR, 'u-petrovich', 'sprint42', L('It counts. Read the criteria.', 'Считается. Читай критерии.'));
  comment(DEMO_START - 4 * DAY, 'u-lyokha', 'claude', L('Yesterday it apologised and created bug #405.', 'Вчера он извинился и создал баг #405.'));
  comment(DEMO_START - 3 * DAY, 'u-valera', 'prod', L('Deploying on Friday at 17:59. For science.', 'Деплою в пятницу в 17:59. Ради науки.'));
  comment(DEMO_START - 2 * DAY, 'u-gosha', 'kostyl', L('I wrote it. It will outlive all of us.', 'Я его писал. Он нас всех переживёт.'));

  // a person-to-person challenge from Valera to Alex (screenshot 6)
  if (meJoined) {
    evs.push({ at: DEMO_START - 3 * HOUR, actor: 'u-valera', action: { type: 'CREATE_CHALLENGE', draft: {
      id: 'daily', communityId: PODLIVA_ID, opponentId: ME, claim: 'Friday daily fits into 15 minutes',
      criteria: 'x', side: 'yes', a: yap(15), c: yap(10), acceptDeadline: d(12, 9, 18), closeAt: d(12, 11, 12),
      arbiterId: 'u-petrovich', probability: 65,
    } }, challengeText: {
      claim: L('Friday’s daily stand-up will fit into 15 minutes', 'Пятничный дейлик уложится в 15 минут'),
      criteria: L('The call recording is under 15:00 from the first “can you hear me?” to the last “bye”.', 'Запись созвона короче 15:00 — от первого «меня слышно?» до последнего «всем пока».'),
    } });
  }
  return evs;
}
