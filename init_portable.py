#!/usr/bin/env python3
"""Idempotent initializer and environment self-check for EverydAI."""

from __future__ import annotations

import os
import platform
import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

REQUIRED_DIRS = [
    "assets",
    "bin/win-x64",
    "bin/linux-x64",
    "bin/macos-arm64",
    "bin/android-arm64",
    "installer",
    "models/whisper",
    "models/piper",
    "maps",
    "output",
    "logs",
    "profiles/daily_life/docs",
    "profiles/office/docs",
    "tests",
    "docs",
]


def detect_platform_key() -> str:
    prefix = os.environ.get("PREFIX", "")
    if os.environ.get("TERMUX_VERSION") or "/com.termux/" in prefix:
        return "android-arm64"
    system = platform.system().lower()
    if system == "windows":
        return "win-x64"
    if system == "darwin":
        return "macos-arm64"
    return "linux-x64"


def check_fts5() -> bool:
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE _fts_check USING fts5(content)")
        conn.close()
        return True
    except Exception:
        return False


def find_in_dirs(dirs: list[Path], names: list[str], exts: tuple[str, ...] = ()) -> Path | None:
    for directory in dirs:
        if not directory.is_dir():
            continue
        for name in names:
            for ext in ("",) + exts:
                candidate = directory / f"{name}{ext}"
                if candidate.is_file():
                    return candidate
        if exts and not names:
            for p in sorted(directory.iterdir()):
                if p.is_file() and p.suffix.lower() in exts:
                    return p
    return None


def main() -> int:
    print("=== EverydAI — Init & Self-Check ===")
    print(f"Root directory : {BASE_DIR}")
    print(f"Python version : {sys.version.split()[0]}")

    for rel in REQUIRED_DIRS:
        (BASE_DIR / rel).mkdir(parents=True, exist_ok=True)
    print(f"Directories    : OK ({len(REQUIRED_DIRS)} folders verified)")

    fts_ok = check_fts5()
    print(f"SQLite version : {sqlite3.sqlite_version} (FTS5: {'OK' if fts_ok else 'MISSING!'})")
    if not fts_ok:
        print("ERROR: Python's sqlite3 build lacks FTS5 support.", file=sys.stderr)
        return 1

    plat = detect_platform_key()
    bin_dir = BASE_DIR / "bin" / plat
    ext = (".exe",) if plat == "win-x64" else ()
    print(f"Detected OS    : {plat}")

    llama_bin = find_in_dirs([bin_dir / "llama", bin_dir], ["llama-server", "server"], ext)
    whisper_bin = find_in_dirs([bin_dir / "whisper", bin_dir], ["whisper-cli", "whisper", "main"], ext)
    piper_bin = find_in_dirs([bin_dir / "piper", bin_dir], ["piper"], ext)
    py_embed = find_in_dirs([bin_dir / "python"], ["python"], ext)
    print(f"Bundled Python : {py_embed.relative_to(BASE_DIR) if py_embed else 'using system Python'}")
    print(f"llama-server   : {llama_bin.relative_to(BASE_DIR) if llama_bin else f'NOT FOUND (bin/{plat}/llama/)'}")
    print(f"whisper-cli    : {whisper_bin.relative_to(BASE_DIR) if whisper_bin else f'optional — missing (bin/{plat}/whisper/)'}")
    print(f"piper TTS      : {piper_bin.relative_to(BASE_DIR) if piper_bin else f'optional — missing (bin/{plat}/piper/)'}")

    shared_dir = BASE_DIR / "models"
    shared_llms = sorted(p for p in shared_dir.iterdir() if p.is_file() and p.suffix.lower() == ".gguf") if shared_dir.is_dir() else []
    for prof in ("daily_life", "office"):
        p_dir = BASE_DIR / "profiles" / prof
        p_llms = sorted(p for p in p_dir.iterdir() if p.is_file() and p.suffix.lower() == ".gguf") if p_dir.is_dir() else []
        resolved = p_llms[0] if p_llms else (shared_llms[0] if shared_llms else None)
        label = str(resolved.relative_to(BASE_DIR)) if resolved else "NOT FOUND (unduh lewat menu Models & Setup)"
        print(f"Model [{prof:10s}]: {label}")

    whisper_model = find_in_dirs([BASE_DIR / "models" / "whisper"], [], (".bin",))
    piper_model = find_in_dirs([BASE_DIR / "models" / "piper"], [], (".onnx",))
    map_file = find_in_dirs([BASE_DIR / "maps"], [], (".mbtiles",))
    print(f"Whisper model  : {whisper_model.name if whisper_model else 'optional — missing (models/whisper/*.bin)'}")
    print(f"Piper voice    : {piper_model.name if piper_model else 'optional — missing (models/piper/*.onnx)'}")
    print(f"Offline map    : {map_file.name if map_file else 'optional — missing (maps/map.mbtiles)'}")

    if (BASE_DIR / "app.py").is_file():
        sys.path.insert(0, str(BASE_DIR))
        try:
            import app as agent_app

            indexer = agent_app.LocalRAGIndexer(BASE_DIR)
            for prof in ("daily_life", "office"):
                stats = indexer.sync_profile(prof)
                print(
                    f"RAG [{prof:10s}] : {stats['total_files']} files, "
                    f"{stats['total_chunks']} chunks indexed "
                    f"(+{len(stats['updated'])} updated, -{len(stats['removed'])} removed)"
                )
        except Exception as exc:
            print(f"WARNING: Failed to build RAG index: {exc}", file=sys.stderr)
            return 1

    print("Status         : Ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
