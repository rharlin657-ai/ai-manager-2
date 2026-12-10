"""Shared test setup: isolated Output folder and import path. Import this first."""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("AI_OUTPUT_DIR", tempfile.mkdtemp(prefix="aimanager_test_"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
