import { useI18n } from '../i18n';

/** Participation rules and About YAP (SC-3, SC-4). One of the three places where the Standalone currency is disclosed. */
export function Rules() {
  const { t } = useI18n();
  return (
    <article className="stack">
      <h1>{t.rules.title}</h1>
      <p className="small muted">{t.rules.version}: {import.meta.env.VITE_TERMS_VERSION ?? '2026-12'} · {t.rules.draft}</p>
      {t.rules.sections.map((s) => (
        <section key={s.h} className="stack-sm"><h2>{s.h}</h2><p>{s.p}</p></section>
      ))}
    </article>
  );
}
