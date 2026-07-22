"""Logging for browser-agent. stderr + rotating file. NEVER stdout (stdio MCP owns stdout)."""
import logging, sys, os
from logging.handlers import RotatingFileHandler
import config

_done = False

def setup():
    global _done
    if _done:
        return logging.getLogger("ba")
    for d in (config.LOG_DIR, config.ERR_DIR, config.SHOT_DIR):
        os.makedirs(d, exist_ok=True)

    fmt = logging.Formatter(
        "%(asctime)s.%(msecs)03d %(levelname)-5s %(name)-12s | %(message)s",
        "%H:%M:%S",
    )
    root = logging.getLogger("ba")
    root.setLevel(logging.DEBUG)
    root.propagate = False

    fh = RotatingFileHandler(os.path.join(config.LOG_DIR, "mcp.log"),
                             maxBytes=5_000_000, backupCount=3)
    fh.setFormatter(fmt); fh.setLevel(logging.DEBUG)        # full detail to file

    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt); sh.setLevel(logging.INFO)         # readable to terminal

    root.addHandler(fh); root.addHandler(sh)
    _done = True
    return root
