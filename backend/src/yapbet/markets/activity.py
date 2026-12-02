"""listCommunityActivity (PRV-F1, D72): derived from the community log and comments with keyset cursors; names-hidden
markets contribute only opened, closed and settled/cancelled events.

Stream C of M1.6 (M1.6 integration contracts §2.1). Empty at the foundation; the stream fills it.
"""

from __future__ import annotations
