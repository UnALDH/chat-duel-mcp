"""Keep skills/chat-duel/SKILL.md in byte-exact sync with src/chat_duel_mcp/SKILL.md (single source of truth)."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_SKILL = REPO_ROOT / "src" / "chat_duel_mcp" / "SKILL.md"
MIRROR_SKILL = REPO_ROOT / "skills" / "chat-duel" / "SKILL.md"


def _read_lf_bytes(path: Path) -> bytes:
    return path.read_bytes().replace(b"\r\n", b"\n")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync or verify SKILL.md copies.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify both SKILL.md files match (exit 1 on drift) without writing.",
    )
    args = parser.parse_args(argv)

    if not SOURCE_SKILL.exists():
        print(f"Error: source skill not found: {SOURCE_SKILL}", file=sys.stderr)
        return 1

    src_data = _read_lf_bytes(SOURCE_SKILL)
    if args.check:
        if not MIRROR_SKILL.exists():
            print(f"Drift detected: missing mirror file {MIRROR_SKILL}", file=sys.stderr)
            return 1
        dst_data = _read_lf_bytes(MIRROR_SKILL)
        if src_data != dst_data:
            print(
                "Drift detected between SKILL.md copies:\n"
                f"  source ({SOURCE_SKILL.relative_to(REPO_ROOT)}): {_sha256_hex(src_data)}\n"
                f"  mirror ({MIRROR_SKILL.relative_to(REPO_ROOT)}): {_sha256_hex(dst_data)}\n"
                "Run `python scripts/sync_skill.py` to synchronize.",
                file=sys.stderr,
            )
            return 1
        print(f"OK: SKILL.md copies are in sync ({_sha256_hex(src_data)[:12]}).")
        return 0

    SOURCE_SKILL.write_bytes(src_data)
    MIRROR_SKILL.parent.mkdir(parents=True, exist_ok=True)
    MIRROR_SKILL.write_bytes(src_data)
    print(f"Synced {MIRROR_SKILL.relative_to(REPO_ROOT)} from {SOURCE_SKILL.relative_to(REPO_ROOT)} ({_sha256_hex(src_data)[:12]}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
