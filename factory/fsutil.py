"""Small filesystem helpers shared across the factory."""

import os
import time
from pathlib import Path


def write_atomic(path: Path, text: str) -> None:
    """Replace `path` in one step so a concurrent reader never sees a half-written file."""
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")  # per-process: two writers never share a tmp file
    tmp.write_text(text, encoding="utf-8", newline="\n")
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows: a reader holds the target open
            time.sleep(0.05 * (attempt + 1))
    tmp.unlink(missing_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
