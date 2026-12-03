# Product Feedback #001 (2026-12-03)

Source: early informal reactions to the interactive demo (https://marvinparanoid.github.io/YapBet/). **Qualitative**,
from a small number of informal reactions, **not a representative user study**. Recorded by the owner on 2026-12-03
(decision register D106).

## Positioning

YapBet is a **social gaming economy for small communities**, not merely a prediction-market platform.
- **Markets** let people predict what will happen.
- **Challenges** let people voluntarily agree to do something for YAP.

## Feedback items

| # | Item | Notes for planning |
|---|---|---|
| PF-01 | Market creators can exclude selected community members from participation. | New creation option; backend rule and API field. |
| PF-02 | Excluded members cannot place stakes or submit forecasts, including zero-stake forecasts. | Enforced server-side, like every eligibility rule. |
| PF-03 | Influence declarations stay a separate mechanism; declaring influence does not automatically imply exclusion. | D71/D76 unchanged. |
| PF-04 | Hiding the existence of markets from selected community members is **not** implemented at this stage. | Excluded members still see the market. |
| PF-05 | Personal probability estimates are optional and collapsed by default; ordinary staking does not require understanding probability scoring. | Frontend (M1.10); no change to scoring rules. |
| PF-06 | Make challenges more prominent: people intuitively understand a challenge as daring someone to do something for YAP. | Frontend emphasis and copy (M1.10). |
| PF-07 | Clearly display who resolves a market. | Read model already carries the resolver; frontend (M1.10). |
| PF-08 | Keep automated content moderation proportionate to a small invitation-only experimental community. | D102/D105: best-effort screening. |

## Scheduling

- The backend and frontend changes are scheduled **no later than M1.10**
  ([M1 roadmap §M1.10](../spec/m1-roadmap.md#m110-production-frontend-and-wallet-screens--p1-unblocked)).
- They are **not** implemented in M1.8 unless its accepted scope already requires them.
- PF-01/PF-02 need a short specification before implementation (eligibility rule, API field, privacy of the exclusion
  list, effect on existing positions); that specification comes with the M1.10 plan or earlier if the owner asks.
- The production frontend keeps the previously stated YapChain-Ecosystem visual direction (recorded in
  [M1 roadmap §M1.10](../spec/m1-roadmap.md#m110-production-frontend-and-wallet-screens--p1-unblocked), non-goals row).
