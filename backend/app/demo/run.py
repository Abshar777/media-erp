"""Starts the demo's own copy of this server. Run by inside.py, never by hand."""
import os
import sys
from pathlib import Path

sys.path[0] = str(Path(__file__).resolve().parents[2])

from app.demo.child import lock_down  # noqa: E402

lock_down()

import uvicorn  # noqa: E402

uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ["DEMO_PORT"]), loop="asyncio",
            log_level="warning", access_log=False)
