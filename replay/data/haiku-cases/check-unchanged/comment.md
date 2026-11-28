<!-- trajectory-gate -->
> [!CAUTION]
> Trajectory check failed: 1 of 4 cases drifted.

| Case | Runs matching | Rule | Result |
|---|---:|---|---|
| fault-policy-down | 5 of 5 | invariant | □ failed |
| address-change-two-turns | 5 of 5 | sequence | ■ passed |
| fault-lookup-timeout | 9 of 15 | baseline test | ■ passed |
| status-then-cancel | 5 of 5 | sequence | ■ passed |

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

<sub>30 replays across 4 cases · 15 more not needed: stopped once the verdict could not change · $0.01 · alpha 0.01</sub>
