/** Server-corrected clock (frontend-integration §6.5): offset = server_time - Date.now(), samples with RTT > 2 s ignored. */
let offset = 0;

export function observeServerTime(serverTime: string | undefined, sentAt: number): void {
  if (!serverTime) return;
  const received = Date.now();
  if (received - sentAt > 2000) return;
  const t = Date.parse(serverTime);
  if (!Number.isNaN(t)) offset = t - (sentAt + received) / 2;
}

export const serverNow = (): number => Date.now() + offset;
export const _resetServerTime = (): void => {
  offset = 0;
};
