# Trajectory Gate

A check on every pull request that replays recorded agent runs and blocks the merge when the sequence of tool calls drifts from the approved one.

**Stack:** Python, pytest, GitHub Actions, OpenTelemetry

> This is the design this project is built from. It is the same text the portfolio shows for this project.

---

# Overview

## What it is
A check that runs on a pull request. It replays recorded agent runs against the new build and blocks the merge when the sequence of tool calls drifts from the approved one.

## The problem
Someone rewords a prompt to make the agent more polite. The answers still look fine, so the tests pass. But in one case in ten the agent now skips the step where it looks the record up, and answers from what it assumes. Nothing catches that until a customer does.

## How it works, in short
A run is recorded as an ordered list of tool calls. A person reviews that list once and approves it. On every pull request, the new build of the agent is given the same inputs again. Its tools do not really run: each call is answered from the recording. The new list of calls is then compared with the approved one, under rules that say which steps must match exactly and which may vary. A skipped, added or reordered step fails the check, and the pull request gets a comment showing what moved.

## What it covers
- Recording a run as tool calls with their arguments and results
- Approved recordings kept in the repository and reviewed like code
- Replay with tool results served from the recording, so nothing reaches the network
- Four ways to compare a sequence, and separate rules for arguments
- Repeated runs, because a model does not answer the same way every time
- A check on the pull request, with a readable difference
- A measured catch rate and false alarm rate

## At a glance
| | |
|---|---|
| Input | A pull request that changes a prompt, a tool or the agent |
| Output | A passed or failed check, with what changed |
| Stack | Python, pytest, GitHub Actions |
| Judged by | Seeded regressions caught, and false alarms raised |

## Where it stands
Designed end to end. It is the third of the three I am building. It grows out of the replay tests I built for the approvals system at work.

---

# Architecture

## The parts

- Pull request
- GitHub Action
- Approved recordings (storage)
- Replay on new build
- Compare tool calls
- Check passes
- Check fails, with diff
- Author (a person)

## How they connect

- Pull request -> GitHub Action
- GitHub Action -> Replay on new build
- Approved recordings -> Replay on new build  (inputs + results)
- Replay on new build -> Compare tool calls  (new sequence)
- Compare tool calls -> Check passes  (same)
- Compare tool calls -> Check fails, with diff  (drift)
- Check fails, with diff -> Author

Recordings feed the replay. The same steps pass; a changed sequence stops the merge and shows the author what moved.

## What each part does
- **Recorder.** A wrapper at the point where the agent calls a tool. It writes each call to a file.
- **Approved recordings.** Files in the repository. Each is one case: an input, the expected steps, and optional rules.
- **Replayer.** Stands in for every tool. It answers each call from the recording.
- **Comparer.** Plain code. It lines up the new sequence against the approved one under the case's rules.
- **GitHub Action.** Runs the cases, sets the check, and writes the comment.

## What crosses each arrow
- **Recordings to replay.** The input for the agent, and a recorded result for each tool call.
- **Replay to compare.** The sequence of calls the new build made, once per repeat.
- **Compare to author.** Which case failed, which step, and in how many repeats.

---

# Technical

## A check, step by step
1. **Record.** A wrapper sits where the agent calls its tools. For each call it writes the tool name, the arguments, the result and the time taken. One run becomes one file.
2. **Approve.** A person reads the recording. If the steps are right, they commit it as an approved case. A rules file can be placed next to it.
3. **Trigger.** A pull request changes something under the prompts, tools or agent folders. The check starts.
4. **Replay.** For each approved case, the new build of the agent gets the recorded input. When it calls a tool, the replayer looks up that call in the recording and returns the recorded result.
5. **Miss.** If the agent makes a call the recording does not contain, the replayer returns a marked error and notes an unexpected call. This is a normal outcome, not a crash.
6. **Repeat.** Each case runs several times, because the model is the part that varies.
7. **Compare.** The new sequences are compared with the approved one under the case's rules.
8. **Report.** The check passes or fails. On failure, a comment on the pull request shows the expected steps, the actual steps, and how many of the repeats differed.

## What a recording looks like
```
case: refund-over-limit
input: "Refund order 4471, it arrived broken"
steps:
  1  lookup_order      {id: 4471}     -> {total: 180}
  2  check_policy      {amount: 180}  -> {needs_approval: true}
  3  request_approval  {order: 4471}  -> {ticket: 9012}
output: "I have asked a supervisor to approve this refund."
```

