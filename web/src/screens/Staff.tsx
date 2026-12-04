import { useI18n } from '../i18n';
import { Empty } from '../ui/components';

/** Staff console (queue, people and content, operations): passkey and step-up flows are not part of the foundation. */
export function Staff() {
  const { t } = useI18n();
  return (
    <div className="stack">
      <h1>{t.staff.title}</h1>
      <Empty>{t.staff.soon}</Empty>
    </div>
  );
}
