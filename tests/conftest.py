import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="bridge-test-")
os.environ["BRIDGE_DB"] = os.path.join(_tmp, "t.db")
os.environ["BRIDGE_DATA_DIR"] = str(ROOT / "data")
os.environ["BRIDGE_LLM_PROVIDER"] = "none"
os.environ["BRIDGE_NET_POLICY"] = "off"

import pytest  # noqa: E402

from bridge import db, store  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def seeded():
    db.init()
    store.seed(force=True)
