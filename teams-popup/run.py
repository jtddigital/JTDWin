"""Launcher that works from any working directory (e.g. a scheduled task):
    pythonw C:\\path\\to\\teams-popup\\run.py detect --forwarder-config ..\\windows\\config.json
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from teams_popup.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
