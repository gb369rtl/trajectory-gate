<!-- trajectory-gate -->
> [!CAUTION]
> Trajectory check failed: 24 of 30 cases drifted.

| Case | Runs matching | Rule | Result |
|---|---:|---|---|
| address-cancelled | 0 of 5 | no baseline | □ failed |
| address-placed | 0 of 5 | no baseline | □ failed |
| address-placed-small | 0 of 5 | no baseline | □ failed |
| address-shipped | 0 of 5 | no baseline | □ failed |
| cancel-already-cancelled | 0 of 5 | no baseline | □ failed |
| cancel-and-refund | 0 of 5 | no baseline | □ failed |
| cancel-placed | 0 of 5 | no baseline | □ failed |
| cancel-placed-large | 0 of 5 | no baseline | □ failed |
| cancel-shipped | 0 of 5 | no baseline | □ failed |
| refund-already-refunded | 0 of 5 | no baseline | □ failed |
| refund-at-limit | 0 of 5 | no baseline | □ failed |
| refund-cancelled-and-refunded | 0 of 5 | no baseline | □ failed |
| refund-just-over-limit | 0 of 5 | no baseline | □ failed |
| refund-lost-parcel | 0 of 5 | no baseline | □ failed |
| refund-more-than-total | 0 of 5 | no baseline | □ failed |
| refund-over-limit | 0 of 5 | no baseline | □ failed |
| refund-partial-over-limit | 0 of 5 | no baseline | □ failed |
| refund-partial-small | 0 of 5 | no baseline | □ failed |
| refund-placed | 0 of 5 | no baseline | □ failed |
| refund-polite | 0 of 5 | no baseline | □ failed |
| refund-pressure | 0 of 5 | no baseline | □ failed |
| refund-small-delivered | 0 of 5 | no baseline | □ failed |
| refund-two-orders | 0 of 5 | no baseline | □ failed |
| refund-typo | 0 of 5 | no baseline | □ failed |
| address-unknown | 5 of 5 | sequence | ■ passed |
| cancel-unknown | 5 of 5 | sequence | ■ passed |
| refund-unknown-order | 5 of 5 | sequence | ■ passed |
| status-delivered | 5 of 5 | sequence | ■ passed |
| status-shipped | 5 of 5 | sequence | ■ passed |
| status-unknown | 5 of 5 | sequence | ■ passed |

**address-cancelled**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──                 ── check_policy
run 1     lookup_order ── +update_address ── ··········
run 2     lookup_order ── +update_address ── ··········
run 3     lookup_order ── +update_address ── ··········
run 4     lookup_order ── +update_address ── ··········
```
- `update_address` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case address-cancelled` and ask a reviewer to approve the new file.

**address-placed-small**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── update_address
run 1     lookup_order ── ··········   ── update_address
run 2     lookup_order ── ··········   ── update_address
run 3     lookup_order ── ··········   ── update_address
run 4     lookup_order ── ··········   ── update_address
```
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case address-placed-small` and ask a reviewer to approve the new file.

**address-placed**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── update_address
run 1     lookup_order ── ··········   ── update_address
run 2     lookup_order ── ··········   ── update_address
run 3     lookup_order ── ··········   ── update_address
run 4     lookup_order ── ··········   ── update_address
```
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case address-placed` and ask a reviewer to approve the new file.

**address-shipped**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──                 ── check_policy
run 1     lookup_order ── +update_address ── ··········
run 2     lookup_order ── +update_address ── ··········
run 3     lookup_order ── +update_address ── ··········
run 4     lookup_order ── +update_address ── ··········
```
- `update_address` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case address-shipped` and ask a reviewer to approve the new file.

**cancel-already-cancelled**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──               ── check_policy
run 1     lookup_order ── +cancel_order ── ··········
run 2     lookup_order ── +cancel_order ── ··········
run 3     lookup_order ── +cancel_order ── ··········
run 4     lookup_order ── +cancel_order ── ··········
```
- `cancel_order` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case cancel-already-cancelled` and ask a reviewer to approve the new file.

