// The prototype's Logo and YapCoin SVGs (copied from prototype/src/ui/components.tsx), with literal colours.
const LOGO = (s) => `<svg width="${s}" height="${s}" viewBox="0 0 32 32"><path d="M4 6a3 3 0 0 1 3-3h18a3 3 0 0 1 3 3v14a3 3 0 0 1-3 3H14l-6 6v-6H7a3 3 0 0 1-3-3z" fill="#fff" stroke="#141417" stroke-width="2"/><path d="M6 5h11L9 21H7a1 1 0 0 1-1-1z" fill="#0a7360"/><path d="M19 5h6a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H11z" fill="#b93d22"/></svg>`;
const COIN = (s) => `<svg width="${s}" height="${s}" viewBox="0 0 16 16"><circle cx="8" cy="8" r="6.9" fill="#fff" stroke="#141417" stroke-width="1.5"/><circle cx="8" cy="8" r="4.9" fill="none" stroke="#e1e1de" stroke-width=".8"/><path d="M5.3 4.6 8 8.1" stroke="#0a7360" stroke-width="1.9" stroke-linecap="round"/><path d="M10.7 4.6 8 8.1" stroke="#b93d22" stroke-width="1.9" stroke-linecap="round"/><path d="M8 8.1v3.4" stroke="#141417" stroke-width="1.9" stroke-linecap="round"/></svg>`;
const Q = new URLSearchParams(location.search);
for (const el of document.querySelectorAll('[data-logo]')) el.innerHTML = LOGO(Number(el.dataset.logo));
for (const el of document.querySelectorAll('[data-coin]')) el.innerHTML = COIN(Number(el.dataset.coin));
for (const el of document.querySelectorAll('[data-q]')) { const v = Q.get(el.dataset.q); if (v !== null) el.innerHTML = v; }
for (const el of document.querySelectorAll('[data-src]')) { const v = Q.get(el.dataset.src); if (v) el.src = v; }
