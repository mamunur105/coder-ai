"""Run CODER AI from a source checkout without installing it."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from coder_ai.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
