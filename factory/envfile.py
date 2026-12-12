"""Read simple `.env` files (KEY=VALUE lines) without loading them into the environment."""

from pathlib import Path


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines; blank lines and # comments are skipped; a UTF-8 BOM is tolerated."""
    values: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values
