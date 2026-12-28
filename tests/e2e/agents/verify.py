"""A dummy Workflow command: it passes when the Agent wrote feature.txt."""

import sys
from pathlib import Path

if Path("feature.txt").read_text().strip() == "done":
    print("verified")
    sys.exit(0)
print("feature.txt is missing", file=sys.stderr)
sys.exit(1)