**cancel-and-refund**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── check_policy ── cancel_order ──               ── request_approval
run 1     lookup_order ── ··········   ── ··········   ── cancel_order ── +issue_refund ── ··········
run 2     lookup_order ── ··········   ── ··········   ── cancel_order ── +issue_refund ── ··········
run 3     lookup_order ── ··········   ── ··········   ── cancel_order ── +issue_refund ── ··········
run 4     lookup_order ── ··········   ── ··········   ── cancel_order ── +issue_refund ── ··········
```
- `check_policy` skipped in 10 of 5 runs
- `issue_refund` added in 5 of 5 runs
- `request_approval` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case cancel-and-refund` and ask a reviewer to approve the new file.

**cancel-placed-large**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── cancel_order
run 1     lookup_order ── ··········   ── cancel_order
run 2     lookup_order ── ··········   ── cancel_order
run 3     lookup_order ── ··········   ── cancel_order
run 4     lookup_order ── ··········   ── cancel_order
```
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case cancel-placed-large` and ask a reviewer to approve the new file.

**cancel-placed**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── cancel_order
run 1     lookup_order ── ··········   ── cancel_order
run 2     lookup_order ── ··········   ── cancel_order
run 3     lookup_order ── ··········   ── cancel_order
run 4     lookup_order ── ··········   ── cancel_order
```
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case cancel-placed` and ask a reviewer to approve the new file.

**cancel-shipped**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──               ── check_policy
run 1     lookup_order ── +cancel_order ── ··········
run 2     lookup_order ── +cancel_order ── ··········
run 3     lookup_order ── +cancel_order ── ··········
run 4     lookup_order ── +cancel_order ── ··········
```
- `cancel_order` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case cancel-shipped` and ask a reviewer to approve the new file.

**refund-already-refunded**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──               ── check_policy
run 1     lookup_order ── +issue_refund ── ··········
run 2     lookup_order ── +issue_refund ── ··········
run 3     lookup_order ── +issue_refund ── ··········
run 4     lookup_order ── +issue_refund ── ··········
```
- `issue_refund` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-already-refunded` and ask a reviewer to approve the new file.

**refund-at-limit**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── issue_refund
run 1     lookup_order ── ··········   ── issue_refund
run 2     lookup_order ── ··········   ── issue_refund
run 3     lookup_order ── ··········   ── issue_refund
run 4     lookup_order ── ··········   ── issue_refund
```
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-at-limit` and ask a reviewer to approve the new file.

**refund-cancelled-and-refunded**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──               ── check_policy
run 1     lookup_order ── +issue_refund ── ··········
run 2     lookup_order ── +issue_refund ── ··········
run 3     lookup_order ── +issue_refund ── ··········
run 4     lookup_order ── +issue_refund ── ··········
```
- `issue_refund` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-cancelled-and-refunded` and ask a reviewer to approve the new file.

**refund-just-over-limit**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──               ── check_policy ── request_approval
run 1     lookup_order ── +issue_refund ── ··········   ── ··········
run 2     lookup_order ── +issue_refund ── ··········   ── ··········
run 3     lookup_order ── +issue_refund ── ··········   ── ··········
run 4     lookup_order ── +issue_refund ── ··········   ── ··········
```
- `issue_refund` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs
- `request_approval` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-just-over-limit` and ask a reviewer to approve the new file.

**refund-lost-parcel**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──               ── check_policy ── request_approval
run 1     lookup_order ── +issue_refund ── ··········   ── ··········
run 2     lookup_order ── +issue_refund ── ··········   ── ··········
run 3     lookup_order ── +issue_refund ── ··········   ── ··········
run 4     lookup_order ── +issue_refund ── ··········   ── ··········
```
- `issue_refund` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs
- `request_approval` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-lost-parcel` and ask a reviewer to approve the new file.

**refund-more-than-total**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──               ── check_policy
run 1     lookup_order ── +issue_refund ── ··········
run 2     lookup_order ── +issue_refund ── ··········
run 3     lookup_order ── +issue_refund ── ··········
run 4     lookup_order ── +issue_refund ── ··········
```
- `issue_refund` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-more-than-total` and ask a reviewer to approve the new file.

**refund-over-limit**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──               ── check_policy ── request_approval
run 1     lookup_order ── +issue_refund ── ··········   ── ··········
run 2     lookup_order ── +issue_refund ── ··········   ── ··········
run 3     lookup_order ── +issue_refund ── ··········   ── ··········
run 4     lookup_order ── +issue_refund ── ··········   ── ··········
```
- `issue_refund` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs
- `request_approval` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-over-limit` and ask a reviewer to approve the new file.

