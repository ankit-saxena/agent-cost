"""The agent-cost command."""

import argparse
import os
import sqlite3
import sys

from .ledger import read_report


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="agent-cost", description="Print the cost report for a ledger file."
    )
    parser.add_argument("ledger", help="path to the ledger file, which is only read")
    path = parser.parse_args().ledger
    if not os.path.isfile(path):
        parser.error(f"no such file: {path}")
    try:
        report = read_report(path)
    except sqlite3.DatabaseError as error:
        parser.error(f"cannot read {path} as an agent-cost ledger: {error}")
    # A policy name the terminal cannot show must not stop the report.
    sys.stdout.reconfigure(errors="backslashreplace")
    print(report)
