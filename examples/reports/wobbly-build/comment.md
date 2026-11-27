<!-- trajectory-gate -->
> [!CAUTION]
> Trajectory check failed: 1 of 4 cases drifted. 2 more could not be told apart from their baselines.

| Case | Runs matching | Rule | Result |
|---|---:|---|---|
| fault-policy-down | 25 of 30 | baseline test | □ failed |
| address-change-two-turns | 26 of 30 | baseline test | ◧ inconclusive |
| fault-lookup-timeout | 26 of 30 | baseline test | ◧ inconclusive |
| status-then-cancel | 5 of 5 | sequence | ■ passed |

**fault-policy-down**: 5 of 30 runs deviated; baseline rate 0.031; p = 0.00221 at or below the Holm threshold 0.0025

```text
approved  lookup_order ── check_policy
run 1     ··········   ── check_policy
run 7     ··········   ── check_policy
run 15    ··········   ── check_policy
run 22    ··········   ── check_policy
```
- `lookup_order` skipped in 5 of 30 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-extra --case fault-policy-down` and ask a reviewer to approve the new file.

**address-change-two-turns**: 4 of 30 runs deviated; baseline rate 0.031; more than the baseline, but too few deviations to call it a regression and too many to rule out a rise of 0.2 in the rate (p = 0.144 above 0.1): more runs, looser rules for this case, or a new baseline would decide it

```text
approved  lookup_order ── check_policy ── │ ── update_address
run 5     ··········   ── check_policy ── │ ── update_address
run 13    ··········   ── check_policy ── │ ── update_address
run 19    ··········   ── check_policy ── │ ── update_address
run 26    ··········   ── check_policy ── │ ── update_address
```
- `│` marks where the user spoke again: this case is a conversation of 2 user turns
- `lookup_order` skipped in 4 of 30 runs

Re-run the check, give this case looser rules, or run `tg calibrate` if its baseline is out of date.

**fault-lookup-timeout**: 4 of 30 runs deviated; baseline rate 0.031; more than the baseline, but too few deviations to call it a regression and too many to rule out a rise of 0.2 in the rate (p = 0.144 above 0.1): more runs, looser rules for this case, or a new baseline would decide it

```text
approved  lookup_order ── lookup_order ── check_policy  ── issue_refund
run 3     ··········   ── ··········   ── check_policy* ── ··········
run 10    ··········   ── ··········   ── check_policy* ── ··········
run 18    ··········   ── ··········   ── check_policy* ── ··········
run 24    ··········   ── ··········   ── check_policy* ── ··········
```
- `lookup_order` skipped in 8 of 30 runs
- `check_policy` called with different arguments (check_policy.amount: missing on one side) in 4 of 30 runs
- `issue_refund` skipped in 4 of 30 runs

Re-run the check, give this case looser rules, or run `tg calibrate` if its baseline is out of date.

<details><summary>Cases that make this gate noisy: 4 flaky</summary>

Over the last 3 check(s) of this agent and model:

| Case | Why | Baseline | Last checks, oldest first | Deviated |
|---|---|---:|---|---:|
| address-change-two-turns | its verdict changed in the last 3 checks: passed, inconclusive, inconclusive | 0 of 30 | ■ ◧ ◧ | 8 of 65 |
| fault-lookup-timeout | its verdict changed in the last 3 checks: failed, failed, inconclusive | 0 of 30 | □ □ ◧ | 14 of 90 |
| fault-policy-down | its verdict changed in the last 3 checks: passed, passed, failed | 0 of 30 | ■ ■ □ | 5 of 40 |
| status-then-cancel | its verdict changed in the last 3 checks: failed, failed, passed | 0 of 30 | □ □ ■ | 10 of 65 |

To take a case out of the gate while it is fixed, add `verdict: {quarantine: "why"}` to its rules file; the change is reviewed like any other.

</details>

<sub>95 replays across 4 cases · $0.00 · alpha 0.01</sub>
