"""Generate settlement fixtures from the accepted M0.2 Python reference for the TypeScript port.

Run from the prototype directory:  python3 scripts/gen_m02_fixtures.py
Output: src/domain/fixtures/m02-reference.json (deterministic; seed fixed).
Outcome index 0 = "yes", 1 = "no". Approved defaults: zero rake, largest remainder, refund on no winner.
"""
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "research" / "economics"))
from yapbet_sim.mechanisms.parimutuel import ParimutuelMarket  # noqa: E402
from yapbet_sim.mechanisms.challenge import TwoPersonChallenge  # noqa: E402

SIDE = {0: "yes", 1: "no"}
rng = random.Random(20261201)
pool_cases = []
for i in range(150):
    m = ParimutuelMarket(n_outcomes=2)
    n = rng.choice([0, 1, 2, 3, 5, 8, 10])
    people = [f"m{j}" for j in range(rng.randint(1, 10))]
    stakes = []
    for k in range(n):
        who = rng.choice(people)
        side = rng.choice([0, 1]) if rng.random() > 0.15 else 0
        amt = rng.choice([1, 2, 3, 7, 10, 25, 33, 50, 99, 100, 250, 1000])
        assert m.place(who, side, amt, 0.0) == "OK"
        stakes.append({"seq": k, "member": who, "side": SIDE[side], "amount": amt})
    for res in (0, 1, "CANCELLED", "INVALID"):
        st = m.settle(res)
        pool_cases.append({
            "stakes": stakes,
            "resolution": SIDE.get(res, res) if isinstance(res, int) else res,
            "status": st.status, "reason": st.reason, "payouts": st.payouts,
            "outcome_valid": st.outcome_valid,
        })

ch_cases = []
for i in range(200):
    a = rng.choice([1, 3, 10, 40, 100, 250])
    c = rng.choice([1, 2, 7, 10, 60, 100, 400])
    side = rng.choice([0, 1])
    ch = TwoPersonChallenge("p", "o", side, a, c, accept_deadline=1.0, close_time=2.0)
    action = rng.choice(["accept", "accept", "accept", "decline", "withdraw", "expire"])
    amount = None
    result = None
    if action == "accept":
        amount = rng.randint(1, c)
        result = ch.accept("o", amount, 0.5)
    elif action == "decline":
        ch.decline("o", 0.5)
    elif action == "withdraw":
        ch.withdraw("p", 0.5)
    else:
        ch.expire(1.0)
    res = rng.choice([0, 1, "CANCELLED", "INVALID"])
    final = ch.resolve(res)
    ch_cases.append({
        "a": a, "c": c, "side": SIDE[side], "action": action, "amount": amount, "accept_result": result,
        "resolution": SIDE.get(res, res) if isinstance(res, int) else res,
        "state": ch.state, "at_risk": ch.at_risk, "final": final,
    })

out = Path(__file__).resolve().parents[1] / "src" / "domain" / "fixtures" / "m02-reference.json"
out.write_text(json.dumps({"source": "research/economics/yapbet_sim (M0.2, accepted 609031f)",
                           "pool": pool_cases, "challenge": ch_cases}, sort_keys=True, separators=(",", ":")) + "\n")
print(f"wrote {len(pool_cases)} pool and {len(ch_cases)} challenge cases to {out}")
