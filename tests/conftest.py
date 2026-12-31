import pytest

from agent_cost import Ledger


@pytest.fixture
def ledger(tmp_path):
    return Ledger(tmp_path / "costs.db")
