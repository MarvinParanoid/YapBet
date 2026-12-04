import { useI18n } from '../i18n';
import type { FeatureName } from '../features';
import { Empty } from './components';

/** Placeholder for a surface that waits for an unfrozen contract. Performs no API call (see features.ts). */
export function Pending({ feature, text }: { feature: FeatureName; text: string }) {
  const { t } = useI18n();
  return (
    <div data-pending={feature}>
      <Empty>
        <span className="kicker">{t.placeholder.title}</span>
        <br />
        {text}
      </Empty>
    </div>
  );
}
