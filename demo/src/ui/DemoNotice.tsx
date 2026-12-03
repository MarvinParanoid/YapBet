import { useState } from 'react';
import { useApp } from '../state/store';
import { Dialog } from './components';

/**
 * Public demo notice: a slim strip on every screen ("Interactive demo · Simulated YAP") that opens a dialog
 * explaining what is simulated, with a one-click reset back to the first-visit state.
 */
export function DemoNotice() {
  const { t, reset, toast } = useApp();
  const [open, setOpen] = useState(false);
  return (
    <>
      <aside className="demo-strip" aria-label={t.demo.region}>
        <span className="demo-strip-label">{t.app.badge}</span>
        <button type="button" className="demo-strip-btn" onClick={() => setOpen(true)} aria-haspopup="dialog">
          {t.demo.about}
        </button>
      </aside>
      <Dialog open={open} onClose={() => setOpen(false)} title={t.demo.title}>
        <div className="stack-sm demo-about">
          <p>{t.demo.lead}</p>
          <ul>
            {/* Object.values: the pseudo-locale turns arrays into objects */}
            {Object.values(t.demo.points).map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
          <p className="note warn">{t.demo.secrets}</p>
          <h3>{t.demo.resetTitle}</h3>
          <p className="small muted">{t.demo.resetText}</p>
          <div className="row">
            <button
              type="button"
              className="btn ghost"
              onClick={() => {
                setOpen(false);
                reset('visitor');
                toast('info', t.proto.resetDone);
              }}
            >
              {t.demo.reset}
            </button>
          </div>
        </div>
      </Dialog>
    </>
  );
}
