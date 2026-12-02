"""quotePrediction (P0, REQ-P7, D31): CURRENT_POOL (Open, exact, including the new stake) or PUBLISHED_BATCH (names
hidden, from the stored rounded share only); max_stake = min(cap − own position, available); integer/rational
arithmetic, never float; labelled as an estimate, never as a chance (D-M2).

Stream B of M1.6 (M1.6 integration contracts §2.1). Empty at the foundation; the stream fills it.
"""

from __future__ import annotations
