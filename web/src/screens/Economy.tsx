import { useCapabilities } from '../api/hooks';
import { useI18n } from '../i18n';
import { fmtDate, ts } from '../lib/format';
import { ErrorNote, Skeleton } from '../ui/components';

/**
 * The currency disclosure (SC-3, SC-4; standalone-contract §6). The Standalone name and symbol of the currency
 * (`economy.currency`) are used in the onboarding card, the rules page and the technical view ONLY: ordinary gameplay
 * keeps writing amounts as YAP (D122). The text follows the flags of GET /capabilities and never claims chain backing
 * unless `economy.backed` is true. Until the descriptor is loaded (or when it cannot be) the conservative static copy of
 * the dictionary is used, which makes no claim about the economy beyond what is true of every deployment.
 */
export function useDisclosure(): { what: string; keeper: string; loaded: boolean } {
  const { t } = useI18n();
  const q = useCapabilities();
  const e = q.data?.economy;
  if (!e) return { what: t.rules.sections[0]?.p ?? '', keeper: t.rules.sections[1]?.p ?? '', loaded: false };
  if (e.backed) return { what: t.disclosure.backedWhat, keeper: t.disclosure.backedKeeper, loaded: true };
  return { what: t.disclosure.internalWhat(e.currency.display_name, e.currency.symbol), keeper: t.disclosure.internalKeeper, loaded: true };
}

/** Technical verification view: what the deployment says about its own currency, straight from the public descriptor. */
export function TechnicalView() {
  const { t, lang } = useI18n();
  const q = useCapabilities();
  const d = t.disclosure;
  if (q.isPending) return <Skeleton lines={3} />;
  if (q.error) return <ErrorNote text={d.techUnavailable} onRetry={() => void q.refetch()} />;
  const c = q.data;
  const yn = (b: boolean): string => (b ? d.yes : d.no);
  return (
    <section className="card stack-sm" aria-labelledby="tech-h" data-testid="technical-view">
      <h2 id="tech-h">{d.techTitle}</h2>
      <p className="small muted">{d.techLead}</p>
      <dl className="facts">
        <dt>{d.techCurrency}</dt><dd>{c.economy.currency.symbol} ({c.economy.currency.code}, {c.economy.currency.decimals} decimals)</dd>
        <dt>{d.techEconomy}</dt><dd className="num small" style={{ overflowWrap: 'anywhere' }}>{c.economy.id}</dd>
        <dt>{d.techSince}</dt><dd>{fmtDate(ts(c.mode_since), lang)}</dd>
        <dt>{d.techBacked}</dt><dd>{yn(c.economy.backed)}</dd>
        <dt>{d.techValue}</dt><dd>{c.economy.external_value ? d.yes : d.techValueNone}</dd>
        <dt>{d.techIssuance}</dt><dd>{c.economy.issuance_bounded ? d.techIssuanceBounded : d.techIssuanceNone}</dd>
        <dt>{d.techSigned}</dt><dd>{yn(c.verification.log_signing)}</dd>
        <dt>{d.techAnchored}</dt><dd>{yn(c.verification.anchored)}</dd>
        <dt>{d.techReceipts}</dt><dd>{c.capabilities.account_receipts ? d.techReceiptsYes : d.techReceiptsNone}</dd>
      </dl>
    </section>
  );
}
