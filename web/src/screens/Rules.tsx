import { useI18n } from '../i18n';
import { TechnicalView, useDisclosure } from './Economy';

/** Participation rules and About YAP (SC-3, SC-4). One of the three places where the currency is disclosed (with onboarding and the technical view). */
export function Rules() {
  const { t } = useI18n();
  const disclosure = useDisclosure();
  // sections 0 and 1 are the currency sections: their text follows the deployment's public descriptor
  const body = (i: number, p: string): string => (disclosure.loaded ? (i === 0 ? disclosure.what : i === 1 ? disclosure.keeper : p) : p);
  return (
    <article className="stack">
      <h1>{t.rules.title}</h1>
      <p className="small muted">{t.rules.version}: {import.meta.env.VITE_TERMS_VERSION ?? '2026-12'} · {t.rules.draft}</p>
      {t.rules.sections.map((s, i) => (
        <section key={s.h} className="stack-sm"><h2>{s.h}</h2><p data-testid={i < 2 ? `rules-currency-${i}` : undefined}>{body(i, s.p)}</p></section>
      ))}
      <TechnicalView />
    </article>
  );
}
