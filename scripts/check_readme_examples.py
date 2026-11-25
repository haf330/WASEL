"""Run the documented Python record examples together, without printing their fixture data.
They live in `docs/contracts.md` since the README was trimmed (2026-11-25)."""

import contextlib
import io
import re
from pathlib import Path


def main():
    readme = Path(__file__).resolve().parents[1] / "docs" / "contracts.md"
    examples = re.findall(r"```python\n(.*?)```", readme.read_text(), re.S)
    namespace = {}
    with contextlib.redirect_stdout(io.StringIO()):
        for code in examples:
            exec(compile(code, str(readme), "exec"), namespace)
    print(f"{len(examples)} documented Python examples pass")


if __name__ == "__main__":
    main()
