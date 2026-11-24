#!/usr/bin/env python3
"""Run the Road to Safety annual release CLI from the repository root."""
from pathlib import Path
import sys

project = Path(__file__).resolve().parents[1] / "projects/road_to_safety"
sys.path.insert(0, str(project / "src"))

from road_to_safety.monitor_prospective import release_main

if __name__ == "__main__":
    raise SystemExit(release_main(project))
