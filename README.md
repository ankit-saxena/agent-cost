# agent-cost

A small Python library that records what AI agents spend and reports the **cost per verified outcome**.

One job, such as a refund ticket, can involve several model calls, tools, retries, sub-agents and human reviews. agent-cost records each of those costs once in a SQLite file, ties it to the job, and adds it up. Failed work stays in the total, and only jobs that passed a check count as done.

It is based on the ideas in [Engineering the Economics of AI Agents](https://ankitsaxena.substack.com/p/engineering-the-economics-of-ai-agents).

This is a first version. All tickets, model names and prices in this README, the demo and the tests are made up.

## Install

It needs Python 3.11 or newer and has no other dependencies. It is not on PyPI, so install it from a copy of this repository:

```
git clone https://github.com/ankit-saxena/agent-cost
cd agent-cost
pip install .
```

## Example

```python
from datetime import datetime, timezone
from agent_cost import Ledger, dollars, model_cost, track

ledger = Ledger("costs.db")
ledger.outcome("T01", policy="A")
usage = {"input_tokens": 100_000, "cached_input_tokens": 0, "output_tokens": 25_000}
rates = {"input_tokens": dollars("5"), "cached_input_tokens": dollars("0.50"), "output_tokens": dollars("10")}  # per million
with track("T01"):
    ledger.charge("T01-model-1", "model", model_cost(usage, rates), purpose="execution", usage=usage, price_version="example-v1")
    ledger.charge("T01-check-1", "tool", None, purpose="verification")  # not billed yet
    ledger.charge("T01-check-1", "tool", dollars("0.90"), purpose="verification")
ledger.verdict("T01", True, evidence="settlement-884", decided_at=datetime.now(timezone.utc))
print(ledger.report())
```

It prints:

```text
policy                         A
jobs                           1
verified jobs                  1
undecided jobs                 0
incomplete jobs                0
total spend                $1.65
cost per verified outcome  $1.65
spend by purpose
  execution                $0.75
  verification             $0.90
  part that was inferred   $0.00
spend by kind
  model                    $0.75
  tool                     $0.90
```

The same report is available from the command line. The command opens the file read-only:

```
agent-cost costs.db
```

In Python, `ledger.report()["A"]` holds the numbers for policy A, including `by_outcome`, the spend of each job. Money is in whole billionths of a dollar.

## What you record

- **`ledger.outcome(outcome_id, policy)`** registers a job. The policy is the setup you want to compare, such as "cheap model, more review".
- **`ledger.charge(event_id, kind, amount, ...)`** records one real cost. Use `None` for an amount you don't know yet, and send the same event again when you do. Use `incurred_at` for a cost from the past.
- **`ledger.verdict(outcome_id, verified, evidence, decided_at)`** records whether a separate check found the job done. A later `False` reverses it.

**Kind** says what was paid for: `model`, `tool`, `human_review` or `shared`.

**Purpose** says why: `understanding`, `discovery`, `planning`, `setup`, `execution`, `verification`, `recovery`, `reporting`, `mixed` or `unknown`. It is optional. `unknown` means someone looked and could not tell. A charge with no purpose is shown as `untagged`. If a purpose was worked out afterwards and not set in the code, pass `purpose_source="inferred"`, with a `confidence` if you have one.

### Event IDs

The event ID is what stops a cost being counted twice.

- The same ID with the same data is ignored, so a report can safely be sent again.
- The same ID can fill in an empty amount, usage or price version. Anything else that differs is an error.
- A second real request costs money again, so it needs a new ID. The provider's own request ID is a good choice.
- To correct a charge, record a new one for the same job with `adjusts_event_id`. Its amount can be negative.

### Sub-agents, threads and queues

Inside `with track("T01"):` every charge belongs to job T01, including charges made by async tasks started there. A new thread, process or queue worker does not normally see it, so send it the ID:

```
ids = current()          # {"outcome_id": "T01"}, a plain dictionary
with track(**ids):       # in the other thread, process or worker
    ...
```

## Demo

[examples/refund_langgraph.py](examples/refund_langgraph.py) follows one refund ticket through LangGraph: an order lookup, a sub-agent that needs one retry, a human review that sends the work back, rework, a second review, the payment, and a separate check that the refund settled. It uses a fake model, so it needs no API key or network and costs nothing.

```
pip install ".[langgraph]"
python examples/refund_langgraph.py
```

```text
Waiting for a person: Refund $4 to order 7
Sent back, reworked:  Refund $40 to order 7
Approved and paid. Settled: yes

policy                      demo
jobs                           1
verified jobs                  1
undecided jobs                 0
incomplete jobs                0
total spend                $4.60
cost per verified outcome  $4.60
spend by purpose
  discovery                $0.02
  execution                $0.43
  recovery                 $0.12
  verification             $4.03
  part that was inferred   $0.00
spend by kind
  human_review             $4.00
  model                    $0.30
  tool                     $0.30
```

After a pause for a person, LangGraph runs the paused step again from its first line. A charge recorded before the pause is therefore recorded twice. The demo gives it the same event ID both times, so it counts once.

A stable ID is only right when the repeated step does not cost money again. In the demo, the review tool treats a repeated key as the same request. If your step calls a model before the pause, resuming makes a second real request, which is a second cost. Put paid calls like that in an earlier step.

## How each number is calculated

| Number | How |
|---|---|
| Jobs | Every outcome ID seen, including jobs with no charges |
| Verified jobs | Jobs whose latest verdict, by `decided_at`, is `True` |
| Undecided jobs | Jobs with no verdict, or whose latest verdicts have the same time and disagree |
| Incomplete jobs | Jobs with no policy, no charges, a charge with no amount yet, or a correction whose original is missing or has no amount yet |
| Total spend | All known amounts, including failed and unfinished jobs, added up per job first |
| Cost per verified outcome | Total spend divided by verified jobs. Shown as `-` if there are none |
| Spend by purpose, spend by kind | Two views of the same total. Never add them together |
| Part that was inferred | How much of the total has an inferred purpose. It is already in the total |

An amount nobody has given yet is shown as `not known`, not as zero. While a policy has incomplete jobs, the report says its totals may change.

Helpers for working out amounts:

- **`model_cost(usage, rates)`** takes cached tokens out of the input tokens, so they are charged once, at the cached rate. It does not price cache-write tokens and refuses usage that includes them. Work out those amounts yourself and pass them to `charge`.
- **`review_cost(sessions, hourly_rate)`** is active time multiplied by the rate. Waiting costs nothing, and overlapping sessions count once. Call it once per reviewer.
- **`split(total, weights)`** shares out a cost so that the parts add back to exactly the total.
- **`dollars("0.75")`** converts exactly and refuses floats.

Amounts are rounded only when they are shown, except that these helpers round to the nearest billionth of a dollar.

## What it does not do

- **It can't see what you don't record.** A missing charge is not detected, and one cost sent under two IDs is counted twice.
- **It can't spot parent totals.** Record individual costs, never a parent's total as well as its children.
- **It doesn't check your evidence.** It stores what the check said, not whether the check was independent or right.
- **It is not tamper-proof.** Database triggers block ordinary updates and deletes, but anyone who can write to the file can get around them.
- **It doesn't report everything it stores.** `incurred_at`, `usage`, `price_version` and `confidence` are kept for checking later. The report covers the whole file and can't be limited to a period.
- **It doesn't store your prices.** `price_version` is a label. Keep the price list yourself if you want to recheck old amounts.

Not included in this version: a dashboard, automatic purpose labelling, budgets, OpenTelemetry export, other databases, currency conversion, and learning from past cases.

Planned after release: benchmarking on public agent traces. Event IDs and times can already be supplied by the caller, so old runs can be loaded.

## Tests

```
pip install -e ".[test,langgraph]"
pytest
```

The main tests build random ledgers from fixed seeds, repeat and shuffle the records, and compare each report with a separate calculation.

## License

MIT