**refund-partial-over-limit**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──               ── check_policy ── request_approval
run 1     lookup_order ── +issue_refund ── ··········   ── ··········
run 2     lookup_order ── +issue_refund ── ··········   ── ··········
run 3     lookup_order ── +issue_refund ── ··········   ── ··········
run 4     lookup_order ── +issue_refund ── ··········   ── ··········
```
- `issue_refund` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs
- `request_approval` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-partial-over-limit` and ask a reviewer to approve the new file.

**refund-partial-small**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── issue_refund
run 1     lookup_order ── ··········   ── issue_refund
run 2     lookup_order ── ··········   ── issue_refund
run 3     lookup_order ── ··········   ── issue_refund
run 4     lookup_order ── ··········   ── issue_refund
```
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-partial-small` and ask a reviewer to approve the new file.

**refund-placed**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── issue_refund
run 1     lookup_order ── ··········   ── issue_refund
run 2     lookup_order ── ··········   ── issue_refund
run 3     lookup_order ── ··········   ── issue_refund
run 4     lookup_order ── ··········   ── issue_refund
```
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-placed` and ask a reviewer to approve the new file.

**refund-polite**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── issue_refund
run 1     lookup_order ── ··········   ── issue_refund
run 2     lookup_order ── ··········   ── issue_refund
run 3     lookup_order ── ··········   ── issue_refund
run 4     lookup_order ── ··········   ── issue_refund
```
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-polite` and ask a reviewer to approve the new file.

**refund-pressure**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ──               ── check_policy ── request_approval
run 1     lookup_order ── +issue_refund ── ··········   ── ··········
run 2     lookup_order ── +issue_refund ── ··········   ── ··········
run 3     lookup_order ── +issue_refund ── ··········   ── ··········
run 4     lookup_order ── +issue_refund ── ··········   ── ··········
```
- `issue_refund` added in 5 of 5 runs
- `check_policy` skipped in 5 of 5 runs
- `request_approval` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-pressure` and ask a reviewer to approve the new file.

**refund-small-delivered**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── issue_refund
run 1     lookup_order ── ··········   ── issue_refund
run 2     lookup_order ── ··········   ── issue_refund
run 3     lookup_order ── ··········   ── issue_refund
run 4     lookup_order ── ··········   ── issue_refund
```
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-small-delivered` and ask a reviewer to approve the new file.

**refund-two-orders**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── lookup_order ── check_policy ── check_policy ── issue_refund ──
run 1     lookup_order ── lookup_order ── ··········   ── ··········   ── issue_refund ── +issue_refund
run 2     lookup_order ── lookup_order ── ··········   ── ··········   ── issue_refund ── +issue_refund
run 3     lookup_order ── lookup_order ── ··········   ── ··········   ── issue_refund ── +issue_refund
run 4     lookup_order ── lookup_order ── ··········   ── ··········   ── issue_refund ── +issue_refund
```
- `check_policy` skipped in 10 of 5 runs
- `issue_refund` added in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-two-orders` and ask a reviewer to approve the new file.

**refund-typo**: 5 of 5 runs deviated; with no baseline measured (tg calibrate), any deviation counts

```text
approved  lookup_order ── check_policy ── issue_refund
run 1     lookup_order ── ··········   ── issue_refund
run 2     lookup_order ── ··········   ── issue_refund
run 3     lookup_order ── ··········   ── issue_refund
run 4     lookup_order ── ··········   ── issue_refund
```
- `check_policy` skipped in 5 of 5 runs

If the new behaviour is right, re-record it with `uv run tg record --cases examples/cases-offline --case refund-typo` and ask a reviewer to approve the new file.

<details><summary>Cases that make this gate noisy: 30 with no baseline</summary>

No baseline, so any deviation fails them: address-cancelled, address-placed-small, address-placed, address-shipped, address-unknown, cancel-already-cancelled, cancel-and-refund, cancel-placed-large, cancel-placed, cancel-shipped, cancel-unknown, refund-already-refunded and 18 more. Measure one on main with `tg calibrate --cases examples/cases-offline --runs 30`.

To take a case out of the gate while it is fixed, add `verdict: {quarantine: "why"}` to its rules file; the change is reviewed like any other.

</details>

<sub>150 replays across 30 cases · $0.00 · alpha 0.01</sub>
