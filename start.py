#!/usr/bin/env python3
"""Cloudera AI application entry. UI, REST API and MCP share one loopback port.

Works as a script (`python3 start.py`) and when its code is run in a notebook
cell, where `__file__` does not exist and an event loop is already running.
"""

import asyncio
import importlib
import importlib.util
import os
import subprocess
import sys
import threading
from pathlib import Path


def project_root() -> Path:
    """The AgentFlow folder: beside this file, else found from the working directory."""
    try:
        return Path(__file__).resolve().parent
    except NameError:
        pass
    configured = os.environ.get("AGENTFLOW_ROOT", "").strip()
    here = Path.cwd().resolve()
    for folder in ([Path(configured)] if configured else []) + [here, *here.parents]:
        if (folder / "backend" / "main.py").is_file():
            return folder
    raise SystemExit(
        "Could not find the AgentFlow project. Change to the project folder first, or set AGENTFLOW_ROOT to its path."
    )


ROOT = project_root()
os.chdir(ROOT)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REQUIRED_MODULES = ("fastapi", "uvicorn", "boto3", "mcp", "openai", "httpx")


def ensure_dependencies() -> None:
    """Install requirements.txt into this interpreter if a module is missing, e.g. in a session that never ran the install job."""
    missing = [name for name in REQUIRED_MODULES if importlib.util.find_spec(name) is None]
    if not missing:
        return
    print(f"Missing {', '.join(missing)} in {sys.executable}. Installing requirements.txt into it.", flush=True)
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")])
    importlib.invalidate_caches()


def port() -> int:
    value = os.environ.get("CDSW_APP_PORT", "").strip()
    if not value:
        raise SystemExit("CDSW_APP_PORT is not set. Cloudera AI sets it for applications; set it yourself to run locally.")
    return int(value)


def main() -> "uvicorn.Server | None":
    chosen = port()
    ensure_dependencies()
    import uvicorn

    print(f"AgentFlow listening on http://127.0.0.1:{chosen}", flush=True)
    print(f"MCP endpoint http://127.0.0.1:{chosen}/mcp", flush=True)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        uvicorn.run("backend.main:app", host="127.0.0.1", port=chosen, workers=1)
        return None
    # A notebook already runs an event loop, and uvicorn.run would fail inside it.
    # Serve from a background thread so the cell returns and the app keeps running.
    server = uvicorn.Server(uvicorn.Config("backend.main:app", host="127.0.0.1", port=chosen, workers=1))
    threading.Thread(target=server.run, name="agentflow", daemon=True).start()
    print("Running in the background. To stop it: server.should_exit = True", flush=True)
    return server


if __name__ == "__main__":
    server = main()
