"""One refund ticket, from request to settled refund, with every cost recorded.

Everything here is made up: the ticket, the model names, the token counts and the
prices. Nothing uses a network or an API key. Run it with:

    python examples/refund_langgraph.py
"""

import os
import tempfile
from datetime import datetime, timedelta, timezone
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agent_cost import Ledger, dollars, model_cost, review_cost, track

TICKET = "R-1042"
PRICES = "made-up-prices-1"
MODEL_RATES = {  # dollars per million tokens
    "small-model": {
        "input_tokens": dollars("1"),
        "cached_input_tokens": dollars("0.10"),
        "output_tokens": dollars("4"),
    },
    "large-model": {
        "input_tokens": dollars("5"),
        "cached_input_tokens": dollars("0.50"),
        "output_tokens": dollars("10"),
    },
}
TOOL_PRICES = {
    "order lookup": dollars("0.02"),
    "review task": dollars("0.01"),
    "refund payment": dollars("0.25"),
    "settlement check": dollars("0.01"),
}
REVIEWER_HOURLY_RATE = dollars(60)


class FakeProviders:
    """Stands in for the model, the tools and the payment service.

    bills is what they would charge for: one entry for each real request.
    """

    def __init__(self):
        self.bills = {}
        self.tool_calls = []
        self.settled = {}

    def ask_model(self, model, text, input_tokens, cached_input_tokens, output_tokens):
        """Every call is a new request with a new ID, so every call is billed."""
        request_id = f"request-{len(self.bills) + 1}"
        usage = {
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_input_tokens,
            "output_tokens": output_tokens,
        }
        self.bills[request_id] = model_cost(usage, MODEL_RATES[model])
        return {"id": request_id, "model": model, "text": text, "usage": usage}

    def call_tool(self, name, key):
        """Repeating a key is the same request, so it is billed only once."""
        self.tool_calls.append(key)
        self.bills[key] = TOOL_PRICES[name]
        return TOOL_PRICES[name]


class State(TypedDict, total=False):
    order: str
    advice: str
    proposal: str
    round: int
    decision: str


def event_id(step):
    """A stable ID: running the same step of the same ticket again gives the same ID."""
    return f"{TICKET}-{step}"


def build_graph(ledger, providers):
    """No step mentions the outcome ID. Each charge takes it from track()."""

    def charge_model(reply, purpose):
        ledger.charge(
            reply["id"],  # the provider's ID, so a second real request is a second charge
            "model",
            model_cost(reply["usage"], MODEL_RATES[reply["model"]]),
            purpose=purpose,
            usage=reply["usage"],
            price_version=PRICES,
        )

    def look_up_order(state):
        price = providers.call_tool("order lookup", key="lookup")
        ledger.charge(event_id("lookup"), "tool", price, purpose="discovery")
        return {"order": "order 7, paid $40", "round": 1}

    def refund_specialist(state):
        """The sub-agent. Its first answer is unusable, so it asks once more."""
        reply = providers.ask_model("small-model", "", 30_000, 0, 5_000)
        charge_model(reply, "execution")
        if not reply["text"]:
            reply = providers.ask_model("small-model", "refund in full", 30_000, 0, 5_000)
            charge_model(reply, "recovery")
        return {"advice": reply["text"]}

    def draft(state):
        reply = providers.ask_model("large-model", "Refund $4 to order 7", 40_000, 20_000, 2_000)
        charge_model(reply, "execution")
        return {"proposal": reply["text"]}

    def review(state):
        """Ask a person, and wait.

        LangGraph runs this function again from its first line after the wait, so
        the review task is requested and recorded twice. The review tool sees the
        same key and the ledger sees the same event ID, so it costs money once.
        """
        step = f"review-{state['round']}"
        price = providers.call_tool("review task", key=step)
        ledger.charge(event_id(f"{step}-task"), "tool", price, purpose="verification")

        answer = interrupt({"proposal": state["proposal"]})

        start, end = (datetime.fromisoformat(moment) for moment in answer["session"])
        ledger.charge(
            event_id(step),
            "human_review",
            review_cost([(start, end)], REVIEWER_HOURLY_RATE),
            purpose="verification",
            usage={"active_seconds": int((end - start).total_seconds())},
            price_version=PRICES,
        )
        return {"decision": answer["decision"], "round": state["round"] + 1}

    def rework(state):
        reply = providers.ask_model("large-model", "Refund $40 to order 7", 30_000, 20_000, 1_000)
        charge_model(reply, "recovery")
        return {"proposal": reply["text"]}

    def pay(state):
        price = providers.call_tool("refund payment", key="payment")
        ledger.charge(event_id("payment"), "tool", price, purpose="execution")
        providers.settled[TICKET] = state["proposal"]
        return {}

    specialist = StateGraph(State)
    specialist.add_node("refund_specialist", refund_specialist)
    specialist.add_edge(START, "refund_specialist")

    graph = StateGraph(State)
    graph.add_node("look_up_order", look_up_order)
    graph.add_node("specialist", specialist.compile())
    graph.add_node("draft", draft)
    graph.add_node("review", review)
    graph.add_node("rework", rework)
    graph.add_node("pay", pay)
    graph.add_edge(START, "look_up_order")
    graph.add_edge("look_up_order", "specialist")
    graph.add_edge("specialist", "draft")
    graph.add_edge("draft", "review")
    graph.add_conditional_edges(
        "review", lambda state: "pay" if state["decision"] == "approve" else "rework"
    )
    graph.add_edge("rework", "review")
    graph.add_edge("pay", END)
    return graph.compile(checkpointer=InMemorySaver())


def check_settlement(ledger, providers, decided_at):
    """Ask the payment service, not the agent, whether the right refund arrived."""
    price = providers.call_tool("settlement check", key="settlement-check")
    ledger.charge(event_id("settlement-check"), "tool", price, purpose="verification")
    settled = providers.settled.get(TICKET) == "Refund $40 to order 7"
    ledger.verdict(
        TICKET, settled, evidence=f"made-up settlement record {TICKET}", decided_at=decided_at
    )
    return settled


def run(ledger, providers, say=print):
    """Take the ticket from request to settled refund. The times are made up too."""
    graph = build_graph(ledger, providers)
    config = {"configurable": {"thread_id": TICKET}}
    picked_up = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)

    def session(start, minutes):
        return [start.isoformat(), (start + timedelta(minutes=minutes)).isoformat()]

    ledger.outcome(TICKET, policy="demo")
    with track(TICKET):
        paused = graph.invoke({}, config, version="v2")
        say(f"Waiting for a person: {paused.interrupts[0].value['proposal']}")

    # Three hours pass. The wait costs nothing, only the minutes spent reviewing.
    answer = {"decision": "wrong amount", "session": session(picked_up, 3)}
    with track(TICKET):
        paused = graph.invoke(Command(resume=answer), config, version="v2")
        say(f"Sent back, reworked:  {paused.interrupts[0].value['proposal']}")

    answer = {"decision": "approve", "session": session(picked_up + timedelta(minutes=5), 1)}
    with track(TICKET):
        graph.invoke(Command(resume=answer), config, version="v2")
        settled = check_settlement(ledger, providers, decided_at=picked_up + timedelta(days=1))
        say(f"Approved and paid. Settled: {'yes' if settled else 'no'}")


def main():
    with tempfile.TemporaryDirectory() as folder:
        ledger = Ledger(os.path.join(folder, "costs.db"))
        run(ledger, FakeProviders())
        print()
        print(ledger.report())


if __name__ == "__main__":
    main()
