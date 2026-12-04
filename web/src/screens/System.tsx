import { useI18n } from '../i18n';
import { Link } from '../ui/router';

/** System states (S24): not found / no access share one text on purpose (privacy). */
export function NotFound() {
  const { t } = useI18n();
  return (
    <div className="stack" role="alert">
      <h1>{t.notFound.title}</h1>
      <p className="muted">{t.notFound.body}</p>
      <Link to="/" className="btn" style={{ alignSelf: 'flex-start' }}>{t.notFound.home}</Link>
    </div>
  );
}
