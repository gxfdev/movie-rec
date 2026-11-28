import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("USER_HASH_SALT", "test-salt")
