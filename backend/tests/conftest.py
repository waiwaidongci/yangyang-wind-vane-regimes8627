import sys
from pathlib import Path

# Tests import the application as ``src``; make ``backend/`` importable whether
# pytest is invoked from the repository root or from ``backend/``.
BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
