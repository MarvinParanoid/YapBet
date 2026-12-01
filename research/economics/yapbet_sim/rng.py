"""Deterministic, order-independent seed derivation.

Every random stream is derived from (root_seed, labels...) with SHA-256, so adding an experiment or changing
iteration order never changes the numbers produced by another experiment.
"""

from __future__ import annotations

import hashlib
import random


def derive_seed(root: int, *labels: object) -> int:
    h = hashlib.sha256()
    h.update(str(int(root)).encode())
    for label in labels:
        h.update(b"\x1f")
        h.update(repr(label).encode())
    return int.from_bytes(h.digest()[:8], "big")


def rng_for(root: int, *labels: object) -> random.Random:
    return random.Random(derive_seed(root, *labels))
