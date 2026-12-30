"""Most tests stand alone. test_station.py tries this repository together with the ground station's own programs and needs a
checkout of it: GROUND_STATION_DIR, or ../ground-station."""
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STATION = Path(os.environ.get("GROUND_STATION_DIR") or REPO.parent / "ground-station")
sys.path.insert(0, str(REPO))
