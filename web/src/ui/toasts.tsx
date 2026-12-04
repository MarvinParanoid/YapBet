import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';
import { useI18n } from '../i18n';

type Toast = { id: number; kind: 'ok' | 'error'; text: string };
type Api = { toast: (kind: Toast['kind'], text: string) => void };
const Ctx = createContext<Api>({ toast: () => {} });
export const useToast = (): Api => useContext(Ctx);

let seq = 1;
export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const { t } = useI18n();
  const dismiss = useCallback((id: number) => setItems((l) => l.filter((x) => x.id !== id)), []);
  const toast = useCallback(
    (kind: Toast['kind'], text: string) => {
      const id = seq++;
      setItems((l) => [...l.slice(-3), { id, kind, text }]);
      if (kind === 'ok') window.setTimeout(() => dismiss(id), 5000);
    },
    [dismiss],
  );
  const api = useMemo(() => ({ toast }), [toast]);
  return (
    <Ctx.Provider value={api}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {items.map((x) => (
          <div key={x.id} className={`toast ${x.kind}`} role={x.kind === 'error' ? 'alert' : undefined}>
            <span style={{ flex: 1 }}>{x.text}</span>
            <button type="button" aria-label={t.common.close} onClick={() => dismiss(x.id)}>
              ×
            </button>
          </div>
        ))}
      </div>
    </Ctx.Provider>
  );
}
