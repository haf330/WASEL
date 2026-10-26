"""Run the documented Python record examples together, without printing their fixture data."""

import contextlib
import io
import re
from pathlib import Path


def main():
    readme = Path(__file__).resolve().parents[1] / "README.md"
    examples = re.findall(r"```python\n(.*?)```", readme.read_text(), re.S)
    namespace = {}
    with contextlib.redirect_stdout(io.StringIO()):
        for code in examples:
            exec(compile(code, str(readme), "exec"), namespace)
    print(f"{len(examples)} README Python examples pass")


if __name__ == "__main__":
    main()
