"""Background worker. Run as a separate process when INLINE_WORKER=false:  python worker.py"""
import os

os.environ["INLINE_WORKER"] = "false"
from app import create_app  # noqa: E402
from app.jobs import loop  # noqa: E402

if __name__ == "__main__":
    loop(create_app())
