"""The one report: what each policy spent and how many verified jobs it bought."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction


@dataclass
class PolicyReport:
    """The numbers for one policy. Money is in billionths of a dollar.

    An amount of None means nothing priced has been recorded, which is not zero.
    inferred_purpose is the part of total whose purpose was inferred, not declared.
    """

    jobs: int = 0
    verified: int = 0
    undecided: int = 0
    incomplete: int = 0
    total: int | None = None
    inferred_purpose: int | None = 0
    by_purpose: dict[str, int | None] = field(default_factory=dict)
    by_kind: dict[str, int | None] = field(default_factory=dict)
    by_outcome: dict[str, int | None] = field(default_factory=dict)

    @property
    def cost_per_verified(self) -> Fraction | None:
        if self.total is None or self.verified == 0:
            return None
        return Fraction(self.total, self.verified)


class Report(dict[str | None, PolicyReport]):
    """A PolicyReport for each policy. The key None holds jobs with no policy."""

    def __str__(self) -> str:
        if not self:
            return "No jobs recorded."
        policies = sorted(self, key=lambda policy: (policy is None, policy or ""))
        rows = [["policy"] + ["(none)" if policy is None else policy for policy in policies]]

        def add(label: str, cell) -> None:
            rows.append([label] + [cell(self[policy]) for policy in policies])

        def add_view(title: str, views: list[dict[str, int | None]]) -> None:
            rows.append([title])
            for name in sorted({name for view in views for name in view}):
                rows.append([f"  {name}"] + [_money(v[name]) if name in v else "-" for v in views])

        add("jobs", lambda p: str(p.jobs))
        add("verified jobs", lambda p: str(p.verified))
        add("undecided jobs", lambda p: str(p.undecided))
        add("incomplete jobs", lambda p: str(p.incomplete))
        add("total spend", lambda p: _money(p.total))
        add(
            "cost per verified outcome",
            lambda p: "-" if p.cost_per_verified is None else _money(p.cost_per_verified),
        )
        add_view("spend by purpose", [self[policy].by_purpose for policy in policies])
        add("  part that was inferred", lambda p: _money(p.inferred_purpose))
        add_view("spend by kind", [self[policy].by_kind for policy in policies])

        widths = [max(len(row[i]) for row in rows if i < len(row)) for i in range(len(rows[0]))]
        lines = [
            "  ".join([row[0].ljust(widths[0])] + [c.rjust(w) for c, w in zip(row[1:], widths[1:])]).rstrip()
            for row in rows
        ]
        for name, policy in zip(rows[0][1:], policies):
            if self[policy].incomplete:
                lines.append(
                    f"Not final: policy {name} has incomplete jobs ({self[policy].incomplete}). "
                    "Its totals and cost per verified outcome may change."
                )
        return "\n".join(lines)


def build_report(
    outcomes: Iterable[Mapping], charges: Iterable[Mapping], verdicts: Iterable[Mapping]
) -> Report:
    """Reduce everything to one record per outcome first, then add those up."""
    policy_of = {row["outcome_id"]: row["policy"] for row in outcomes}
    charges_of: dict[str, list[Mapping]] = {}
    amount_of = {}
    for charge in charges:
        charges_of.setdefault(charge["outcome_id"], []).append(charge)
        amount_of[charge["event_id"]] = charge["amount"]
    latest: dict[str, set[bool]] = {}
    for row in verdicts:
        latest.setdefault(row["outcome_id"], set()).add(bool(row["verified"]))

    report = Report()
    inferred: dict[str | None, int | None] = {}
    for outcome_id in sorted(policy_of.keys() | charges_of.keys() | latest.keys()):
        policy = policy_of.get(outcome_id)
        numbers = report.setdefault(policy, PolicyReport())
        own_charges = charges_of.get(outcome_id, [])

        numbers.by_outcome[outcome_id] = None
        for charge in own_charges:
            _add(numbers.by_outcome, outcome_id, charge["amount"])
            _add(numbers.by_purpose, charge["purpose"] or "untagged", charge["amount"])
            _add(numbers.by_kind, charge["kind"], charge["amount"])
            if charge["purpose_source"] == "inferred":
                _add(inferred, policy, charge["amount"])
        spent = numbers.by_outcome[outcome_id]
        if spent is not None:
            numbers.total = (numbers.total or 0) + spent

        # Verdicts from the same moment that disagree leave the job undecided.
        verdict = latest.get(outcome_id, set())
        numbers.jobs += 1
        numbers.verified += verdict == {True}
        numbers.undecided += len(verdict) != 1
        numbers.incomplete += (
            policy is None
            or not own_charges
            or any(charge["amount"] is None for charge in own_charges)
            or any(
                charge["adjusts_event_id"] is not None
                and amount_of.get(charge["adjusts_event_id"]) is None
                for charge in own_charges
            )
        )
    for policy, amount in inferred.items():
        report[policy].inferred_purpose = amount
    return report


def _add(view: dict, key: str | None, amount: int | None) -> None:
    """Add to a view. A key with no priced charge stays None."""
    view.setdefault(key, None)
    if amount is not None:
        view[key] = (view[key] or 0) + amount


def _money(amount: int | Fraction | None) -> str:
    """Show cents, or all nine decimals for a non-zero amount under one cent."""
    if amount is None:
        return "not known"
    places = 9 if 0 < abs(amount) < 10**7 else 2
    units = int(Fraction(abs(amount), 10 ** (9 - places)) + Fraction(1, 2))
    whole, part = divmod(units, 10**places)
    return f"{'-' if amount < 0 else ''}${whole:,}.{part:0{places}d}"
