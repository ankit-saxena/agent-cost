"""The example in the README must run and print what the README says."""

import re
from pathlib import Path

README = Path(__file__).parent.parent / "README.md"


def test_the_example_works(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    example, output = re.search(
        r"```python\n(.*?)```.*?```text\n(.*?)```", README.read_text(encoding="utf-8"), re.DOTALL
    ).groups()
    exec(example, {})
    assert capsys.readouterr().out == output
