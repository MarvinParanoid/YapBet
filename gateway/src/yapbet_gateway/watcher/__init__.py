"""``chain_watcher`` (owner in M1.2: Agent C): records executed reserve transactions of final blocks of the own node
(:mod:`.core`), sets own intents ``FINAL`` and confirms large deposits on a second node (:mod:`.second_node`)."""

from .core import BlockReport, Direction, Observed, Watcher, WatcherStop, WatchReport
from .second_node import SecondNodeReport, confirm_large_deposits

__all__ = [
    "BlockReport",
    "Direction",
    "Observed",
    "SecondNodeReport",
    "WatchReport",
    "Watcher",
    "WatcherStop",
    "confirm_large_deposits",
]
