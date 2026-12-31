"""The agent-cost command."""

import argparse
import os

from .ledger import Ledger


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="agent-cost", description="Print the cost report for a ledger file."
    )
    parser.add_argument("ledger", help="path to the ledger file")
    path = parser.parse_args().ledger
    if not os.path.isfile(path):
        parser.error(f"no such file: {path}")
    print(Ledger(path).report())
