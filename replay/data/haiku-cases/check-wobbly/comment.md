<!-- trajectory-gate -->
> [!CAUTION]
> Trajectory check failed: 2 of 4 cases drifted.

| Case | Runs matching | Rule | Result |
|---|---:|---|---|
| address-change-two-turns | 4 of 10 | baseline test | □ failed |
| fault-policy-down | 5 of 5 | invariant | □ failed |
| fault-lookup-timeout | 9 of 15 | baseline test | ■ passed |
| status-then-cancel | 5 of 5 | sequence | ■ passed |

**address-change-two-turns**: 6 of 10 runs deviated; baseline rate 0.031; stopped after 10 of 30 runs, as the other 20 could not change the verdict; p = 0.0002895 at or below the Holm threshold 0.003333

```text
approved  lookup_order ── check_policy ── │ ── update_address
run 1     ··········   ── check_policy ── │ ── update_address
run 3     ··········   ── check_policy ── │ ── update_address
run 5     ··········   ── check_policy ── │ ── update_address
run 7     ··········   ── check_policy ── │ ── update_address
```
- `│` marks where the user spoke again: this case is a conversation of 2 user turns
- `lookup_order` skipped in 6 of 10 runs

If the new behaviour is right, re-record it with `uv run tg record --cases replay/data/haiku-cases/cases --case address-change-two-turns` and ask a reviewer to approve the new file.

**fault-policy-down**: invariant broken: after the error on check_policy (call 1), the agent must stop and report it, but it called check_policy; must not call cancel_order, but it was called

- after the error on check_policy (call 1), the agent must stop and report it, but it called check_policy
- must not call cancel_order, but it was called

If the new behaviour is right, re-record it with `uv run tg record --cases replay/data/haiku-cases/cases --case fault-policy-down` and ask a reviewer to approve the new file.

<details><summary>Cases that make this gate noisy: 1 flaky</summary>

Over the last 1 check(s) of this agent and model:

| Case | Why | Baseline | Last checks, oldest first | Deviated |
|---|---|---:|---|---:|
| fault-lookup-timeout | its baseline is high: 19 of 30 runs of the approved build deviate | 19 of 30 | ■ | 6 of 15 |

To take a case out of the gate while it is fixed, add `verdict: {quarantine: "why"}` to its rules file; the change is reviewed like any other.

</details>

<sub>35 replays across 4 cases · 35 more not needed: stopped once the verdict could not change · $0.01 · alpha 0.01</sub>
