"""The gateway service (M1.2, state machines §11.3; owner: Agent B).

A separate process (``yapbet-gateway serve``) that turns application obligations into executed YapChain
transactions, exactly once per obligation:

* G1–G3 — under the obligation lock (``gateway_lock_obligation``): check ``cancel_state`` and the freeze, allocate
  the sender's next nonce (or re-bind the nonce of a cancelled intent), sign OFFLINE through the M1.1 CLI bridge,
  decode and verify the signed bytes (R-3, R-5), derive both identifiers and insert intent + attempt in ONE
  transaction (no nonce hole: ``chain_intent_has_attempt``);
* G4 — append the attempt to the append-only journal and ``fsync`` (never skipped, also not for a cancelled
  obligation);
* G5 — before each broadcast: lock, check ``cancel_state = NONE`` and the freeze, then send the identical bytes;
* confirmation — ``executed(sender, nonce)`` on the own node; ``UNKNOWN`` on any ambiguity; non-execution only by the
  proof F3; same-nonce re-signing after the proof; a foreign transaction on our nonce → ``HALTED``;
* recovery — journal ⇄ database at start (re-journal committed attempts; journal entries newer than a restored
  database are re-imported as potentially executable before anything is allocated).

``FINAL`` is set by the watcher (Agent C) from chain facts; this service never inserts ``chain_tx``.
"""