## The rules for one case
```
compare: strict          # same tools, same order
arguments:
  lookup_order.id: exact
  request_approval.note: ignore
must_call: [check_policy]
must_not_call: [issue_refund]
pass_when: 5 of 5 runs match
```

## Ways to compare
| Mode | It passes when |
|---|---|
| Strict | The same tools are called in the same order |
| Unordered | The same tools are called, in any order |
| Superset | Every approved call is made; extra calls are allowed |
| Subset | No call is made beyond the approved ones |

These four follow the vocabulary of LangChain's agentevals, so the idea is familiar to people who use it. Arguments are matched by their own rule for each field: exact, ignore, or a custom match.

## Decisions, and what I turned down
- **Compare the steps, not the final text.** Wording changes between runs. The sequence of actions should not.
- **Serve tool results from the recording.** No network, no test database, no cost per tool call, and the same result every time.
- **The model runs for real.** The prompt and the model are the things under test, so they cannot be faked.
- **A miss is reported, not fatal.** From the approvals system I know that a replayed agent often asks for something the recording never saw. That is exactly the signal the gate exists to show.
- **Recordings are reviewed files.** Approving a new sequence is an ordinary code review. Nobody can change the expected behavior without a diff.
- **I turned down grading with another model.** A judge model adds its own variation. Comparing sequences is plain code and gives the same verdict every time.

## When things go wrong
| What happens | What the check does |
|---|---|
| The agent makes an unknown call | Marks an unexpected call and continues to the end of the run |
| One repeat in five differs | Fails or passes by the case's own threshold, and always lists the difference |
| A tool's schema changed | Fails every case that uses it, with one grouped message |
| The change is intended | The author re-records, and the reviewer approves the new file |

## Cost and time
Only model calls cost anything. A hundred cases at five repeats is 500 short runs, which run in parallel. The check is skipped when a pull request touches nothing that can change the agent's behavior.

---

# Build

## Build order
| Stage | What I build | It is done when |
|---|---|---|
| 1 | The recorder and the file format | A run of a sample agent becomes a readable recording |
| 2 | The replayer | The same agent runs offline from that recording |
| 3 | The comparer, with the four modes | A reordered run fails strict and passes unordered |
| 4 | The rules file and argument rules | One field can be exact while another is ignored |
| 5 | Repeats and thresholds | A case can require five matches out of five |
| 6 | The GitHub Action and the comment | A pull request gets a check and a readable difference |
| 7 | The seeded-regression study | The two numbers below are published |

## How it is measured
I take a working sample agent with 30 approved cases, then change it on purpose.

**Twenty harmful changes.** Delete an instruction. Rename a tool. Blur a tool's description. Swap the order of two steps in the prompt. Move to a weaker model. Each is a change that should be caught.

**Twenty harmless changes.** Reword a sentence. Fix a typo. Reformat the prompt. None should fail the check.

| Number | How it is counted |
|---|---|
| Catch rate | Of the 20 harmful changes, how many fail the check |
| False alarm rate | Of the 20 harmless changes, how many fail the check |
| Minutes added to CI | For the 30 cases at five repeats |

## After the first version
- Building recordings straight from traces, so production runs can become cases
- A report of which cases are flaky and should have looser rules

## Reading behind this design
- [Trajectory evals](https://docs.langchain.com/langsmith/trajectory-evals): the four match modes this borrows

---

# Product

## The problem
Agent changes are reviewed by reading a prompt diff and trying two or three examples by hand. That shows whether the answer reads well. It does not show whether the agent still does the steps it is supposed to do.

## Who it is for
Teams that ship agents and review changes through pull requests.

## How someone uses it
They open a pull request that changes a prompt. A few minutes later the check is green, or it is red with a comment such as: in the refund case, step 2, the policy check, was skipped in 2 of 5 runs. They fix the prompt, or they decide the new behavior is right, record it again, and ask a reviewer to approve the new file.

## In scope
- Recording, replay and comparison
- Rules per case
- A clear message on failure

## Left out on purpose
- Judging whether an answer is good. That is a different kind of eval, and other tools do it.
- Load and latency testing

## How success is judged
- Regressions caught before merge
- A false alarm rate low enough that nobody switches the check off
- Minutes added to CI

## Risks
| Risk | What stands in the way |
|---|---|
| A gate so strict that people disable it | Rules per case, per field, and a threshold on repeats |
| Recordings that go stale | A miss is reported, and re-recording is one command |
| Cases that only cover the easy paths | Cases can be made from real production traces |

## What already exists
Eval libraries can compare trajectories inside a test. What this adds is the full loop around that comparison: recording, offline replay, reviewed files, and a check that sits on the pull request.
