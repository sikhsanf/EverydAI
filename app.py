#!/usr/bin/env python3
"""Portable Dual-Profile Offline AI Agent (Single-File, Pure Python Stdlib).

Supports:
- Windows 10/11 laptops (8GB RAM, CPU-only) & Android Termux (Samsung phones)
- Dual isolated profiles: `daily_life` and `office`
- llama.cpp (`llama-server`) subprocess lifecycle manager + `--mock-llm` mode
- Incremental SQLite FTS5 Local RAG Indexer (zero external vector DB)
- Lightweight `<tool_call>` agent loop: search_docs, analyze_csv, save_document
- Proactive Watcher (low-stock CSV alerts, docs updates, offline reminders)
- Duet Background Task Queue + Async Voice hooks (Whisper STT / Piper TTS / browser fallback)
- Offline MBTiles SQLite Map Tile server (TMS Y-flip) + Vanilla JS viewer
- Zero-CDN embedded responsive Web UI on http://127.0.0.1:3000
"""

from __future__ import annotations

import argparse
import atexit
import base64
import csv
import datetime
import html
import io
import json
import math
import os
import platform
import queue
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants & Configuration
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
BIN_DIR = BASE_DIR / "bin"
MODELS_DIR = BASE_DIR / "models"
MAPS_DIR = BASE_DIR / "maps"
OUTPUT_DIR = BASE_DIR / "output"
LOGS_DIR = BASE_DIR / "logs"
PROFILES_DIR = BASE_DIR / "profiles"

APP_VERSION = "0.6.1"
DEFAULT_UPDATE_REPO = "sikhsanf/EverydAI"
DEFAULT_UPDATE_BRANCH = "main"

PROFILES: dict[str, dict[str, Any]] = {
    "daily_life": {
        "key": "daily_life",
        "label": "Daily Life",
        "short": "Daily",
        "accent": "#0f766e",
        "desc": "P3K & kesehatan dasar, troubleshooting rumah/kendaraan, dapur, utilitas, dan siaga darurat.",
        "starters": [
            "Bagaimana pertolongan pertama luka bakar ringan dan takaran oralit darurat?",
            "MCB listrik rumah jeglek terus, langkah cek cepat yang aman apa?",
            "Lihat ringkasan obat_dasar.csv untuk demam atau maag.",
            "Hitung biaya listrik kipas angin 50W nyala 10 jam per hari.",
        ],
    },
    "office": {
        "key": "office",
        "label": "Office Work",
        "short": "Office",
        "accent": "#4338ca",
        "desc": "Olah CSV stok & kas toko, rumus Excel siap-tempel, serta draf Invoice, Surat Jalan, PO, dan SOP siap-Word.",
        "starters": [
            "Cek barang stok menipis di stok_toko.csv dan buatkan draf PO restock HTML.",
            "Berapa total transaksi di kas_harian.csv?",
            "Buatkan template Invoice penjualan siap dibuka di Microsoft Word.",
            "Kasih rumus Excel untuk cek status stok menipis dan saldo kas bersih.",
        ],
    },
}

DEFAULT_PROFILE = "daily_life"
DEFAULT_PORT = 3000
DEFAULT_LLM_PORT = 8081
DEFAULT_CTX_SIZE = 4096
ALLOWED_DOC_EXTS = {".md", ".txt", ".csv"}
ALLOWED_TOOLS = {"search_docs", "analyze_csv", "save_document"}
MAX_TOOL_ITERATIONS = 3
MAX_RAG_CHARS = 1800
MAX_HISTORY_MESSAGES = 6
MAX_HISTORY_CHARS = 3200
MAX_UPLOAD_BYTES = 12 * 1024 * 1024  # 12 MB safety cap for voice WAV / API payloads
WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# ---------------------------------------------------------------------------
# Path & Formatting Helpers
# ---------------------------------------------------------------------------


def now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def safe_filename(raw_name: str, default_ext: str = ".html") -> str:
    """Sanitize a filename strictly for Windows, Linux, macOS, and Android."""
    ext = default_ext.lower() if default_ext.startswith(".") else f".{default_ext.lower()}"
    if ext not in {".csv", ".html"}:
        ext = ".html"

    # Strip any path segments (both POSIX and Windows separators)
    cleaned = str(raw_name or "").replace("\\", "/").split("/")[-1].strip()
    cleaned = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", cleaned)
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._ ")

    if not cleaned:
        cleaned = f"dokumen_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"

    stem = cleaned
    lower = cleaned.lower()
    if lower.endswith((".csv", ".html", ".htm")):
        stem = cleaned.rsplit(".", 1)[0].strip("._ ") or "dokumen"
    # Prevent Windows reserved names like CON.html or NUL.csv
    if stem.upper() in WINDOWS_RESERVED:
        stem = f"file_{stem}"
    stem = stem[:80]
    return f"{stem}{ext}"


def sanitize_path_under(base_dir: Path, filename: str) -> Path:
    """Resolve filename strictly inside base_dir, rejecting path traversal."""
    if not filename or "\x00" in filename:
        raise ValueError("Nama file tidak valid.")
    # Normalize Windows backslashes so '../' variants are caught consistently
    rel = filename.replace("\\", "/").lstrip("/")
    if ".." in rel.split("/"):
        raise ValueError("Akses path di luar folder kerja ditolak.")
    base_resolved = base_dir.resolve()
    target = (base_resolved / rel).resolve()
    if not target.is_relative_to(base_resolved):
        raise ValueError("Akses path di luar folder kerja ditolak.")
    return target


def parse_number(value: Any) -> float | None:
    """Robustly parse standard and Indonesian-formatted numbers (e.g. 'Rp 15.000', '1.250,50')."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    # Remove currency symbols and spaces
    s = re.sub(r"(?i)rp\.?", "", s).replace(" ", "")
    if not re.fullmatch(r"-?[\d.,]+", s):
        return None
    neg = s.startswith("-")
    s = s.lstrip("-")
    if not s:
        return None

    if "." in s and "," in s:
        # Whichever appears last is the decimal separator
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "." in s:
        parts = s.split(".")
        # Treat dot as thousand separator if grouped in threes (e.g., 15.000 or 1.250.000)
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) >= 1):
            s = "".join(parts)
    elif "," in s:
        parts = s.split(",")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) >= 1):
            s = "".join(parts)
        else:
            s = s.replace(",", ".")

    try:
        num = float(s)
        return -num if neg else num
    except ValueError:
        return None


def fmt_number(val: float) -> str:
    if math.isfinite(val) and abs(val - round(val)) < 1e-9:
        return f"{int(round(val)):,}".replace(",", ".")
    return f"{val:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def strip_markdown_for_speech(text: str) -> str:
    s = re.sub(r"```[\s\S]*?```", " (blok kode atau rumus tersedia di layar) ", text)
    s = re.sub(r"<tool_call>[\s\S]*?</tool_call>", " ", s)
    s = re.sub(r"\|[-:\s|]+\|", " ", s)
    s = re.sub(r"[|#*_`>~]+", " ", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:650]


def markdown_to_html_body(content: str) -> str:
    """Convert lightweight Markdown (headings, tables, lists, bold, code) into clean Word-friendly HTML."""
    lines = content.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    in_ul = False
    in_ol = False
    in_code = False
    code_buf: list[str] = []
    table_buf: list[str] = []

    def inline_fmt(txt: str) -> str:
        esc = html.escape(txt)
        esc = re.sub(r"`([^`]+)`", r"<code>\1</code>", esc)
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", esc)
        return esc

    def close_lists() -> None:
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
            in_ol = False

    def flush_table() -> None:
        nonlocal table_buf
        if not table_buf:
            return
        rows: list[list[str]] = []
        for raw in table_buf:
            cells = [c.strip() for c in raw.strip().strip("|").split("|")]
            if cells and all(re.fullmatch(r":?-+:?", c) for c in cells):
                continue
            rows.append(cells)
        if rows:
            out.append("<table>")
            for idx, cells in enumerate(rows):
                tag = "th" if idx == 0 else "td"
                if idx == 0:
                    out.append("<thead><tr>")
                elif idx == 1:
                    out.append("<tbody><tr>")
                else:
                    out.append("<tr>")
                for c in cells:
                    out.append(f"<{tag}>{inline_fmt(c)}</{tag}>")
                out.append("</tr>")
                if idx == 0:
                    out.append("</thead>")
            if len(rows) > 1:
                out.append("</tbody>")
            out.append("</table>")
        table_buf = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_table()
            close_lists()
            if in_code:
                out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
                code_buf = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue

        if stripped.startswith("|") and "|" in stripped[1:]:
            close_lists()
            table_buf.append(stripped)
            continue
        else:
            flush_table()

        if not stripped:
            close_lists()
            continue

        if re.fullmatch(r"[-*_]{3,}", stripped):
            close_lists()
            out.append("<hr>")
            continue

        h_match = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if h_match:
            close_lists()
            lvl = len(h_match.group(1))
            out.append(f"<h{lvl}>{inline_fmt(h_match.group(2))}</h{lvl}>")
            continue

        if stripped.startswith("> "):
            close_lists()
            out.append(f"<blockquote>{inline_fmt(stripped[2:])}</blockquote>")
            continue

        ul_match = re.match(r"^[-*]\s+(.*)$", stripped)
        if ul_match:
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{inline_fmt(ul_match.group(1))}</li>")
            continue

        ol_match = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if ol_match:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append(f"<li>{inline_fmt(ol_match.group(1))}</li>")
            continue

        close_lists()
        out.append(f"<p>{inline_fmt(stripped)}</p>")

    if in_code and code_buf:
        out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
    flush_table()
    close_lists()
    return "\n".join(out)


def wrap_word_ready_html(title: str, content: str) -> str:
    stripped = content.lstrip()
    if stripped.lower().startswith("<!doctype html") or "<html" in stripped[:200].lower():
        return content
    # If content already uses block HTML tags, keep them directly; otherwise convert Markdown
    if re.search(r"<(table|h1|h2|h3|div|p|section|article)\b", content, flags=re.IGNORECASE):
        body = content
    else:
        body = markdown_to_html_body(content)
    safe_title = html.escape(title)
    generated = now_iso()
    return f"""<!DOCTYPE html>
<html lang="id">
<head>
<meta charset="UTF-8">
<title>{safe_title}</title>
<style>
  @page {{ size: A4; margin: 18mm; }}
  body {{
    font-family: Calibri, Arial, Helvetica, sans-serif;
    font-size: 11pt;
    line-height: 1.5;
    color: #111827;
    max-width: 800px;
    margin: 0 auto;
    padding: 20px;
  }}
  h1 {{ font-size: 18pt; color: #0f172a; border-bottom: 2px solid #0f172a; padding-bottom: 6px; margin-top: 0; }}
  h2 {{ font-size: 13.5pt; color: #1e293b; margin-top: 18px; margin-bottom: 6px; }}
  h3 {{ font-size: 11.5pt; color: #334155; margin-top: 12px; }}
  p {{ margin: 6px 0; }}
  ul, ol {{ margin: 6px 0 10px 20px; }}
  li {{ margin: 3px 0; }}
  table {{ border-collapse: collapse; width: 100%; margin: 12px 0; font-size: 10pt; }}
  th, td {{ border: 1px solid #475569; padding: 6px 9px; text-align: left; vertical-align: top; }}
  th {{ background: #e2e8f0; font-weight: bold; }}
  blockquote {{ border-left: 3px solid #64748b; margin: 10px 0; padding: 6px 12px; color: #334155; background: #f8fafc; }}
  pre {{ background: #f1f5f9; padding: 10px; border: 1px solid #cbd5e1; white-space: pre-wrap; font-size: 9.5pt; }}
  code {{ font-family: Consolas, "Courier New", monospace; background: #f1f5f9; padding: 1px 4px; }}
  hr {{ border: none; border-top: 1px solid #cbd5e1; margin: 14px 0; }}
  .doc-footer {{ margin-top: 28px; font-size: 9pt; color: #64748b; border-top: 1px solid #cbd5e1; padding-top: 6px; }}

</style>
</head>
<body>
{body}
<div class="doc-footer">Dibuat offline oleh Portable Offline AI Agent &bull; {generated}</div>
</body>
</html>
"""


def convert_text_to_csv(content: str) -> str:
    """Convert Markdown pipe tables to clean CSV if needed; otherwise normalize raw CSV."""
    lines = [ln for ln in content.replace("\r\n", "\n").split("\n") if ln.strip()]
    pipe_lines = [ln for ln in lines if ln.strip().startswith("|") and ln.strip().count("|") >= 2]
    if len(pipe_lines) >= 2:
        buf = io.StringIO()
        writer = csv.writer(buf)
        for ln in pipe_lines:
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if cells and all(re.fullmatch(r":?-+:?", c) for c in cells):
                continue
            writer.writerow(cells)
        return buf.getvalue()
    # Otherwise keep raw text normalized with LF (written with utf-8-sig later)
    return content.replace("\r\n", "\n").rstrip() + "\n"


def detect_csv_delimiter(sample: str) -> str:
    """Sniff comma vs semicolon delimiter (handles Indonesian Excel CSV exports)."""
    first_line = sample.splitlines()[0] if sample.splitlines() else ""
    if first_line.count(";") > first_line.count(","):
        return ";"
    if first_line.count("\t") > first_line.count(",") and first_line.count("\t") > first_line.count(";"):
        return "\t"
    try:
        dialect = csv.Sniffer().sniff(sample[:2048], delimiters=",;\t")
        return dialect.delimiter
    except csv.Error:
        return ","


def read_csv_rows(csv_path: Path) -> tuple[list[str], list[dict[str, str]], str]:
    """Read CSV safely with UTF-8-BOM / cp1252 fallback and delimiter sniffing."""
    raw_bytes = csv_path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw_bytes.decode("utf-8", errors="replace")

    delim = detect_csv_delimiter(text)
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    fieldnames = [f.strip() for f in (reader.fieldnames or []) if f is not None]
    rows: list[dict[str, str]] = []
    for row in reader:
        cleaned = {(k.strip() if k else ""): (v.strip() if isinstance(v, str) else "") for k, v in row.items()}
        if any(cleaned.values()):
            rows.append(cleaned)
    return fieldnames, rows, delim


# ---------------------------------------------------------------------------
# 1. Platform & Binary Manager
# ---------------------------------------------------------------------------


class PlatformManager:
    BINARY_CANDIDATES = {
        "llama": ["llama-server", "server"],
        "whisper": ["whisper-cli", "whisper", "main"],
        "piper": ["piper"],
    }

    def __init__(self, base_dir: Path = BASE_DIR) -> None:
        self.base_dir = base_dir
        self.platform_key = self.detect_platform()
        self.is_windows = self.platform_key == "win-x64"
        self.is_termux = self.platform_key == "android-arm64"
        self.cpu_count = os.cpu_count() or 4
        self.safe_threads = max(2, self.cpu_count - 2) if self.cpu_count >= 4 else max(1, self.cpu_count)

    @staticmethod
    def detect_platform() -> str:
        # Check Termux BEFORE generic Linux so Samsung Android devices are detected accurately
        prefix = os.environ.get("PREFIX", "")
        if os.environ.get("TERMUX_VERSION") or "/com.termux/" in prefix:
            return "android-arm64"
        sys_name = platform.system().lower()
        if sys_name == "windows":
            return "win-x64"
        if sys_name == "darwin":
            return "macos-arm64"
        return "linux-x64"

    def _tmp_bin_dir(self) -> Path:
        prefix = os.environ.get("PREFIX", "")
        if prefix and Path(prefix).exists():
            d = Path(prefix) / "tmp" / "offline_ai_bin"
        else:
            d = Path(tempfile.gettempdir()) / "offline_ai_bin"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _ensure_executable(self, bin_path: Path) -> Path:
        if self.is_windows:
            return bin_path
        path_str = str(bin_path)
        on_android_storage = path_str.startswith(("/storage/", "/sdcard/", "/mnt/media_rw/"))
        if not on_android_storage:
            try:
                if not os.access(bin_path, os.X_OK):
                    os.chmod(bin_path, 0o755)
                if os.access(bin_path, os.X_OK):
                    return bin_path
            except OSError:
                pass
        # Copy to executable temp dir when mounted noexec (e.g., Android SD card / FAT32 USB)
        dst = self._tmp_bin_dir() / bin_path.name
        try:
            src_stat = bin_path.stat()
            need_copy = not dst.exists() or dst.stat().st_size != src_stat.st_size
            if need_copy:
                shutil.copy2(bin_path, dst)
            os.chmod(dst, 0o755)
            return dst
        except OSError:
            return bin_path

    def find_binary(self, kind: str) -> Path | None:
        names = self.BINARY_CANDIDATES.get(kind, [kind])
        plat_dir = self.base_dir / "bin" / self.platform_key
        # Search isolated subfolder bin/<platform>/<kind>/ FIRST to avoid DLL conflicts (e.g. llama vs whisper ggml.dll)
        search_dirs = [plat_dir / kind, plat_dir]
        exts = (".exe", ".cmd") if self.is_windows else ("",)

        for sdir in search_dirs:
            if not sdir.is_dir():
                continue
            for name in names:
                for ext in exts:
                    cand = sdir / f"{name}{ext}"
                    if cand.is_file():
                        return self._ensure_executable(cand)

        for name in names:
            found = shutil.which(name)
            if found:
                return Path(found)
        return None

    def active_model_pref_path(self) -> Path:
        return self.base_dir / "models" / "active_model.txt"

    def set_active_model(self, filename: str) -> Path:
        shared_dir = self.base_dir / "models"
        target = sanitize_path_under(shared_dir, Path(filename).name)
        if not target.is_file() or target.suffix.lower() != ".gguf":
            raise FileNotFoundError(f"Model GGUF '{filename}' tidak ditemukan di models/.")
        pref = self.active_model_pref_path()
        pref.parent.mkdir(parents=True, exist_ok=True)
        pref.write_text(target.name, encoding="utf-8")
        return target

    def list_installed_llms(self) -> list[dict[str, Any]]:
        shared_dir = self.base_dir / "models"
        if not shared_dir.is_dir():
            return []
        active_name = ""
        pref = self.active_model_pref_path()
        if pref.is_file():
            active_name = pref.read_text(encoding="utf-8", errors="replace").strip()
        out = []
        for p in sorted(shared_dir.iterdir()):
            if p.is_file() and p.suffix.lower() == ".gguf":
                st = p.stat()
                out.append({
                    "filename": p.name,
                    "size_bytes": int(st.st_size),
                    "size_mb": round(st.st_size / (1024 * 1024), 1),
                    "active": (p.name == active_name),
                })
        return out

    def find_model(self, profile: str) -> Path | None:
        prof_dir = self.base_dir / "profiles" / profile
        shared_dir = self.base_dir / "models"
        # 1. Profile-specific override
        for cand in (prof_dir / "model.gguf",):
            if cand.is_file():
                return cand
        if prof_dir.is_dir():
            ggufs = sorted(p for p in prof_dir.iterdir() if p.is_file() and p.suffix.lower() == ".gguf")
            if ggufs:
                return ggufs[0]
        # 2. User-selected active shared model
        pref = self.active_model_pref_path()
        if pref.is_file():
            chosen = pref.read_text(encoding="utf-8", errors="replace").strip()
            if chosen:
                try:
                    cpath = sanitize_path_under(shared_dir, chosen)
                    if cpath.is_file() and cpath.suffix.lower() == ".gguf":
                        return cpath
                except ValueError:
                    pass
        # 3. Default shared model.gguf or first *.gguf
        direct = shared_dir / "model.gguf"
        if direct.is_file():
            return direct
        if shared_dir.is_dir():
            ggufs = sorted(p for p in shared_dir.iterdir() if p.is_file() and p.suffix.lower() == ".gguf")
            if ggufs:
                return ggufs[0]
        return None

    def find_whisper_model(self) -> Path | None:
        wdir = self.base_dir / "models" / "whisper"
        if not wdir.is_dir():
            return None
        bins = sorted(p for p in wdir.iterdir() if p.is_file() and p.suffix.lower() == ".bin")
        return bins[0] if bins else None

    def find_piper_model(self) -> Path | None:
        pdir = self.base_dir / "models" / "piper"
        if not pdir.is_dir():
            return None
        onnxs = sorted(p for p in pdir.iterdir() if p.is_file() and p.suffix.lower() == ".onnx")
        return onnxs[0] if onnxs else None

    def find_mbtiles(self) -> Path | None:
        mdir = self.base_dir / "maps"
        direct = mdir / "map.mbtiles"
        if direct.is_file():
            return direct
        if mdir.is_dir():
            files = sorted(p for p in mdir.iterdir() if p.is_file() and p.suffix.lower() == ".mbtiles")
            if files:
                return files[0]
        return None

    def find_ollama_cli(self) -> Path | None:
        found = shutil.which("ollama")
        if found:
            return Path(found)
        if not self.is_windows:
            return None

        local_app = os.environ.get("LOCALAPPDATA", "")
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        user_prof = os.environ.get("USERPROFILE", "")
        candidates: list[Path] = []
        if local_app:
            candidates.extend([
                Path(local_app) / "Programs" / "Ollama" / "ollama.exe",
                Path(local_app) / "Ollama" / "ollama.exe",
                Path(local_app) / "Microsoft" / "WinGet" / "Links" / "ollama.exe",
            ])
        candidates.extend([
            Path(pf) / "Ollama" / "ollama.exe",
            Path(pfx86) / "Ollama" / "ollama.exe",
        ])
        if user_prof:
            candidates.append(Path(user_prof) / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe")
        candidates.append(Path.home() / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe")

        for cand in candidates:
            try:
                if cand.is_file():
                    return cand
            except OSError:
                continue

        if local_app:
            winget_pkgs = Path(local_app) / "Microsoft" / "WinGet" / "Packages"
            try:
                if winget_pkgs.is_dir():
                    for pkg_dir in winget_pkgs.glob("Ollama*"):
                        if not pkg_dir.is_dir():
                            continue
                        direct = pkg_dir / "ollama.exe"
                        if direct.is_file():
                            return direct
                        for child in pkg_dir.iterdir():
                            if child.is_dir():
                                cand = child / "ollama.exe"
                                if cand.is_file():
                                    return cand
            except OSError:
                pass

        # Check fresh Windows Registry Path & Uninstall keys (handles newly installed / custom drive Ollama)
        try:
            import winreg  # type: ignore[import-not-found]

            for hive, subkey in (
                (winreg.HKEY_CURRENT_USER, r"Environment"),
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            ):
                try:
                    with winreg.OpenKey(hive, subkey) as key:
                        raw_path, _ = winreg.QueryValueEx(key, "Path")
                    for entry in str(raw_path).split(";"):
                        entry = os.path.expandvars(entry.strip().strip('"'))
                        if not entry:
                            continue
                        cand = Path(entry) / "ollama.exe"
                        if cand.is_file():
                            return cand
                except OSError:
                    continue

            uninstall_keys = (
                (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
                (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            )
            for hive, base_key in uninstall_keys:
                try:
                    with winreg.OpenKey(hive, base_key) as root:
                        count, _, _ = winreg.QueryInfoKey(root)
                        for idx in range(count):
                            try:
                                sk_name = winreg.EnumKey(root, idx)
                                with winreg.OpenKey(root, sk_name) as app_key:
                                    disp = ""
                                    try:
                                        disp = str(winreg.QueryValueEx(app_key, "DisplayName")[0])
                                    except OSError:
                                        continue
                                    if "ollama" not in disp.lower():
                                        continue
                                    for val_name in ("InstallLocation", "DisplayIcon"):
                                        try:
                                            raw_val = str(winreg.QueryValueEx(app_key, val_name)[0]).strip()
                                        except OSError:
                                            continue
                                        raw_val = os.path.expandvars(raw_val.split(",", 1)[0].strip().strip('"'))
                                        if not raw_val:
                                            continue
                                        vp = Path(raw_val)
                                        probe_dirs = [vp] if vp.is_dir() else [vp.parent]
                                        for pd in probe_dirs:
                                            cand = pd / "ollama.exe"
                                            if cand.is_file():
                                                return cand
                            except OSError:
                                continue
                except OSError:
                    continue
        except Exception:
            pass

        try:
            proc = subprocess.run(
                ["where.exe", "ollama"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
            if proc.returncode == 0:
                for line in (proc.stdout or "").splitlines():
                    cand = Path(line.strip())
                    if cand.is_file():
                        return cand
        except Exception:
            pass

        return None

    def _read_memory_gb(self) -> tuple[float, float]:
        """Return (total_ram_gb, available_ram_gb) using OS-native stdlib APIs."""
        try:
            if self.is_windows:
                import ctypes

                class MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                stat = MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                    return round(stat.ullTotalPhys / (1024 ** 3), 1), round(stat.ullAvailPhys / (1024 ** 3), 1)
            elif Path("/proc/meminfo").is_file():
                info: dict[str, int] = {}
                for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace").splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        toks = v.strip().split()
                        if toks and toks[0].isdigit():
                            info[k.strip()] = int(toks[0])
                total_kb = info.get("MemTotal", 0)
                avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
                if total_kb > 0:
                    return round(total_kb / (1024 ** 2), 1), round(avail_kb / (1024 ** 2), 1)
            elif self.platform_key == "macos-arm64":
                proc = subprocess.run(
                    ["sysctl", "-n", "hw.memsize"],
                    capture_output=True, text=True, timeout=2,
                )
                if proc.returncode == 0 and proc.stdout.strip().isdigit():
                    total = round(int(proc.stdout.strip()) / (1024 ** 3), 1)
                    return total, round(total * 0.5, 1)
        except Exception:
            pass
        return 8.0, 4.0

    def _detect_hw_static(self) -> dict[str, Any]:
        if hasattr(self, "_hw_cache"):
            return self._hw_cache  # type: ignore[attr-defined]
        arch = platform.machine() or "unknown"
        os_label = f"{platform.system()} {platform.release()}".strip()
        device_name = platform.node() or os_label
        cpu_name = platform.processor() or ""

        if self.is_windows and not cpu_name:
            try:
                import winreg  # type: ignore[import-not-found]
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                    cpu_name = str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
            except Exception:
                pass
        elif not cpu_name and Path("/proc/cpuinfo").is_file():
            try:
                for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.lower().startswith("model name") and ":" in line:
                        cpu_name = line.split(":", 1)[1].strip()
                        break
            except Exception:
                pass
        if not cpu_name:
            cpu_name = f"CPU ({arch})"

        gpu_name = "CPU-only / Integrated"
        gpu_vram_gb = 0.0
        if shutil.which("nvidia-smi"):
            try:
                proc = subprocess.run(
                    ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=2,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    first = proc.stdout.strip().splitlines()[0]
                    parts = [x.strip() for x in first.split(",")]
                    if parts:
                        gpu_name = parts[0]
                    if len(parts) > 1:
                        try:
                            gpu_vram_gb = round(float(parts[1]) / 1024.0, 1)
                        except ValueError:
                            pass
            except Exception:
                pass

        self._hw_cache = {
            "device_name": device_name,
            "os_label": os_label,
            "arch": arch,
            "cpu_name": cpu_name,
            "gpu_name": gpu_name,
            "gpu_vram_gb": gpu_vram_gb,
        }
        return self._hw_cache

    def device_check(self) -> dict[str, Any]:
        hw = self._detect_hw_static()
        ram_total, ram_avail = self._read_memory_gb()
        try:
            usage = shutil.disk_usage(self.base_dir)
            storage_free = round(usage.free / (1024 ** 3), 1)
        except Exception:
            storage_free = 0.0
        cpu_cores = int(self.cpu_count)
        is_mobile = bool(self.is_termux)
        gpu_vram = float(hw["gpu_vram_gb"])

        specs = [
            {"id": "qwen25_0.5b", "ollama": "qwen2.5:0.5b", "name": "Qwen 2.5 0.5B Instruct", "size_label": "~0,40 GB", "disk_gb": 0.45, "ram_need": 0.8},
            {"id": "qwen25_1.5b", "ollama": "qwen2.5:1.5b", "name": "Qwen 2.5 1.5B Instruct", "size_label": "~1,04 GB", "disk_gb": 1.15, "ram_need": 1.6},
            {"id": "qwen25_3b", "ollama": "qwen2.5:3b", "name": "Qwen 2.5 3B Instruct", "size_label": "~1,96 GB", "disk_gb": 2.1, "ram_need": 2.8},
            {"id": "qwen25_7b", "ollama": "qwen2.5:7b", "name": "Qwen 2.5 7B Instruct", "size_label": "~4,68 GB", "disk_gb": 4.9, "ram_need": 5.8},
        ]

        if is_mobile:
            if ram_total < 5.0:
                tier, tier_label, rec_idx = "ultra_light", "Ultra Ringan (HP RAM Kecil)", 0
                statuses = ["recommended", "heavy", "unsupported", "unsupported"]
                reasons = ["Paling pas & stabil di HP RAM < 5 GB.", "Rawan force-close saat RAM penuh.", "Terlalu besar untuk RAM HP ini.", "Tidak didukung di RAM HP ini."]
            elif ram_total < 10.5:
                tier, tier_label, rec_idx = "light", "Ringan & Cepat (HP Menengah)", 1
                statuses = ["compatible", "recommended", "heavy", "unsupported"]
                reasons = ["Sangat ringan & responsif.", "Keseimbangan terbaik kecepatan vs kualitas.", "Butuh RAM lega; bisa agak lambat/hangat.", "Terlalu berat untuk HP RAM < 11 GB."]
            elif ram_total < 15.0:
                tier, tier_label, rec_idx = "balanced", "Seimbang (HP RAM 12 GB)", 2
                statuses = ["compatible", "compatible", "recommended", "heavy"]
                reasons = ["Sangat ringan.", "Sangat cepat untuk chat harian.", "Ideal untuk jawaban lebih cerdas & dokumen.", "Bisa berat & boros baterai di CPU HP."]
            else:
                tier, tier_label, rec_idx = "pro", "Flagship (HP RAM 16 GB+)", 2
                statuses = ["compatible", "compatible", "recommended", "compatible"]
                reasons = ["Sangat ringan.", "Sangat cepat.", "Paling pas & tetap responsif di HP.", "RAM cukup, tapi lambat di CPU HP."]
        else:
            if gpu_vram >= 6.0 or (ram_total >= 15.0 and ram_avail >= 6.0):
                tier, tier_label, rec_idx = "pro", "Pro (RAM 16 GB+ / GPU)", 3
                statuses = ["compatible", "compatible", "compatible", "recommended"]
                reasons = ["Sangat ringan.", "Sangat cepat.", "Cepat & hemat RAM.", "Terbaik untuk penalaran & dokumen kompleks."]
            elif ram_total >= 11.0 or (ram_total >= 7.5 and ram_avail >= 3.8 and cpu_cores >= 6):
                tier, tier_label, rec_idx = "balanced", "Seimbang (Office & Dokumen)", 2
                st_7b = "heavy" if ram_total >= 12.0 else "unsupported"
                statuses = ["compatible", "compatible", "recommended", st_7b]
                reasons = [
                    "Sangat ringan & instan.",
                    "Cepat & hemat RAM.",
                    "Paling pas untuk analisa stok/kas & draf surat.",
                    "Bisa jalan tapi lambat di CPU tanpa GPU." if st_7b == "heavy" else "Butuh RAM 16 GB atau GPU VRAM 6 GB+.",
                ]
            elif ram_total >= 5.5:
                tier, tier_label, rec_idx = "light", "Ringan (Laptop 8 GB / CPU)", 1
                statuses = ["compatible", "recommended", "heavy", "unsupported"]
                reasons = ["Super ringan & responsif.", "Rekomendasi terbaik agar laptop tetap enteng.", "Bisa jalan tapi RAM akan padat.", "Butuh RAM 16 GB atau GPU VRAM 6 GB+."]
            else:
                tier, tier_label, rec_idx = "ultra_light", "Ultra Ringan (RAM Terbatas)", 0
                statuses = ["recommended", "heavy", "unsupported", "unsupported"]
                reasons = ["Paling aman & cepat di RAM < 6 GB.", "Agak berat; tutup aplikasi lain dulu.", "Terlalu berat untuk RAM saat ini.", "Butuh RAM 16 GB atau GPU VRAM 6 GB+."]

        rec = specs[rec_idx]
        models_out = []
        for idx, sp in enumerate(specs):
            models_out.append({
                "id": sp["id"],
                "ollama": sp["ollama"],
                "name": sp["name"],
                "size_label": sp["size_label"],
                "ram_need_gb": sp["ram_need"],
                "status": statuses[idx],
                "reason": reasons[idx],
            })

        storage_warning = ""
        if storage_free > 0 and storage_free < rec["disk_gb"] + 0.5:
            storage_warning = f"Ruang disk bebas tinggal {storage_free} GB (butuh ~{rec['disk_gb']} GB + margin 0,5 GB). Kosongkan storage atau pilih model lebih kecil."

        summary = (
            f"Dengan RAM {ram_total} GB ({ram_avail} GB bebas) & {cpu_cores} core CPU"
            + (f" + {hw['gpu_name']}" if gpu_vram > 0 else "")
            + f", rekomendasi terbaik adalah {rec['name']} ({rec['size_label']})."
        )
        return {
            "ok": True,
            "device_name": hw["device_name"],
            "os_label": hw["os_label"],
            "arch": hw["arch"],
            "is_mobile": is_mobile,
            "cpu_cores": cpu_cores,
            "cpu_name": hw["cpu_name"],
            "ram_total_gb": ram_total,
            "ram_avail_gb": ram_avail,
            "storage_free_gb": storage_free,
            "gpu_name": hw["gpu_name"],
            "gpu_vram_gb": gpu_vram,
            "tier": tier,
            "tier_label": tier_label,
            "recommended_gguf_id": rec["id"],
            "recommended_ollama": rec["ollama"],
            "recommended_name": rec["name"],
            "recommended_size_label": rec["size_label"],
            "summary": summary,
            "storage_warning": storage_warning,
            "models": models_out,
        }

    def backend_config_path(self) -> Path:
        return self.base_dir / "models" / "backend_config.json"

    def load_backend_config(self) -> dict[str, str]:
        env_host = os.environ.get("OLLAMA_HOST", "").strip()
        default_url = env_host if env_host else "http://127.0.0.1:11434"
        if default_url and not default_url.startswith(("http://", "https://")):
            default_url = "http://" + default_url
        default_url = default_url.rstrip("/")
        cfg = {
            "backend": "auto",
            "ollama_url": default_url,
            "ollama_model": "",
        }
        p = self.backend_config_path()
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    b = str(loaded.get("backend", cfg["backend"])).strip().lower()
                    if b in {"auto", "ollama", "llama"}:
                        cfg["backend"] = b
                    u = str(loaded.get("ollama_url", "")).strip()
                    if u:
                        if not u.startswith(("http://", "https://")):
                            u = "http://" + u
                        cfg["ollama_url"] = u.rstrip("/")
                    m = str(loaded.get("ollama_model", "")).strip()
                    cfg["ollama_model"] = m
            except Exception:
                pass
        return cfg

    def save_backend_config(self, updates: dict[str, Any]) -> dict[str, str]:
        cfg = self.load_backend_config()
        if "backend" in updates and updates["backend"] is not None:
            b = str(updates["backend"]).strip().lower()
            if b in {"auto", "ollama", "llama"}:
                cfg["backend"] = b
        if "ollama_url" in updates and updates["ollama_url"]:
            u = str(updates["ollama_url"]).strip()
            if not u.startswith(("http://", "https://")):
                u = "http://" + u
            cfg["ollama_url"] = u.rstrip("/")
        if "ollama_model" in updates and updates["ollama_model"] is not None:
            cfg["ollama_model"] = str(updates["ollama_model"]).strip()
        p = self.backend_config_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        return cfg


# ---------------------------------------------------------------------------
# 2. Local RAG Indexer (SQLite FTS5)
# ---------------------------------------------------------------------------


class LocalRAGIndexer:
    def __init__(self, base_dir: Path = BASE_DIR) -> None:
        self.base_dir = base_dir
        self._lock = threading.RLock()

    def db_path(self, profile: str) -> Path:
        return self.base_dir / "profiles" / profile / "knowledge.db"

    def docs_dir(self, profile: str) -> Path:
        return self.base_dir / "profiles" / profile / "docs"

    def _connect(self, profile: str) -> sqlite3.Connection:
        dbp = self.db_path(profile)
        dbp.parent.mkdir(parents=True, exist_ok=True)
        # Keep default DELETE journal mode for FAT32/exFAT USB and Android SD compatibility
        conn = sqlite3.connect(str(dbp), timeout=5.0)
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS file_meta (
                filename TEXT PRIMARY KEY,
                mtime REAL NOT NULL,
                size INTEGER NOT NULL,
                chunk_count INTEGER NOT NULL DEFAULT 0
            )"""
        )
        conn.execute(
            """CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts
               USING fts5(filename, section, content, tokenize='unicode61')"""
        )

    @staticmethod
    def _chunk_markdown_or_text(filename: str, text: str, max_chars: int = 900) -> list[tuple[str, str, str]]:
        chunks: list[tuple[str, str, str]] = []
        section = "Ringkasan"
        buf: list[str] = []
        buf_len = 0

        def flush() -> None:
            nonlocal buf, buf_len
            joined = "\n".join(buf).strip()
            if joined:
                chunks.append((filename, section, joined))
            buf = []
            buf_len = 0

        for line in text.replace("\r\n", "\n").split("\n"):
            heading = re.match(r"^(#{1,4})\s+(.*)$", line.strip())
            if heading:
                flush()
                section = heading.group(2).strip()[:100] or "Bagian"
                buf.append(line.strip())
                buf_len = len(line)
                continue

            if buf_len + len(line) + 1 > max_chars and buf:
                flush()
            # Handle very long single lines cleanly
            if len(line) > max_chars:
                for i in range(0, len(line), max_chars):
                    chunks.append((filename, section, line[i : i + max_chars].strip()))
                continue
            buf.append(line)
            buf_len += len(line) + 1

        flush()
        return chunks

    @staticmethod
    def _chunk_csv(csv_path: Path, rows_per_chunk: int = 12) -> list[tuple[str, str, str]]:
        fieldnames, rows, _ = read_csv_rows(csv_path)
        if not fieldnames:
            return []
        header_line = " | ".join(fieldnames)
        chunks: list[tuple[str, str, str]] = []
        for idx in range(0, len(rows), rows_per_chunk):
            batch = rows[idx : idx + rows_per_chunk]
            lines = [f"Kolom: {header_line}"]
            for r in batch:
                lines.append(" | ".join(r.get(col, "") for col in fieldnames))
            section = f"Baris {idx + 1}-{idx + len(batch)}"
            chunks.append((csv_path.name, section, "\n".join(lines)))
        if not chunks:
            chunks.append((csv_path.name, "Header", f"Kolom: {header_line}"))
        return chunks

    def sync_profile(self, profile: str) -> dict[str, Any]:
        docs = self.docs_dir(profile)
        docs.mkdir(parents=True, exist_ok=True)
        updated: list[str] = []
        removed: list[str] = []

        with self._lock:
            conn = self._connect(profile)
            try:
                self._ensure_schema(conn)
                existing = {
                    row[0]: (row[1], row[2], row[3])
                    for row in conn.execute("SELECT filename, mtime, size, chunk_count FROM file_meta").fetchall()
                }
                disk_files: dict[str, Path] = {}
                for p in sorted(docs.iterdir()):
                    if p.is_file() and p.suffix.lower() in ALLOWED_DOC_EXTS:
                        disk_files[p.name] = p

                # Remove deleted files
                for old_name in list(existing.keys()):
                    if old_name not in disk_files:
                        conn.execute("DELETE FROM docs_fts WHERE filename = ?", (old_name,))
                        conn.execute("DELETE FROM file_meta WHERE filename = ?", (old_name,))
                        removed.append(old_name)

                # Add / update modified files
                for fname, fpath in disk_files.items():
                    stat = fpath.stat()
                    prev = existing.get(fname)
                    if prev and abs(prev[0] - stat.st_mtime) < 1e-6 and prev[1] == stat.st_size:
                        continue
                    conn.execute("DELETE FROM docs_fts WHERE filename = ?", (fname,))
                    if fpath.suffix.lower() == ".csv":
                        chunks = self._chunk_csv(fpath)
                    else:
                        text = fpath.read_text(encoding="utf-8", errors="replace")
                        chunks = self._chunk_markdown_or_text(fname, text)
                    if chunks:
                        conn.executemany(
                            "INSERT INTO docs_fts (filename, section, content) VALUES (?, ?, ?)",
                            chunks,
                        )
                    conn.execute(
                        """INSERT INTO file_meta (filename, mtime, size, chunk_count)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT(filename) DO UPDATE SET
                             mtime=excluded.mtime, size=excluded.size, chunk_count=excluded.chunk_count""",
                        (fname, stat.st_mtime, stat.st_size, len(chunks)),
                    )
                    updated.append(fname)

                conn.commit()
                total_files = conn.execute("SELECT COUNT(*) FROM file_meta").fetchone()[0]
                total_chunks = conn.execute("SELECT COUNT(*) FROM docs_fts").fetchone()[0]
                return {
                    "profile": profile,
                    "total_files": int(total_files),
                    "total_chunks": int(total_chunks),
                    "updated": updated,
                    "removed": removed,
                }
            finally:
                conn.close()

    @staticmethod
    def sanitize_fts_query(query: str) -> tuple[str, str]:
        """Convert arbitrary user input into safe FTS5 MATCH queries (AND primary, OR fallback)."""
        tokens = re.findall(r"[^\W_]+", str(query or "").lower(), flags=re.UNICODE)
        seen: set[str] = set()
        clean: list[str] = []
        stop = {"yang", "dan", "di", "ke", "dari", "apa", "gimana", "bagaimana", "tolong", "buatin", "buat", "untuk", "ini", "itu", "ya", "ga", "gak", "dong", "aja"}
        for tok in tokens:
            if len(tok) < 2 or tok in seen:
                continue
            if len(tokens) > 2 and tok in stop:
                continue
            seen.add(tok)
            clean.append(tok)
        if not clean:
            # Retry without stopword removal
            for tok in tokens:
                if tok not in seen:
                    seen.add(tok)
                    clean.append(tok)
        if not clean:
            return "", ""
        quoted = [f'"{t}"*' if len(t) >= 4 else f'"{t}"' for t in clean[:10]]
        return " AND ".join(quoted), " OR ".join(quoted)

    def search(self, profile: str, query: str, limit: int = 4) -> list[dict[str, Any]]:
        self.sync_profile(profile)
        and_q, or_q = self.sanitize_fts_query(query)
        if not and_q:
            return []

        conn = self._connect(profile)
        try:
            self._ensure_schema(conn)
            for fts_q in (and_q, or_q):
                if not fts_q:
                    continue
                try:
                    rows = conn.execute(
                        """SELECT filename, section, content, bm25(docs_fts) AS rank
                           FROM docs_fts
                           WHERE docs_fts MATCH ?
                           ORDER BY rank
                           LIMIT ?""",
                        (fts_q, max(1, min(limit, 10))),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
                if rows:
                    return [
                        {
                            "filename": r[0],
                            "section": r[1],
                            "content": r[2],
                            "score": round(float(r[3]), 3),
                        }
                        for r in rows
                    ]
            return []
        finally:
            conn.close()

    def list_docs(self, profile: str) -> list[dict[str, Any]]:
        self.sync_profile(profile)
        conn = self._connect(profile)
        try:
            self._ensure_schema(conn)
            rows = conn.execute(
                "SELECT filename, size, chunk_count, mtime FROM file_meta ORDER BY filename"
            ).fetchall()
            return [
                {
                    "filename": r[0],
                    "size": int(r[1]),
                    "chunks": int(r[2]),
                    "mtime": datetime.datetime.fromtimestamp(r[3]).strftime("%Y-%m-%d %H:%M"),
                }
                for r in rows
            ]
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 3. llama-server Lifecycle Manager + Mock Mode
# ---------------------------------------------------------------------------


OLLAMA_CATALOG: list[dict[str, Any]] = [
    {
        "name": "qwen2.5:0.5b",
        "title": "Qwen 2.5 0.5B",
        "tag": "Ultra Ringan (RAM 4 GB)",
        "size_label": "~0,40 GB",
        "desc": "Super ringan & instan di CPU lama atau RAM terbatas (~0,8 GB aktif). Cocok untuk tanya cepat & RAG.",
    },
    {
        "name": "qwen2.5:1.5b",
        "title": "Qwen 2.5 1.5B",
        "tag": "Rekomendasi 8GB + Suara",
        "size_label": "~1,04 GB",
        "desc": "Cepat di CPU & hemat RAM. Paling pas untuk Daily Life, Office ringan, dan mode suara di laptop 8 GB.",
    },
    {
        "name": "qwen2.5:3b",
        "title": "Qwen 2.5 3B",
        "tag": "Seimbang (Office & Dokumen)",
        "size_label": "~1,96 GB",
        "desc": "Penalaran, rumus Excel, & draf surat/PO lebih tajam. Ideal untuk RAM 8–12 GB.",
    },
    {
        "name": "qwen2.5:7b",
        "title": "Qwen 2.5 7B",
        "tag": "Pro (RAM 16 GB+ / GPU)",
        "size_label": "~4,68 GB",
        "desc": "Kualitas paling tinggi untuk dokumen panjang & penalaran kompleks. Disarankan RAM 16 GB+ atau GPU VRAM 6 GB+.",
    },
]


class OllamaManager:
    def __init__(self, platform_mgr: PlatformManager, base_url: str = "http://127.0.0.1:11434") -> None:
        self.plat = platform_mgr
        self.base_url = self._normalize_url(base_url)
        self._lock = threading.RLock()
        self._pulls: dict[str, dict[str, Any]] = {}
        self._serve_proc: subprocess.Popen[Any] | None = None
        self._serve_log: Any = None
        atexit.register(self.stop_owned_server)

    @staticmethod
    def _normalize_url(raw: str) -> str:
        u = (raw or "http://127.0.0.1:11434").strip()
        if not u.startswith(("http://", "https://")):
            u = "http://" + u
        return u.rstrip("/")

    def set_url(self, raw: str) -> None:
        with self._lock:
            self.base_url = self._normalize_url(raw)

    def stop_owned_server(self) -> None:
        with self._lock:
            if self._serve_proc is not None and self._serve_proc.poll() is None:
                try:
                    self._serve_proc.terminate()
                    self._serve_proc.wait(timeout=3)
                except Exception:
                    try:
                        self._serve_proc.kill()
                    except Exception:
                        pass
            self._serve_proc = None
            if self._serve_log is not None:
                try:
                    self._serve_log.close()
                except Exception:
                    pass
                self._serve_log = None

    def is_reachable(self, timeout: float = 0.8) -> bool:
        try:
            req = urllib.request.Request(f"{self.base_url}/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status == 200
        except Exception:
            return False

    def ensure_running(self, wait_sec: float = 4.0) -> bool:
        if self.is_reachable(timeout=0.8):
            return True
        # Only spawn local CLI when URL points to localhost
        parsed = urllib.parse.urlparse(self.base_url)
        if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            return False
        cli = self.plat.find_ollama_cli()
        if cli is None:
            return False
        with self._lock:
            if self._serve_proc is None or self._serve_proc.poll() is not None:
                LOGS_DIR.mkdir(parents=True, exist_ok=True)
                self._serve_log = open(LOGS_DIR / "ollama.log", "a", encoding="utf-8", errors="replace")
                self._serve_log.write(f"\n--- [{now_iso()}] Starting ollama serve ---\n")
                self._serve_log.flush()
                kw: dict[str, Any] = {
                    "stdout": self._serve_log,
                    "stderr": subprocess.STDOUT,
                    "stdin": subprocess.DEVNULL,
                }
                if self.plat.is_windows:
                    kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                try:
                    self._serve_proc = subprocess.Popen([str(cli), "serve"], **kw)
                except OSError:
                    return False
        deadline = time.monotonic() + wait_sec
        while time.monotonic() < deadline:
            if self.is_reachable(timeout=0.6):
                return True
            time.sleep(0.4)
        return False

    def list_models(self, timeout: float = 1.5) -> list[dict[str, Any]]:
        try:
            req = urllib.request.Request(f"{self.base_url}/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            return []
        out = []
        for m in body.get("models") or []:
            name = str(m.get("name") or m.get("model") or "").strip()
            if not name:
                continue
            sz = int(m.get("size") or 0)
            out.append({
                "name": name,
                "size_mb": round(sz / (1024 * 1024), 1) if sz else 0.0,
                "modified_at": str(m.get("modified_at") or ""),
            })
        return out

    def resolve_model(self, preferred: str = "", models: list[dict[str, Any]] | None = None) -> str | None:
        installed = models if models is not None else self.list_models()
        if not installed:
            return None
        names = [m["name"] for m in installed]
        if preferred:
            pref = preferred.strip()
            for n in names:
                if n == pref or n == f"{pref}:latest" or n.split(":", 1)[0] == pref:
                    return n
        for want in ("qwen2.5:1.5b", "qwen2.5:3b"):
            for n in names:
                if n == want or n.startswith(want + "-"):
                    return n
        for n in names:
            if "qwen" in n.lower():
                return n
        return names[0]

    def chat_completion(
        self,
        messages: list[dict[str, str]],
        model: str,
        temperature: float = 0.25,
        max_tokens: int = 768,
        ctx_size: int = DEFAULT_CTX_SIZE,
    ) -> str:
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {
                "num_ctx": ctx_size,
                "temperature": temperature,
                "num_predict": max_tokens,
            },
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=180.0) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            raise RuntimeError(f"Ollama HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Koneksi ke Ollama ({self.base_url}) gagal: {exc}") from exc
        msg = body.get("message") or {}
        return str(msg.get("content", "")).strip()

    def pull_states(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self._pulls.items()}

    def start_pull(self, model_name: str, on_complete: Any = None) -> dict[str, Any]:
        name = (model_name or "").strip()
        if not name:
            return {"ok": False, "error": "Nama model Ollama kosong."}
        with self._lock:
            cur = self._pulls.get(name)
            if cur and cur.get("state") == "downloading":
                return {"ok": True, "already_running": True, "pull": dict(cur)}
            self._pulls[name] = {
                "state": "downloading",
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "percent": 0.0,
                "status_text": "Menghubungkan ke Ollama...",
                "error": "",
            }
        t = threading.Thread(target=self._pull_worker, args=(name, on_complete), daemon=True)
        t.start()
        return {"ok": True, "model": name, "state": "downloading"}

    def _pull_worker(self, model_name: str, on_complete: Any) -> None:
        try:
            payload = json.dumps({"name": model_name, "stream": True}).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base_url}/api/pull",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=600.0) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if obj.get("error"):
                        raise RuntimeError(str(obj["error"]))
                    status_txt = str(obj.get("status") or "")
                    completed = int(obj.get("completed") or 0)
                    total = int(obj.get("total") or 0)
                    pct = (completed / total * 100.0) if total > 0 else (100.0 if status_txt.lower() == "success" else 0.0)
                    with self._lock:
                        self._pulls[model_name] = {
                            "state": "downloading",
                            "downloaded_bytes": completed,
                            "total_bytes": total,
                            "percent": round(min(99.9, pct), 1),
                            "status_text": status_txt or "Mengunduh...",
                            "error": "",
                        }
            with self._lock:
                self._pulls[model_name] = {
                    "state": "done",
                    "downloaded_bytes": self._pulls[model_name].get("total_bytes", 0),
                    "total_bytes": self._pulls[model_name].get("total_bytes", 0),
                    "percent": 100.0,
                    "status_text": "Selesai",
                    "error": "",
                }
            if callable(on_complete):
                on_complete(model_name)
        except Exception as exc:
            with self._lock:
                self._pulls[model_name] = {
                    "state": "error",
                    "downloaded_bytes": 0,
                    "total_bytes": 0,
                    "percent": 0.0,
                    "status_text": "Gagal",
                    "error": str(exc),
                }

    def status_payload(self, active_model: str | None = None) -> dict[str, Any]:
        reachable = self.is_reachable(timeout=0.8)
        installed = self.list_models(timeout=1.5) if reachable else []
        pulls = self.pull_states()
        known_names = {c["name"] for c in OLLAMA_CATALOG}
        inst_map = {m["name"]: m for m in installed}

        catalog = []
        for c in OLLAMA_CATALOG:
            cname = c["name"]
            match = inst_map.get(cname) or inst_map.get(f"{cname}:latest")
            pull = dict(pulls.get(cname, {
                "state": "done" if match else "idle",
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "percent": 100.0 if match else 0.0,
                "status_text": "Terpasang" if match else "",
                "error": "",
            }))
            if match and pull.get("state") == "idle":
                pull["state"] = "done"
                pull["percent"] = 100.0
            catalog.append({
                "name": cname,
                "title": c["title"],
                "tag": c["tag"],
                "size_label": c["size_label"],
                "desc": c["desc"],
                "installed": bool(match),
                "installed_mb": match["size_mb"] if match else 0.0,
                "active": bool(active_model and (active_model == cname or (match and active_model == match["name"]))),
                "pull": pull,
            })

        # Surface any extra user-pulled Ollama models not in OLLAMA_CATALOG
        for m in installed:
            if m["name"] in known_names or m["name"].replace(":latest", "") in known_names:
                continue
            pull = dict(pulls.get(m["name"], {
                "state": "done",
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "percent": 100.0,
                "status_text": "Terpasang",
                "error": "",
            }))
            catalog.append({
                "name": m["name"],
                "title": m["name"],
                "tag": "Model Ollama Lokal",
                "size_label": f"{m['size_mb']} MB",
                "desc": "Model yang sudah tersedia di Ollama lokal kamu.",
                "installed": True,
                "installed_mb": m["size_mb"],
                "active": bool(active_model and active_model == m["name"]),
                "pull": pull,
            })

        return {
            "reachable": reachable,
            "cli_found": bool(self.plat.find_ollama_cli()),
            "url": self.base_url,
            "active_model": active_model,
            "models": installed,
            "catalog": catalog,
        }


class LlamaServerManager:
    def __init__(
        self,
        platform_mgr: PlatformManager,
        llm_port: int = DEFAULT_LLM_PORT,
        ctx_size: int = DEFAULT_CTX_SIZE,
        mock_llm: bool = False,
        backend_mode: str = "",
        ollama_url: str = "",
        ollama_model: str = "",
    ) -> None:
        self.plat = platform_mgr
        self.llm_port = llm_port
        self.ctx_size = ctx_size
        self.mock_llm = mock_llm

        cfg = self.plat.load_backend_config()
        self.backend_mode = (backend_mode or cfg["backend"] or "auto").lower()
        if self.backend_mode not in {"auto", "ollama", "llama"}:
            self.backend_mode = "auto"
        self.preferred_ollama_model = ollama_model if ollama_model != "" else cfg.get("ollama_model", "")
        self.ollama = OllamaManager(self.plat, base_url=(ollama_url or cfg["ollama_url"]))

        self.proc: subprocess.Popen[Any] | None = None
        self.log_handle: Any = None
        self.current_model: Path | None = None
        self.active_backend = "mock" if mock_llm else "none"
        self.active_ollama_model: str | None = None
        self.state = "mock" if mock_llm else "stopped"
        self.detail = "Mock LLM aktif (mode uji coba tanpa model)" if mock_llm else "Belum berjalan"
        self._proc_lock = threading.RLock()
        self._stop_event = threading.Event()

        # Priority-aware inference lock (interactive user beats background proactive tasks)
        self._cond = threading.Condition()
        self._busy = False
        self._high_waiters = 0

        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        atexit.register(self.stop)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.llm_port}"

    def apply_config(self, backend_mode: str | None = None, ollama_url: str | None = None, ollama_model: str | None = None) -> None:
        if backend_mode and backend_mode.lower() in {"auto", "ollama", "llama"}:
            self.backend_mode = backend_mode.lower()
        if ollama_url:
            self.ollama.set_url(ollama_url)
        if ollama_model is not None:
            self.preferred_ollama_model = ollama_model.strip()

    def acquire_inference(self, priority: str = "high", timeout: float = 120.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            if priority == "high":
                self._high_waiters += 1
            try:
                while self._busy or (priority != "high" and self._high_waiters > 0):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return False
                    self._cond.wait(timeout=remaining)
                self._busy = True
                return True
            finally:
                if priority == "high":
                    self._high_waiters -= 1

    def release_inference(self) -> None:
        with self._cond:
            self._busy = False
            self._cond.notify_all()

    def status_dict(self) -> dict[str, Any]:
        model_label = None
        if self.active_backend == "ollama":
            model_label = self.active_ollama_model
        elif self.current_model:
            model_label = self.current_model.name
        return {
            "state": self.state,
            "detail": self.detail,
            "mock_llm": self.mock_llm,
            "backend_mode": self.backend_mode,
            "active_backend": self.active_backend,
            "ollama_url": self.ollama.base_url,
            "model": model_label,
            "model_path": str(self.current_model) if (self.active_backend == "llama" and self.current_model) else None,
            "port": self.llm_port,
            "ctx_size": self.ctx_size,
            "threads": self.plat.safe_threads,
            "binary": (self.plat.find_binary("llama").name if self.plat.find_binary("llama") else None),
        }

    def stop(self) -> None:
        self._stop_event.set()
        with self._proc_lock:
            if self.proc is not None and self.proc.poll() is None:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=5)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
            self.proc = None
            if self.log_handle is not None:
                try:
                    self.log_handle.close()
                except Exception:
                    pass
                self.log_handle = None
            if not self.mock_llm and self.active_backend != "ollama" and self.state not in {"missing_binary", "missing_model", "sac_blocked"}:
                self.state = "stopped"

    def _poll_health(self, expected_pid: int) -> None:
        deadline = time.monotonic() + 90.0
        while not self._stop_event.is_set() and time.monotonic() < deadline:
            with self._proc_lock:
                if self.proc is None or self.proc.pid != expected_pid:
                    return
                if self.proc.poll() is not None:
                    self.state = "error"
                    self.detail = f"llama-server berhenti (exit {self.proc.returncode}). Cek logs/llama-server.log"
                    return
            try:
                req = urllib.request.Request(f"{self.base_url}/health", method="GET")
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    if resp.status == 200:
                        with self._proc_lock:
                            if self.proc is not None and self.proc.pid == expected_pid:
                                self.state = "ready"
                                self.detail = f"Siap ({self.current_model.name if self.current_model else 'model'})"
                        return
            except Exception:
                pass
            time.sleep(0.75)

        with self._proc_lock:
            if self.proc is not None and self.proc.pid == expected_pid and self.state == "starting":
                self.state = "error"
                self.detail = "Timeout menunggu /health dari llama-server. Cek logs/llama-server.log"

    def ensure_profile(self, profile: str) -> dict[str, Any]:
        if self.mock_llm:
            self.active_backend = "mock"
            self.state = "mock"
            self.detail = "Mock LLM aktif (uji coba alur penuh tanpa model)"
            return self.status_dict()

        # 1. Try Ollama adapter first when mode is 'auto' or 'ollama'
        if self.backend_mode in {"auto", "ollama"}:
            reachable = self.ollama.is_reachable(timeout=0.8)
            llama_exists = bool(self.plat.find_binary("llama"))
            if not reachable and (self.backend_mode == "ollama" or not llama_exists):
                reachable = self.ollama.ensure_running(wait_sec=4.0)

            if reachable:
                self.stop()  # Stop llama-server subprocess to save RAM when Ollama is active
                self.active_backend = "ollama"
                chosen = self.ollama.resolve_model(self.preferred_ollama_model)
                self.active_ollama_model = chosen
                if chosen:
                    self.state = "ready"
                    self.detail = f"Ollama siap ({chosen})"
                else:
                    self.state = "missing_model"
                    self.detail = "Ollama aktif, tapi belum ada model. Unduh qwen2.5:1.5b di Models & Setup."
                return self.status_dict()

            if self.backend_mode == "ollama":
                self.stop()
                self.active_backend = "ollama"
                self.active_ollama_model = None
                self.state = "missing_binary"
                self.detail = "Ollama belum aktif di 127.0.0.1:11434. Jalankan setup_everydai.py atau buka aplikasi Ollama."
                return self.status_dict()

        # 2. Fallback / explicit llama-server backend
        self.active_backend = "llama"
        self.active_ollama_model = None

        binary = self.plat.find_binary("llama")
        if binary is None:
            self.stop()
            self.state = "missing_binary"
            self.detail = f"Ollama tidak aktif & llama-server belum ada di bin/{self.plat.platform_key}/."
            return self.status_dict()

        model = self.plat.find_model(profile)
        if model is None:
            self.stop()
            self.state = "missing_model"
            self.detail = f"model.gguf belum ada di profiles/{profile}/ atau models/ (lihat models/README.txt)"
            return self.status_dict()

        with self._proc_lock:
            # Hot-swap optimization: reuse running server if both profiles share the same model.gguf
            if (
                self.proc is not None
                and self.proc.poll() is None
                and self.current_model is not None
                and self.current_model.resolve() == model.resolve()
            ):
                return self.status_dict()

        self.stop()
        self._stop_event.clear()

        with self._proc_lock:
            log_path = LOGS_DIR / "llama-server.log"
            self.log_handle = open(log_path, "a", encoding="utf-8", errors="replace")
            self.log_handle.write(f"\n--- [{now_iso()}] Starting llama-server for {profile} ({model.name}) ---\n")
            self.log_handle.flush()

            cmd = [
                str(binary),
                "-m", str(model),
                "--host", "127.0.0.1",
                "--port", str(self.llm_port),
                "-c", str(self.ctx_size),
                "-t", str(self.plat.safe_threads),
            ]
            # Explicitly NO --mlock to protect 8GB RAM laptops & Android Termux from OOM
            kwargs: dict[str, Any] = {
                "stdout": self.log_handle,
                "stderr": subprocess.STDOUT,
                "stdin": subprocess.DEVNULL,
                "cwd": str(binary.parent),
            }
            if self.plat.is_windows:
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

            try:
                self.proc = subprocess.Popen(cmd, **kwargs)
                self.current_model = model
                self.state = "starting"
                self.detail = f"Memuat {model.name} ({self.plat.safe_threads} threads, ctx {self.ctx_size})..."
                pid = self.proc.pid
            except OSError as exc:
                if getattr(exc, "winerror", None) == 4551:
                    self.state = "sac_blocked"
                    self.detail = "llama-server.exe diblokir Smart App Control. Alihkan mesin ke Ollama (SAC-Safe) di Models & Setup."
                else:
                    self.state = "error"
                    self.detail = f"Gagal menjalankan llama-server: {exc}"
                return self.status_dict()

        t = threading.Thread(target=self._poll_health, args=(pid,), daemon=True)
        t.start()
        return self.status_dict()

    def chat_completion(
        self,
        messages: list[dict[str, str]],
        profile: str,
        temperature: float = 0.25,
        max_tokens: int = 768,
        priority: str = "high",
    ) -> str:
        if self.mock_llm:
            return self._mock_reply(messages, profile)

        if self.state != "ready":
            raise RuntimeError(f"LLM belum siap ({self.state}): {self.detail}")

        if not self.acquire_inference(priority=priority, timeout=120.0):
            raise RuntimeError("Antrian inference sibuk. Coba lagi sebentar.")
        try:
            if self.active_backend == "ollama":
                model_name = self.active_ollama_model or self.ollama.resolve_model(self.preferred_ollama_model)
                if not model_name:
                    raise RuntimeError("Model Ollama belum tersedia.")
                return self.ollama.chat_completion(
                    messages=messages,
                    model=model_name,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    ctx_size=self.ctx_size,
                )

            payload = {
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": False,
            }
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base_url}/v1/chat/completions",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=180.0) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
            choices = body.get("choices") or []
            if not choices:
                return ""
            return str(choices[0].get("message", {}).get("content", "")).strip()
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Koneksi ke llama-server gagal: {exc}") from exc
        finally:
            self.release_inference()

    @staticmethod
    def _mock_reply(messages: list[dict[str, str]], profile: str) -> str:
        """Deterministic simulator that exercises real <tool_call> rounds for offline self-testing."""
        time.sleep(0.05)
        user_msgs = [m["content"] for m in messages if m.get("role") == "user"]
        last_user = user_msgs[-1] if user_msgs else ""
        # Find original user prompt (before any [TOOL_RESULT])
        orig_prompt = ""
        for txt in reversed(user_msgs):
            if not txt.startswith("[TOOL_RESULT"):
                orig_prompt = txt
                break
        lower_orig = orig_prompt.lower()

        tool_results = [m["content"] for m in messages if m.get("role") == "user" and m.get("content", "").startswith("[TOOL_RESULT")]

        if not tool_results:
            if profile == "office":
                if any(k in lower_orig for k in ("stok", "menipis", "restock", "po", "inventory")):
                    return '<tool_call>{"name": "analyze_csv", "args": {"filename": "stok_toko.csv", "operation": "filter:stok<=min_stok"}}</tool_call>'
                if any(k in lower_orig for k in ("kas", "saldo", "omzet", "transaksi", "total")):
                    return '<tool_call>{"name": "analyze_csv", "args": {"filename": "kas_harian.csv", "operation": "sum:nominal"}}</tool_call>'
                if any(k in lower_orig for k in ("invoice", "surat jalan", "sop", "template")):
                    return '<tool_call>{"name": "search_docs", "args": {"query": "template invoice surat jalan"}}</tool_call>'
                if any(k in lower_orig for k in ("rumus", "excel")):
                    return (
                        "Berikut rumus Excel/Calc siap tempel untuk operasional toko:\n\n"
                        "- **Status stok menipis:** `=IF(D2<=E2,\"RESTOCK\",\"AMAN\")`\n"
                        "- **Total nilai stok (modal):** `=SUMPRODUCT(D2:D100,G2:G100)`\n"
                        "- **Total kas masuk:** `=SUMIF(C2:C100,\"Masuk\",F2:F100)`\n"
                        "- **Saldo kas bersih:** `=SUMIF(C2:C100,\"Masuk\",F2:F100)-SUMIF(C2:C100,\"Keluar\",F2:F100)`\n\n"
                        "*(Mode `--mock-llm` aktif)*"
                    )
            else:
                if "obat" in lower_orig:
                    return '<tool_call>{"name": "analyze_csv", "args": {"filename": "obat_dasar.csv", "operation": "summary"}}</tool_call>'
                if any(k in lower_orig for k in ("p3k", "luka", "oralit", "demam", "mcb", "listrik", "darurat", "air", "kipas")):
                    return f'<tool_call>{{"name": "search_docs", "args": {{"query": {json.dumps(orig_prompt[:60])}}}}}</tool_call>'

            return (
                f"**[Mode Uji Coba `--mock-llm` | Profil: {profile}]**\n\n"
                f"Pesan diterima: *\"{orig_prompt[:140]}\"*\n\n"
                "Server, UI, RAG SQLite FTS5, Proactive Watcher, dan export dokumen berfungsi normal. "
                "Untuk jawaban AI sesungguhnya, taruh file `model.gguf` (Qwen 2.5 1.5B/3B `Q4_K_M`) di `models/` "
                "dan `llama-server` di folder `bin/`."
            )

        # Turn 2+: process tool result; optionally emit save_document if user asked to draft/save PO
        if (
            profile == "office"
            and len(tool_results) == 1
            and any(k in lower_orig for k in ("simpan", "export", "buatkan draf po", "po restock", "buat po"))
            and "analyze_csv" in tool_results[0]
        ):
            po_md = (
                "# PURCHASE ORDER (PO) — RESTOCK OTOMATIS\n\n"
                f"**Tanggal:** {datetime.date.today().isoformat()}\n"
                "**Status:** Draf Otomatis (Mock Mode)\n\n"
                "## Barang yang Perlu Segera Dipesan\n"
                "| SKU | Nama Barang | Stok | Min | Saran Order |\n"
                "|-----|-------------|------|-----|-------------|\n"
                "| BRG-001 | Kertas HVS A4 80gr | 4 | 10 | 10 rim |\n"
                "| BRG-002 | Tinta Printer Hitam 100ml | 3 | 5 | 5 botol |\n"
                "| BRG-004 | Plastik Bubble Wrap 125cm | 2 | 6 | 6 roll |\n"
                "| BRG-006 | Minyak Goreng 2L | 5 | 10 | 10 pouch |\n\n"
                "> Dibuat berdasarkan analisa presisi `stok_toko.csv`.\n"
            )
            call = {
                "name": "save_document",
                "args": {"filename": "po_restock_draft.html", "content": po_md, "format": "html"},
            }
            return f"<tool_call>{json.dumps(call, ensure_ascii=False)}</tool_call>"

        latest = tool_results[-1]
        if len(tool_results) >= 2 and "save_document" in latest:
            return (
                "Selesai! Data stok menipis sudah dianalisa dan draf **PO Restock** sudah disimpan ke folder `/output/` "
                "dalam format `.html` siap dibuka & di-Save As `.docx` di Microsoft Word.\n\n"
                f"Ringkasan simpan:\n{latest}\n\n*(Mode `--mock-llm`)*"
            )

        return (
            "Berikut hasil pembacaan data lokal yang baru saja dieksekusi:\n\n"
            f"{latest}\n\n"
            "Kamu bisa langsung klik **Salin**, **Export CSV**, atau **Export Word (.html)** di bawah pesan ini.\n"
            "*(Mode `--mock-llm`)*"
        )


# ---------------------------------------------------------------------------
# 4. Local Tools Engine & Agent Loop
# ---------------------------------------------------------------------------



class MemoryStore:
    """Local persistent memory & custom brief injected into the AI system prompt (JSON file, atomic write)."""

    VALID_CATEGORIES = ("profil", "kerja", "preferensi", "harian")
    MAX_BRIEF_CHARS = 1500
    MAX_ITEM_CHARS = 400
    MAX_ITEMS = 40

    def __init__(self, base_dir: Path) -> None:
        self.path = base_dir / "memory.json"
        self._lock = threading.Lock()
        self._data: dict[str, Any] = self._load()

    def _default(self) -> dict[str, Any]:
        return {"enabled": True, "brief": "", "items": []}

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return self._default()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8", errors="replace"))
            if not isinstance(raw, dict):
                return self._default()
            enabled = bool(raw.get("enabled", True))
            brief = str(raw.get("brief", "") or "").strip()[: self.MAX_BRIEF_CHARS]
            items_in = raw.get("items", [])
            items: list[dict[str, Any]] = []
            if isinstance(items_in, list):
                for it in items_in[: self.MAX_ITEMS]:
                    if not isinstance(it, dict):
                        continue
                    txt = str(it.get("text", "") or "").strip()[: self.MAX_ITEM_CHARS]
                    if not txt:
                        continue
                    cat = str(it.get("category", "profil") or "profil").strip().lower()
                    if cat not in self.VALID_CATEGORIES:
                        cat = "profil"
                    items.append({
                        "id": str(it.get("id") or f"mem_{uuid.uuid4().hex[:8]}"),
                        "text": txt,
                        "category": cat,
                        "created_at": str(it.get("created_at") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M")),
                    })
            return {"enabled": enabled, "brief": brief, "items": items}
        except Exception:
            return self._default()

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            items = [dict(x) for x in self._data.get("items", [])]
            return {
                "ok": True,
                "enabled": bool(self._data.get("enabled", True)),
                "brief": str(self._data.get("brief", "")),
                "items": items,
                "count": len(items),
            }

    def summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": bool(self._data.get("enabled", True)),
                "count": len(self._data.get("items", [])),
                "has_brief": bool(str(self._data.get("brief", "")).strip()),
            }

    def set_brief(self, brief: str | None = None, enabled: bool | None = None) -> dict[str, Any]:
        with self._lock:
            if brief is not None:
                self._data["brief"] = str(brief).strip()[: self.MAX_BRIEF_CHARS]
            if enabled is not None:
                self._data["enabled"] = bool(enabled)
            self._save_locked()
        return self.get_state()

    def add_item(self, text: str, category: str = "profil") -> dict[str, Any]:
        clean = str(text or "").strip()[: self.MAX_ITEM_CHARS]
        if not clean:
            return {"ok": False, "error": "Isi memori tidak boleh kosong."}
        cat = str(category or "profil").strip().lower()
        if cat not in self.VALID_CATEGORIES:
            cat = "profil"
        item = {
            "id": f"mem_{uuid.uuid4().hex[:8]}",
            "text": clean,
            "category": cat,
            "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        with self._lock:
            items = self._data.setdefault("items", [])
            items.insert(0, item)
            if len(items) > self.MAX_ITEMS:
                del items[self.MAX_ITEMS :]
            self._save_locked()
        state = self.get_state()
        state["item"] = item
        return state

    def delete_item(self, item_id: str = "", clear_all: bool = False) -> dict[str, Any]:
        with self._lock:
            if clear_all:
                self._data["items"] = []
            elif item_id:
                self._data["items"] = [x for x in self._data.get("items", []) if x.get("id") != item_id]
            self._save_locked()
        return self.get_state()

    def build_prompt_block(self, max_chars: int = 1500) -> str:
        with self._lock:
            if not self._data.get("enabled", True):
                return ""
            brief = str(self._data.get("brief", "") or "").strip()
            items = list(self._data.get("items", []))
        if not brief and not items:
            return ""
        parts = ["[BRIEF & MEMORI LOKAL PENGGUNA]"]
        if brief:
            parts.append("Instruksi Khusus:\n" + brief)
        if items:
            lines = ["Fakta Tersimpan:"]
            for it in items:
                cat = str(it.get("category", "profil")).capitalize()
                lines.append(f"- ({cat}) {it.get('text', '')}")
            parts.append("\n".join(lines))
        block = "\n\n".join(parts)
        return block[:max_chars]


class LocalToolsEngine:
    def __init__(self, base_dir: Path, rag: LocalRAGIndexer, llm: LlamaServerManager, memory: MemoryStore | None = None) -> None:
        self.base_dir = base_dir
        self.rag = rag
        self.llm = llm
        self.memory = memory
        self.output_dir = base_dir / "output"
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def load_system_prompt(self, profile: str) -> str:
        p = self.base_dir / "profiles" / profile / "system.txt"
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace").strip()
        return f"Kamu adalah asisten offline untuk profil {profile}. Jawab dalam Bahasa Indonesia ringkas."

    def tool_search_docs(self, profile: str, query: str) -> dict[str, Any]:
        hits = self.rag.search(profile, query, limit=4)
        if not hits:
            return {"ok": True, "count": 0, "summary": f"Tidak ditemukan referensi untuk '{query}' di profil {profile}.", "results": []}
        lines = []
        for idx, h in enumerate(hits, 1):
            snippet = h["content"][:480]
            lines.append(f"[{idx}] {h['filename']} ({h['section']}):\n{snippet}")
        return {
            "ok": True,
            "count": len(hits),
            "summary": "\n\n".join(lines),
            "results": hits,
        }

    def tool_analyze_csv(self, profile: str, filename: str, operation: str = "summary") -> dict[str, Any]:
        docs_dir = self.base_dir / "profiles" / profile / "docs"
        csv_path = sanitize_path_under(docs_dir, filename)
        if not csv_path.is_file():
            # Convenience: allow checking by bare basename if file exists in docs
            alt = sanitize_path_under(docs_dir, Path(filename).name)
            if alt.is_file():
                csv_path = alt
            else:
                raise FileNotFoundError(f"File CSV '{filename}' tidak ditemukan di profiles/{profile}/docs/.")
        if csv_path.suffix.lower() != ".csv":
            raise ValueError("Tool analyze_csv hanya mendukung file .csv.")

        fieldnames, rows, delim = read_csv_rows(csv_path)
        op = (operation or "summary").strip()
        op_lower = op.lower()

        if op_lower == "summary":
            numeric_stats: dict[str, dict[str, Any]] = {}
            for col in fieldnames:
                nums = [n for n in (parse_number(r.get(col)) for r in rows) if n is not None]
                if nums and len(nums) >= max(1, len(rows) // 2):
                    total = sum(nums)
                    numeric_stats[col] = {
                        "count": len(nums),
                        "sum": fmt_number(total),
                        "avg": fmt_number(total / len(nums)),
                        "min": fmt_number(min(nums)),
                        "max": fmt_number(max(nums)),
                    }
            lines = [
                f"File: {csv_path.name} (delimiter '{delim}', {len(rows)} baris)",
                f"Kolom: {', '.join(fieldnames)}",
            ]
            if numeric_stats:
                lines.append("Statistik kolom numerik:")
                for col, st in numeric_stats.items():
                    lines.append(f"- {col}: sum={st['sum']}, avg={st['avg']}, min={st['min']}, max={st['max']}")
            if rows:
                lines.append("Contoh baris (maks 5):")
                for r in rows[:5]:
                    lines.append("  " + " | ".join(f"{c}={r.get(c, '')}" for c in fieldnames))
            return {"ok": True, "operation": "summary", "row_count": len(rows), "summary": "\n".join(lines)}

        if op_lower.startswith(("sum:", "avg:")):
            kind = op_lower.split(":", 1)[0]
            target_col_raw = op.split(":", 1)[1].strip()
            col = self._match_column(fieldnames, target_col_raw)
            nums = [n for n in (parse_number(r.get(col)) for r in rows) if n is not None]
            if not nums:
                return {"ok": False, "summary": f"Kolom '{col}' tidak memiliki nilai numerik."}
            total = sum(nums)
            val = total if kind == "sum" else (total / len(nums))
            label = "Total (SUM)" if kind == "sum" else "Rata-rata (AVG)"
            return {
                "ok": True,
                "operation": f"{kind}:{col}",
                "value": val,
                "summary": f"{label} kolom '{col}' pada {csv_path.name}: {fmt_number(val)} (dari {len(nums)} baris numerik).",
            }

        if op_lower.startswith("filter:"):
            expr = op.split(":", 1)[1].strip()
            m = re.match(r"^([^<>=!~]+?)\s*(<=|>=|!=|=|~|<|>)\s*(.+)$", expr)
            if not m:
                raise ValueError(f"Format filter tidak valid: '{expr}'. Contoh: filter:stok<=min_stok atau filter:tipe=Masuk")
            lhs_raw, operator, rhs_raw = m.group(1).strip(), m.group(2), m.group(3).strip().strip('"\'')
            lhs_col = self._match_column(fieldnames, lhs_raw)
            # Support column-to-column comparison (e.g. stok<=min_stok)
            rhs_col = self._match_column(fieldnames, rhs_raw, required=False)

            matched: list[dict[str, str]] = []
            for r in rows:
                left_val = r.get(lhs_col, "")
                right_val = r.get(rhs_col, "") if rhs_col else rhs_raw
                if self._compare(left_val, operator, right_val):
                    matched.append(r)

            lines = [f"Filter `{lhs_col} {operator} {rhs_col or rhs_raw}` pada {csv_path.name}: {len(matched)} baris cocok."]
            for r in matched[:25]:
                lines.append("- " + " | ".join(f"{c}={r.get(c, '')}" for c in fieldnames))
            if len(matched) > 25:
                lines.append(f"... ({len(matched) - 25} baris lainnya dipotong)")
            return {
                "ok": True,
                "operation": f"filter:{expr}",
                "match_count": len(matched),
                "rows": matched[:25],
                "summary": "\n".join(lines),
            }

        raise ValueError(
            f"Operasi '{op}' tidak dikenal. Gunakan: summary, sum:<kolom>, avg:<kolom>, atau filter:<kolom><op><nilai>."
        )

    @staticmethod
    def _match_column(fieldnames: list[str], candidate: str, required: bool = True) -> str:
        c_low = candidate.strip().lower()
        for f in fieldnames:
            if f.lower() == c_low:
                return f
        if required:
            raise ValueError(f"Kolom '{candidate}' tidak ditemukan. Kolom tersedia: {', '.join(fieldnames)}")
        return ""

    @staticmethod
    def _compare(left: str, op: str, right: str) -> bool:
        ln = parse_number(left)
        rn = parse_number(right)
        if op in {"<=", ">=", "<", ">"}:
            if ln is None or rn is None:
                return False
            if op == "<=":
                return ln <= rn
            if op == ">=":
                return ln >= rn
            if op == "<":
                return ln < rn
            return ln > rn
        if op == "~":
            return right.lower() in left.lower()
        if op == "=":
            if ln is not None and rn is not None:
                return abs(ln - rn) < 1e-9
            return left.strip().lower() == right.strip().lower()
        if op == "!=":
            if ln is not None and rn is not None:
                return abs(ln - rn) >= 1e-9
            return left.strip().lower() != right.strip().lower()
        return False

    def tool_save_document(self, filename: str, content: str, fmt: str = "html") -> dict[str, Any]:
        fmt_clean = str(fmt or "html").strip().lower().lstrip(".")
        if fmt_clean in {"doc", "docx", "word", "htm"}:
            fmt_clean = "html"
        elif fmt_clean in {"excel", "xlsx", "tsv"}:
            fmt_clean = "csv"
        if fmt_clean not in {"csv", "html"}:
            fmt_clean = "html"

        target_name = safe_filename(filename, default_ext=f".{fmt_clean}")
        target_path = sanitize_path_under(self.output_dir, target_name)

        if fmt_clean == "csv":
            csv_data = convert_text_to_csv(content)
            # UTF-8 with BOM so Microsoft Excel on Windows opens columns & accents properly
            target_path.write_text(csv_data, encoding="utf-8-sig")
        else:
            title = target_name.rsplit(".", 1)[0].replace("_", " ").title()
            html_data = wrap_word_ready_html(title, content)
            target_path.write_text(html_data, encoding="utf-8")

        size = target_path.stat().st_size
        return {
            "ok": True,
            "filename": target_name,
            "format": fmt_clean,
            "size": size,
            "path": str(target_path),
            "url": f"/output/{urllib.parse.quote(target_name)}",
            "summary": f"Dokumen berhasil disimpan: output/{target_name} ({size:,} bytes).".replace(",", "."),
        }

    def execute_tool(self, profile: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "search_docs":
                return self.tool_search_docs(profile, str(args.get("query", "")))
            if name == "analyze_csv":
                return self.tool_analyze_csv(
                    profile,
                    str(args.get("filename", "")),
                    str(args.get("operation", "summary")),
                )
            if name == "save_document":
                return self.tool_save_document(
                    str(args.get("filename", "dokumen")),
                    str(args.get("content", "")),
                    str(args.get("format", "html")),
                )
            return {"ok": False, "summary": f"Tool '{name}' tidak dikenal."}
        except Exception as exc:
            return {"ok": False, "summary": f"Error tool {name}: {exc}"}

    @staticmethod
    def parse_tool_calls(text: str) -> list[dict[str, Any]]:
        """Extract <tool_call>{...}</tool_call> JSON payloads robustly (tolerates fences/unclosed tags)."""
        calls: list[dict[str, Any]] = []
        pattern = re.compile(r"<tool_call>\s*([\s\S]*?)(?:</tool_call>|$)", re.IGNORECASE)
        for m in pattern.finditer(text or ""):
            raw = m.group(1).strip()
            if not raw:
                continue
            # Strip optional markdown code fences inside tag
            raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
            raw = re.sub(r"\s*```$", "", raw).strip()
            # Slice outermost JSON object if trailing commentary exists
            start = raw.find("{")
            end = raw.rfind("}")
            if start == -1 or end <= start:
                continue
            try:
                obj = json.loads(raw[start : end + 1])
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            name = str(obj.get("name", "")).strip()
            if name not in ALLOWED_TOOLS:
                continue
            args = obj.get("args")
            if args is None:
                args = obj.get("arguments", {})
            if not isinstance(args, dict):
                args = {}
            calls.append({"name": name, "args": args})
        return calls

    @staticmethod
    def _trim_history(history: list[dict[str, Any]] | None) -> list[dict[str, str]]:
        if not history:
            return []
        cleaned: list[dict[str, str]] = []
        total = 0
        for item in reversed(history[-MAX_HISTORY_MESSAGES:]):
            role = item.get("role")
            content = str(item.get("content", "")).strip()
            if role not in {"user", "assistant"} or not content:
                continue
            content = content[:1200]
            if total + len(content) > MAX_HISTORY_CHARS and cleaned:
                break
            cleaned.append({"role": role, "content": content})
            total += len(content)
        cleaned.reverse()
        return cleaned

    def run_agent_turn(
        self,
        profile: str,
        user_message: str,
        rag_enabled: bool = True,
        history: list[dict[str, Any]] | None = None,
        priority: str = "high",
    ) -> dict[str, Any]:
        sys_prompt = self.load_system_prompt(profile)
        if self.memory is not None:
            mem_block = self.memory.build_prompt_block()
            if mem_block:
                sys_prompt += "\n\n" + mem_block
        rag_sources: list[dict[str, Any]] = []
        if rag_enabled:
            hits = self.rag.search(profile, user_message, limit=4)
            if hits:
                budget = MAX_RAG_CHARS
                snippets: list[str] = []
                for h in hits:
                    chunk = f"[{h['filename']} - {h['section']}]\n{h['content']}"
                    if len(chunk) > budget:
                        chunk = chunk[: max(0, budget)]
                    if chunk:
                        snippets.append(chunk)
                        rag_sources.append({"filename": h["filename"], "section": h["section"]})
                        budget -= len(chunk)
                    if budget < 180:
                        break
                if snippets:
                    sys_prompt += "\n\n[REFERENSI LOKAL]:\n" + "\n\n".join(snippets)

        messages: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]
        messages.extend(self._trim_history(history))
        messages.append({"role": "user", "content": user_message.strip()})

        tool_traces: list[dict[str, Any]] = []
        saved_files: list[dict[str, Any]] = []
        final_reply = ""

        for _ in range(MAX_TOOL_ITERATIONS + 1):
            raw_reply = self.llm.chat_completion(messages, profile=profile, priority=priority)
            calls = self.parse_tool_calls(raw_reply)
            if not calls or len(tool_traces) >= MAX_TOOL_ITERATIONS:
                # Strip stray tool tags if model emitted one on final allowed pass
                cleaned = re.sub(r"<tool_call>[\s\S]*?(?:</tool_call>|$)", "", raw_reply, flags=re.IGNORECASE).strip()
                final_reply = cleaned or raw_reply.strip() or "(Tidak ada respons teks dari model.)"
                break

            call = calls[0]  # Execute 1 tool per turn for predictable 1.5B/3B behavior
            result = self.execute_tool(profile, call["name"], call["args"])
            tool_traces.append({
                "name": call["name"],
                "args": call["args"],
                "ok": bool(result.get("ok")),
                "summary": result.get("summary", ""),
            })
            if call["name"] == "save_document" and result.get("ok"):
                saved_files.append({
                    "filename": result["filename"],
                    "format": result["format"],
                    "url": result["url"],
                    "size": result["size"],
                })

            messages.append({"role": "assistant", "content": raw_reply})
            messages.append({
                "role": "user",
                "content": f"[TOOL_RESULT name={call['name']}]\n{result.get('summary', '')}",
            })

        return {
            "reply": final_reply,
            "profile": profile,
            "rag_enabled": rag_enabled,
            "rag_sources": rag_sources,
            "tools": tool_traces,
            "saved_files": saved_files,
        }


# ---------------------------------------------------------------------------
# 5. Proactive Watcher (Low-Stock CSV, Docs Updates, Reminders)
# ---------------------------------------------------------------------------


class ProactiveWatcher:
    def __init__(self, base_dir: Path, rag: LocalRAGIndexer, interval_sec: int = 20) -> None:
        self.base_dir = base_dir
        self.rag = rag
        self.interval_sec = interval_sec
        self._lock = threading.RLock()
        self._alerts: list[dict[str, Any]] = []
        self._seen_keys: set[str] = set()
        self._dismissed_keys: set[str] = set()
        self._stop_event = threading.Event()
        self._initialized = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _loop(self) -> None:
        # Initial scan right away so alerts appear quickly on launch
        try:
            self.scan_now(initial=True)
        except Exception:
            pass
        while not self._stop_event.wait(self.interval_sec):
            try:
                self.scan_now(initial=False)
            except Exception:
                pass

    def _add_alert(
        self,
        key: str,
        profile: str,
        severity: str,
        title: str,
        message: str,
        action_prompt: str = "",
        category: str = "system",
    ) -> bool:
        with self._lock:
            if key in self._seen_keys or key in self._dismissed_keys:
                return False
            self._seen_keys.add(key)
            self._alerts.insert(0, {
                "id": uuid.uuid4().hex[:10],
                "key": key,
                "profile": profile,
                "severity": severity,
                "category": category,
                "title": title,
                "message": message,
                "action_prompt": action_prompt,
                "created_at": now_iso(),
                "dismissed": False,
            })
            # Cap memory list
            if len(self._alerts) > 80:
                self._alerts = self._alerts[:80]
            return True

    def push_external_alert(
        self,
        profile: str,
        title: str,
        message: str,
        severity: str = "info",
        category: str = "duet_task",
        action_prompt: str = "",
    ) -> None:
        key = f"{category}:{uuid.uuid4().hex[:8]}"
        self._add_alert(key, profile, severity, title, message, action_prompt, category=category)

    def _reminders_path(self, profile: str) -> Path:
        return self.base_dir / "profiles" / profile / "reminders.json"

    def list_reminders(self, profile: str) -> list[dict[str, Any]]:
        path = self._reminders_path(profile)
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_reminders(self, profile: str, items: list[dict[str, Any]]) -> None:
        path = self._reminders_path(profile)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

    def add_reminder(self, profile: str, text: str, due_at: str) -> dict[str, Any]:
        with self._lock:
            items = self.list_reminders(profile)
            item = {
                "id": uuid.uuid4().hex[:8],
                "profile": profile,
                "text": text.strip()[:220],
                "due_at": due_at.strip(),
                "notified": False,
                "created_at": now_iso(),
            }
            items.append(item)
            self._save_reminders(profile, items)
            return item

    def delete_reminder(self, profile: str, reminder_id: str) -> bool:
        with self._lock:
            items = self.list_reminders(profile)
            new_items = [it for it in items if it.get("id") != reminder_id]
            if len(new_items) == len(items):
                return False
            self._save_reminders(profile, new_items)
            return True

    def scan_now(self, initial: bool = False) -> dict[str, Any]:
        new_count = 0
        # 1. Incremental RAG sync for both profiles
        for prof in PROFILES:
            stats = self.rag.sync_profile(prof)
            if not initial and self._initialized and stats["updated"]:
                files_str = ", ".join(stats["updated"][:4])
                key = f"docs_update:{prof}:{files_str}:{int(time.time() // 30)}"
                if self._add_alert(
                    key, prof, "info",
                    f"Dokumen baru terindeks ({prof})",
                    f"File diperbarui di SQLite FTS5: {files_str}",
                    category="docs",
                ):
                    new_count += 1

        # 2. Low-stock CSV detection in office profile
        office_docs = self.base_dir / "profiles" / "office" / "docs"
        if office_docs.is_dir():
            for csv_path in sorted(office_docs.glob("*.csv")):
                try:
                    fieldnames, rows, _ = read_csv_rows(csv_path)
                    lower_map = {f.lower(): f for f in fieldnames}
                    stok_col = lower_map.get("stok") or lower_map.get("stock") or lower_map.get("qty")
                    min_col = lower_map.get("min_stok") or lower_map.get("min_stock") or lower_map.get("min") or lower_map.get("batas_min")
                    name_col = lower_map.get("nama_barang") or lower_map.get("nama") or lower_map.get("item") or fieldnames[0]
                    if not (stok_col and min_col):
                        continue
                    low_items: list[str] = []
                    for r in rows:
                        s_val = parse_number(r.get(stok_col))
                        m_val = parse_number(r.get(min_col))
                        if s_val is not None and m_val is not None and s_val <= m_val:
                            low_items.append(f"{r.get(name_col, '?')} ({fmt_number(s_val)}/{fmt_number(m_val)})")
                    if low_items:
                        sig = ",".join(sorted(low_items))
                        key = f"low_stock:{csv_path.name}:{sig}"
                        sample = "; ".join(low_items[:5])
                        if len(low_items) > 5:
                            sample += f"; +{len(low_items) - 5} lainnya"
                        if self._add_alert(
                            key,
                            "office",
                            "warning",
                            f"Stok menipis di {csv_path.name} ({len(low_items)} item)",
                            f"Perlu restock: {sample}.",
                            action_prompt=f"Cek barang stok menipis di {csv_path.name} dan buatkan draf PO restock HTML.",
                            category="low_stock",
                        ):
                            new_count += 1
                except Exception:
                    continue

        # 3. Check local offline reminders
        now_dt = datetime.datetime.now()
        for prof in PROFILES:
            with self._lock:
                items = self.list_reminders(prof)
                changed = False
                for it in items:
                    if it.get("notified"):
                        continue
                    due_raw = str(it.get("due_at", "")).replace("T", " ").strip()
                    due_dt = None
                    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                        try:
                            due_dt = datetime.datetime.strptime(due_raw, fmt)
                            break
                        except ValueError:
                            continue
                    if due_dt is not None and due_dt <= now_dt:
                        it["notified"] = True
                        changed = True
                        key = f"reminder:{prof}:{it['id']}"
                        if self._add_alert(
                            key, prof, "info",
                            "Pengingat Lokal",
                            str(it.get("text", "")),
                            action_prompt=str(it.get("text", "")),
                            category="reminder",
                        ):
                            new_count += 1
                if changed:
                    self._save_reminders(prof, items)

        self._initialized = True
        return {"ok": True, "new_alerts": new_count, "active_alerts": len(self.list_alerts())}

    def list_alerts(self, profile: str | None = None, include_dismissed: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            out = []
            for a in self._alerts:
                if not include_dismissed and a.get("dismissed"):
                    continue
                if profile and a.get("profile") != profile and a.get("category") != "duet_task":
                    continue
                out.append(dict(a))
            return out

    def dismiss_alert(self, alert_id: str) -> bool:
        with self._lock:
            for a in self._alerts:
                if a.get("id") == alert_id:
                    a["dismissed"] = True
                    self._dismissed_keys.add(a["key"])
                    return True
            return False


# ---------------------------------------------------------------------------
# 6. Duet Background Task Queue (Work-While-Talking)
# ---------------------------------------------------------------------------


class BackgroundTaskManager:
    def __init__(self, tools: LocalToolsEngine, watcher: ProactiveWatcher) -> None:
        self.tools = tools
        self.watcher = watcher
        self._q: queue.Queue[str] = queue.Queue()
        self._lock = threading.RLock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._worker = threading.Thread(target=self._run_worker, daemon=True)
        self._worker.start()

    def submit(self, profile: str, prompt: str, rag_enabled: bool = True) -> dict[str, Any]:
        tid = uuid.uuid4().hex[:8]
        task = {
            "id": tid,
            "profile": profile,
            "prompt": prompt.strip(),
            "rag_enabled": rag_enabled,
            "status": "queued",
            "created_at": now_iso(),
            "started_at": None,
            "finished_at": None,
            "answer": "",
            "tools": [],
            "saved_files": [],
            "error": "",
        }
        with self._lock:
            self._tasks[tid] = task
            self._order.insert(0, tid)
            if len(self._order) > 40:
                old_id = self._order.pop()
                self._tasks.pop(old_id, None)
        self._q.put(tid)
        return dict(task)

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(self._tasks[tid]) for tid in self._order if tid in self._tasks]

    def _run_worker(self) -> None:
        while True:
            tid = self._q.get()
            with self._lock:
                task = self._tasks.get(tid)
                if not task:
                    continue
                task["status"] = "running"
                task["started_at"] = now_iso()
                profile = task["profile"]
                prompt = task["prompt"]
                rag_enabled = task["rag_enabled"]
            try:
                res = self.tools.run_agent_turn(
                    profile=profile,
                    user_message=prompt,
                    rag_enabled=rag_enabled,
                    history=[],
                    priority="low",
                )
                with self._lock:
                    task["status"] = "done"
                    task["finished_at"] = now_iso()
                    task["answer"] = res["reply"]
                    task["tools"] = res["tools"]
                    task["saved_files"] = res["saved_files"]
                saved_note = ""
                if res["saved_files"]:
                    names = ", ".join(f["filename"] for f in res["saved_files"])
                    saved_note = f" File tersimpan: {names}."
                self.watcher.push_external_alert(
                    profile=profile,
                    title=f"Tugas Duet selesai (#{tid})",
                    message=f"\"{prompt[:70]}\" selesai.{saved_note}",
                    severity="success",
                    category="duet_task",
                )
            except Exception as exc:
                with self._lock:
                    task["status"] = "error"
                    task["finished_at"] = now_iso()
                    task["error"] = str(exc)
                self.watcher.push_external_alert(
                    profile=profile,
                    title=f"Tugas Duet gagal (#{tid})",
                    message=str(exc),
                    severity="warning",
                    category="duet_task",
                )


# ---------------------------------------------------------------------------
# 7. Async Voice Manager (Whisper STT + Piper TTS + Browser Fallback)
# ---------------------------------------------------------------------------


class VoiceManager:
    def __init__(self, platform_mgr: PlatformManager) -> None:
        self.plat = platform_mgr

    def status_dict(self) -> dict[str, Any]:
        w_bin = self.plat.find_binary("whisper")
        w_mod = self.plat.find_whisper_model()
        p_bin = self.plat.find_binary("piper")
        p_mod = self.plat.find_piper_model()
        return {
            "stt_ready": bool(w_bin and w_mod),
            "stt_binary": w_bin.name if w_bin else None,
            "stt_model": w_mod.name if w_mod else None,
            "tts_ready": bool(p_bin and p_mod),
            "tts_binary": p_bin.name if p_bin else None,
            "tts_model": p_mod.name if p_mod else None,
            "tts_fallback": "browser_speech_synthesis",
        }

    def transcribe_wav(self, wav_bytes: bytes) -> dict[str, Any]:
        w_bin = self.plat.find_binary("whisper")
        w_mod = self.plat.find_whisper_model()
        if not w_bin or not w_mod:
            return {
                "ok": False,
                "reason": "Whisper lokal belum dipasang.",
                "hint": f"Taruh whisper-cli di bin/{self.plat.platform_key}/ dan ggml-base.bin di models/whisper/.",
            }
        if not wav_bytes or len(wav_bytes) < 44:
            return {"ok": False, "reason": "Audio rekaman kosong atau terlalu pendek."}

        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "input.wav"
            wav_path.write_bytes(wav_bytes)
            cmd = [str(w_bin), "-m", str(w_mod), "-f", str(wav_path), "-l", "id", "--no-timestamps", "-nt"]
            kw: dict[str, Any] = {
                "capture_output": True,
                "text": True,
                "timeout": 60,
                "encoding": "utf-8",
                "errors": "replace",
                "cwd": str(w_bin.parent),
            }
            if self.plat.is_windows:
                kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.run(cmd, **kw)
                if proc.returncode != 0:
                    # Fallback flags for older whisper.cpp main binary
                    cmd_alt = [str(w_bin), "-m", str(w_mod), "-f", str(wav_path), "-l", "id", "-nt"]
                    proc = subprocess.run(cmd_alt, **kw)
                text = (proc.stdout or "").strip()
                text = re.sub(r"\[[^\]]*\]", "", text).strip()
                if not text:
                    return {"ok": False, "reason": "Tidak ada suara jelas yang terdeteksi."}
                return {"ok": True, "text": text}
            except Exception as exc:
                return {"ok": False, "reason": f"Gagal transkripsi Whisper: {exc}"}

    def synthesize_wav(self, text: str) -> tuple[bytes | None, str]:
        p_bin = self.plat.find_binary("piper")
        p_mod = self.plat.find_piper_model()
        if not p_bin or not p_mod:
            return None, "Piper TTS belum terpasang; menggunakan suara bawaan browser offline."
        clean = strip_markdown_for_speech(text)
        if not clean:
            return None, "Teks kosong untuk dibacakan."
        with tempfile.TemporaryDirectory() as td:
            out_wav = Path(td) / "reply.wav"
            cmd = [str(p_bin), "--model", str(p_mod), "--output_file", str(out_wav)]
            kw: dict[str, Any] = {
                "input": clean.encode("utf-8"),
                "capture_output": True,
                "timeout": 30,
                "cwd": str(p_bin.parent),
            }
            if self.plat.is_windows:
                kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.run(cmd, **kw)
                if proc.returncode == 0 and out_wav.is_file() and out_wav.stat().st_size > 44:
                    return out_wav.read_bytes(), ""
                return None, "Piper gagal menghasilkan audio; fallback ke suara browser."
            except Exception as exc:
                return None, f"Piper error ({exc}); fallback ke suara browser."


# ---------------------------------------------------------------------------
# 8. Offline Map Manager (SQLite MBTiles with TMS Y-flip)
# ---------------------------------------------------------------------------


class OfflineMapManager:
    def __init__(self, platform_mgr: PlatformManager) -> None:
        self.plat = platform_mgr

    @staticmethod
    def _detect_mime(data: bytes, fmt_hint: str = "png") -> str:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if data.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp"
        hint = (fmt_hint or "png").lower()
        if "webp" in hint:
            return "image/webp"
        if "jpg" in hint or "jpeg" in hint:
            return "image/jpeg"
        return "image/png"

    def info(self) -> dict[str, Any]:
        mb_path = self.plat.find_mbtiles()
        if mb_path is None:
            return {
                "available": False,
                "filename": None,
                "hint": "Taruh file peta raster SQLite (.mbtiles, disarankan zoom 0-14) ke folder maps/map.mbtiles.",
            }
        try:
            conn = sqlite3.connect(f"{mb_path.resolve().as_uri()}?mode=ro", uri=True, timeout=3.0)
            try:
                meta = {}
                try:
                    for k, v in conn.execute("SELECT name, value FROM metadata").fetchall():
                        meta[str(k)] = str(v)
                except sqlite3.OperationalError:
                    pass
                minz = int(meta.get("minzoom", 0) or 0)
                maxz = int(meta.get("maxzoom", 14) or 14)
                tile_count = conn.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]
                center = [106.8456, -6.2088, min(maxz, max(minz, 10))]
                if meta.get("center"):
                    parts = [p.strip() for p in meta["center"].split(",")]
                    if len(parts) >= 3:
                        center = [float(parts[0]), float(parts[1]), int(float(parts[2]))]
                elif meta.get("bounds"):
                    b = [float(p.strip()) for p in meta["bounds"].split(",")]
                    if len(b) == 4:
                        center = [(b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0, min(maxz, max(minz, 11))]
                return {
                    "available": True,
                    "filename": mb_path.name,
                    "name": meta.get("name", mb_path.stem),
                    "format": meta.get("format", "png"),
                    "minzoom": minz,
                    "maxzoom": maxz,
                    "bounds": meta.get("bounds"),
                    "center": center,
                    "tile_count": int(tile_count),
                    "size_mb": round(mb_path.stat().st_size / (1024 * 1024), 2),
                }
            finally:
                conn.close()
        except Exception as exc:
            return {
                "available": False,
                "filename": mb_path.name,
                "hint": f"File {mb_path.name} tidak bisa dibaca sebagai MBTiles: {exc}",
            }

    def get_tile(self, z: int, x: int, y: int) -> tuple[bytes, str] | None:
        mb_path = self.plat.find_mbtiles()
        if mb_path is None:
            return None
        if z < 0 or z > 22:
            return None
        limit = 1 << z
        if x < 0 or x >= limit or y < 0 or y >= limit:
            return None
        # Critical: MBTiles uses TMS Y coordinate (bottom-left origin), browser uses XYZ (top-left origin)
        tms_y = (limit - 1) - y
        try:
            conn = sqlite3.connect(f"{mb_path.resolve().as_uri()}?mode=ro", uri=True, timeout=3.0)
            try:
                row = conn.execute(
                    "SELECT tile_data FROM tiles WHERE zoom_level = ? AND tile_column = ? AND tile_row = ? LIMIT 1",
                    (z, x, tms_y),
                ).fetchone()
                if not row or not row[0]:
                    return None
                data = bytes(row[0])
                return data, self._detect_mime(data)
            finally:
                conn.close()
        except Exception:
            return None


# ---------------------------------------------------------------------------
# 8b. Option A Model Catalog & In-App Streaming Downloader (Zero-CDN in HTML)
# ---------------------------------------------------------------------------

MODEL_CATALOG: list[dict[str, Any]] = [
    {
        "id": "qwen25_0.5b",
        "kind": "llm",
        "name": "Qwen 2.5 0.5B Instruct",
        "tag": "Ultra Ringan (RAM 4 GB)",
        "size_label": "~0,40 GB",
        "desc": "Super ringan & instan (~0,8 GB aktif). Aman di perangkat RAM kecil atau CPU tua.",
        "files": [
            {
                "rel_path": "models/qwen2.5-0.5b-instruct-q4_k_m.gguf",
                "url": "https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf",
            }
        ],
    },
    {
        "id": "qwen25_1.5b",
        "kind": "llm",
        "name": "Qwen 2.5 1.5B Instruct",
        "tag": "Rekomendasi 8GB + Suara",
        "size_label": "~1,04 GB",
        "desc": "Cepat di CPU + hemat RAM (~1,6 GB aktif). Cocok untuk Daily Life, Office ringan, dan mode suara.",
        "files": [
            {
                "rel_path": "models/qwen2.5-1.5b-instruct-q4_k_m.gguf",
                "url": "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/main/qwen2.5-1.5b-instruct-q4_k_m.gguf",
            }
        ],
    },
    {
        "id": "qwen25_3b",
        "kind": "llm",
        "name": "Qwen 2.5 3B Instruct",
        "tag": "Seimbang (Office/Dokumen)",
        "size_label": "~1,96 GB",
        "desc": "Penalaran & draf surat/PO/rumus Excel lebih tajam (~2,8 GB aktif). Ideal untuk RAM 8–12 GB.",
        "files": [
            {
                "rel_path": "models/qwen2.5-3b-instruct-q4_k_m.gguf",
                "url": "https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf",
            }
        ],
    },
    {
        "id": "qwen25_7b",
        "kind": "llm",
        "name": "Qwen 2.5 7B Instruct",
        "tag": "Pro (RAM 16 GB+ / GPU)",
        "size_label": "~4,68 GB",
        "desc": "Kualitas terbaik untuk dokumen kompleks (~5,8 GB aktif). Disarankan RAM 16 GB+ atau GPU VRAM 6 GB+.",
        "files": [
            {
                "rel_path": "models/Qwen2.5-7B-Instruct-Q4_K_M.gguf",
                "url": "https://huggingface.co/bartowski/Qwen2.5-7B-Instruct-GGUF/resolve/main/Qwen2.5-7B-Instruct-Q4_K_M.gguf",
            }
        ],
    },
    {
        "id": "whisper_base",
        "kind": "stt",
        "name": "Whisper Base Q5_1",
        "tag": "Suara → Teks (Mic Offline)",
        "size_label": "~57 MB",
        "desc": "Transkripsi tombol Mic 100% offline dengan akurasi Bahasa Indonesia yang jauh lebih baik dari tiny.",
        "files": [
            {
                "rel_path": "models/whisper/ggml-base-q5_1.bin",
                "url": "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base-q5_1.bin",
            }
        ],
    },
    {
        "id": "piper_id",
        "kind": "tts",
        "name": "Piper Suara Indonesia",
        "tag": "Teks → Suara (Offline TTS)",
        "size_label": "~60 MB",
        "desc": "Suara Bahasa Indonesia natural offline (model news_tts medium). Tanpa ini tetap fallback ke suara browser.",
        "files": [
            {
                "rel_path": "models/piper/id_ID-news_tts-medium.onnx",
                "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/id/id_ID/news_tts/medium/id_ID-news_tts-medium.onnx",
            },
            {
                "rel_path": "models/piper/id_ID-news_tts-medium.onnx.json",
                "url": "https://huggingface.co/rhasspy/piper-voices/resolve/main/id/id_ID/news_tts/medium/id_ID-news_tts-medium.onnx.json",
            },
        ],
    },
]


class ModelDownloadManager:
    def __init__(self, base_dir: Path, plat: PlatformManager, on_llm_ready: Any = None) -> None:
        self.base_dir = base_dir
        self.plat = plat
        self.on_llm_ready = on_llm_ready
        self._lock = threading.RLock()
        self._downloads: dict[str, dict[str, Any]] = {}
        self._cancel_flags: dict[str, threading.Event] = {}

    def _entry_by_id(self, model_id: str) -> dict[str, Any] | None:
        for e in MODEL_CATALOG:
            if e["id"] == model_id:
                return e
        return None

    def catalog_status(self, active_profile: str) -> dict[str, Any]:
        active_model_path = self.plat.find_model(active_profile)
        active_model_name = active_model_path.name if active_model_path else None
        items = []
        with self._lock:
            for e in MODEL_CATALOG:
                all_present = True
                total_size = 0
                primary_name = Path(e["files"][0]["rel_path"]).name
                for f in e["files"]:
                    fp = self.base_dir / f["rel_path"]
                    if fp.is_file() and fp.stat().st_size > 0:
                        total_size += int(fp.stat().st_size)
                    else:
                        all_present = False
                dl = dict(self._downloads.get(e["id"], {
                    "state": "done" if all_present else "idle",
                    "downloaded_bytes": total_size if all_present else 0,
                    "total_bytes": total_size if all_present else 0,
                    "percent": 100.0 if all_present else 0.0,
                    "speed_mbps": 0.0,
                    "error": "",
                }))
                if all_present and dl.get("state") in {"idle", "cancelled"}:
                    dl["state"] = "done"
                    dl["percent"] = 100.0
                items.append({
                    "id": e["id"],
                    "kind": e["kind"],
                    "name": e["name"],
                    "tag": e["tag"],
                    "size_label": e["size_label"],
                    "desc": e["desc"],
                    "filename": primary_name,
                    "installed": all_present,
                    "installed_mb": round(total_size / (1024 * 1024), 1) if all_present else 0.0,
                    "active": (e["kind"] == "llm" and active_model_name == primary_name),
                    "download": dl,
                })
        engines = {
            "llama": bool(self.plat.find_binary("llama")),
            "whisper": bool(self.plat.find_binary("whisper")),
            "piper": bool(self.plat.find_binary("piper")),
        }
        return {
            "ok": True,
            "active_model": active_model_name,
            "installed_llms": self.plat.list_installed_llms(),
            "engines": engines,
            "platform": self.plat.platform_key,
            "catalog": items,
        }

    def start_download(self, model_id: str) -> dict[str, Any]:
        entry = self._entry_by_id(model_id)
        if not entry:
            return {"ok": False, "error": f"Model '{model_id}' tidak ada di katalog."}
        with self._lock:
            cur = self._downloads.get(model_id)
            if cur and cur.get("state") == "downloading":
                return {"ok": True, "already_running": True, "download": dict(cur)}
            cancel_ev = threading.Event()
            self._cancel_flags[model_id] = cancel_ev
            self._downloads[model_id] = {
                "state": "downloading",
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "percent": 0.0,
                "speed_mbps": 0.0,
                "error": "",
            }
        t = threading.Thread(target=self._download_worker, args=(entry, cancel_ev), daemon=True)
        t.start()
        return {"ok": True, "id": model_id, "state": "downloading"}

    def cancel_download(self, model_id: str) -> dict[str, Any]:
        with self._lock:
            ev = self._cancel_flags.get(model_id)
            if ev:
                ev.set()
            cur = self._downloads.get(model_id)
            if cur and cur.get("state") == "downloading":
                cur["state"] = "cancelled"
        return {"ok": True, "id": model_id}

    def _download_worker(self, entry: dict[str, Any], cancel_ev: threading.Event) -> None:
        mid = entry["id"]
        files = entry["files"]
        try:
            # Calculate total bytes across files lazily
            completed_bytes = 0
            known_total = 0
            started_at = time.monotonic()

            for f in files:
                if cancel_ev.is_set():
                    raise InterruptedError("Unduhan dibatalkan.")
                dst = self.base_dir / f["rel_path"]
                dst.parent.mkdir(parents=True, exist_ok=True)
                part = dst.with_suffix(dst.suffix + ".part")
                req = urllib.request.Request(f["url"], headers={"User-Agent": "KitaPelita/1.0"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    cl_header = resp.headers.get("Content-Length")
                    file_total = int(cl_header) if cl_header and cl_header.isdigit() else 0
                    known_total += file_total
                    with open(part, "wb") as out:
                        while True:
                            if cancel_ev.is_set():
                                raise InterruptedError("Unduhan dibatalkan.")
                            chunk = resp.read(256 * 1024)
                            if not chunk:
                                break
                            out.write(chunk)
                            completed_bytes += len(chunk)
                            elapsed = max(0.1, time.monotonic() - started_at)
                            speed = (completed_bytes / (1024 * 1024)) / elapsed
                            pct = (completed_bytes / known_total * 100.0) if known_total > 0 else 0.0
                            with self._lock:
                                self._downloads[mid] = {
                                    "state": "downloading",
                                    "downloaded_bytes": completed_bytes,
                                    "total_bytes": known_total,
                                    "percent": round(min(99.9, pct), 1),
                                    "speed_mbps": round(speed, 2),
                                    "error": "",
                                }
                # Atomic replace after successful download
                if dst.exists():
                    dst.unlink()
                part.replace(dst)

            # Set active LLM model automatically when downloaded
            if entry["kind"] == "llm":
                primary_name = Path(files[0]["rel_path"]).name
                self.plat.set_active_model(primary_name)
                if callable(self.on_llm_ready):
                    self.on_llm_ready(primary_name)

            with self._lock:
                self._downloads[mid] = {
                    "state": "done",
                    "downloaded_bytes": completed_bytes,
                    "total_bytes": completed_bytes,
                    "percent": 100.0,
                    "speed_mbps": 0.0,
                    "error": "",
                }
        except InterruptedError:
            for f in files:
                (self.base_dir / f["rel_path"]).with_suffix(Path(f["rel_path"]).suffix + ".part").unlink(missing_ok=True)
            with self._lock:
                self._downloads[mid] = {
                    "state": "cancelled",
                    "downloaded_bytes": 0,
                    "total_bytes": 0,
                    "percent": 0.0,
                    "speed_mbps": 0.0,
                    "error": "Dibatalkan oleh pengguna.",
                }
        except Exception as exc:
            for f in files:
                (self.base_dir / f["rel_path"]).with_suffix(Path(f["rel_path"]).suffix + ".part").unlink(missing_ok=True)
            with self._lock:
                self._downloads[mid] = {
                    "state": "error",
                    "downloaded_bytes": 0,
                    "total_bytes": 0,
                    "percent": 0.0,
                    "speed_mbps": 0.0,
                    "error": str(exc),
                }


# ---------------------------------------------------------------------------
# 8b. Repo Auto-Updater & Offline Changelog
# ---------------------------------------------------------------------------


class UpdateManager:
    """Checks GitHub commits/zipball for updates and reads local CHANGELOG.md (100% stdlib)."""

    SAFE_ROOT_FILES = {
        "app.py",
        "setup_everydai.py",
        "init_portable.py",
        "README.md",
        "CHANGELOG.md",
        "VERSION",
        "run.sh",
        "run_daily_life.bat",
        "run_office.bat",
        ".gitignore",
    }
    SAFE_DIRS = {"assets", "docs", "tests", "installer"}

    def __init__(self, base_dir: Path, on_updated: Any = None) -> None:
        self.base_dir = base_dir
        self.on_updated = on_updated
        self.repo = os.environ.get("EVERYDAI_UPDATE_REPO", DEFAULT_UPDATE_REPO).strip() or DEFAULT_UPDATE_REPO
        self.branch = os.environ.get("EVERYDAI_UPDATE_BRANCH", DEFAULT_UPDATE_BRANCH).strip() or DEFAULT_UPDATE_BRANCH
        self.api_base = os.environ.get("EVERYDAI_GITHUB_API_BASE", "https://api.github.com").strip().rstrip("/")
        self.state_path = MODELS_DIR / "update_state.json"
        self._lock = threading.Lock()
        self.needs_restart = False
        self._state: dict[str, Any] = self._load_state()

    def current_version(self) -> str:
        vfile = self.base_dir / "VERSION"
        try:
            if vfile.is_file():
                txt = vfile.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    return txt
        except OSError:
            pass
        return APP_VERSION

    def _load_state(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            "installed_sha": "",
            "installed_version": self.current_version(),
            "last_checked_at": "",
            "latest_sha": "",
            "latest_message": "",
            "latest_date": "",
            "recent_commits": [],
            "update_available": False,
            "offline": False,
            "error": "",
        }
        try:
            if self.state_path.is_file():
                raw = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    base.update(raw)
        except Exception:
            pass
        base["installed_version"] = self.current_version()
        return base

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _gh_get_json(self, path: str, timeout: float = 6.0) -> Any:
        url = f"{self.api_base}{path}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "KitaPelita-Updater/1.0",
                "Accept": "application/vnd.github+json",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    def status_payload(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._state)
        st["ok"] = True
        st["version"] = self.current_version()
        st["repo"] = self.repo
        st["branch"] = self.branch
        st["needs_restart"] = self.needs_restart
        return st

    def changelog_payload(self) -> dict[str, Any]:
        cfile = self.base_dir / "CHANGELOG.md"
        md = ""
        if cfile.is_file():
            try:
                md = cfile.read_text(encoding="utf-8", errors="replace")
            except OSError:
                md = ""
        sections: list[dict[str, Any]] = []
        cur: dict[str, Any] | None = None
        for line in md.splitlines():
            s = line.strip()
            if s.startswith("## "):
                if cur is not None:
                    sections.append(cur)
                cur = {"title": s[3:].strip(), "items": []}
            elif s.startswith("- ") and cur is not None:
                cur["items"].append(s[2:].strip())
        if cur is not None:
            sections.append(cur)
        with self._lock:
            recent = list(self._state.get("recent_commits") or [])
        return {
            "ok": True,
            "version": self.current_version(),
            "markdown": md,
            "sections": sections,
            "recent_commits": recent,
        }

    def check_update(self, timeout: float = 6.0) -> dict[str, Any]:
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            head = self._gh_get_json(f"/repos/{self.repo}/commits/{self.branch}", timeout=timeout)
            sha = str(head.get("sha") or "")
            cinfo = head.get("commit") or {}
            msg = str(cinfo.get("message") or "").splitlines()[0].strip() if cinfo.get("message") else ""
            cdate = str(((cinfo.get("committer") or {}).get("date")) or ((cinfo.get("author") or {}).get("date")) or "")[:10]

            recent: list[dict[str, str]] = []
            try:
                commits = self._gh_get_json(f"/repos/{self.repo}/commits?per_page=5&sha={self.branch}", timeout=timeout)
                if isinstance(commits, list):
                    for item in commits[:5]:
                        ci = item.get("commit") or {}
                        cmsg = str(ci.get("message") or "").splitlines()[0].strip() if ci.get("message") else ""
                        cd = str(((ci.get("committer") or {}).get("date")) or "")[:10]
                        recent.append({
                            "sha": str(item.get("sha") or "")[:7],
                            "message": cmsg,
                            "date": cd,
                        })
            except Exception:
                if sha:
                    recent = [{"sha": sha[:7], "message": msg, "date": cdate}]

            with self._lock:
                installed = str(self._state.get("installed_sha") or "")
                avail = bool(sha and (not installed or sha != installed))
                self._state.update({
                    "last_checked_at": now,
                    "latest_sha": sha,
                    "latest_message": msg,
                    "latest_date": cdate,
                    "recent_commits": recent,
                    "update_available": avail,
                    "offline": False,
                    "error": "",
                })
                self._save_state()
            return self.status_payload()
        except Exception as exc:
            with self._lock:
                self._state.update({
                    "last_checked_at": now,
                    "offline": True,
                    "error": str(exc),
                })
                self._save_state()
            return self.status_payload()

    def install_update(self, timeout: float = 60.0) -> dict[str, Any]:
        st = self.check_update(timeout=min(timeout, 8.0))
        if st.get("offline") or not st.get("latest_sha"):
            return {
                "ok": False,
                "error": "Tidak bisa terhubung ke GitHub. Pastikan internet aktif lalu coba lagi.",
                "status": st,
            }
        target_sha = str(st["latest_sha"])
        zip_url = f"{self.api_base}/repos/{self.repo}/zipball/{self.branch}"
        tmp_dir = Path(tempfile.mkdtemp(prefix="everydai_upd_"))
        zip_path = tmp_dir / "repo.zip"
        updated_files: list[str] = []
        try:
            req = urllib.request.Request(zip_url, headers={"User-Agent": "KitaPelita-Updater/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp, open(zip_path, "wb") as out:
                shutil.copyfileobj(resp, out)

            extract_dir = tmp_dir / "extracted"
            extract_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)

            roots = [p for p in extract_dir.iterdir() if p.is_dir()]
            src_root = roots[0] if roots else extract_dir

            for fname in self.SAFE_ROOT_FILES:
                src = src_root / fname
                if src.is_file():
                    dst = self.base_dir / fname
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    updated_files.append(fname)

            for dname in self.SAFE_DIRS:
                src_dir = src_root / dname
                if not src_dir.is_dir():
                    continue
                for src in src_dir.rglob("*"):
                    if not src.is_file():
                        continue
                    rel = src.relative_to(src_root)
                    if "__pycache__" in rel.parts:
                        continue
                    dst = self.base_dir / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    updated_files.append(str(rel).replace("\\", "/"))

            # Preserve user docs in profiles/*/docs/: only add new files, never overwrite existing
            src_profiles = src_root / "profiles"
            if src_profiles.is_dir():
                for pdir in src_profiles.iterdir():
                    if not pdir.is_dir():
                        continue
                    sys_src = pdir / "system.txt"
                    if sys_src.is_file():
                        sys_dst = self.base_dir / "profiles" / pdir.name / "system.txt"
                        sys_dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(sys_src, sys_dst)
                        updated_files.append(f"profiles/{pdir.name}/system.txt")
                    docs_src = pdir / "docs"
                    if docs_src.is_dir():
                        for doc in docs_src.rglob("*"):
                            if doc.is_file():
                                rel_doc = doc.relative_to(src_root)
                                dst_doc = self.base_dir / rel_doc
                                if not dst_doc.exists():
                                    dst_doc.parent.mkdir(parents=True, exist_ok=True)
                                    shutil.copy2(doc, dst_doc)
                                    updated_files.append(str(rel_doc).replace("\\", "/"))

            new_ver = self.current_version()
            with self._lock:
                self.needs_restart = True
                self._state.update({
                    "installed_sha": target_sha,
                    "installed_version": new_ver,
                    "update_available": False,
                    "offline": False,
                    "error": "",
                })
                self._save_state()

            if callable(self.on_updated):
                try:
                    self.on_updated()
                except Exception:
                    pass

            return {
                "ok": True,
                "updated_files": len(updated_files),
                "installed_version": new_ver,
                "installed_sha": target_sha[:7],
                "needs_restart": True,
                "status": self.status_payload(),
            }
        except Exception as exc:
            return {"ok": False, "error": f"Gagal install update: {exc}", "status": self.status_payload()}
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 9. Application State Container
# ---------------------------------------------------------------------------


class AgentApp:
    def __init__(
        self,
        initial_profile: str,
        llm_port: int,
        ctx_size: int,
        mock_llm: bool,
        backend_mode: str = "",
        ollama_url: str = "",
        ollama_model: str = "",
    ) -> None:
        self.platform = PlatformManager(BASE_DIR)
        self.rag = LocalRAGIndexer(BASE_DIR)
        self.llm = LlamaServerManager(
            self.platform,
            llm_port=llm_port,
            ctx_size=ctx_size,
            mock_llm=mock_llm,
            backend_mode=backend_mode,
            ollama_url=ollama_url,
            ollama_model=ollama_model,
        )
        self.memory = MemoryStore(BASE_DIR)
        self.tools = LocalToolsEngine(BASE_DIR, self.rag, self.llm, self.memory)
        self.watcher = ProactiveWatcher(BASE_DIR, self.rag, interval_sec=20)
        self.tasks = BackgroundTaskManager(self.tools, self.watcher)
        self.voice = VoiceManager(self.platform)
        self.maps = OfflineMapManager(self.platform)
        self.models = ModelDownloadManager(BASE_DIR, self.platform, on_llm_ready=self._on_llm_downloaded)
        self.updater = UpdateManager(BASE_DIR, on_updated=self._sync_all_rag)

        self._profile_lock = threading.RLock()
        self.active_profile = initial_profile if initial_profile in PROFILES else DEFAULT_PROFILE

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        for p in PROFILES:
            (PROFILES_DIR / p / "docs").mkdir(parents=True, exist_ok=True)

        self.llm.ensure_profile(self.active_profile)
        self.watcher.start()

    def _sync_all_rag(self) -> None:
        for p in PROFILES:
            try:
                self.rag.sync_profile(p)
            except Exception:
                pass

    def _on_llm_downloaded(self, filename: str) -> None:
        self.watcher.push_external_alert(
            profile=self.active_profile,
            title=f"Model {filename} siap dipakai!",
            message="Unduhan selesai. Mesin AI sedang dimuat otomatis.",
            severity="success",
            category="docs",
        )
        self.llm.ensure_profile(self.active_profile)

    def _on_ollama_pulled(self, model_name: str) -> None:
        self.platform.save_backend_config({"backend": "ollama", "ollama_model": model_name})
        self.llm.apply_config(backend_mode=self.llm.backend_mode, ollama_model=model_name)
        self.watcher.push_external_alert(
            profile=self.active_profile,
            title=f"Model Ollama {model_name} siap!",
            message="Model berhasil diunduh dan diaktifkan otomatis.",
            severity="success",
            category="docs",
        )
        self.llm.ensure_profile(self.active_profile)

    def models_status(self) -> dict[str, Any]:
        payload = self.models.catalog_status(self.active_profile)
        payload["backend_mode"] = self.llm.backend_mode
        payload["active_backend"] = self.llm.active_backend
        payload["ollama"] = self.llm.ollama.status_payload(
            active_model=(self.llm.active_ollama_model if self.llm.active_backend == "ollama" else None)
        )
        payload["engines"]["ollama"] = payload["ollama"]["reachable"]
        payload["engines"]["ollama_cli"] = payload["ollama"]["cli_found"]
        payload["device"] = self.platform.device_check()
        return payload

    def apply_backend_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        saved = self.platform.save_backend_config(updates)
        keep_url = str(updates["ollama_url"]) if updates.get("ollama_url") else self.llm.ollama.base_url
        self.llm.apply_config(
            backend_mode=saved["backend"],
            ollama_url=keep_url,
            ollama_model=saved["ollama_model"],
        )
        llm_status = self.llm.ensure_profile(self.active_profile)
        return {"ok": True, "config": saved, "llm": llm_status, "models": self.models_status()}

    def pull_ollama_model(self, model_name: str) -> dict[str, Any]:
        if not self.llm.ollama.is_reachable(timeout=0.8):
            self.llm.ollama.ensure_running(wait_sec=4.0)
        return self.llm.ollama.start_pull(model_name, on_complete=self._on_ollama_pulled)

    def select_model(self, filename: str) -> dict[str, Any]:
        target = self.platform.set_active_model(filename)
        llm_status = self.llm.ensure_profile(self.active_profile)
        return {"ok": True, "active_model": target.name, "llm": llm_status}

    def switch_profile(self, profile: str) -> dict[str, Any]:
        if profile not in PROFILES:
            raise ValueError(f"Profil '{profile}' tidak dikenal.")
        with self._profile_lock:
            self.active_profile = profile
        llm_status = self.llm.ensure_profile(profile)
        rag_stats = self.rag.sync_profile(profile)
        return {
            "ok": True,
            "profile": profile,
            "profile_info": PROFILES[profile],
            "llm": llm_status,
            "rag": rag_stats,
        }

    def status(self) -> dict[str, Any]:
        with self._profile_lock:
            prof = self.active_profile
        alerts = self.watcher.list_alerts(include_dismissed=False)
        active_tasks = [t for t in self.tasks.list_tasks() if t["status"] in {"queued", "running"}]
        return {
            "ok": True,
            "brand": "KitaPelita",
            "profile": prof,
            "profiles": PROFILES,
            "platform": self.platform.platform_key,
            "cpu_count": self.platform.cpu_count,
            "safe_threads": self.platform.safe_threads,
            "device": self.platform.device_check(),
            "llm": self.llm.status_dict(),
            "voice": self.voice.status_dict(),
            "map": self.maps.info(),
            "installed_llms": self.platform.list_installed_llms(),
            "rag": {
                "docs": self.rag.list_docs(prof),
            },
            "alert_count": len(alerts),
            "active_task_count": len(active_tasks),
            "memory": self.memory.summary(),
            "update": self.updater.status_payload(),
        }

    def list_output_files(self) -> list[dict[str, Any]]:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        out = []
        for p in sorted(OUTPUT_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.is_file() and p.name != ".gitkeep":
                st = p.stat()
                out.append({
                    "filename": p.name,
                    "size": int(st.st_size),
                    "format": p.suffix.lower().lstrip("."),
                    "mtime": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                    "url": f"/output/{urllib.parse.quote(p.name)}",
                })
        return out


# ---------------------------------------------------------------------------
# 10. Embedded Zero-CDN Responsive Web UI (Desktop Windows + Samsung Mobile)
# ---------------------------------------------------------------------------

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="id" data-theme="light">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, viewport-fit=cover">
<title>KitaPelita — Offline AI Assistant</title>
<style>
  :root, [data-theme="light"] {
    --shell: #ffffff;
    --bg: rgba(255, 255, 255, 0.72);
    --sidebar: rgba(255, 255, 255, 0.80);
    --surface: rgba(255, 255, 255, 0.90);
    --surface-2: rgba(246, 247, 251, 0.85);
    --surface-hover: #eef0f6;
    --user-bubble: #f1f2f7;
    --code-bg: #141311;
    --text: #141311;
    --text-2: #42403c;
    --muted: #6c6a66;
    --border: rgba(20, 19, 17, 0.08);
    --border-strong: rgba(20, 19, 17, 0.14);
    --shadow: 0 1px 2px rgba(20, 19, 17, 0.03), 0 16px 36px -22px rgba(67, 56, 202, 0.16);
    --shadow-pill: 0 2px 6px rgba(20, 19, 17, 0.04), 0 14px 30px -16px rgba(67, 56, 202, 0.16);
    --accent: #7c3a52;
    --accent-hover: #652d42;
    --accent-soft: rgba(124, 58, 82, 0.10);
    --accent-border: rgba(124, 58, 82, 0.36);
    --wing-daily: #0f766e;
    --wing-office: #4338ca;
    --amber: #4338ca;
    --amber-soft: rgba(67, 56, 202, 0.10);
    --danger: #be123c;
    --send-bg: #141311;
    --send-fg: #ffffff;
    --backdrop: rgba(20, 19, 17, 0.28);
  }
  [data-theme="dark"] {
    --shell: #121216;
    --bg: rgba(24, 23, 28, 0.82);
    --sidebar: rgba(18, 18, 22, 0.90);
    --surface: rgba(34, 32, 39, 0.90);
    --surface-2: rgba(29, 27, 34, 0.85);
    --surface-hover: #2d2a35;
    --user-bubble: #2a2733;
    --code-bg: #0c0c10;
    --text: #ffffff;
    --text-2: #d0cdd8;
    --muted: #938fa0;
    --border: rgba(255, 255, 255, 0.09);
    --border-strong: rgba(255, 255, 255, 0.16);
    --shadow: 0 6px 26px rgba(0, 0, 0, 0.40);
    --shadow-pill: 0 8px 30px rgba(0, 0, 0, 0.46);
    --accent: #e87a90;
    --accent-hover: #f090a3;
    --accent-soft: rgba(232, 122, 144, 0.16);
    --accent-border: rgba(232, 122, 144, 0.48);
    --wing-daily: #2dd4bf;
    --wing-office: #818cf8;
    --amber: #818cf8;
    --amber-soft: rgba(129, 140, 248, 0.14);
    --danger: #fb7185;
    --send-bg: #ffffff;
    --send-fg: #141311;
    --backdrop: rgba(0, 0, 0, 0.58);
  }

  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    height: 100%;
    width: 100%;
    overflow: hidden;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    font-size: 14.5px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }

  button, input, textarea { font-family: inherit; color: inherit; }
  button { cursor: pointer; background: none; border: none; }
  svg.ico { width: 17px; height: 17px; stroke: currentColor; stroke-width: 1.85; stroke-linecap: round; stroke-linejoin: round; fill: none; flex-shrink: 0; }
  svg.ico-sm { width: 14px; height: 14px; stroke-width: 2; }

  /* Subtle scrollbars */
  ::-webkit-scrollbar { width: 7px; height: 7px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: var(--border-strong); border-radius: 99px; }
  ::-webkit-scrollbar-thumb:hover { background: var(--muted); }

  /* Shell Layout */
  .app {
    display: flex;
    height: 100vh;
    height: 100dvh;
    width: 100%;
    overflow: hidden;
    position: relative;
  }

  /* Sidebar */
  .sidebar {
    width: 260px;
    flex-shrink: 0;
    background: var(--sidebar);
    border-right: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    transition: width 0.2s ease, transform 0.22s ease;
    z-index: 30;
    overflow: hidden;
  }
  .sidebar.collapsed { width: 0; border-right: none; }
  .sb-inner {
    width: 260px;
    height: 100%;
    display: flex;
    flex-direction: column;
    padding: 10px 10px 12px;
    gap: 6px;
  }
  .sb-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 4px 6px 8px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 9px;
    font-weight: 650;
    font-size: 15.5px;
    letter-spacing: -0.015em;
    color: var(--text);
  }
  .brand-mark {
    width: 26px;
    height: 26px;
    border-radius: 8px;
    background: transparent;
    display: grid;
    place-items: center;
    color: #fff;
    flex-shrink: 0;
  }
  .icon-btn {
    width: 34px;
    height: 34px;
    border-radius: 9px;
    display: grid;
    place-items: center;
    color: var(--text-2);
    transition: background 0.14s, color 0.14s;
  }
  .icon-btn:hover { background: var(--surface-hover); color: var(--text); }

  .new-chat-btn {
    width: 100%;
    display: flex;
    align-items: center;
    gap: 9px;
    padding: 9px 11px;
    border-radius: 10px;
    border: 1px solid var(--border);
    background: transparent;
    color: var(--text);
    font-size: 13.5px;
    font-weight: 500;
    transition: background 0.14s, border-color 0.14s;
  }
  .new-chat-btn:hover { background: var(--surface); border-color: var(--border-strong); }

  /* Mode Switcher in Sidebar */
  .mode-switch {
    display: grid;
    grid-template-columns: 1fr 1fr;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 3px;
    gap: 3px;
    margin: 4px 0 6px;
  }
  .mode-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    padding: 6px 6px;
    border-radius: 7px;
    font-size: 12.5px;
    font-weight: 550;
    color: var(--muted);
    transition: all 0.15s;
  }
  .mode-btn:hover { color: var(--text); }
  .mode-btn.active {
    background: var(--surface);
    color: var(--text);
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.22);
  }
  .mode-dot { width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0; }
  .mode-dot.daily { background: var(--wing-daily); }
  .mode-dot.office { background: var(--wing-office); }

  .sb-nav { display: flex; flex-direction: column; gap: 2px; margin-bottom: 8px; }
  .nav-item {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 8px 10px;
    border-radius: 9px;
    font-size: 13.5px;
    color: var(--text-2);
    font-weight: 480;
    transition: background 0.14s, color 0.14s;
    text-align: left;
  }
  .nav-item:hover { background: var(--surface); color: var(--text); }
  .nav-item.active { background: var(--surface); color: var(--text); font-weight: 560; }
  .nav-badge {
    margin-left: auto;
    font-size: 11px;
    font-weight: 650;
    padding: 1px 7px;
    border-radius: 99px;
    background: var(--amber-soft);
    color: var(--amber);
  }

  .sb-section-label {
    font-size: 11px;
    font-weight: 600;
    color: var(--muted);
    padding: 8px 10px 4px;
    letter-spacing: 0.03em;
    text-transform: uppercase;
  }
  .sb-history {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding-right: 2px;
  }
  .hist-item {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 7px 9px;
    border-radius: 8px;
    font-size: 13px;
    color: var(--text-2);
    transition: background 0.12s;
  }
  .hist-item:hover, .hist-item.active { background: var(--surface); color: var(--text); }
  .hist-title {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    text-align: left;
  }
  .hist-del {
    opacity: 0;
    color: var(--muted);
    padding: 2px 4px;
    border-radius: 5px;
    font-size: 14px;
    line-height: 1;
  }
  .hist-item:hover .hist-del { opacity: 1; }
  .hist-del:hover { color: var(--danger); background: var(--surface-hover); }
  .hist-empty { font-size: 12px; color: var(--muted); padding: 6px 10px; }

  .sb-footer {
    border-top: 1px solid var(--border);
    padding-top: 9px;
    margin-top: 4px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .status-card {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 8px 10px;
    border-radius: 9px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    text-align: left;
    transition: background 0.14s, border-color 0.14s;
  }
  .status-card:hover { background: var(--surface); border-color: var(--border-strong); }
  .s-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); flex-shrink: 0; }
  .s-dot.ok { background: var(--wing-daily); }
  .s-dot.warn { background: var(--accent); }
  .s-dot.err { background: #ef4444; }
  .s-info { flex: 1; min-width: 0; }
  .s-title { font-size: 12.5px; font-weight: 560; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .s-sub { font-size: 11px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .sb-foot-actions { display: flex; justify-content: space-between; align-items: center; padding: 0 2px; }
  .foot-chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--text-2);
    padding: 5px 8px;
    border-radius: 8px;
  }
  .foot-chip:hover { background: var(--surface); color: var(--text); }
  .foot-chip.danger:hover { color: var(--danger); }

  .drawer-backdrop {
    display: none;
    position: fixed;
    inset: 0;
    background: var(--backdrop);
    z-index: 25;
  }
  .drawer-backdrop.open { display: block; }

  /* Main Area */
  .main {
    flex: 1;
    min-width: 0;
    height: 100%;
    display: flex;
    flex-direction: column;
    background: var(--bg);
    position: relative;
  }

  .topbar {
    height: 52px;
    flex-shrink: 0;
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 14px;
    border-bottom: 1px solid transparent;
    gap: 10px;
  }
  .topbar.lined { border-bottom-color: var(--border); }
  .tb-left { display: flex; align-items: center; gap: 6px; min-width: 0; }
  .tb-title-pill {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 6px 10px;
    border-radius: 9px;
    font-size: 14.5px;
    font-weight: 600;
    color: var(--text);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .tb-title-pill:hover { background: var(--surface); }
  .tb-sub { font-size: 12.5px; font-weight: 450; color: var(--muted); }
  .tb-right { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
  .pill-btn {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 5px 11px;
    border-radius: 99px;
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--text-2);
    font-size: 12px;
    font-weight: 550;
    transition: all 0.14s;
  }
  .pill-btn:hover { background: var(--surface-hover); color: var(--text); }
  .pill-btn.active { border-color: var(--accent); color: var(--accent); background: var(--accent-soft); }

  /* Views */
  .view { display: none; flex: 1; min-height: 0; flex-direction: column; overflow: hidden; }
  .view.active { display: flex; }

  /* Chat View */
  .chat-scroll {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: 12px 16px 24px;
    display: flex;
    flex-direction: column;
  }
  .welcome {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    max-width: 720px;
    width: 100%;
    margin: 0 auto;
    padding: 16px 0 32px;
    text-align: center;
  }
  .welcome-mark {
    width: 44px;
    height: 44px;
    border-radius: 14px;
    background: transparent;
    display: grid;
    place-items: center;
    color: #fff;
    margin-bottom: 16px;
    box-shadow: none;
  }
  .welcome h2 {
    font-size: 27px;
    font-weight: 600;
    letter-spacing: -0.025em;
    color: var(--text);
    margin-bottom: 6px;
  }
  .welcome p.sub {
    font-size: 14px;
    color: var(--muted);
    margin-bottom: 22px;
  }

  /* Setup Banner when no model installed */
  .setup-banner {
    width: 100%;
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: 16px;
    padding: 14px 16px;
    margin-bottom: 20px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    text-align: left;
    flex-wrap: wrap;
  }
  .setup-banner strong { display: block; font-size: 13.5px; color: var(--text); margin-bottom: 2px; }
  .setup-banner span { font-size: 12.5px; color: var(--text-2); }
  .setup-progress { width: 100%; height: 6px; border-radius: 99px; background: var(--bg); overflow: hidden; margin-top: 8px; display: none; }
  .setup-progress-fill { height: 100%; width: 0%; background: var(--accent); transition: width 0.25s ease; }

  .suggest-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
    width: 100%;
  }
  .suggest-card {
    background: transparent;
    border: 1px solid var(--border);
    border-radius: 14px;
    padding: 14px 15px;
    text-align: left;
    display: flex;
    flex-direction: column;
    gap: 4px;
    transition: background 0.14s, border-color 0.14s, transform 0.12s;
  }
  .suggest-card:hover { background: var(--surface); border-color: var(--border-strong); transform: translateY(-1px); }
  .suggest-card .sc-title { font-size: 13.5px; font-weight: 560; color: var(--text); }
  .suggest-card .sc-sub { font-size: 12.5px; color: var(--muted); line-height: 1.38; }

  /* Conversation Thread */
  .thread {
    max-width: 780px;
    width: 100%;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
    gap: 22px;
    padding-top: 8px;
  }
  .turn-user {
    display: flex;
    justify-content: flex-end;
  }
  .user-bubble {
    max-width: 78%;
    background: var(--user-bubble);
    color: var(--text);
    padding: 11px 16px;
    border-radius: 20px;
    font-size: 15px;
    line-height: 1.55;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .turn-ai {
    display: flex;
    gap: 14px;
    align-items: flex-start;
  }
  .ai-avatar {
    width: 28px;
    height: 28px;
    border-radius: 99px;
    background: transparent;
    color: #fff;
    display: grid;
    place-items: center;
    flex-shrink: 0;
    margin-top: 2px;
  }
  .ai-content { flex: 1; min-width: 0; }
  .prose {
    font-size: 15px;
    line-height: 1.68;
    color: var(--text);
    word-break: break-word;
  }
  .prose p { margin-bottom: 10px; }
  .prose p:last-child { margin-bottom: 0; }
  .prose h2, .prose h3, .prose h4 { margin: 14px 0 6px; font-weight: 620; color: var(--text); line-height: 1.35; }
  .prose h2 { font-size: 18px; }
  .prose h3 { font-size: 16px; }
  .prose h4 { font-size: 15px; }
  .prose ul, .prose ol { margin: 6px 0 12px 22px; }
  .prose li { margin: 4px 0; }
  .prose strong { font-weight: 650; }
  .prose blockquote { border-left: 3px solid var(--border-strong); padding-left: 12px; color: var(--text-2); margin: 10px 0; }
  .prose code {
    background: var(--surface);
    padding: 2px 6px;
    border-radius: 6px;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
    font-size: 13px;
  }
  .code-wrap {
    margin: 10px 0 14px;
    border-radius: 12px;
    overflow: hidden;
    border: 1px solid var(--border);
    background: var(--code-bg);
  }
  .code-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 6px 12px;
    background: rgba(255,255,255,0.05);
    color: #a3a3a3;
    font-size: 11.5px;
  }
  .code-head button { color: #d4d4d4; font-size: 11.5px; padding: 2px 6px; border-radius: 5px; }
  .code-head button:hover { background: rgba(255,255,255,0.1); }
  .code-wrap pre {
    padding: 12px 14px;
    overflow-x: auto;
    color: #f3f4f6;
    font-size: 13px;
    line-height: 1.5;
    font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
  }
  .code-wrap pre code { background: none; padding: 0; color: inherit; font-size: inherit; }
  .table-wrap { overflow-x: auto; margin: 10px 0 14px; border: 1px solid var(--border); border-radius: 10px; }
  .prose table { border-collapse: collapse; width: 100%; font-size: 13.5px; }
  .prose th, .prose td { padding: 8px 12px; border-bottom: 1px solid var(--border); text-align: left; }
  .prose tr:last-child td { border-bottom: none; }
  .prose th { background: var(--surface); font-weight: 600; color: var(--text); }

  .disclosure {
    display: inline-flex;
    flex-direction: column;
    margin-bottom: 8px;
    font-size: 12px;
    color: var(--muted);
  }
  .disclosure summary {
    cursor: pointer;
    list-style: none;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 3px 9px;
    border-radius: 99px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--text-2);
    font-weight: 500;
  }
  .disclosure summary:hover { background: var(--surface); }
  .disclosure-body {
    margin-top: 6px;
    padding: 8px 11px;
    border-radius: 10px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--text-2);
    font-size: 12px;
    line-height: 1.5;
  }

  .file-chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
  .file-chip {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 7px 12px;
    border-radius: 10px;
    background: var(--surface);
    border: 1px solid var(--border-strong);
    color: var(--text);
    text-decoration: none;
    font-size: 12.5px;
    font-weight: 550;
    transition: background 0.14s;
  }
  .file-chip:hover { background: var(--surface-hover); }

  .ai-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 2px;
    margin-top: 8px;
    align-items: center;
  }
  .act-btn {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 5px 8px;
    border-radius: 7px;
    font-size: 12px;
    color: var(--muted);
    transition: background 0.12s, color 0.12s;
  }
  .act-btn:hover { background: var(--surface); color: var(--text); }

  .sys-note {
    text-align: center;
    font-size: 12.5px;
    color: var(--text-2);
    background: var(--surface-2);
    border: 1px solid var(--border);
    padding: 7px 14px;
    border-radius: 99px;
    align-self: center;
    max-width: 90%;
  }

  .typing-dots { display: inline-flex; gap: 5px; padding: 8px 2px; }
  .typing-dots span {
    width: 7px; height: 7px; border-radius: 50%; background: var(--muted);
    animation: bounce 1.3s infinite ease-in-out;
  }
  .typing-dots span:nth-child(2) { animation-delay: 0.16s; }
  .typing-dots span:nth-child(3) { animation-delay: 0.32s; }
  @keyframes bounce { 0%, 80%, 100% { transform: scale(0.7); opacity: 0.45; } 40% { transform: scale(1); opacity: 1; } }
  .typing-wrap { display: inline-flex; align-items: center; gap: 10px; padding: 6px 2px; flex-wrap: wrap; }
  .typing-label { font-size: 13px; color: var(--muted); }
  .typing-cancel {
    background: transparent;
    border: 1px solid var(--border);
    color: var(--muted);
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
    cursor: pointer;
    transition: border-color 0.15s, color 0.15s;
  }
  .typing-cancel:hover { border-color: var(--border-strong); color: var(--text); }

  /* Floating Pill Composer */
  .composer-area {
    flex-shrink: 0;
    padding: 8px 16px 12px;
    background: var(--bg);
  }
  .composer-shell {
    max-width: 780px;
    margin: 0 auto;
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: 24px;
    padding: 12px 14px 10px 18px;
    box-shadow: var(--shadow);
    display: flex;
    flex-direction: column;
    gap: 8px;
    transition: border-color 0.15s;
  }
  .composer-shell:focus-within { border-color: var(--muted); }
  textarea#prompt {
    width: 100%;
    border: none;
    background: transparent;
    color: var(--text);
    font-size: 15px;
    line-height: 1.5;
    resize: none;
    min-height: 26px;
    max-height: 160px;
    outline: none;
  }
  textarea#prompt::placeholder { color: var(--muted); }
  .composer-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .c-toggles { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  .c-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 5px 10px;
    border-radius: 99px;
    border: 1px solid var(--border);
    font-size: 12px;
    font-weight: 500;
    color: var(--text-2);
    transition: all 0.14s;
  }
  .c-pill:hover { background: var(--surface-hover); color: var(--text); }
  .c-pill.on { border-color: var(--accent); background: var(--accent-soft); color: var(--accent); }
  .c-send-group { display: flex; align-items: center; gap: 7px; }
  .mic-btn {
    width: 34px;
    height: 34px;
    border-radius: 99px;
    display: grid;
    place-items: center;
    color: var(--text-2);
    border: 1px solid var(--border);
    background: transparent;
    transition: all 0.14s;
  }
  .mic-btn:hover { background: var(--surface-hover); color: var(--text); }
  .mic-btn.recording { background: var(--danger); border-color: var(--danger); color: #fff; animation: pulse 1.1s infinite; }
  @keyframes pulse { 50% { opacity: 0.65; } }
  .send-btn {
    width: 34px;
    height: 34px;
    border-radius: 99px;
    display: grid;
    place-items: center;
    background: var(--send-bg);
    color: var(--send-fg);
    transition: opacity 0.14s, transform 0.1s;
  }
  .send-btn:hover { opacity: 0.9; }
  .send-btn:disabled { opacity: 0.3; cursor: default; }
  .composer-caption {
    text-align: center;
    font-size: 11.5px;
    color: var(--muted);
    margin-top: 8px;
  }

  /* Secondary Views (Proactive / Files / Models) */
  .page-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 20px 20px 36px; }
  .page-inner { max-width: 840px; margin: 0 auto; display: flex; flex-direction: column; gap: 18px; }
  .page-header h2 { font-size: 20px; font-weight: 620; letter-spacing: -0.02em; }
  .page-header p { font-size: 13.5px; color: var(--muted); margin-top: 3px; }

  .card {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 16px 18px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .card-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
  .card-head h3 { font-size: 14.5px; font-weight: 600; color: var(--text); }

  .list-stack { display: flex; flex-direction: column; gap: 8px; }
  .list-row {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    padding: 12px 14px;
    border-radius: 12px;
    background: var(--bg);
    border: 1px solid var(--border);
    flex-wrap: wrap;
  }
  .list-row.warn { border-left: 3px solid var(--amber); }
  .list-row.success { border-left: 3px solid var(--wing-daily); }
  .list-row.info { border-left: 3px solid var(--text-2); }
  .list-main { flex: 1; min-width: 190px; }
  .list-main strong { font-size: 13.5px; font-weight: 600; color: var(--text); }
  .list-main p { font-size: 12.5px; color: var(--text-2); margin-top: 3px; }
  .empty-state { font-size: 13px; color: var(--muted); padding: 6px 0; }

  .btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    padding: 7px 13px;
    border-radius: 9px;
    font-size: 12.5px;
    font-weight: 560;
    transition: all 0.14s;
    text-decoration: none;
    white-space: nowrap;
  }
  .btn-primary { background: var(--send-bg); color: var(--send-fg); }
  .btn-primary:hover { opacity: 0.88; }
  .btn-accent { background: var(--accent); color: #fff; }
  .btn-accent:hover { opacity: 0.9; }
  .btn-ghost { border: 1px solid var(--border-strong); color: var(--text); background: transparent; }
  .btn-ghost:hover { background: var(--surface-hover); }
  .btn-danger { border: 1px solid rgba(239,68,68,0.4); color: var(--danger); }
  .btn-danger:hover { background: rgba(239,68,68,0.1); }

  .form-row { display: flex; gap: 8px; flex-wrap: wrap; }
  .field {
    background: var(--bg);
    border: 1px solid var(--border-strong);
    color: var(--text);
    padding: 9px 12px;
    border-radius: 10px;
    font-size: 13.5px;
    outline: none;
  }
  .field:focus { border-color: var(--muted); }
  .field-grow { flex: 1; min-width: 180px; }

  /* Models Grid */
  .engine-strip { display: flex; flex-wrap: wrap; gap: 8px; }
  .engine-pill {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 6px 12px;
    border-radius: 99px;
    background: var(--surface);
    border: 1px solid var(--border);
    font-size: 12.5px;
    color: var(--text);
  }
  .models-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  .model-card {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 16px;
    display: flex;
    flex-direction: column;
    gap: 9px;
  }
  .model-card.active { border-color: var(--accent); }
  .mc-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
  .mc-top h3 { font-size: 15px; font-weight: 600; }
  .mc-tag {
    font-size: 11px;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 99px;
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--text-2);
    white-space: nowrap;
  }
  .mc-tag.ok { background: var(--accent-soft); border-color: transparent; color: var(--accent); }
  .mc-desc { font-size: 12.8px; color: var(--text-2); line-height: 1.48; flex: 1; }
  .mc-meta { font-size: 12px; color: var(--muted); }
  .progress-bar { width: 100%; height: 6px; border-radius: 99px; background: var(--bg); overflow: hidden; }
  .progress-fill { height: 100%; width: 0%; background: var(--accent); transition: width 0.25s ease; }
  .mc-actions { display: flex; gap: 8px; align-items: center; margin-top: 2px; flex-wrap: wrap; }

  /* Offline Map */
  .map-wrap { flex: 1; position: relative; overflow: hidden; background: var(--code-bg); touch-action: none; }
  .map-canvas { position: absolute; inset: 0; cursor: grab; }
  .map-canvas:active { cursor: grabbing; }
  .map-tile { position: absolute; width: 256px; height: 256px; user-select: none; -webkit-user-drag: none; }
  .map-hud { position: absolute; top: 14px; right: 14px; display: flex; flex-direction: column; gap: 6px; z-index: 5; }
  .map-hud button {
    width: 38px; height: 38px; border-radius: 10px;
    background: var(--surface); border: 1px solid var(--border-strong); color: var(--text);
    font-size: 18px; font-weight: 600; box-shadow: var(--shadow);
  }
  .map-hud button:hover { background: var(--surface-hover); }
  .map-coord {
    position: absolute; bottom: 14px; left: 14px; right: 14px; z-index: 5;
    max-width: 560px; margin: 0 auto;
    background: var(--surface); border: 1px solid var(--border-strong); border-radius: 12px;
    padding: 8px 14px; font-size: 12.5px; display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px;
    box-shadow: var(--shadow);
  }
  .map-empty {
    flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center;
    padding: 32px; text-align: center; color: var(--muted); gap: 8px;
  }
  .map-empty h3 { color: var(--text); font-size: 17px; }
  .map-empty p { max-width: 440px; font-size: 13.5px; }
  .pin {
    position: absolute; width: 14px; height: 14px; border-radius: 50%;
    background: var(--danger); border: 2px solid #fff; transform: translate(-50%, -50%);
    pointer-events: none; z-index: 4; box-shadow: 0 2px 6px rgba(0,0,0,0.45);
  }

  /* Toast */
  .toast {
    position: fixed;
    bottom: 24px;
    left: 50%;
    transform: translateX(-50%);
    background: var(--text);
    color: var(--bg);
    padding: 9px 16px;
    border-radius: 99px;
    font-size: 13px;
    font-weight: 520;
    z-index: 80;
    box-shadow: 0 8px 28px rgba(0,0,0,0.3);
    display: none;
    max-width: 90vw;
    text-align: center;
  }

  .update-dot {
    width: 7px; height: 7px; border-radius: 50%; background: var(--accent);
    display: none; box-shadow: 0 0 0 3px var(--accent-soft);
  }
  .update-dot.show { display: inline-block; }
  .pill-btn.update-ready {
    border-color: var(--accent-border);
    background: var(--accent-soft);
    color: var(--accent);
    font-weight: 600;
  }
  .modal-backdrop {
    position: fixed; inset: 0; background: rgba(0, 0, 0, 0.62);
    display: none; align-items: center; justify-content: center;
    z-index: 100; padding: 16px;
  }
  .modal-backdrop.open { display: flex; }
  .modal-card {
    width: 100%; max-width: 620px; max-height: 85vh;
    background: var(--surface); border: 1px solid var(--border-strong);
    border-radius: 16px; display: flex; flex-direction: column;
    box-shadow: 0 20px 50px rgba(0, 0, 0, 0.45); overflow: hidden;
  }
  .modal-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 14px 18px; border-bottom: 1px solid var(--border);
  }
  .modal-head h3 { font-size: 15.5px; font-weight: 600; color: var(--text); margin: 0; }
  .modal-body {
    padding: 16px 18px; overflow-y: auto; display: flex; flex-direction: column; gap: 14px;
  }
  .changelog-sec {
    background: var(--surface-2); border: 1px solid var(--border);
    border-radius: 12px; padding: 12px 14px;
  }
  .changelog-sec h4 { font-size: 13.5px; font-weight: 600; color: var(--text); margin-bottom: 6px; }
  .changelog-sec ul { margin: 0; padding-left: 18px; font-size: 13px; color: var(--muted); display: flex; flex-direction: column; gap: 4px; }
  .commit-row {
    display: flex; align-items: baseline; gap: 8px; font-size: 12.5px;
    padding: 6px 0; border-bottom: 1px solid var(--border);
  }
  .commit-row:last-child { border-bottom: none; }
  .commit-sha {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11px; padding: 1px 6px; border-radius: 5px;
    background: var(--surface); border: 1px solid var(--border); color: var(--accent);
  }

  .device-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(132px, 1fr));
    gap: 8px;
    margin: 10px 0 12px;
  }
  .dev-stat {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 9px 11px;
  }
  .dev-stat .ds-lbl { font-size: 11px; color: var(--muted); margin-bottom: 2px; }
  .dev-stat .ds-val { font-size: 13px; font-weight: 600; color: var(--text); word-break: break-word; }
  .dev-rec-box {
    background: var(--accent-soft);
    border: 1px solid var(--accent-border);
    border-radius: 12px;
    padding: 11px 13px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 10px;
  }
  .dev-rec-box strong { display: block; font-size: 13.5px; color: var(--text); }
  .dev-rec-box span { font-size: 12px; color: var(--muted); }
  .dev-warn {
    background: var(--amber-soft);
    border: 1px solid rgba(67, 56, 202, 0.30);
    color: var(--amber);
    border-radius: 10px;
    padding: 8px 11px;
    font-size: 12px;
    margin-bottom: 10px;
  }
  .compat-list { display: flex; flex-direction: column; gap: 6px; }
  .compat-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 8px 10px;
    border-radius: 10px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    flex-wrap: wrap;
  }
  .compat-row .cr-name { font-size: 13px; font-weight: 600; color: var(--text); }
  .compat-row .cr-sub { font-size: 11.5px; color: var(--muted); }
  .compat-badge {
    font-size: 11px;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 99px;
    white-space: nowrap;
  }
  .compat-badge.recommended { background: var(--accent-soft); color: var(--accent); border: 1px solid var(--accent-border); }
  .compat-badge.compatible { background: var(--amber-soft); color: var(--amber); border: 1px solid rgba(67, 56, 202, 0.28); }
  .compat-badge.heavy { background: var(--amber-soft); color: var(--amber); border: 1px solid rgba(67, 56, 202, 0.32); }
  .compat-badge.unsupported { background: rgba(239, 68, 68, 0.14); color: #f87171; border: 1px solid rgba(239, 68, 68, 0.35); }

  /* Mobile / Samsung Responsive */
  @media (max-width: 820px) {
    .sidebar {
      position: fixed;
      top: 0;
      bottom: 0;
      left: 0;
      transform: translateX(-100%);
      width: 272px;
      box-shadow: 0 8px 40px rgba(0,0,0,0.5);
    }
    .sidebar.mobile-open { transform: translateX(0); width: 272px; }
    .sidebar.collapsed { width: 272px; transform: translateX(-100%); }
    .suggest-grid, .models-grid { grid-template-columns: 1fr; }
    .welcome h2 { font-size: 23px; }
    .user-bubble { max-width: 88%; }
    .composer-area { padding: 6px 10px 10px; }
    .chat-scroll { padding: 10px 12px 18px; }
    .tb-sub { display: none; }
  }

  /* ---- Claude-Inspired Minimalist UI/UX + LearnersFam Palette (v0.5.1) ---- */
  html, body {
    overscroll-behavior: none;
    -webkit-tap-highlight-color: transparent;
    background: var(--shell);
  }
  .sidebar {
    background: var(--sidebar);
    border-right: 1px solid var(--border);
  }
  .brand { font-family: Georgia, "Iowan Old Style", "Palatino Linotype", serif; font-size: 17px; font-weight: 500; letter-spacing: -0.015em; }
  .brand-mark {
    background: transparent !important;
    box-shadow: none !important;
    color: var(--accent) !important;
    width: 24px !important;
    height: 24px !important;
    border-radius: 0 !important;
  }
  .welcome-mark {
    background: transparent !important;
    box-shadow: none !important;
    color: var(--accent) !important;
    width: 44px !important;
    height: 44px !important;
    margin-bottom: 14px !important;
    border-radius: 0 !important;
  }
  .welcome {
    max-width: 680px;
    padding: 20px 16px 36px;
  }
  .welcome h2 {
    font-family: Georgia, "Iowan Old Style", "Palatino Linotype", "Times New Roman", serif;
    font-size: 31px;
    font-weight: 400;
    letter-spacing: -0.02em;
    color: var(--text);
    line-height: 1.22;
    margin-bottom: 8px;
  }
  .welcome p.sub {
    font-size: 13.5px;
    color: var(--muted);
    margin-bottom: 20px;
    font-weight: 400;
  }
  .ai-avatar {
    background: transparent !important;
    border: none !important;
    color: var(--accent) !important;
    box-shadow: none !important;
    width: 26px !important;
    height: 26px !important;
  }
  .btn-accent {
    background: var(--accent) !important;
    color: #fff !important;
    border: none !important;
  }
  .btn-accent:hover { background: var(--accent-hover) !important; }
  .pill-btn.update-ready {
    border-color: var(--accent-border);
    background: var(--accent-soft);
    color: var(--accent);
  }
  .update-dot {
    background: var(--accent);
    box-shadow: 0 0 0 3px var(--accent-soft);
  }

  /* Slim single-row setup banner (only shown when model missing) */
  .setup-banner {
    width: 100%;
    max-width: 520px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 10px 12px 10px 14px;
    margin: 0 auto 18px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    text-align: left;
    flex-wrap: nowrap;
  }
  .setup-banner strong { display: none; }
  .setup-banner span#setupBannerText {
    font-size: 12.5px;
    color: var(--text-2);
    line-height: 1.38;
    display: block;
  }
  .setup-banner .setup-btn-group { display: flex; gap: 6px; flex-shrink: 0; }
  .setup-banner .btn { padding: 6px 12px; font-size: 12px; border-radius: 99px; white-space: nowrap; }
  .setup-progress {
    height: 4px; border-radius: 99px; background: var(--border); margin-top: 7px; overflow: hidden; display: none;
  }
  .setup-progress-fill {
    height: 100%; background: var(--accent); border-radius: 99px; transition: width 0.25s ease;
  }

  /* Compact desktop starter chips */
  .suggest-grid {
    display: flex !important;
    flex-wrap: wrap;
    justify-content: center;
    gap: 8px;
    width: 100%;
    max-width: 620px;
    margin-top: 4px;
  }
  .suggest-card {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 99px;
    padding: 7px 14px;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    text-align: left;
    transition: background 0.15s, border-color 0.15s;
    width: auto;
  }
  .suggest-card:hover { background: var(--surface-hover); border-color: var(--border-strong); }
  .suggest-card .sc-title { font-size: 12.5px; font-weight: 500; color: var(--text-2); margin: 0; }
  .suggest-card .sc-sub { display: none; }

  /* Main sheet wrapper */
  .main {
    background: var(--bg);
    display: flex;
    flex-direction: column;
    flex: 1;
    min-width: 0;
    height: 100%;
    overflow: hidden;
  }
  .topbar {
    background: var(--bg);
    min-height: 54px;
    padding: 8px 16px;
    border-bottom: 1px solid transparent;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-shrink: 0;
  }
  .topbar.lined { border-bottom-color: var(--border); }
  .view-sheet {
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
    background: var(--bg);
    overflow: hidden;
  }
  .tb-circle {
    width: 36px; height: 36px; border-radius: 50%;
    display: inline-flex; align-items: center; justify-content: center;
    color: var(--text); background: transparent;
    transition: background 0.15s;
    flex-shrink: 0;
  }
  .tb-circle:hover { background: var(--surface-hover); }
  .tb-right-group { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
  .tb-mobile-pair { display: none; align-items: center; gap: 2px; background: var(--surface); border-radius: 99px; padding: 3px; border: 1px solid var(--border); box-shadow: 0 2px 10px rgba(20,19,17,0.04); }
  .tb-profile-dot {
    width: 7px; height: 7px; border-radius: 50%;
    background: var(--wing-daily);
    position: absolute; top: 7px; right: 7px;
    border: 1.5px solid var(--surface);
  }
  .tb-profile-dot.office { background: var(--wing-office); }

  /* Single-Pill Claude Composer + '+' Popover */
  .composer-area {
    flex-shrink: 0;
    padding: 8px 16px 16px;
    background: var(--bg);
    position: relative;
  }
  .composer-wrap {
    max-width: 720px;
    width: 100%;
    margin: 0 auto;
    position: relative;
  }
  .composer-pill {
    display: flex;
    align-items: flex-end;
    gap: 8px;
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: 28px;
    padding: 6px 8px;
    box-shadow: var(--shadow-pill);
    transition: border-color 0.15s, box-shadow 0.15s;
  }
  .composer-pill:focus-within {
    border-color: var(--accent-border);
  }
  .composer-pill textarea#prompt {
    flex: 1;
    min-width: 0;
    border: none;
    outline: none;
    background: transparent;
    color: var(--text);
    font-size: 15px;
    line-height: 1.45;
    resize: none;
    padding: 7px 4px;
    min-height: 36px;
    max-height: 132px;
  }
  .composer-pill textarea#prompt::placeholder { color: var(--muted); }
  .c-circle-btn {
    width: 36px; height: 36px; border-radius: 50%;
    display: inline-flex; align-items: center; justify-content: center;
    flex-shrink: 0;
    transition: background 0.15s, transform 0.1s;
  }
  .c-plus-btn {
    background: var(--surface-2);
    color: var(--text);
    border: 1px solid var(--border);
  }
  .c-plus-btn:hover { background: var(--surface-hover); }
  .c-mic-btn {
    background: var(--surface-2);
    color: var(--text-2);
  }
  .c-mic-btn:hover { background: var(--surface-hover); color: var(--text); }
  .c-mic-btn.recording { background: rgba(220,38,38,0.14); color: var(--danger); }
  .c-send-btn {
    background: var(--send-bg);
    color: var(--send-fg);
  }
  .c-send-btn:disabled { opacity: 0.32; cursor: default; }

  .composer-menu {
    position: absolute;
    bottom: calc(100% + 10px);
    left: 0;
    width: min(310px, calc(100vw - 28px));
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: 20px;
    padding: 10px;
    box-shadow: 0 12px 36px rgba(0, 0, 0, 0.14);
    display: none;
    flex-direction: column;
    gap: 8px;
    z-index: 40;
  }
  .composer-menu.open { display: flex; }
  .cm-label { font-size: 10.5px; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em; padding: 2px 6px 0; }
  .cm-toggles { display: flex; gap: 6px; flex-wrap: wrap; }
  .c-pill {
    padding: 6px 12px; border-radius: 99px; font-size: 12.5px; font-weight: 500;
    background: var(--surface-2); border: 1px solid var(--border); color: var(--text-2);
    transition: all 0.15s;
  }
  .c-pill.on { background: var(--accent-soft); border-color: var(--accent-border); color: var(--accent); }
  .cm-modes { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
  .cm-starters { display: flex; flex-direction: column; gap: 2px; border-top: 1px solid var(--border); padding-top: 6px; }
  .cm-starter-btn {
    text-align: left; padding: 7px 9px; border-radius: 10px; font-size: 12.5px; color: var(--text-2);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .cm-starter-btn:hover { background: var(--surface-hover); color: var(--text); }

  /* Minimalist Mobile Bottom Navigation (visible <= 820px) */
  .mobile-nav {
    display: none;
    flex-shrink: 0;
    background: var(--bg);
    padding: 6px 18px max(10px, env(safe-area-inset-bottom));
    justify-content: space-around;
    align-items: center;
    gap: 8px;
  }
  .mnav-item {
    position: relative;
    width: 56px; height: 40px; border-radius: 99px;
    display: inline-flex; align-items: center; justify-content: center;
    color: var(--muted);
    transition: background 0.15s, color 0.15s;
  }
  .mnav-item.active { background: var(--surface-hover); color: var(--text); }
  .mnav-dot {
    position: absolute; top: 8px; right: 14px;
    width: 7px; height: 7px; border-radius: 50%; background: var(--accent);
    display: none;
  }
  .mnav-dot.show { display: block; }

  /* Keep cards clean on light & dark */
  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 18px;
    padding: 16px;
  }
  .dev-rec-box {
    background: var(--accent-soft);
    border-color: var(--accent-border);
  }
  .compat-badge.recommended { background: var(--accent-soft); color: var(--accent); border: 1px solid var(--accent-border); }

  /* Mobile Claude Layout (<= 820px) */
  @media (max-width: 820px) {
    .main { background: var(--shell); }
    .topbar {
      background: var(--shell);
      border-bottom: none !important;
      padding: max(10px, env(safe-area-inset-top)) 14px 10px;
      min-height: 58px;
    }
    #openSidebarBtn {
      background: var(--surface);
      border: 1px solid var(--border);
      box-shadow: 0 2px 10px rgba(20, 19, 17, 0.05);
      width: 40px; height: 40px; border-radius: 50%;
    }
    .tb-title-pill, #tbVersionBtn, #tbRagPill { display: none !important; }
    .tb-mobile-pair { display: inline-flex; }
    .view-sheet {
      border-radius: 26px 26px 0 0;
      box-shadow: 0 -2px 18px rgba(20, 19, 17, 0.04);
    }
    .suggest-grid { display: none !important; }
    .welcome { padding: 16px 20px 28px; }
    .welcome h2 { font-size: 27px; }
    .setup-banner { flex-wrap: wrap; max-width: 100%; }
    .composer-area { padding: 6px 14px 8px; }
    .mobile-nav { display: flex; }
    .device-grid { grid-template-columns: repeat(2, 1fr); }
  }


  /* ---- v0.6.0 Polish: Top-bar/Keyboard Safety, Fast Typing, Unified Models & Memory ---- */
  .chat-scroll {
    display: flex;
    flex-direction: column;
    overflow-y: auto;
    overscroll-behavior-y: contain;
  }
  .welcome {
    flex: 0 0 auto !important;
    margin: auto !important;
    width: 100%;
    max-width: 680px;
    padding: 20px 18px 28px;
  }
  @keyframes sparkPulse {
    0%, 100% { transform: scale(1) rotate(0deg); opacity: 0.85; }
    50% { transform: scale(1.08) rotate(18deg); opacity: 1; }
  }
  .ai-avatar.thinking svg { animation: sparkPulse 1.3s ease-in-out infinite; }
  @keyframes cursorBlink { 0%, 48% { opacity: 1; } 52%, 100% { opacity: 0; } }
  .typing-cursor {
    display: inline-block;
    width: 2px;
    height: 15px;
    background: var(--accent);
    margin-left: 2px;
    vertical-align: -2px;
    border-radius: 2px;
    animation: cursorBlink 0.72s steps(1) infinite;
  }
  .typing-skip {
    background: transparent;
    border: none;
    color: var(--muted);
    font-size: 11.5px;
    padding: 4px 2px 0;
    cursor: pointer;
    text-decoration: underline;
    text-underline-offset: 2px;
  }
  .typing-skip:hover { color: var(--text); }

  /* Clean Unified Models & Download Hub */
  .device-pill-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin: 2px 0 12px;
  }
  .dev-mini-pill {
    font-size: 12px;
    color: var(--text-2);
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 99px;
    padding: 4px 10px;
  }
  .unified-models {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .um-row {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding: 12px 14px;
    border-radius: 14px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    transition: border-color 0.15s, background 0.15s;
  }
  .um-row.active {
    border-color: var(--accent-border);
    background: var(--accent-soft);
  }
  .um-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }
  .um-info { flex: 1; min-width: 0; }
  .um-title {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
    font-size: 14px;
    font-weight: 600;
    color: var(--text);
  }
  .um-size {
    font-size: 12px;
    font-weight: 400;
    color: var(--muted);
  }
  .um-desc {
    font-size: 12.2px;
    color: var(--muted);
    margin-top: 2px;
    line-height: 1.4;
  }
  .um-actions {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-shrink: 0;
  }
  .um-actions .btn {
    padding: 7px 13px;
    font-size: 12.5px;
    border-radius: 99px;
    white-space: nowrap;
  }
  .um-prog-meta {
    display: flex;
    justify-content: space-between;
    font-size: 11.5px;
    color: var(--muted);
  }
  .adv-details {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 18px;
    overflow: hidden;
  }
  .adv-details > summary {
    padding: 13px 16px;
    font-size: 13.5px;
    font-weight: 600;
    color: var(--text-2);
    cursor: pointer;
    list-style: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
    user-select: none;
  }
  .adv-details > summary::-webkit-details-marker { display: none; }
  .adv-details > summary::after { content: "▾"; color: var(--muted); transition: transform 0.15s; }
  .adv-details[open] > summary::after { transform: rotate(180deg); }
  .adv-details-body {
    padding: 14px 16px 16px;
    display: flex;
    flex-direction: column;
    gap: 14px;
    border-top: 1px solid var(--border);
  }
  .adv-subhead {
    font-size: 12px;
    font-weight: 600;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    margin-bottom: 6px;
  }

  /* Memori & Brief AI */
  .mem-brief-input {
    width: 100%;
    min-height: 112px;
    resize: vertical;
    border: 1px solid var(--border-strong);
    background: var(--surface-2);
    color: var(--text);
    border-radius: 14px;
    padding: 11px 13px;
    font-family: inherit;
    font-size: 13.5px;
    line-height: 1.5;
    outline: none;
    transition: border-color 0.15s;
  }
  .mem-brief-input:focus { border-color: var(--accent-border); }
  .mem-presets {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin: 9px 0 10px;
  }
  .mem-preset-btn {
    padding: 5px 11px;
    border-radius: 99px;
    font-size: 12px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    color: var(--text-2);
    cursor: pointer;
    transition: all 0.15s;
  }
  .mem-preset-btn:hover { background: var(--surface-hover); color: var(--text); border-color: var(--border-strong); }
  .mem-foot {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .mem-count { font-size: 12px; color: var(--muted); }
  .mem-add-row {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    margin-bottom: 12px;
  }
  .mem-add-row input[type="text"] {
    flex: 1;
    min-width: 180px;
    height: 38px;
    padding: 0 12px;
    border-radius: 12px;
    border: 1px solid var(--border-strong);
    background: var(--surface-2);
    color: var(--text);
    font-size: 13.5px;
    outline: none;
  }
  .mem-add-row input[type="text"]:focus { border-color: var(--accent-border); }
  .mem-cat-select {
    height: 38px;
    padding: 0 10px;
    border-radius: 12px;
    border: 1px solid var(--border-strong);
    background: var(--surface-2);
    color: var(--text);
    font-size: 13px;
    outline: none;
  }
  .mem-item {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 10px;
    padding: 10px 12px;
    border-radius: 12px;
    background: var(--surface-2);
    border: 1px solid var(--border);
  }
  .mem-item-body { flex: 1; min-width: 0; }
  .mem-item-meta { display: flex; align-items: center; gap: 6px; margin-bottom: 3px; }
  .mem-cat-tag {
    font-size: 10.5px;
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 99px;
    background: var(--accent-soft);
    color: var(--accent);
    text-transform: capitalize;
  }
  .mem-item-time { font-size: 11px; color: var(--muted); }
  .mem-item-text { font-size: 13.5px; color: var(--text); line-height: 1.45; word-break: break-word; }
  .mem-del-btn {
    width: 28px;
    height: 28px;
    border-radius: 50%;
    border: none;
    background: transparent;
    color: var(--muted);
    font-size: 17px;
    line-height: 1;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
  }
  .mem-del-btn:hover { background: var(--surface-hover); color: var(--danger); }
  .mem-toggle-pill {
    padding: 6px 12px;
    border-radius: 99px;
    font-size: 12px;
    font-weight: 600;
    border: 1px solid var(--border-strong);
    background: var(--surface-2);
    color: var(--muted);
    cursor: pointer;
    white-space: nowrap;
  }
  .mem-toggle-pill.on {
    border-color: var(--accent-border);
    background: var(--accent-soft);
    color: var(--accent);
  }
  .mnav-item { width: 48px !important; }
  @media (max-width: 820px) {
    .mem-add-row input[type="text"] { flex: 1 1 100%; }
    .mem-add-row .mem-cat-select { flex: 1; }
    .mobile-nav { padding: 6px 10px max(10px, env(safe-area-inset-bottom)) !important; gap: 4px !important; }
    .um-top { flex-direction: column; align-items: flex-start; gap: 8px; }
    .um-actions { width: 100%; justify-content: flex-end; }
    .welcome { padding: 14px 20px 20px !important; }
    body.kb-open .mobile-nav { display: none !important; }
    body.kb-open .welcome { padding: 10px 18px 12px !important; }
    body.kb-open .welcome-mark { width: 32px !important; height: 32px !important; margin-bottom: 8px !important; }
    body.kb-open .welcome h2 { font-size: 22px !important; }
    body.kb-open .composer-area { padding: 6px 12px 8px !important; }
  }

  /* ---- v0.6.1 LearnersFam Luminous White + Ambient Wash & Top-Bar Clearance ---- */
  html, body {
    background: var(--shell) !important;
  }
  .ambient-wash {
    position: fixed;
    inset: 0;
    z-index: 0;
    pointer-events: none;
    overflow: hidden;
    background: linear-gradient(135deg, #ffffff 0%, #fcfbfe 50%, #f3f5fc 100%);
  }
  [data-theme="dark"] .ambient-wash {
    background: linear-gradient(135deg, #111115 0%, #16141c 55%, #12151d 100%);
  }
  .wash-orb {
    position: absolute;
    border-radius: 9999px;
    filter: blur(84px);
    will-change: transform;
  }
  .orb-violet {
    width: 560px; height: 560px; top: -210px; right: -140px;
    background: radial-gradient(circle, rgba(124, 108, 240, 0.16) 0%, rgba(124, 108, 240, 0.04) 50%, transparent 74%);
    animation: kpDriftA 18s ease-in-out infinite alternate;
  }
  .orb-rose {
    width: 520px; height: 520px; top: 18%; left: -200px;
    background: radial-gradient(circle, rgba(232, 122, 144, 0.14) 0%, rgba(232, 122, 144, 0.03) 50%, transparent 74%);
    animation: kpDriftB 22s ease-in-out infinite alternate;
  }
  .orb-teal {
    width: 500px; height: 500px; bottom: -190px; right: 8%;
    background: radial-gradient(circle, rgba(42, 157, 143, 0.12) 0%, rgba(42, 157, 143, 0.03) 52%, transparent 74%);
    animation: kpDriftA 24s ease-in-out infinite alternate-reverse;
  }
  [data-theme="dark"] .orb-violet {
    background: radial-gradient(circle, rgba(124, 108, 240, 0.10) 0%, transparent 70%);
  }
  [data-theme="dark"] .orb-rose {
    background: radial-gradient(circle, rgba(232, 122, 144, 0.08) 0%, transparent 70%);
  }
  [data-theme="dark"] .orb-teal {
    background: radial-gradient(circle, rgba(42, 157, 143, 0.08) 0%, transparent 70%);
  }
  @keyframes kpDriftA {
    0% { transform: translate3d(0, 0, 0) scale(1); }
    100% { transform: translate3d(-44px, 38px, 0) scale(1.06); }
  }
  @keyframes kpDriftB {
    0% { transform: translate3d(0, 0, 0) scale(1.02); }
    100% { transform: translate3d(52px, -28px, 0) scale(0.96); }
  }
  @keyframes kpSilkFlow {
    0% { background-position: 0% 50%; }
    100% { background-position: 100% 50%; }
  }
  .silk-bar {
    position: fixed;
    top: 0; left: 0; right: 0;
    height: 2.5px;
    z-index: 60;
    pointer-events: none;
    background: linear-gradient(90deg, #5b6cf9, #e87a90, #7c3a52, #2a9d8f, #5b6cf9);
    background-size: 260% 100%;
    animation: kpSilkFlow 12s linear infinite;
  }
  @media (prefers-reduced-motion: reduce) {
    .wash-orb, .silk-bar { animation: none !important; }
  }

  .app {
    position: relative;
    z-index: 1;
    background: transparent !important;
  }
  .sidebar {
    background: var(--sidebar) !important;
    backdrop-filter: blur(20px);
    -webkit-backdrop-filter: blur(20px);
  }
  [data-theme="light"] .sidebar {
    background: rgba(255, 255, 255, 0.88) !important;
  }
  .main {
    background: transparent !important;
  }
  .topbar {
    background: transparent !important;
  }
  .view-sheet {
    background: rgba(255, 255, 255, 0.88) !important;
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    border-top: 1px solid var(--border);
  }
  [data-theme="dark"] .view-sheet {
    background: rgba(24, 23, 28, 0.90) !important;
  }
  .composer-area {
    background: transparent !important;
  }
  .mobile-nav {
    background: rgba(255, 255, 255, 0.94) !important;
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    border-top: 1px solid var(--border);
  }
  [data-theme="dark"] .mobile-nav {
    background: rgba(24, 23, 28, 0.94) !important;
  }
  .card, .adv-details {
    background: var(--surface);
    backdrop-filter: blur(14px);
    -webkit-backdrop-filter: blur(14px);
  }
  .modal-card {
    margin-top: 12px;
    max-height: calc(100dvh - 48px);
  }

  @media (max-width: 820px) {
    .main { background: transparent !important; }
    .topbar {
      background: transparent !important;
      padding: max(14px, env(safe-area-inset-top)) 14px 12px !important;
      min-height: 62px !important;
    }
    .sidebar .sb-inner {
      padding-top: max(16px, env(safe-area-inset-top)) !important;
    }
    .page-scroll {
      padding: 18px 14px 36px !important;
    }
    .view-sheet {
      border-radius: 26px 26px 0 0;
      box-shadow: 0 -2px 24px rgba(67, 56, 202, 0.06);
    }
    .sidebar.mobile-open {
      background: rgba(255, 255, 255, 0.96) !important;
    }
    [data-theme="dark"] .sidebar.mobile-open {
      background: rgba(18, 18, 22, 0.97) !important;
    }
  }
</style>
</head>
<body>
<div class="silk-bar" aria-hidden="true"></div>
<div class="ambient-wash" aria-hidden="true">
  <div class="wash-orb orb-violet"></div>
  <div class="wash-orb orb-rose"></div>
  <div class="wash-orb orb-teal"></div>
</div>
<div class="app">
  <div id="backdrop" class="drawer-backdrop" onclick="closeMobileSidebar()"></div>

  <!-- SIDEBAR -->
  <aside id="sidebar" class="sidebar">
    <div class="sb-inner">
      <div class="sb-top">
        <div class="brand">
          <div class="brand-mark">
            <svg viewBox="0 0 24 24" width="20" height="20" fill="none"><g stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><line x1="12" y1="2.5" x2="12" y2="21.5"/><line x1="2.5" y1="12" x2="21.5" y2="12"/><line x1="5.28" y1="5.28" x2="18.72" y2="18.72"/><line x1="18.72" y1="5.28" x2="5.28" y2="18.72"/><line x1="7.25" y1="3.77" x2="16.75" y2="20.23"/><line x1="16.75" y1="3.77" x2="7.25" y2="20.23"/><line x1="3.77" y1="7.25" x2="20.23" y2="16.75"/><line x1="20.23" y1="7.25" x2="3.77" y2="16.75"/></g></svg>
          </div>
          <span>KitaPelita</span>
        </div>
        <button class="icon-btn" onclick="toggleSidebar()" title="Tutup sidebar">
          <svg class="ico" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="3"/><path d="M9 3v18"/></svg>
        </button>
      </div>

      <button class="new-chat-btn" onclick="startNewChat()">
        <svg class="ico ico-sm" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>
        <span>Chat Baru</span>
      </button>

      <div class="mode-switch" role="group" aria-label="Pilih mode">
        <button id="btnDaily" class="mode-btn" onclick="switchProfile('daily_life')">
          <span class="mode-dot daily"></span>Daily Life
        </button>
        <button id="btnOffice" class="mode-btn" onclick="switchProfile('office')">
          <span class="mode-dot office"></span>Office Work
        </button>
      </div>

      <nav class="sb-nav">
        <button class="nav-item active" data-tab="chat" onclick="showTab('chat')">
          <svg class="ico" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
          <span>Chat &amp; Duet</span>
        </button>
        <button class="nav-item" data-tab="memory" onclick="showTab('memory')">
          <svg class="ico" viewBox="0 0 24 24"><path d="M12 2a4 4 0 0 0-4 4v1a3 3 0 0 0-2 5.2A3.5 3.5 0 0 0 8.5 18H10v2a2 2 0 0 0 4 0v-2h1.5a3.5 3.5 0 0 0 2.5-5.8A3 3 0 0 0 16 7V6a4 4 0 0 0-4-4z"/></svg>
          <span>Memori &amp; Brief</span>
          <span id="memoryBadge" class="nav-badge" style="display:none">0</span>
        </button>
        <button class="nav-item" data-tab="proactive" onclick="showTab('proactive')">
          <svg class="ico" viewBox="0 0 24 24"><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>
          <span>Proactive &amp; Tasks</span>
          <span id="alertBadge" class="nav-badge" style="display:none">0</span>
        </button>
        <button class="nav-item" data-tab="files" onclick="showTab('files')">
          <svg class="ico" viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>
          <span>Knowledge &amp; Files</span>
        </button>
        <button class="nav-item" data-tab="map" onclick="showTab('map')">
          <svg class="ico" viewBox="0 0 24 24"><path d="M21 10c0 7-9 13-9 13S3 17 3 10a9 9 0 0 1 18 0z"/><circle cx="12" cy="10" r="3"/></svg>
          <span>Offline Map</span>
        </button>
        <button class="nav-item" data-tab="models" onclick="showTab('models')">
          <svg class="ico" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M7 10l5 5 5-5M12 15V3"/></svg>
          <span>Models &amp; Setup</span>
        </button>
      </nav>

      <div class="sb-section-label">Riwayat Chat</div>
      <div id="historyList" class="sb-history"></div>

      <div class="sb-footer">
        <button class="status-card" onclick="showTab('models')" title="Kelola model &amp; status mesin">
          <span id="llmDot" class="s-dot"></span>
          <div class="s-info">
            <div id="llmLabel" class="s-title">Memuat status...</div>
            <div id="llmSub" class="s-sub">100% lokal</div>
          </div>
          <svg class="ico ico-sm" style="color:var(--muted)" viewBox="0 0 24 24"><path d="M9 18l6-6-6-6"/></svg>
        </button>
        <div class="sb-foot-actions">
          <button class="foot-chip" onclick="toggleTheme()" title="Ganti tema Gelap / Terang">
            <svg id="themeIcon" class="ico ico-sm" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>
            <span id="themeLabel">Mode Terang</span>
          </button>
          <button class="foot-chip danger" onclick="shutdownServer()" title="Matikan server lokal KitaPelita">
            <svg class="ico ico-sm" viewBox="0 0 24 24"><path d="M12 2v10"/><path d="M18.36 6.64a9 9 0 1 1-12.73 0"/></svg>
            <span>Keluar</span>
          </button>
        </div>
      </div>
    </div>
  </aside>

  <!-- MAIN WORKSPACE -->
  <div class="main">
    <header id="topbar" class="topbar">
      <div class="tb-left" style="display:flex;align-items:center;gap:8px">
        <button id="openSidebarBtn" class="icon-btn" onclick="toggleSidebar()" title="Menu">
          <svg class="ico" viewBox="0 0 24 24"><path d="M5 9h14M5 15h9"/></svg>
        </button>
        <button class="tb-title-pill" onclick="showTab('models')">
          <span id="tbModeName">Daily Life</span>
          <span id="tbModelName" class="tb-sub">Offline</span>
        </button>
      </div>
      <div class="tb-right-group">
        <button id="tbUpdateBtn" class="pill-btn update-ready" style="display:none" onclick="handleTopUpdateClick()" title="Klik untuk update atau restart KitaPelita">
          <svg class="ico ico-sm" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M7 10l5 5 5-5M12 15V3"/></svg>
          <span id="tbUpdateText">Update</span>
        </button>
        <button id="tbVersionBtn" class="pill-btn" onclick="openChangelogModal()" title="Lihat versi &amp; Changelog">
          <span id="tbUpdateDot" class="update-dot"></span>
          <span id="tbVersionText">v0.5.0</span>
        </button>
        <button id="tbRagPill" class="pill-btn active" style="display:none" onclick="toggleRag()"><span id="tbRagText">RAG Aktif</span></button>
        <div class="tb-mobile-pair">
          <button id="tbSearchBtn" class="tb-circle" onclick="showTab('files')" title="Cari dokumen lokal">
            <svg class="ico" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
          </button>
          <button id="tbProfileBtn" class="tb-circle" style="position:relative" onclick="quickToggleProfile()" title="Ganti mode Daily Life / Office Work">
            <svg class="ico" viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 20c1.5-4 5-6 8-6s6.5 2 8 6"/></svg>
            <span id="tbProfileDot" class="tb-profile-dot"></span>
          </button>
        </div>
      </div>
    </header>

    <div class="view-sheet">
    <!-- VIEW: CHAT -->
    <section id="tab-chat" class="view active">
      <div id="chatScroll" class="chat-scroll">
        <div id="welcomeView" class="welcome">
          <div class="welcome-mark">
            <svg viewBox="0 0 24 24" width="40" height="40" fill="none"><g stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><line x1="12" y1="2.5" x2="12" y2="21.5"/><line x1="2.5" y1="12" x2="21.5" y2="12"/><line x1="5.28" y1="5.28" x2="18.72" y2="18.72"/><line x1="18.72" y1="5.28" x2="5.28" y2="18.72"/><line x1="7.25" y1="3.77" x2="16.75" y2="20.23"/><line x1="16.75" y1="3.77" x2="7.25" y2="20.23"/><line x1="3.77" y1="7.25" x2="20.23" y2="16.75"/><line x1="20.23" y1="7.25" x2="3.77" y2="16.75"/></g></svg>
          </div>
          <h2 id="welcomeHeading">Ada yang bisa kubantu hari ini?</h2>
          <p id="welcomeSub" class="sub">Asisten offline pribadi &amp; operasional toko</p>

          <div id="setupBanner" class="setup-banner" style="display:none">
            <div style="flex:1;min-width:160px">
              <strong>Model AI belum terpasang</strong>
              <span id="setupBannerText">Unduh Qwen 2.5 1.5B (~1,04 GB) sekali saja.</span>
              <div id="setupProg" class="setup-progress"><div id="setupProgFill" class="setup-progress-fill"></div></div>
            </div>
            <div class="setup-btn-group">
              <button id="btnQuickDl" class="btn btn-accent" onclick="quickDownloadDefault()">Unduh</button>
              <button class="btn btn-ghost" onclick="showTab('models')">Model</button>
            </div>
          </div>

          <div id="suggestGrid" class="suggest-grid"></div>
        </div>

        <div id="threadView" class="thread" style="display:none"></div>
      </div>

      <div class="composer-area">
        <div class="composer-wrap">
          <div id="composerMenu" class="composer-menu" role="menu">
            <div class="cm-label">Fitur &amp; Konteks</div>
            <div class="cm-toggles">
              <button id="pillRag" class="c-pill on" onclick="toggleRag()">Dokumen</button>
              <button id="pillDuet" class="c-pill" onclick="toggleDuet()">Duet</button>
              <button id="pillSpeak" class="c-pill" onclick="toggleSpeak()">Suara</button>
              <button class="c-pill" onclick="showTab('memory')">Memori &amp; Brief</button>
            </div>
            <div class="cm-label">Mode</div>
            <div class="cm-modes">
              <button id="cmDaily" class="c-pill" onclick="switchProfile('daily_life');closeComposerMenu()">Daily Life</button>
              <button id="cmOffice" class="c-pill" onclick="switchProfile('office');closeComposerMenu()">Office Work</button>
            </div>
            <div class="cm-label">Prompt Cepat</div>
            <div id="menuStarters" class="cm-starters"></div>
          </div>
          <div class="composer-pill">
            <button id="btnPlus" class="c-circle-btn c-plus-btn" onclick="toggleComposerMenu(event)" title="Opsi, dokumen, &amp; prompt cepat">
              <svg class="ico" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg>
            </button>
            <textarea id="prompt" rows="1" placeholder="Tanya KitaPelita..."></textarea>
            <button id="btnMic" class="c-circle-btn c-mic-btn" onclick="toggleMic()" title="Rekam suara">
              <svg class="ico" viewBox="0 0 24 24"><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v4M8 23h8"/></svg>
            </button>
            <button id="btnSend" class="c-circle-btn c-send-btn" onclick="sendMessage()" title="Kirim" disabled>
              <svg class="ico ico-sm" viewBox="0 0 24 24"><path d="M12 19V5M5 12l7-7 7 7"/></svg>
            </button>
          </div>
        </div>
      </div>
    </section>

    <!-- VIEW: PROACTIVE & TASKS -->
    <section id="tab-proactive" class="view">
      <div class="page-scroll">
        <div class="page-inner">
          <div class="page-header">
            <h2>Proactive &amp; Tasks</h2>
            <p>Peringatan otomatis stok menipis, antrian tugas background Duet, dan pengingat lokal offline.</p>
          </div>
          <div class="card">
            <div class="card-head">
              <h3>Proactive Alerts</h3>
              <button class="btn btn-ghost" onclick="scanAlerts()">Scan Ulang</button>
            </div>
            <div id="alertsList" class="list-stack"></div>
          </div>
          <div class="card">
            <div class="card-head"><h3>Duet Background Tasks</h3></div>
            <div id="tasksList" class="list-stack"></div>
          </div>
          <div class="card">
            <div class="card-head"><h3>Pengingat Lokal</h3></div>
            <form class="form-row" onsubmit="addReminder(event)">
              <input class="field field-grow" type="text" id="remText" placeholder="Contoh: Cek stok minyak &amp; bayar listrik" required>
              <input class="field" type="datetime-local" id="remDue" required>
              <button class="btn btn-primary" type="submit">Simpan</button>
            </form>
            <div id="remindersList" class="list-stack"></div>
          </div>
        </div>
      </div>
    </section>

    <!-- VIEW: KNOWLEDGE & FILES -->
    <section id="tab-files" class="view">
      <div class="page-scroll">
        <div class="page-inner">
          <div class="page-header">
            <h2>Knowledge &amp; Files</h2>
            <p>Pencarian instan SQLite FTS5 di dokumen profil aktif serta daftar file hasil export siap-Excel/Word.</p>
          </div>
          <div class="card">
            <div class="card-head"><h3>Cari di Knowledge Base</h3></div>
            <form class="form-row" onsubmit="searchKnowledge(event)">
              <input class="field field-grow" type="text" id="searchQuery" placeholder="Ketik kata kunci (contoh: oralit, mcb, template invoice)...">
              <button class="btn btn-primary" type="submit">Cari</button>
            </form>
            <div id="searchResults" class="list-stack"></div>
          </div>
          <div class="card">
            <div class="card-head">
              <h3>Hasil Export (<code>/output</code>)</h3>
              <button class="btn btn-ghost" onclick="loadFiles()">Refresh</button>
            </div>
            <div id="outputList" class="list-stack"></div>
          </div>
          <div class="card">
            <div class="card-head"><h3>Dokumen Terindeks (<code>/docs</code>)</h3></div>
            <div id="docsList" class="list-stack"></div>
          </div>
        </div>
      </div>
    </section>

    <!-- VIEW: OFFLINE MAP -->
    <section id="tab-map" class="view">
      <div id="mapEmpty" class="map-empty" style="display:none">
        <h3>Peta Offline Belum Diisi</h3>
        <p id="mapHint"></p>
      </div>
      <div id="mapWrap" class="map-wrap" style="display:none">
        <div id="mapCanvas" class="map-canvas"></div>
        <div class="map-hud">
          <button onclick="mapZoom(1)" title="Zoom In">+</button>
          <button onclick="mapZoom(-1)" title="Zoom Out">&minus;</button>
          <button onclick="mapReset()" title="Reset Center" style="font-size:14px">&#8962;</button>
        </div>
        <div class="map-coord">
          <span id="mapMeta">-</span>
          <span id="mapPinText">Klik/tap peta untuk pin koordinat</span>
        </div>
      </div>
    </section>

    <!-- VIEW: MEMORI & BRIEF AI -->
    <section id="tab-memory" class="view">
      <div class="page-scroll">
        <div class="page-inner">
          <div class="page-header" style="display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap">
            <div>
              <h2>Memori &amp; Brief AI</h2>
              <p>100% disimpan lokal di perangkat ini. Dipakai otomatis sebagai konteks tiap percakapan.</p>
            </div>
            <button id="memEnabledBtn" class="mem-toggle-pill on" onclick="toggleMemoryEnabled()">Memori: Aktif</button>
          </div>

          <div class="card">
            <div class="card-head">
              <h3>Brief untuk AI Agent</h3>
              <span class="engine-pill">Lokal (memory.json)</span>
            </div>
            <p style="font-size:12.5px;color:var(--muted);margin-bottom:8px">Tulis gaya bahasa, peran, atau instruksi tetap agar jawaban selalu sesuai kebutuhanmu.</p>
            <textarea id="memBriefInput" class="mem-brief-input" maxlength="1500" placeholder="Contoh: Panggil aku San. Jawab singkat dan langsung ke poin. Untuk hitungan bisnis gunakan format Rupiah rapi."></textarea>
            <div class="mem-presets">
              <button type="button" class="mem-preset-btn" onclick="applyBriefPreset('casual')">Singkat &amp; Santai</button>
              <button type="button" class="mem-preset-btn" onclick="applyBriefPreset('formal')">Formal &amp; Rapi</button>
              <button type="button" class="mem-preset-btn" onclick="applyBriefPreset('ops')">Fokus Operasional</button>
            </div>
            <div class="mem-foot">
              <span id="memBriefCount" class="mem-count">0 / 1500 karakter</span>
              <button class="btn btn-accent" onclick="saveMemoryBrief()">Simpan Brief</button>
            </div>
          </div>

          <div class="card">
            <div class="card-head">
              <h3>Memori Tersimpan <span id="memCountLabel" style="font-weight:400;color:var(--muted);font-size:13px">(0)</span></h3>
              <button id="memClearAllBtn" class="btn btn-ghost" style="display:none;color:var(--danger)" onclick="clearAllMemory()">Hapus Semua</button>
            </div>
            <div class="mem-add-row">
              <input id="memItemInput" type="text" maxlength="400" placeholder="Tambah fakta/catatan yang perlu diingat AI..." onkeydown="if(event.key==='Enter')addMemoryItem()">
              <select id="memItemCat" class="mem-cat-select" aria-label="Kategori memori">
                <option value="profil">Profil</option>
                <option value="kerja">Kerja</option>
                <option value="preferensi">Preferensi</option>
                <option value="harian">Harian</option>
              </select>
              <button class="btn btn-accent" onclick="addMemoryItem()">Tambah</button>
            </div>
            <div id="memItemList" class="list-stack"></div>
          </div>
        </div>
      </div>
    </section>

    <!-- VIEW: MODELS & SETUP -->
    <section id="tab-models" class="view">
      <div class="page-scroll">
        <div class="page-inner">
          <div class="page-header">
            <h2>Model &amp; Unduhan</h2>
            <p>Unduh satu model offline sesuai perangkatmu. Sekali unduh, bisa dipakai tanpa internet.</p>
          </div>

          <div id="deviceCheckCard" class="card">
            <div class="card-head">
              <h3>Model Aktif &amp; Rekomendasi</h3>
              <div style="display:flex;gap:6px;align-items:center">
                <span id="modelHeroStatusPill" class="engine-pill">Belum terpasang</span>
                <button class="btn btn-ghost" onclick="loadDeviceCheck(true)">Cek Ulang</button>
              </div>
            </div>
            <div id="deviceSummaryLine" class="device-pill-bar">
              <span class="dev-mini-pill">Mendeteksi perangkat...</span>
            </div>
            <div id="deviceRecBox" class="dev-rec-box" style="display:none;margin-bottom:0">
              <div style="flex:1;min-width:190px">
                <strong id="deviceRecTitle">Rekomendasi Model</strong>
                <span id="deviceRecDesc">-</span>
                <div id="heroDlProg" style="display:none;margin-top:8px">
                  <div class="progress-bar" style="margin:0"><div id="heroDlProgFill" class="progress-fill" style="width:0%"></div></div>
                  <div id="heroDlProgText" style="font-size:11.5px;color:var(--muted);margin-top:4px"></div>
                </div>
              </div>
              <button id="btnDownloadRec" class="btn btn-accent" onclick="downloadRecommendedModel()">Unduh Rekomendasi</button>
            </div>
            <div id="deviceWarnBox" class="dev-warn" style="display:none;margin-top:10px;margin-bottom:0"></div>
          </div>

          <div class="card">
            <div class="card-head">
              <h3>Pilih Model Offline</h3>
              <span id="unifiedBackendTag" class="engine-pill">Qwen 2.5</span>
            </div>
            <div id="unifiedModelsList" class="unified-models"></div>
          </div>

          <div class="card">
            <div class="card-head">
              <h3>Pembaruan Aplikasi &amp; Changelog</h3>
              <span id="updVersionPill" class="engine-pill">v0.6.1</span>
            </div>
            <p id="updStatusText" style="font-size:13px;color:var(--muted);margin-bottom:10px">Memeriksa status versi lokal...</p>
            <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center">
              <button id="btnCheckUpd" class="btn btn-ghost" onclick="checkUpdates(false)">Cek Update</button>
              <button id="btnInstallUpd" class="btn btn-accent" style="display:none" onclick="runOneClickUpdate()">Install Update</button>
              <button id="btnRestartUpd" class="btn btn-accent" style="display:none" onclick="restartEverydAI()">Restart KitaPelita</button>
              <button class="btn btn-ghost" onclick="openChangelogModal()">Lihat Changelog</button>
            </div>
          </div>

          <details id="advancedSetupDetails" class="adv-details">
            <summary>Pengaturan Lanjutan &amp; Detail Perangkat</summary>
            <div class="adv-details-body">
              <div>
                <div class="adv-subhead">Detail Spesifikasi Perangkat</div>
                <div id="deviceStatsGrid" class="device-grid">
                  <div class="dev-stat"><div class="ds-lbl">Status</div><div class="ds-val">Mendeteksi perangkat...</div></div>
                </div>
              </div>
              <div id="desktopEngineWrap">
                <div class="adv-subhead">Mesin AI Desktop</div>
                <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;margin-bottom:8px">
                  <div id="backendSwitch" class="mode-switch" style="grid-template-columns:repeat(3,auto);margin:0;min-width:250px">
                    <button class="mode-btn" data-backend="auto" onclick="setBackendMode('auto')">Auto</button>
                    <button class="mode-btn" data-backend="ollama" onclick="setBackendMode('ollama')">Ollama</button>
                    <button class="mode-btn" data-backend="llama" onclick="setBackendMode('llama')">llama-server</button>
                  </div>
                  <span id="ollamaConnPill" class="engine-pill"><span class="s-dot"></span>Ollama: memeriksa...</span>
                </div>
                <div id="engineStrip" class="engine-strip" style="margin-bottom:12px"></div>
                <div class="adv-subhead">Model Suara Offline (Whisper / Piper)</div>
                <div id="voiceModelsGrid" class="models-grid"></div>
              </div>
            </div>
          </details>
        </div>
      </div>
    </section>
    </div>

    <nav id="mobileNav" class="mobile-nav" aria-label="Navigasi utama">
      <button class="mnav-item active" data-tab="chat" onclick="showTab('chat')" title="Chat">
        <svg class="ico" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
      </button>
      <button class="mnav-item" data-tab="memory" onclick="showTab('memory')" title="Memori &amp; Brief">
        <svg class="ico" viewBox="0 0 24 24"><path d="M12 2a4 4 0 0 0-4 4v1a3 3 0 0 0-2 5.2A3.5 3.5 0 0 0 8.5 18H10v2a2 2 0 0 0 4 0v-2h1.5a3.5 3.5 0 0 0 2.5-5.8A3 3 0 0 0 16 7V6a4 4 0 0 0-4-4z"/></svg>
      </button>
      <button class="mnav-item" data-tab="proactive" onclick="showTab('proactive')" title="Proactive &amp; Tasks">
        <svg class="ico" viewBox="0 0 24 24"><path d="M18 8a6 6 0 1 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>
        <span id="mnavAlertDot" class="mnav-dot"></span>
      </button>
      <button class="mnav-item" data-tab="files" onclick="showTab('files')" title="Knowledge &amp; Files">
        <svg class="ico" viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>
      </button>
      <button class="mnav-item" data-tab="models" onclick="showTab('models')" title="Model &amp; Unduhan">
        <svg class="ico" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M7 10l5 5 5-5M12 15V3"/></svg>
      </button>
    </nav>
  </div>
</div>

<div id="changelogModal" class="modal-backdrop" onclick="if(event.target===this)closeChangelogModal()">
  <div class="modal-card" role="dialog" aria-modal="true" aria-labelledby="clModalTitle">
    <div class="modal-head">
      <div style="display:flex;align-items:center;gap:8px">
        <h3 id="clModalTitle">Changelog &amp; Pembaruan</h3>
        <span id="clVersionPill" class="engine-pill">v0.5.0</span>
      </div>
      <button class="icon-btn" onclick="closeChangelogModal()" title="Tutup">&times;</button>
    </div>
    <div class="modal-body">
      <div id="clUpdateBox" class="changelog-sec" style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px">
        <div style="min-width:200px;flex:1">
          <div id="clUpdateTitle" style="font-size:13.5px;font-weight:600;color:var(--text)">Status Pembaruan</div>
          <div id="clUpdateSub" style="font-size:12px;color:var(--muted)">Memeriksa...</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button id="clBtnCheck" class="btn btn-ghost" onclick="checkUpdates(false)">Cek Update</button>
          <button id="clBtnInstall" class="btn btn-accent" style="display:none" onclick="runOneClickUpdate()">Install Update</button>
          <button id="clBtnRestart" class="btn btn-accent" style="display:none" onclick="restartEverydAI()">Restart KitaPelita</button>
        </div>
      </div>
      <div id="clCommitsWrap" style="display:none">
        <div style="font-size:12px;font-weight:600;color:var(--muted);margin-bottom:6px;text-transform:uppercase;letter-spacing:0.04em">Commit Terbaru (GitHub)</div>
        <div id="clCommitsList" class="changelog-sec"></div>
      </div>
      <div id="clSectionsWrap"></div>
    </div>
  </div>
</div>

<div id="toast" class="toast"></div>

<script>
const STORAGE_CONVS = 'everydai_convs_v1';
const STORAGE_THEME = 'kitapelita_theme_v2';

const SUGGESTION_CARDS = {
  daily_life: [
    { title: 'Pertolongan pertama luka bakar', sub: 'Langkah aman & takaran oralit darurat', prompt: 'Bagaimana pertolongan pertama luka bakar ringan dan takaran oralit darurat?' },
    { title: 'MCB listrik jeglek terus', sub: 'Diagnosa cepat & batas aman beban', prompt: 'MCB listrik rumah jeglek terus, langkah cek cepat yang aman apa?' },
    { title: 'Referensi obat dasar', sub: 'Ringkasan dari obat_dasar.csv', prompt: 'Lihat ringkasan obat_dasar.csv untuk demam atau maag.' },
    { title: 'Hitung biaya listrik', sub: 'Estimasi kWh kipas angin 50W/hari', prompt: 'Hitung biaya listrik kipas angin 50W nyala 10 jam per hari.' }
  ],
  office: [
    { title: 'Cek stok menipis & buat PO', sub: 'Analisa stok_toko.csv → draf Word', prompt: 'Cek barang stok menipis di stok_toko.csv dan buatkan draf PO restock HTML.' },
    { title: 'Rekap total kas harian', sub: 'Hitung akurat dari kas_harian.csv', prompt: 'Berapa total transaksi di kas_harian.csv?' },
    { title: 'Template Invoice siap-Word', sub: 'Format bersih tinggal Save As .docx', prompt: 'Buatkan template Invoice penjualan siap dibuka di Microsoft Word.' },
    { title: 'Rumus Excel operasional', sub: 'Cek restock & saldo kas bersih', prompt: 'Kasih rumus Excel untuk cek status stok menipis dan saldo kas bersih.' }
  ]
};

const state = {
  profile: 'daily_life',
  profiles: {},
  ragEnabled: true,
  duetEnabled: false,
  speakEnabled: false,
  currentConvId: null,
  conversations: [],
  llmState: 'starting',
  llmModel: null,
  docsCount: 0,
  voice: {},
  seenAlertIds: new Set(),
  micActive: false,
  audioCtx: null,
  micStream: null,
  micNode: null,
  pcmChunks: [],
  modelsPollTimer: null,
  sending: false,
  mapInfo: null,
  mapCenter: { lon: 106.8456, lat: -6.2088, z: 10 },
  mapPin: null,
  mapDrag: null,
  mapInited: false,
  update: null,
  device: null
};

const SPARK_SVG = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none"><g stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><line x1="12" y1="2.5" x2="12" y2="21.5"/><line x1="2.5" y1="12" x2="21.5" y2="12"/><line x1="5.28" y1="5.28" x2="18.72" y2="18.72"/><line x1="18.72" y1="5.28" x2="5.28" y2="18.72"/><line x1="7.25" y1="3.77" x2="16.75" y2="20.23"/><line x1="16.75" y1="3.77" x2="7.25" y2="20.23"/><line x1="3.77" y1="7.25" x2="20.23" y2="16.75"/><line x1="20.23" y1="7.25" x2="3.77" y2="16.75"/></g></svg>';

function esc(s) {
  return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

function showToast(msg, ms = 3200) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.style.display = 'block';
  clearTimeout(t._timer);
  t._timer = setTimeout(() => { t.style.display = 'none'; }, ms);
}

/* ---- Theme & Sidebar ---- */
function applyTheme(theme) {
  const t = theme === 'light' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', t);
  document.getElementById('themeLabel').textContent = t === 'dark' ? 'Mode Terang' : 'Mode Gelap';
  const ic = document.getElementById('themeIcon');
  ic.innerHTML = t === 'dark'
    ? '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>'
    : '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>';
  try { localStorage.setItem(STORAGE_THEME, t); } catch (e) {}
  try {
    if (window.KitaPelitaAndroid && typeof window.KitaPelitaAndroid.setTheme === 'function') {
      window.KitaPelitaAndroid.setTheme(t === 'dark');
    }
  } catch (e) {}
}

function toggleTheme() {
  const cur = document.documentElement.getAttribute('data-theme') || 'dark';
  applyTheme(cur === 'dark' ? 'light' : 'dark');
}

function isMobile() { return window.innerWidth <= 820; }

function syncSidebarBtn() {
  const sb = document.getElementById('sidebar');
  const openBtn = document.getElementById('openSidebarBtn');
  if (isMobile()) {
    openBtn.style.visibility = 'visible';
  } else {
    openBtn.style.visibility = sb.classList.contains('collapsed') ? 'visible' : 'hidden';
  }
}

function toggleSidebar() {
  const sb = document.getElementById('sidebar');
  const bd = document.getElementById('backdrop');
  if (isMobile()) {
    const opening = !sb.classList.contains('mobile-open');
    sb.classList.toggle('mobile-open', opening);
    bd.classList.toggle('open', opening);
  } else {
    sb.classList.toggle('collapsed');
  }
  syncSidebarBtn();
}

function closeMobileSidebar() {
  document.getElementById('sidebar').classList.remove('mobile-open');
  document.getElementById('backdrop').classList.remove('open');
}

window.addEventListener('resize', () => {
  if (!isMobile()) closeMobileSidebar();
  syncSidebarBtn();
});

/* ---- Markdown Renderer ---- */
function renderMarkdown(md) {
  const lines = String(md || '').replace(/\r\n/g, '\n').split('\n');
  let out = '', inUl = false, inOl = false, inCode = false, codeLang = '', codeBuf = [], tableBuf = [];
  const inline = (txt) => {
    let s = esc(txt);
    s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
    s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/\*([^*]+)\*/g, '<em>$1</em>');
    return s;
  };
  const closeLists = () => {
    if (inUl) { out += '</ul>'; inUl = false; }
    if (inOl) { out += '</ol>'; inOl = false; }
  };
  const flushTable = () => {
    if (!tableBuf.length) return;
    const rows = [];
    for (const r of tableBuf) {
      const cells = r.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
      if (cells.length && cells.every(c => /^:?-+:?$/.test(c))) continue;
      rows.push(cells);
    }
    if (rows.length) {
      out += '<div class="table-wrap"><table>';
      rows.forEach((cells, idx) => {
        const tag = idx === 0 ? 'th' : 'td';
        out += '<tr>' + cells.map(c => `<${tag}>${inline(c)}</${tag}>`).join('') + '</tr>';
      });
      out += '</table></div>';
    }
    tableBuf = [];
  };
  for (const line of lines) {
    const st = line.trim();
    if (st.startsWith('```')) {
      flushTable(); closeLists();
      if (inCode) {
        const raw = codeBuf.join('\n');
        out += `<div class="code-wrap"><div class="code-head"><span>${esc(codeLang || 'kode')}</span><button onclick='copyEncoded(${JSON.stringify(raw)})'>Salin</button></div><pre><code>${esc(raw)}</code></pre></div>`;
        codeBuf = []; codeLang = ''; inCode = false;
      } else {
        codeLang = st.slice(3).trim();
        inCode = true;
      }
      continue;
    }
    if (inCode) { codeBuf.push(line); continue; }
    if (st.startsWith('|') && st.slice(1).includes('|')) { closeLists(); tableBuf.push(st); continue; }
    flushTable();
    if (!st) { closeLists(); continue; }
    if (st.startsWith('> ')) { closeLists(); out += `<blockquote>${inline(st.slice(2))}</blockquote>`; continue; }
    const hm = st.match(/^(#{1,4})\s+(.*)$/);
    if (hm) { closeLists(); const l = Math.min(4, hm[1].length + 1); out += `<h${l}>${inline(hm[2])}</h${l}>`; continue; }
    const um = st.match(/^[-*]\s+(.*)$/);
    if (um) {
      if (inOl) { out += '</ol>'; inOl = false; }
      if (!inUl) { out += '<ul>'; inUl = true; }
      out += `<li>${inline(um[1])}</li>`; continue;
    }
    const om = st.match(/^\d+[.)]\s+(.*)$/);
    if (om) {
      if (inUl) { out += '</ul>'; inUl = false; }
      if (!inOl) { out += '<ol>'; inOl = true; }
      out += `<li>${inline(om[1])}</li>`; continue;
    }
    closeLists();
    out += `<p>${inline(st)}</p>`;
  }
  if (inCode) {
    const raw = codeBuf.join('\n');
    out += `<div class="code-wrap"><div class="code-head"><span>${esc(codeLang || 'kode')}</span></div><pre><code>${esc(raw)}</code></pre></div>`;
  }
  flushTable(); closeLists();
  return out;
}

function copyEncoded(txt) { copyText(txt); }

/* ---- LocalStorage Conversations ---- */
function loadConvs() {
  try {
    const raw = localStorage.getItem(STORAGE_CONVS);
    const parsed = raw ? JSON.parse(raw) : [];
    state.conversations = Array.isArray(parsed) ? parsed : [];
  } catch (e) { state.conversations = []; }
}

function saveConvs() {
  try {
    localStorage.setItem(STORAGE_CONVS, JSON.stringify(state.conversations.slice(0, 35)));
  } catch (e) {}
}

function getCurrentConv() {
  return state.conversations.find(c => c.id === state.currentConvId) || null;
}

function renderHistoryList() {
  const el = document.getElementById('historyList');
  const filtered = state.conversations.filter(c => c.profile === state.profile);
  if (!filtered.length) {
    el.innerHTML = '<div class="hist-empty">Belum ada riwayat chat</div>';
    return;
  }
  el.innerHTML = filtered.map(c => `
    <div class="hist-item ${c.id === state.currentConvId ? 'active' : ''}">
      <button class="hist-title" onclick="openConv('${esc(c.id)}')">${esc(c.title || 'Chat baru')}</button>
      <button class="hist-del" onclick="deleteConv(event, '${esc(c.id)}')" title="Hapus">&times;</button>
    </div>`).join('');
}

function startNewChat() {
  state.currentConvId = null;
  renderChatArea();
  renderHistoryList();
  showTab('chat');
  closeMobileSidebar();
  const el = document.getElementById('prompt');
  if (el) el.focus();
}

function openConv(id) {
  state.currentConvId = id;
  renderChatArea();
  renderHistoryList();
  showTab('chat');
  closeMobileSidebar();
}

function deleteConv(ev, id) {
  ev.stopPropagation();
  state.conversations = state.conversations.filter(c => c.id !== id);
  if (state.currentConvId === id) state.currentConvId = null;
  saveConvs();
  renderHistoryList();
  renderChatArea();
}

/* ---- API ---- */
async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const ctype = res.headers.get('content-type') || '';
  if (ctype.includes('application/json')) return res.json();
  return res;
}

/* ---- Tabs & Header ---- */
function toggleComposerMenu(ev) {
  if (ev) ev.stopPropagation();
  document.getElementById('composerMenu').classList.toggle('open');
}
function closeComposerMenu() {
  const m = document.getElementById('composerMenu');
  if (m) m.classList.remove('open');
}
function quickToggleProfile() {
  switchProfile(state.profile === 'daily_life' ? 'office' : 'daily_life');
}
document.addEventListener('click', (e) => {
  const menu = document.getElementById('composerMenu');
  const plus = document.getElementById('btnPlus');
  if (menu && menu.classList.contains('open') && !menu.contains(e.target) && plus && !plus.contains(e.target)) {
    menu.classList.remove('open');
  }
});

function showTab(name) {
  document.querySelectorAll('.nav-item, .mnav-item').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
  document.querySelectorAll('.view').forEach(p => p.classList.toggle('active', p.id === 'tab-' + name));
  document.getElementById('topbar').classList.toggle('lined', name !== 'chat');
  closeMobileSidebar();
  closeComposerMenu();
  if (name === 'memory') { loadMemory(); }
  if (name === 'proactive') { loadAlerts(); loadTasks(); loadReminders(); }
  if (name === 'files') { loadFiles(); }
  if (name === 'map') { initMapView(); }
  if (name === 'models') { loadModels(); startModelsPoll(); }
  else { stopModelsPoll(); }
}

function renderStatus(data) {
  state.profile = data.profile;
  state.profiles = data.profiles || state.profiles;
  state.voice = data.voice || {};
  state.mapInfo = data.map || { available: false };
  state.docsCount = (data.rag && data.rag.docs) ? data.rag.docs.length : 0;
  if (data.update) renderUpdateState(data.update);
  if (data.device) renderDeviceCheck(data.device);
  if (data.memory) updateMemoryBadge(data.memory);

  document.getElementById('btnDaily').classList.toggle('active', state.profile === 'daily_life');
  document.getElementById('btnOffice').classList.toggle('active', state.profile === 'office');

  const pInfo = state.profiles[state.profile] || { label: state.profile };
  document.getElementById('tbModeName').textContent = pInfo.label;

  const llm = data.llm || {};
  state.llmState = llm.state || 'stopped';
  state.llmModel = llm.model || null;
  state.activeBackend = llm.active_backend || 'none';

  const dot = document.getElementById('llmDot');
  const lbl = document.getElementById('llmLabel');
  const sub = document.getElementById('llmSub');
  const tbMod = document.getElementById('tbModelName');

  if (llm.state === 'ready') {
    dot.className = 's-dot ok';
    const shortMod = llm.model ? llm.model.replace(/\.gguf$/i, '').replace(/-instruct-q4_k_m/i, '') : 'Offline';
    const bePrefix = llm.active_backend === 'ollama' ? 'Ollama' : 'llama';
    lbl.textContent = `${bePrefix} • ${shortMod}`;
    sub.textContent = `${data.platform} • Offline siap`;
    tbMod.textContent = `${bePrefix} • ${shortMod}`;
  } else if (llm.state === 'mock') {
    dot.className = 's-dot ok';
    lbl.textContent = 'Mode Simulasi (Mock)';
    sub.textContent = `${data.platform} • Uji alur tanpa model`;
    tbMod.textContent = 'Mock';
  } else if (llm.state === 'starting') {
    dot.className = 's-dot warn';
    lbl.textContent = 'Memuat model...';
    sub.textContent = llm.detail || 'Tunggu sebentar';
    tbMod.textContent = 'Memuat...';
  } else if (llm.state === 'missing_model') {
    dot.className = 's-dot warn';
    lbl.textContent = llm.active_backend === 'ollama' ? 'Ollama aktif — pilih model' : 'Model belum terpasang';
    sub.textContent = state.device ? `Saran: ${state.device.recommended_name}` : 'Klik untuk unduh';
    tbMod.textContent = 'Setup Model';
  } else if (llm.state === 'sac_blocked') {
    dot.className = 's-dot err';
    lbl.textContent = 'Diblokir Smart App Control';
    sub.textContent = 'Pilih Ollama (SAC-Safe)';
    tbMod.textContent = 'Ganti ke Ollama';
  } else {
    dot.className = 's-dot err';
    lbl.textContent = llm.state === 'missing_binary' ? 'Mesin belum aktif' : 'Mesin offline';
    sub.textContent = llm.detail || 'Buka Models & Setup';
    tbMod.textContent = 'Perlu Setup';
  }

  // Show setup banner on welcome state when missing_model or sac_blocked
  const banner = document.getElementById('setupBanner');
  if (llm.state === 'missing_model') {
    banner.style.display = 'flex';
    const recName = state.device ? state.device.recommended_name : 'Qwen 2.5 1.5B';
    const recSize = state.device ? state.device.recommended_size_label : '~1,04 GB';
    const recRam = state.device ? ` (RAM ${state.device.ram_total_gb} GB)` : '';
    document.getElementById('setupBannerText').textContent = llm.active_backend === 'ollama'
      ? `Ollama aktif · Saran${recRam}: ${recName} (${recSize})`
      : `Rekomendasi${recRam}: ${recName} (${recSize})`;
  } else if (llm.state === 'sac_blocked') {
    banner.style.display = 'flex';
    document.getElementById('setupBannerText').textContent = 'llama-server.exe diblokir Smart App Control. Alihkan ke Ollama (SAC-Safe) di Models & Setup.';
  } else {
    banner.style.display = 'none';
  }

  const badge = document.getElementById('alertBadge');
  const count = (data.alert_count || 0) + (data.active_task_count || 0);
  badge.style.display = count > 0 ? 'inline-block' : 'none';
  badge.textContent = String(count);
  const mdot = document.getElementById('mnavAlertDot');
  if (mdot) mdot.classList.toggle('show', count > 0);
  const pDot = document.getElementById('tbProfileDot');
  if (pDot) pDot.classList.toggle('office', state.profile === 'office');
  const cmD = document.getElementById('cmDaily'), cmO = document.getElementById('cmOffice');
  if (cmD) cmD.classList.toggle('on', state.profile === 'daily_life');
  if (cmO) cmO.classList.toggle('on', state.profile === 'office');

  renderWelcomeMeta();
  renderHistoryList();
}

function renderWelcomeMeta() {
  const heading = document.getElementById('welcomeHeading');
  const sub = document.getElementById('welcomeSub');
  const grid = document.getElementById('suggestGrid');
  if (state.profile === 'office') {
    heading.textContent = 'Mau bereskan apa hari ini?';
    sub.textContent = `Office Work · ${state.docsCount} dokumen toko siap`;
  } else {
    heading.textContent = 'Ada yang bisa kubantu?';
    sub.textContent = `Daily Life · ${state.docsCount} panduan offline siap`;
  }
  const cards = SUGGESTION_CARDS[state.profile] || [];
  grid.innerHTML = cards.map(c => `
    <button class="suggest-card" onclick='useStarter(${JSON.stringify(c.prompt)})'>
      <span class="sc-title">${esc(c.title)}</span>
      <span class="sc-sub">${esc(c.sub)}</span>
    </button>`).join('');
  const ms = document.getElementById('menuStarters');
  if (ms) {
    ms.innerHTML = cards.map(c => `<button class="cm-starter-btn" onclick='closeComposerMenu();useStarter(${JSON.stringify(c.prompt)})'>${esc(c.title)}</button>`).join('');
  }
}

function useStarter(txt) {
  const el = document.getElementById('prompt');
  el.value = txt;
  autoGrow(el);
  updateSendBtn();
  showTab('chat');
  el.focus();
}

async function refreshStatus() {
  try {
    const data = await api('/api/status');
    renderStatus(data);
  } catch (e) {}
}

async function switchProfile(prof) {
  if (prof === state.profile) return;
  const res = await api('/api/switch', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ profile: prof })
  });
  if (res.ok) {
    state.currentConvId = null;
    await refreshStatus();
    renderChatArea();
    renderHistoryList();
    showToast(`Beralih ke mode ${res.profile_info.label}`);
  }
}

function toggleRag() {
  state.ragEnabled = !state.ragEnabled;
  const top = document.getElementById('tbRagPill');
  const topTxt = document.getElementById('tbRagText');
  const pill = document.getElementById('pillRag');
  top.classList.toggle('active', state.ragEnabled);
  topTxt.textContent = state.ragEnabled ? 'RAG Aktif' : 'RAG Mati';
  pill.classList.toggle('on', state.ragEnabled);
}

function toggleDuet() {
  state.duetEnabled = !state.duetEnabled;
  document.getElementById('pillDuet').classList.toggle('on', state.duetEnabled);
  showToast(state.duetEnabled ? 'Duet ON: perintah berikutnya dikerjakan di background.' : 'Duet OFF: mode chat langsung.');
}

function toggleSpeak() {
  state.speakEnabled = !state.speakEnabled;
  document.getElementById('pillSpeak').classList.toggle('on', state.speakEnabled);
}

/* ---- Render Chat Thread ---- */
function renderChatArea() {
  flushActiveTyping();
  const conv = getCurrentConv();
  const welcome = document.getElementById('welcomeView');
  const thread = document.getElementById('threadView');
  if (!conv || !conv.messages || !conv.messages.length) {
    welcome.style.display = 'flex';
    thread.style.display = 'none';
    thread.innerHTML = '';
    renderWelcomeMeta();
    return;
  }
  welcome.style.display = 'none';
  thread.style.display = 'flex';
  thread.innerHTML = '';
  for (const msg of conv.messages) {
    appendMessageEl(msg.role, msg.content, msg.meta || {});
  }
  scrollChatBottom();
}

let activeTypingStop = null;
function flushActiveTyping() {
  if (activeTypingStop) {
    const fn = activeTypingStop;
    activeTypingStop = null;
    fn();
  }
}

function animateAiReply(proseEl, content, onDone) {
  flushActiveTyping();
  const full = String(content || '');
  if (!full || full.length <= 8) {
    proseEl.innerHTML = renderMarkdown(full);
    if (onDone) onDone();
    return;
  }
  const step = Math.max(4, Math.ceil(full.length / 85));
  let pos = 0;
  let frame = 0;
  let rafId = null;
  let finished = false;
  const finish = () => {
    if (finished) return;
    finished = true;
    if (rafId !== null) cancelAnimationFrame(rafId);
    if (activeTypingStop === finish) activeTypingStop = null;
    proseEl.innerHTML = renderMarkdown(full);
    if (onDone) onDone();
  };
  activeTypingStop = finish;
  const cs = document.getElementById('chatScroll');
  const tick = () => {
    if (finished) return;
    pos = Math.min(full.length, pos + step);
    frame += 1;
    if (pos >= full.length) {
      finish();
      return;
    }
    if (frame % 2 === 1) {
      const stick = cs ? (cs.scrollHeight - cs.scrollTop - cs.clientHeight < 140) : false;
      proseEl.innerHTML = renderMarkdown(full.slice(0, pos)) + '<span class="typing-cursor"></span>';
      if (stick && cs) cs.scrollTop = cs.scrollHeight;
    }
    rafId = requestAnimationFrame(tick);
  };
  proseEl.innerHTML = '<span class="typing-cursor"></span>';
  rafId = requestAnimationFrame(tick);
}

function appendMessageEl(role, content, meta = {}, opts = {}) {
  const thread = document.getElementById('threadView');
  if (role === 'system') {
    const n = document.createElement('div');
    n.className = 'sys-note';
    n.textContent = content;
    thread.appendChild(n);
    return n;
  }
  if (role === 'user') {
    const row = document.createElement('div');
    row.className = 'turn-user';
    const b = document.createElement('div');
    b.className = 'user-bubble';
    b.textContent = content;
    row.appendChild(b);
    thread.appendChild(row);
    return row;
  }
  const row = document.createElement('div');
  row.className = 'turn-ai';
  const av = document.createElement('div');
  av.className = 'ai-avatar';
  av.innerHTML = SPARK_SVG;
  const body = document.createElement('div');
  body.className = 'ai-content';

  // Compact collapsible disclosure for RAG sources & local tool traces
  const toolCount = (meta.tools && meta.tools.length) ? meta.tools.length : 0;
  const srcCount = (meta.rag_sources && meta.rag_sources.length) ? meta.rag_sources.length : 0;
  if (toolCount || srcCount) {
    const det = document.createElement('details');
    det.className = 'disclosure';
    const parts = [];
    if (toolCount) parts.push(`${toolCount} aksi lokal`);
    if (srcCount) parts.push(`${srcCount} referensi`);
    det.innerHTML = `<summary>${parts.join(' • ')}</summary><div class="disclosure-body">` +
      (srcCount ? `<div><strong>Referensi RAG:</strong> ${meta.rag_sources.map(s => esc(s.filename)).join(', ')}</div>` : '') +
      (toolCount ? meta.tools.map(t => `<div style="margin-top:4px"><strong>${esc(t.name)}</strong> &rarr; ${t.ok ? 'OK' : 'Error'}: ${esc((t.summary||'').slice(0,180))}</div>`).join('') : '') +
      `</div>`;
    body.appendChild(det);
  }

  const shouldAnimate = Boolean(opts && opts.animate && content && String(content).length > 8);
  const prose = document.createElement('div');
  prose.className = 'prose';
  if (!shouldAnimate) prose.innerHTML = renderMarkdown(content);
  body.appendChild(prose);

  let skipBtn = null;
  if (shouldAnimate) {
    skipBtn = document.createElement('button');
    skipBtn.type = 'button';
    skipBtn.className = 'typing-skip';
    skipBtn.textContent = 'Tampilkan semua';
    skipBtn.onclick = () => flushActiveTyping();
    body.appendChild(skipBtn);
  }

  let chipsEl = null;
  if (meta.saved_files && meta.saved_files.length) {
    const chips = document.createElement('div');
    chips.className = 'file-chips';
    chips.innerHTML = meta.saved_files.map(f =>
      `<a class="file-chip" href="${esc(f.url)}" download><svg class="ico ico-sm" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M7 10l5 5 5-5M12 15V3"/></svg><span>${esc(f.filename)}</span></a>`
    ).join('');
    if (shouldAnimate) chips.style.display = 'none';
    chipsEl = chips;
    body.appendChild(chips);
  }

  const acts = document.createElement('div');
  acts.className = 'ai-actions';
  const mkAct = (label, svg, fn) => {
    const b = document.createElement('button');
    b.className = 'act-btn';
    b.innerHTML = `${svg}<span>${label}</span>`;
    b.onclick = fn;
    return b;
  };
  acts.append(
    mkAct('Salin', '<svg class="ico ico-sm" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>', () => copyText(content)),
    mkAct('Word (.html)', '<svg class="ico ico-sm" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>', () => exportContent(content, 'html')),
    mkAct('Excel (.csv)', '<svg class="ico ico-sm" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M9 21V9"/></svg>', () => exportContent(content, 'csv')),
    mkAct('Dengar', '<svg class="ico ico-sm" viewBox="0 0 24 24"><path d="M11 5L6 9H2v6h4l5 4V5z"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/></svg>', () => speakText(content))
  );
  if (shouldAnimate) acts.style.display = 'none';
  body.appendChild(acts);
  row.append(av, body);
  thread.appendChild(row);
  if (shouldAnimate) {
    av.classList.add('thinking');
    animateAiReply(prose, content, () => {
      av.classList.remove('thinking');
      if (skipBtn) skipBtn.remove();
      if (chipsEl) chipsEl.style.display = '';
      acts.style.display = '';
      scrollChatBottom();
    });
  }
  return row;
}

let typingTimer = null;
let chatAbortCtrl = null;

function appendTypingIndicator() {
  removeTypingIndicator();
  const thread = document.getElementById('threadView');
  const row = document.createElement('div');
  row.className = 'turn-ai';
  row.id = 'typingRow';
  row.innerHTML = `<div class="ai-avatar thinking">${SPARK_SVG}</div><div class="ai-content"><div class="typing-wrap"><div class="typing-dots"><span></span><span></span><span></span></div><span id="typingLabel" class="typing-label">Sedang berpikir... (0d)</span><button type="button" class="typing-cancel" onclick="cancelActiveChat()">Batal</button></div></div>`;
  thread.appendChild(row);
  scrollChatBottom();
  const startedAt = Date.now();
  typingTimer = setInterval(() => {
    const lbl = document.getElementById('typingLabel');
    if (!lbl) { clearInterval(typingTimer); typingTimer = null; return; }
    const sec = Math.floor((Date.now() - startedAt) / 1000);
    if (sec < 5) lbl.textContent = `Sedang berpikir... (${sec}d)`;
    else if (sec < 15) lbl.textContent = `Memuat model lokal / menyusun jawaban... (${sec}d)`;
    else lbl.textContent = `Masih memproses di CPU lokal... (${sec}d)`;
  }, 1000);
}

function removeTypingIndicator() {
  if (typingTimer) { clearInterval(typingTimer); typingTimer = null; }
  const r = document.getElementById('typingRow');
  if (r) r.remove();
}

function cancelActiveChat() {
  if (chatAbortCtrl) chatAbortCtrl.abort();
}

function scrollChatBottom() {
  const cs = document.getElementById('chatScroll');
  cs.scrollTop = cs.scrollHeight;
}

function autoGrow(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(160, Math.max(26, el.scrollHeight)) + 'px';
}

function updateSendBtn() {
  const hasText = document.getElementById('prompt').value.trim().length > 0;
  document.getElementById('btnSend').disabled = !hasText || state.sending;
}

const promptEl = document.getElementById('prompt');
promptEl.addEventListener('input', () => { autoGrow(promptEl); updateSendBtn(); });
promptEl.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMessage(); }
});

async function copyText(txt) {
  try { await navigator.clipboard.writeText(txt); showToast('Disalin ke clipboard'); }
  catch (e) { showToast('Blok teks manual untuk menyalin'); }
}

async function exportContent(content, fmt) {
  const name = `kitapelita_${state.profile}_${Date.now()}.${fmt}`;
  const res = await api('/api/export', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ filename: name, content, format: fmt })
  });
  if (res.ok) {
    showToast(`Tersimpan di output/${res.filename}`);
    const a = document.createElement('a');
    a.href = res.url; a.download = res.filename; a.click();
  } else {
    showToast('Gagal export: ' + (res.error || 'unknown'));
  }
}

async function sendMessage(overrideText = null) {
  if (state.sending) return;
  flushActiveTyping();
  const txt = (overrideText !== null ? overrideText : promptEl.value).trim();
  if (!txt) return;
  if (overrideText === null) { promptEl.value = ''; autoGrow(promptEl); }

  let conv = getCurrentConv();
  if (!conv) {
    conv = {
      id: 'c_' + Date.now(),
      profile: state.profile,
      title: txt.slice(0, 44),
      messages: [],
      updated_at: Date.now()
    };
    state.conversations.unshift(conv);
    state.currentConvId = conv.id;
  }
  const historyPayload = conv.messages
    .filter(m => m.role === 'user' || m.role === 'assistant')
    .slice(-6)
    .map(m => ({ role: m.role, content: m.content }));

  conv.messages.push({ role: 'user', content: txt });
  conv.updated_at = Date.now();
  saveConvs();
  renderHistoryList();
  document.getElementById('welcomeView').style.display = 'none';
  document.getElementById('threadView').style.display = 'flex';
  appendMessageEl('user', txt);
  scrollChatBottom();

  state.sending = true;
  updateSendBtn();
  appendTypingIndicator();
  chatAbortCtrl = new AbortController();

  try {
    const res = await api('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal: chatAbortCtrl.signal,
      body: JSON.stringify({
        message: txt,
        rag_enabled: state.ragEnabled,
        history: historyPayload,
        duet_background: state.duetEnabled
      })
    });
    removeTypingIndicator();
    if (!res.ok) {
      const errTxt = 'Gagal memproses: ' + (res.error || 'unknown');
      conv.messages.push({ role: 'assistant', content: errTxt });
      appendMessageEl('assistant', errTxt);
    } else if (res.mode === 'background') {
      const note = `Tugas #${res.task.id} dikirim ke antrian background Duet. Kamu bisa lanjut ngobrol!`;
      conv.messages.push({ role: 'system', content: note });
      appendMessageEl('system', note);
      if (state.speakEnabled) speakText('Oke, tugas lagi aku kerjakan di background.');
      refreshStatus();
    } else {
      conv.messages.push({ role: 'assistant', content: res.reply, meta: res });
      appendMessageEl('assistant', res.reply, res, { animate: true });
      if (state.speakEnabled) speakText(res.reply);
    }
    saveConvs();
    scrollChatBottom();
  } catch (err) {
    removeTypingIndicator();
    if (err && err.name === 'AbortError') {
      appendMessageEl('system', 'Permintaan dibatalkan.');
    } else {
      appendMessageEl('system', 'Error koneksi lokal: ' + err.message);
    }
  } finally {
    chatAbortCtrl = null;
    state.sending = false;
    updateSendBtn();
  }
}

/* ---- Async Voice (Pure JS 16kHz Mono PCM WAV) ---- */
function encodeWav16k(chunks, inputRate) {
  let total = 0;
  for (const c of chunks) total += c.length;
  const merged = new Float32Array(total);
  let off = 0;
  for (const c of chunks) { merged.set(c, off); off += c.length; }
  const targetRate = 16000;
  const ratio = inputRate / targetRate;
  const outLen = Math.floor(merged.length / ratio);
  const pcm = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const s = Math.max(-1, Math.min(1, merged[Math.floor(i * ratio)] || 0));
    pcm[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
  }
  const buf = new ArrayBuffer(44 + pcm.length * 2);
  const v = new DataView(buf);
  const ws = (p, s) => { for (let i = 0; i < s.length; i++) v.setUint8(p + i, s.charCodeAt(i)); };
  ws(0, 'RIFF'); v.setUint32(4, 36 + pcm.length * 2, true); ws(8, 'WAVE');
  ws(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, targetRate, true); v.setUint32(28, targetRate * 2, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  ws(36, 'data'); v.setUint32(40, pcm.length * 2, true);
  for (let i = 0; i < pcm.length; i++) v.setInt16(44 + i * 2, pcm[i], true);
  return new Blob([buf], { type: 'audio/wav' });
}

async function toggleMic() {
  const btn = document.getElementById('btnMic');
  if (!state.micActive) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showToast('Mic browser memerlukan 127.0.0.1 / localhost.');
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const ctx = new (window.AudioContext || window.webkitAudioContext)();
      const src = ctx.createMediaStreamSource(stream);
      const node = ctx.createScriptProcessor(4096, 1, 1);
      state.pcmChunks = [];
      node.onaudioprocess = (ev) => { state.pcmChunks.push(new Float32Array(ev.inputBuffer.getChannelData(0))); };
      src.connect(node); node.connect(ctx.destination);
      state.micStream = stream; state.audioCtx = ctx; state.micNode = node; state.micActive = true;
      btn.classList.add('recording');
      showToast('Merekam... klik lagi untuk berhenti.');
    } catch (e) { showToast('Izin mic ditolak: ' + e.message); }
  } else {
    state.micActive = false;
    btn.classList.remove('recording');
    const rate = state.audioCtx ? state.audioCtx.sampleRate : 44100;
    try { state.micNode.disconnect(); } catch (e) {}
    try { state.micStream.getTracks().forEach(t => t.stop()); } catch (e) {}
    try { await state.audioCtx.close(); } catch (e) {}
    const wav = encodeWav16k(state.pcmChunks, rate);
    showToast('Mentranskripsi suara...');
    const res = await api('/api/voice/transcribe', {
      method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: wav
    });
    if (res.ok && res.text) {
      promptEl.value = res.text;
      autoGrow(promptEl);
      updateSendBtn();
      showToast('Suara berhasil diubah ke teks');
    } else {
      showToast((res.reason || 'Whisper belum terpasang.') + ' Cek menu Models & Setup.', 4500);
    }
  }
}

async function speakText(txt) {
  try {
    const res = await fetch('/api/voice/speak', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: txt })
    });
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('audio/wav')) {
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audio.onended = () => URL.revokeObjectURL(url);
      await audio.play();
      return;
    }
  } catch (e) {}
  if ('speechSynthesis' in window) {
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(String(txt).replace(/[#*_`|>~]/g, ' ').slice(0, 500));
    u.lang = 'id-ID';
    window.speechSynthesis.speak(u);
  }
}

/* ---- Proactive Alerts, Tasks & Reminders ---- */
async function loadAlerts() {
  const data = await api('/api/alerts');
  const el = document.getElementById('alertsList');
  const alerts = data.alerts || [];
  el.innerHTML = alerts.length ? alerts.map(a => `
    <div class="list-row ${esc(a.severity)}">
      <div class="list-main">
        <strong>${esc(a.title)}</strong>
        <p>${esc(a.message)} &bull; ${esc(a.created_at)}</p>
      </div>
      <div style="display:flex;gap:6px">
        ${a.action_prompt ? `<button class="btn btn-primary" onclick='runAlertAction(${JSON.stringify(a.profile)}, ${JSON.stringify(a.action_prompt)})'>Tindaklanjuti</button>` : ''}
        <button class="btn btn-ghost" onclick="dismissAlert('${esc(a.id)}')">Tutup</button>
      </div>
    </div>`).join('') : '<p class="empty-state">Tidak ada peringatan aktif saat ini.</p>';

  for (const a of alerts) {
    if (!state.seenAlertIds.has(a.id)) {
      state.seenAlertIds.add(a.id);
      if (a.category === 'duet_task' || a.category === 'reminder') {
        showToast(a.title, 4200);
        if (state.speakEnabled) speakText(a.title + '. ' + a.message);
      }
    }
  }
}

async function runAlertAction(prof, prompt) {
  if (prof && prof !== state.profile) await switchProfile(prof);
  showTab('chat');
  sendMessage(prompt);
}

async function scanAlerts() {
  await api('/api/alerts/scan', { method: 'POST' });
  await loadAlerts();
  await refreshStatus();
  showToast('Scan proaktif selesai');
}

async function dismissAlert(id) {
  await api('/api/alerts/dismiss', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({id}) });
  await loadAlerts();
  await refreshStatus();
}

async function loadTasks() {
  const data = await api('/api/tasks');
  const el = document.getElementById('tasksList');
  const tasks = data.tasks || [];
  el.innerHTML = tasks.length ? tasks.map(t => `
    <div class="list-row ${t.status === 'done' ? 'success' : (t.status === 'error' ? 'warn' : 'info')}">
      <div class="list-main">
        <strong>#${esc(t.id)} &bull; ${esc(t.status.toUpperCase())} (${esc(t.profile)})</strong>
        <p>${esc(t.prompt)}</p>
        ${t.answer ? `<p style="color:var(--text);margin-top:6px">${esc(t.answer.slice(0,260))}${t.answer.length>260?'...':''}</p>` : ''}
        ${t.error ? `<p style="color:var(--danger)">${esc(t.error)}</p>` : ''}
      </div>
      ${t.saved_files && t.saved_files.length ? t.saved_files.map(f => `<a class="btn btn-ghost" href="${esc(f.url)}" download>${esc(f.filename)}</a>`).join('') : ''}
    </div>`).join('') : '<p class="empty-state">Belum ada tugas background Duet.</p>';
}

async function loadReminders() {
  const data = await api(`/api/reminders?profile=${encodeURIComponent(state.profile)}`);
  const el = document.getElementById('remindersList');
  const items = data.reminders || [];
  el.innerHTML = items.length ? items.map(r => `
    <div class="list-row info">
      <div class="list-main">
        <strong>${esc(r.text)}</strong>
        <p>Jadwal: ${esc(r.due_at)} ${r.notified ? '• Sudah diingatkan' : ''}</p>
      </div>
      <button class="btn btn-danger" onclick="delReminder('${esc(r.id)}')">Hapus</button>
    </div>`).join('') : '<p class="empty-state">Belum ada pengingat.</p>';
}

async function addReminder(ev) {
  ev.preventDefault();
  const text = document.getElementById('remText').value.trim();
  const due_at = document.getElementById('remDue').value.replace('T', ' ');
  if (!text || !due_at) return;
  await api('/api/reminders', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ profile: state.profile, text, due_at })
  });
  document.getElementById('remText').value = '';
  loadReminders();
  showToast('Pengingat tersimpan');
}

async function delReminder(id) {
  await api(`/api/reminders?profile=${encodeURIComponent(state.profile)}&id=${encodeURIComponent(id)}`, { method: 'DELETE' });
  loadReminders();
}

/* ---- Knowledge & Files ---- */
async function searchKnowledge(ev) {
  ev.preventDefault();
  const q = document.getElementById('searchQuery').value.trim();
  if (!q) return;
  const res = await api('/api/search', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ query: q })
  });
  const el = document.getElementById('searchResults');
  const rows = res.results || [];
  el.innerHTML = rows.length ? rows.map(r => `
    <div class="list-row info"><div class="list-main">
      <strong>${esc(r.filename)} &bull; ${esc(r.section)}</strong>
      <p style="white-space:pre-wrap;color:var(--text)">${esc(r.content.slice(0,420))}</p>
    </div></div>`).join('') : '<p class="empty-state">Tidak ditemukan hasil yang cocok.</p>';
}

async function loadFiles() {
  const res = await api('/api/files');
  const outs = res.output || [];
  const docs = res.docs || [];
  document.getElementById('outputList').innerHTML = outs.length ? outs.map(f => `
    <div class="list-row success">
      <div class="list-main"><strong>${esc(f.filename)}</strong><p>${f.size} bytes &bull; ${esc(f.mtime)}</p></div>
      <a class="btn btn-primary" href="${esc(f.url)}" download>Unduh</a>
    </div>`).join('') : '<p class="empty-state">Belum ada file export.</p>';
  document.getElementById('docsList').innerHTML = docs.length ? docs.map(f => `
    <div class="list-row info">
      <div class="list-main"><strong>${esc(f.filename)}</strong><p>${f.chunks} bagian terindeks &bull; ${f.size} bytes</p></div>
    </div>`).join('') : '<p class="empty-state">Folder /docs masih kosong.</p>';
}

/* ---- Models & Setup (Ollama SAC-Safe + Option A GGUF Downloader) ---- */
const COMPAT_LABEL = {
  recommended: '★ Direkomendasikan',
  compatible: 'Bisa Jalan',
  heavy: 'Agak Berat',
  unsupported: 'Tidak Disarankan'
};

function getCompatEntry(idOrOllama) {
  const models = (state.device && state.device.models) ? state.device.models : [];
  return models.find(m => m.id === idOrOllama || m.ollama === idOrOllama) || null;
}

function compatBadgeHtml(idOrOllama) {
  const c = getCompatEntry(idOrOllama);
  if (!c) return '';
  const lbl = COMPAT_LABEL[c.status] || c.status;
  return `<span class="compat-badge ${esc(c.status)}" title="${esc(c.reason || '')}">${esc(lbl)}</span>`;
}

function renderDeviceCheck(dev) {
  if (!dev) return;
  state.device = dev;

  const sumBar = document.getElementById('deviceSummaryLine');
  if (sumBar) {
    const pills = [];
    if (dev.device_name || dev.os_label) pills.push(dev.device_name || dev.os_label);
    if (dev.ram_total_gb) pills.push(`RAM ${dev.ram_total_gb} GB`);
    if (dev.storage_free_gb) pills.push(`Sisa ${dev.storage_free_gb} GB`);
    sumBar.innerHTML = pills.map(p => `<span class="dev-mini-pill">${esc(p)}</span>`).join('');
  }

  const stats = document.getElementById('deviceStatsGrid');
  if (stats) {
    const gpuTxt = dev.gpu_vram_gb > 0 ? `${dev.gpu_name} (${dev.gpu_vram_gb} GB)` : (dev.gpu_name || 'CPU-only');
    stats.innerHTML = [
      ['Perangkat', dev.device_name || dev.os_label || '-'],
      ['RAM Total / Bebas', `${dev.ram_total_gb} GB / ${dev.ram_avail_gb} GB`],
      ['CPU', `${dev.cpu_cores} core • ${dev.arch || ''}`],
      ['Storage Bebas', dev.storage_free_gb ? `${dev.storage_free_gb} GB` : '-'],
      ['Akselerasi', dev.is_mobile ? 'ARM64 Mobile CPU' : gpuTxt],
      ['Profil Perangkat', dev.tier_label || '-']
    ].map(([k, v]) => `<div class="dev-stat"><div class="ds-lbl">${esc(k)}</div><div class="ds-val">${esc(v)}</div></div>`).join('');
  }

  const deskWrap = document.getElementById('desktopEngineWrap');
  if (deskWrap) deskWrap.style.display = dev.is_mobile ? 'none' : 'block';

  const recBox = document.getElementById('deviceRecBox');
  if (recBox) {
    recBox.style.display = 'flex';
    document.getElementById('deviceRecTitle').textContent = `Rekomendasi: ${dev.recommended_name} (${dev.recommended_size_label})`;
    document.getElementById('deviceRecDesc').textContent = dev.summary || '';
  }
  const warnBox = document.getElementById('deviceWarnBox');
  if (warnBox) {
    if (dev.storage_warning) {
      warnBox.style.display = 'block';
      warnBox.textContent = dev.storage_warning;
    } else {
      warnBox.style.display = 'none';
    }
  }
}

async function loadDeviceCheck(notify = false) {
  try {
    const dev = await api('/api/device');
    renderDeviceCheck(dev);
    if (notify) showToast(`Cek selesai — saran: ${dev.recommended_name}`);
  } catch (e) {
    if (notify) showToast('Gagal memeriksa spesifikasi perangkat');
  }
}

async function downloadRecommendedModel() {
  if (!state.device) await loadDeviceCheck(false);
  const dev = state.device;
  if (!dev) return;
  if (state.activeBackend === 'ollama') {
    await pullOllama(dev.recommended_ollama || 'qwen2.5:1.5b');
  } else {
    await downloadModel(dev.recommended_gguf_id || 'qwen25_1.5b');
  }
}

async function loadModels() {
  try {
    const data = await api('/api/models');
    if (data.device) renderDeviceCheck(data.device);
    const dev = data.device || state.device || {};
    const isMobileDev = Boolean(dev.is_mobile);
    const mode = data.backend_mode || 'auto';
    document.querySelectorAll('#backendSwitch button').forEach(b => {
      b.classList.toggle('active', b.dataset.backend === mode);
    });

    const oll = data.ollama || {};
    const connPill = document.getElementById('ollamaConnPill');
    if (connPill) {
      const hostLabel = String(oll.url || '127.0.0.1:11434').replace(/^https?:\/\//i, '');
      if (oll.reachable) {
        connPill.innerHTML = `<span class="s-dot ok"></span>Ollama aktif (${esc(hostLabel)})`;
      } else if (oll.cli_found) {
        connPill.innerHTML = `<span class="s-dot warn"></span>Ollama terpasang (belum jalan)`;
      } else {
        connPill.innerHTML = `<span class="s-dot err"></span>Ollama belum terpasang`;
      }
    }

    const eng = data.engines || {};
    const engStrip = document.getElementById('engineStrip');
    if (engStrip) {
      engStrip.innerHTML = [
        ['Ollama', eng.ollama],
        ['llama-server', eng.llama],
        ['whisper-cli', eng.whisper],
        ['piper', eng.piper]
      ].map(([name, ok]) =>
        `<span class="engine-pill"><span class="s-dot ${ok ? 'ok' : 'err'}"></span>${esc(name)}: <strong>${ok ? 'Siap' : 'Belum ada'}</strong></span>`
      ).join('');
    }

    const useOllama = !isMobileDev && (mode === 'ollama' || (mode === 'auto' && oll.reachable));
    const backendTag = document.getElementById('unifiedBackendTag');
    if (backendTag) backendTag.textContent = useOllama ? 'Ollama (Lokal)' : 'Qwen 2.5 GGUF';

    let anyDownloading = false;
    let activeDl = null;
    let activeItemName = '';

    const unifiedRows = [];
    if (useOllama) {
      for (const item of (oll.catalog || [])) {
        const pull = item.pull || {};
        const downloading = pull.state === 'downloading';
        if (downloading) {
          anyDownloading = true;
          activeDl = { name: item.title || item.name, pct: pull.percent || 0, sub: pull.status_text || 'Mengunduh...' };
        }
        if (item.active) activeItemName = item.title || item.name;
        const pct = pull.percent || 0;
        let btnHtml = '';
        if (downloading) {
          btnHtml = `<span class="um-size">${pct}%</span>`;
        } else if (item.active) {
          btnHtml = `<span class="mc-tag ok">Aktif</span>`;
        } else if (item.installed) {
          btnHtml = `<button class="btn btn-primary" onclick="selectOllamaModel('${esc(item.name)}')">Pakai</button>`;
        } else if (!oll.reachable) {
          btnHtml = `<span class="um-size">Jalankan Ollama dulu</span>`;
        } else {
          btnHtml = `<button class="btn btn-accent" onclick="pullOllama('${esc(item.name)}')">Unduh</button>`;
        }
        const compat = compatBadgeHtml(item.name);
        const desc = (item.desc || '').trim();
        unifiedRows.push(`
          <div class="um-row ${item.active ? 'active' : ''}">
            <div class="um-top">
              <div class="um-info">
                <div class="um-title">${esc(item.title || item.name)} <span class="um-size">${esc(item.size_label || '')}</span> ${compat}</div>
                <div class="um-desc">${esc(desc)}${item.installed && !item.active ? ` • Terpasang (${item.installed_mb} MB)` : ''}</div>
              </div>
              <div class="um-actions">${btnHtml}</div>
            </div>
            ${downloading ? `<div class="progress-bar" style="margin:0"><div class="progress-fill" style="width:${pct}%"></div></div><div class="um-prog-meta"><span>${esc(pull.status_text || 'Mengunduh...')}</span><span>${pct}%</span></div>` : ''}
            ${pull.state === 'error' && pull.error ? `<div style="font-size:11.5px;color:var(--danger)">Error: ${esc(pull.error)}</div>` : ''}
          </div>`);
      }
    } else {
      for (const item of (data.catalog || []).filter(i => i.kind === 'llm')) {
        const dl = item.download || {};
        const downloading = dl.state === 'downloading';
        const pct = dl.percent || 0;
        const mbDone = ((dl.downloaded_bytes || 0) / (1024 * 1024)).toFixed(1);
        const mbTotal = ((dl.total_bytes || 0) / (1024 * 1024)).toFixed(1);
        if (downloading) {
          anyDownloading = true;
          activeDl = { name: item.name, pct, sub: `${mbDone}/${mbTotal} MB • ${dl.speed_mbps || 0} MB/s` };
        }
        if (item.active) activeItemName = item.name;
        let btnHtml = '';
        if (downloading) {
          btnHtml = `<button class="btn btn-danger" onclick="cancelModel('${esc(item.id)}')">Batal</button>`;
        } else if (item.active) {
          btnHtml = `<span class="mc-tag ok">Aktif</span>`;
        } else if (item.installed) {
          btnHtml = `<button class="btn btn-primary" onclick="selectModel('${esc(item.filename)}')">Pakai</button>`;
        } else {
          btnHtml = `<button class="btn btn-accent" onclick="downloadModel('${esc(item.id)}')">Unduh</button>`;
        }
        const compat = compatBadgeHtml(item.id);
        unifiedRows.push(`
          <div class="um-row ${item.active ? 'active' : ''}">
            <div class="um-top">
              <div class="um-info">
                <div class="um-title">${esc(item.name)} <span class="um-size">${esc(item.size_label || '')}</span> ${compat}</div>
                <div class="um-desc">${esc(item.desc || '')}${item.installed && !item.active ? ` • Terpasang (${item.installed_mb} MB)` : ''}</div>
              </div>
              <div class="um-actions">${btnHtml}</div>
            </div>
            ${downloading ? `<div class="progress-bar" style="margin:0"><div class="progress-fill" style="width:${pct}%"></div></div><div class="um-prog-meta"><span>${mbDone} / ${mbTotal} MB (${dl.speed_mbps || 0} MB/s)</span><span>${pct}%</span></div>` : ''}
            ${dl.state === 'error' && dl.error ? `<div style="font-size:11.5px;color:var(--danger)">Error: ${esc(dl.error)}</div>` : ''}
          </div>`);
      }
    }

    const uList = document.getElementById('unifiedModelsList');
    if (uList) uList.innerHTML = unifiedRows.join('') || '<div style="font-size:13px;color:var(--muted)">Daftar model belum tersedia.</div>';

    const vGrid = document.getElementById('voiceModelsGrid');
    if (vGrid && !isMobileDev) {
      const voiceItems = (data.catalog || []).filter(i => i.kind !== 'llm');
      vGrid.innerHTML = voiceItems.map(item => {
        const dl = item.download || {};
        const downloading = dl.state === 'downloading';
        if (downloading) anyDownloading = true;
        const pct = dl.percent || 0;
        let actions = '';
        if (downloading) actions = `<button class="btn btn-danger" onclick="cancelModel('${esc(item.id)}')">Batal</button><span class="mc-meta">${pct}%</span>`;
        else if (item.installed) actions = `<span class="mc-meta">Tersimpan (${item.installed_mb} MB)</span>`;
        else actions = `<button class="btn btn-accent" onclick="downloadModel('${esc(item.id)}')">Unduh ${esc(item.size_label)}</button>`;
        return `<div class="model-card"><div class="mc-top"><div><h3>${esc(item.name)}</h3><div class="mc-meta">${esc(item.tag || '')}</div></div><span class="mc-tag">${esc(item.size_label)}</span></div><p class="mc-desc">${esc(item.desc || '')}</p>${downloading ? `<div class="progress-bar"><div class="progress-fill" style="width:${pct}%"></div></div>` : ''}<div class="mc-actions">${actions}</div></div>`;
      }).join('');
    }

    const heroPill = document.getElementById('modelHeroStatusPill');
    if (heroPill) {
      if (activeItemName) {
        heroPill.innerHTML = `<span class="s-dot ok"></span>Aktif: ${esc(activeItemName)}`;
      } else if (activeDl) {
        heroPill.innerHTML = `<span class="s-dot warn"></span>Mengunduh ${activeDl.pct}%`;
      } else {
        heroPill.innerHTML = `<span class="s-dot err"></span>Belum terpasang`;
      }
    }
    const heroProg = document.getElementById('heroDlProg');
    const recBtn = document.getElementById('btnDownloadRec');
    if (activeDl && heroProg) {
      heroProg.style.display = 'block';
      document.getElementById('heroDlProgFill').style.width = `${activeDl.pct}%`;
      document.getElementById('heroDlProgText').textContent = `Mengunduh ${activeDl.name} — ${activeDl.pct}% (${activeDl.sub})`;
      if (recBtn) recBtn.style.display = 'none';
    } else if (heroProg) {
      heroProg.style.display = 'none';
      if (recBtn) {
        const recId = useOllama ? dev.recommended_ollama : dev.recommended_gguf_id;
        const alreadyInstalled = useOllama
          ? (oll.catalog || []).some(i => i.name === recId && i.installed)
          : (data.catalog || []).some(i => i.id === recId && i.installed);
        recBtn.style.display = alreadyInstalled ? 'none' : 'inline-flex';
      }
    }

    if (activeDl) {
      document.getElementById('setupProg').style.display = 'block';
      document.getElementById('setupProgFill').style.width = `${activeDl.pct}%`;
      document.getElementById('setupBannerText').textContent = `Mengunduh ${activeDl.name}... ${activeDl.pct}%`;
      document.getElementById('btnQuickDl').style.display = 'none';
    }

    if (!anyDownloading && !document.getElementById('tab-models').classList.contains('active')) {
      stopModelsPoll();
    }
  } catch (e) {}
}

/* ---- Local Memory & Brief AI ---- */
const BRIEF_PRESETS = {
  casual: 'Jawab singkat, santai, langsung ke inti dalam Bahasa Indonesia yang natural. Pakai poin seperlunya saja.',
  formal: 'Jawab dengan Bahasa Indonesia yang rapi, terstruktur, dan profesional. Gunakan heading atau tabel bila relevan.',
  ops: 'Fokus pada angka akurat, cek stok/kas/dokumen lokal terlebih dahulu, dan siapkan format siap-Excel atau siap-Word dengan satuan Rupiah yang jelas.'
};

function updateMemoryBadge(mem) {
  const cnt = (mem && typeof mem.count === 'number') ? mem.count : 0;
  const badge = document.getElementById('memoryBadge');
  if (badge) {
    badge.textContent = String(cnt);
    badge.style.display = cnt > 0 ? 'inline-block' : 'none';
  }
}

function renderMemory(mem) {
  if (!mem) return;
  const enabled = mem.enabled !== false;
  const enBtn = document.getElementById('memEnabledBtn');
  if (enBtn) {
    enBtn.classList.toggle('on', enabled);
    enBtn.textContent = enabled ? 'Memori: Aktif' : 'Memori: Nonaktif';
  }
  const briefEl = document.getElementById('memBriefInput');
  if (briefEl && document.activeElement !== briefEl) {
    briefEl.value = mem.brief || '';
  }
  updateBriefCounter();
  const items = Array.isArray(mem.items) ? mem.items : [];
  const cntLbl = document.getElementById('memCountLabel');
  if (cntLbl) cntLbl.textContent = `(${items.length})`;
  const clearBtn = document.getElementById('memClearAllBtn');
  if (clearBtn) clearBtn.style.display = items.length > 0 ? 'inline-flex' : 'none';
  const listEl = document.getElementById('memItemList');
  if (listEl) {
    if (!items.length) {
      listEl.innerHTML = '<div style="font-size:13px;color:var(--muted);padding:6px 2px">Belum ada memori tersimpan. Tambahkan info tentang dirimu, kebiasaan kerja, atau catatan penting agar AI lebih nyambung.</div>';
    } else {
      listEl.innerHTML = items.map(it => `
        <div class="mem-item">
          <div class="mem-item-body">
            <div class="mem-item-meta">
              <span class="mem-cat-tag">${esc(it.category || 'profil')}</span>
              <span class="mem-item-time">${esc(it.created_at || '')}</span>
            </div>
            <div class="mem-item-text">${esc(it.text || '')}</div>
          </div>
          <button type="button" class="mem-del-btn" onclick="deleteMemoryItem('${esc(it.id)}')" title="Hapus memori">&times;</button>
        </div>
      `).join('');
    }
  }
  updateMemoryBadge({ count: items.length, enabled });
}

function updateBriefCounter() {
  const el = document.getElementById('memBriefInput');
  const c = document.getElementById('memBriefCount');
  if (el && c) c.textContent = `${el.value.length} / 1500 karakter`;
}

function applyBriefPreset(key) {
  const el = document.getElementById('memBriefInput');
  if (!el || !BRIEF_PRESETS[key]) return;
  el.value = BRIEF_PRESETS[key];
  updateBriefCounter();
  el.focus();
}

async function loadMemory() {
  try {
    const res = await api('/api/memory');
    if (res.ok) renderMemory(res);
  } catch (e) {}
}

async function toggleMemoryEnabled() {
  const btn = document.getElementById('memEnabledBtn');
  const next = !(btn && btn.classList.contains('on'));
  const res = await api('/api/memory/brief', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled: next })
  });
  if (res.ok) {
    renderMemory(res);
    showToast(next ? 'Memori lokal diaktifkan' : 'Memori lokal dinonaktifkan sementara');
  }
}

async function saveMemoryBrief() {
  const el = document.getElementById('memBriefInput');
  const res = await api('/api/memory/brief', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ brief: el ? el.value : '' })
  });
  if (res.ok) {
    renderMemory(res);
    showToast('Brief lokal tersimpan');
  }
}

async function addMemoryItem() {
  const inp = document.getElementById('memItemInput');
  const cat = document.getElementById('memItemCat');
  const txt = inp ? inp.value.trim() : '';
  if (!txt) { showToast('Tulis isi memori dulu'); return; }
  const res = await api('/api/memory/item', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text: txt, category: cat ? cat.value : 'profil' })
  });
  if (res.ok) {
    if (inp) inp.value = '';
    renderMemory(res);
    showToast('Memori tersimpan lokal');
  } else {
    showToast(res.error || 'Gagal menyimpan memori');
  }
}

async function deleteMemoryItem(id) {
  const res = await api('/api/memory/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id })
  });
  if (res.ok) renderMemory(res);
}

async function clearAllMemory() {
  const res = await api('/api/memory/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ clear_all: true })
  });
  if (res.ok) {
    renderMemory(res);
    showToast('Semua memori lokal dihapus');
  }
}

/* ---- Mobile Keyboard Detector (keeps top bar & chat clean when typing) ---- */
function initKeyboardDetector() {
  const syncKb = () => {
    const mobile = isMobile();
    const vv = window.visualViewport;
    const focused = document.activeElement && document.activeElement.id === 'prompt';
    const shrunk = vv ? (vv.height < window.innerHeight * 0.78) : false;
    document.body.classList.toggle('kb-open', Boolean(mobile && (shrunk || focused)));
  };
  if (window.visualViewport) window.visualViewport.addEventListener('resize', syncKb);
  window.addEventListener('resize', syncKb);
  promptEl.addEventListener('focus', () => { syncKb(); setTimeout(syncKb, 200); });
  promptEl.addEventListener('blur', () => setTimeout(syncKb, 120));
  const briefEl = document.getElementById('memBriefInput');
  if (briefEl) briefEl.addEventListener('input', updateBriefCounter);
}

function startModelsPoll() {
  stopModelsPoll();
  state.modelsPollTimer = setInterval(() => { loadModels(); refreshStatus(); }, 1000);
}
function stopModelsPoll() {
  if (state.modelsPollTimer) { clearInterval(state.modelsPollTimer); state.modelsPollTimer = null; }
}

async function setBackendMode(backend) {
  const res = await api('/api/backend/config', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ backend })
  });
  if (res.ok) {
    showToast(`Mode mesin diubah ke ${backend.toUpperCase()}`);
    await refreshStatus();
    await loadModels();
  } else {
    showToast('Gagal mengubah mode mesin: ' + (res.error || 'unknown'));
  }
}

async function pullOllama(model) {
  const res = await api('/api/ollama/pull', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ model })
  });
  if (res.ok) { showToast(`Mengunduh ${model} via Ollama...`); loadModels(); startModelsPoll(); }
  else showToast('Gagal pull Ollama: ' + (res.error || 'unknown'));
}

async function selectOllamaModel(model) {
  const res = await api('/api/backend/config', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ backend: 'ollama', ollama_model: model })
  });
  if (res.ok) { showToast(`Ollama aktif memakai ${model}`); await refreshStatus(); await loadModels(); }
  else showToast('Gagal memilih model Ollama: ' + (res.error || 'unknown'));
}

async function downloadModel(id) {
  const res = await api('/api/models/download', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ id })
  });
  if (res.ok) { showToast('Unduhan dimulai...'); loadModels(); startModelsPoll(); }
  else showToast('Gagal mulai unduhan: ' + (res.error || 'unknown'));
}

async function quickDownloadDefault() {
  const recOll = (state.device && state.device.recommended_ollama) ? state.device.recommended_ollama : 'qwen2.5:1.5b';
  const recGguf = (state.device && state.device.recommended_gguf_id) ? state.device.recommended_gguf_id : 'qwen25_1.5b';
  if (state.activeBackend === 'ollama') {
    await pullOllama(recOll);
  } else if (state.llmState === 'sac_blocked') {
    await setBackendMode('ollama');
  } else {
    await downloadModel(recGguf);
  }
  showTab('models');
}

async function cancelModel(id) {
  await api('/api/models/cancel', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ id })
  });
  showToast('Unduhan dibatalkan');
  loadModels();
}

async function selectModel(filename) {
  const res = await api('/api/backend/config', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ backend: 'llama' })
  });
  const sel = await api('/api/models/select', {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ filename })
  });
  if (sel.ok) { showToast(`Memuat ${filename}...`); refreshStatus(); loadModels(); }
  else showToast('Gagal mengganti model: ' + (sel.error || res.error || 'unknown'));
}

/* ---- Shutdown Server (for pythonw.exe windowless launches) ---- */
async function shutdownServer() {
  if (!confirm('Matikan server lokal KitaPelita sekarang?')) return;
  try { await api('/api/shutdown', { method: 'POST' }); } catch (e) {}
  document.body.innerHTML = '<div style="height:100vh;display:grid;place-items:center;background:#171717;color:#ececec;font-family:system-ui;text-align:center;padding:24px"><div><h2 style="margin-bottom:8px">KitaPelita dimatikan</h2><p style="color:#8e8e8e;font-size:14px">Kamu bisa menutup jendela ini. Jalankan lagi dari ikon Desktop kapan saja.</p></div></div>';
  setTimeout(() => { try { window.close(); } catch (e) {} }, 350);
}

/* ---- Repo Auto-Update & Changelog ---- */
let updatingNow = false;

function renderUpdateState(upd) {
  if (!upd) return;
  state.update = upd;
  const ver = 'v' + (upd.version || '0.5.0');
  const shortInstalled = upd.installed_sha ? upd.installed_sha.slice(0, 7) : '';
  const shortLatest = upd.latest_sha ? upd.latest_sha.slice(0, 7) : '';

  const tbVer = document.getElementById('tbVersionText');
  if (tbVer) tbVer.textContent = ver;
  const updPill = document.getElementById('updVersionPill');
  if (updPill) updPill.textContent = shortInstalled ? `${ver} (${shortInstalled})` : ver;
  const clPill = document.getElementById('clVersionPill');
  if (clPill) clPill.textContent = ver;

  const avail = !!upd.update_available;
  const needRestart = !!upd.needs_restart;
  const dot = document.getElementById('tbUpdateDot');
  if (dot) dot.classList.toggle('show', avail && !needRestart);

  const tbBtn = document.getElementById('tbUpdateBtn');
  const tbTxt = document.getElementById('tbUpdateText');
  if (tbBtn && tbTxt) {
    if (needRestart) {
      tbBtn.style.display = 'inline-flex';
      tbTxt.textContent = 'Restart KitaPelita';
    } else if (avail) {
      tbBtn.style.display = 'inline-flex';
      const lblVer = upd.latest_version ? `v${upd.latest_version}` : 'Tersedia';
      tbTxt.textContent = updatingNow ? 'Mengunduh...' : `Update ${lblVer}`;
    } else {
      tbBtn.style.display = 'none';
    }
  }

  let statusLine = `Versi lokal: ${ver}`;
  if (needRestart) {
    statusLine = `Update ke ${ver} (${shortInstalled}) berhasil dipasang! Klik Restart KitaPelita untuk memakai versi baru.`;
  } else if (avail) {
    const newVerTxt = upd.latest_version ? `v${upd.latest_version}` : (shortLatest || 'terbaru');
    statusLine = `Update tersedia di ${upd.repo || 'GitHub'} (${newVerTxt}${upd.latest_message ? ': ' + upd.latest_message : ''}).`;
  } else if (upd.offline) {
    statusLine = `Offline — cek pembaruan dilewati (${ver}${shortInstalled ? ' • ' + shortInstalled : ''}).`;
  } else if (upd.last_checked_at) {
    statusLine = `Sudah versi terbaru (${ver}${shortInstalled ? ' • ' + shortInstalled : ''}). Terakhir dicek ${upd.last_checked_at}.`;
  }

  const stEl = document.getElementById('updStatusText');
  if (stEl) stEl.textContent = statusLine;
  const btnInst = document.getElementById('btnInstallUpd');
  if (btnInst) btnInst.style.display = (avail && !needRestart) ? 'inline-flex' : 'none';
  const btnRest = document.getElementById('btnRestartUpd');
  if (btnRest) btnRest.style.display = needRestart ? 'inline-flex' : 'none';

  const clTitle = document.getElementById('clUpdateTitle');
  const clSub = document.getElementById('clUpdateSub');
  const clInst = document.getElementById('clBtnInstall');
  const clRest = document.getElementById('clBtnRestart');
  if (clTitle) clTitle.textContent = needRestart ? 'Update siap dipakai' : (avail ? 'Update Tersedia!' : 'Status Versi');
  if (clSub) clSub.textContent = statusLine;
  if (clInst) clInst.style.display = (avail && !needRestart) ? 'inline-flex' : 'none';
  if (clRest) clRest.style.display = needRestart ? 'inline-flex' : 'none';
}

function handleTopUpdateClick() {
  if (state.update && state.update.needs_restart) {
    restartEverydAI();
  } else {
    runOneClickUpdate();
  }
}

async function checkUpdates(silent = false) {
  const btn = document.getElementById('btnCheckUpd');
  const clBtn = document.getElementById('clBtnCheck');
  if (!silent) {
    if (btn) btn.disabled = true;
    if (clBtn) clBtn.disabled = true;
  }
  try {
    const res = await api('/api/update/check', { method: 'POST' });
    renderUpdateState(res);
    if (!silent) {
      if (res.offline) showToast('Offline — tidak bisa cek update ke GitHub');
      else if (res.update_available) showToast('Update tersedia! Klik Install Update.');
      else showToast('KitaPelita sudah versi terbaru');
    }
  } catch (e) {
    if (!silent) showToast('Gagal cek update');
  } finally {
    if (btn) btn.disabled = false;
    if (clBtn) clBtn.disabled = false;
  }
}

async function runOneClickUpdate() {
  if (updatingNow) return;
  updatingNow = true;
  renderUpdateState(state.update);
  showToast('Mengunduh & memasang update KitaPelita dari GitHub...');
  try {
    const res = await api('/api/update/install', { method: 'POST' });
    if (res.status) renderUpdateState(res.status);
    if (!res.ok) {
      showToast(res.error || 'Gagal install update');
      return;
    }
    if (res.mode === 'android_installer') {
      showToast(res.message || 'Installer Android dibuka — tap Install untuk menyelesaikan update.', 5000);
      return;
    }
    showToast(`Update terpasang (${res.updated_files} file). Memuat ulang...`);
    await restartEverydAI();
  } catch (e) {
    showToast('Gagal mengunduh update: ' + e.message);
  } finally {
    updatingNow = false;
    renderUpdateState(state.update);
  }
}

async function restartEverydAI() {
  showToast('Memulai ulang KitaPelita...');
  try { await api('/api/restart', { method: 'POST' }); } catch (e) {}
  for (let i = 0; i < 30; i++) {
    await new Promise(r => setTimeout(r, 500));
    try {
      const r = await fetch('/api/status', { cache: 'no-store' });
      if (r.ok) { location.reload(); return; }
    } catch (e) {}
  }
  location.reload();
}

async function openChangelogModal() {
  document.getElementById('changelogModal').classList.add('open');
  try {
    const data = await api('/api/changelog');
    const secWrap = document.getElementById('clSectionsWrap');
    const secs = data.sections || [];
    let upHtml = '';
    if (data.upcoming_release && data.upcoming_release.version) {
      const up = data.upcoming_release;
      const upLines = String(up.body || '').split(/\r?\n/).map(l => l.trim()).filter(Boolean);
      const upItems = upLines.map(l => l.startsWith('- ') || l.startsWith('* ') ? `<li>${formatInlineMd(l.slice(2))}</li>` : `<li>${formatInlineMd(l)}</li>`).join('');
      upHtml = `
        <div class="changelog-sec" style="margin-bottom:10px;border-color:var(--accent-border);background:var(--accent-soft)">
          <h4>✨ Tersedia: ${esc(up.title || ('v' + up.version))} ${up.date ? `<span style="font-weight:400;font-size:11.5px;color:var(--muted)">(${esc(up.date)})</span>` : ''}</h4>
          ${upItems ? `<ul>${upItems}</ul>` : '<p style="font-size:12.5px;color:var(--muted);margin:0">Klik Install Update di atas untuk memasang versi terbaru.</p>'}
        </div>`;
    }
    if (secs.length) {
      secWrap.innerHTML = upHtml + secs.map(s => `
        <div class="changelog-sec" style="margin-bottom:10px">
          <h4>${esc(s.title)}</h4>
          <ul>${(s.items || []).map(it => `<li>${formatInlineMd(it)}</li>`).join('')}</ul>
        </div>
      `).join('');
    } else {
      secWrap.innerHTML = `<div class="changelog-sec"><pre style="white-space:pre-wrap;font-size:12.5px;color:var(--muted)">${esc(data.markdown || 'Belum ada catatan rilis.')}</pre></div>`;
    }
    const cWrap = document.getElementById('clCommitsWrap');
    const cList = document.getElementById('clCommitsList');
    const commits = data.recent_commits || [];
    if (commits.length) {
      cWrap.style.display = 'block';
      cList.innerHTML = commits.map(c => `
        <div class="commit-row">
          <span class="commit-sha">${esc(c.sha || '')}</span>
          <span style="flex:1;color:var(--text)">${esc(c.message || '')}</span>
          <span style="color:var(--muted);font-size:11px">${esc(c.date || '')}</span>
        </div>
      `).join('');
    } else {
      cWrap.style.display = 'none';
    }
  } catch (e) {
    showToast('Gagal memuat changelog');
  }
}

function closeChangelogModal() {
  document.getElementById('changelogModal').classList.remove('open');
}

/* ---- Pure Vanilla JS Offline Slippy Map Viewer (MBTiles) ---- */
function lonToX(lon, z) { return ((lon + 180) / 360) * Math.pow(2, z); }
function latToY(lat, z) {
  const rad = Math.max(-85, Math.min(85, lat)) * Math.PI / 180;
  return (1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2 * Math.pow(2, z);
}
function xToLon(x, z) { return (x / Math.pow(2, z)) * 360 - 180; }
function yToLat(y, z) {
  const n = Math.PI - (2 * Math.PI * y) / Math.pow(2, z);
  return (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
}

async function initMapView() {
  const info = await api('/api/map/info');
  state.mapInfo = info;
  const empty = document.getElementById('mapEmpty');
  const wrap = document.getElementById('mapWrap');
  if (!info.available) {
    empty.style.display = 'flex'; wrap.style.display = 'none';
    document.getElementById('mapHint').textContent = info.hint || 'Taruh map.mbtiles di folder maps/.';
    return;
  }
  empty.style.display = 'none'; wrap.style.display = 'block';
  if (!state.mapInited) {
    state.mapCenter = { lon: info.center[0], lat: info.center[1], z: info.center[2] };
    bindMapEvents();
    state.mapInited = true;
  }
  document.getElementById('mapMeta').textContent = `${info.name} • Z${info.minzoom}-${info.maxzoom} • ${info.size_mb} MB`;
  renderMapTiles();
}

function renderMapTiles() {
  const canvas = document.getElementById('mapCanvas');
  if (!canvas || !state.mapInfo || !state.mapInfo.available) return;
  const w = canvas.clientWidth || 320, h = canvas.clientHeight || 400;
  const z = state.mapCenter.z;
  const maxIdx = Math.pow(2, z);
  const cx = lonToX(state.mapCenter.lon, z) * 256;
  const cy = latToY(state.mapCenter.lat, z) * 256;
  const left = cx - w / 2, top = cy - h / 2;
  const tx0 = Math.floor(left / 256), tx1 = Math.floor((left + w) / 256);
  const ty0 = Math.floor(top / 256), ty1 = Math.floor((top + h) / 256);
  canvas.innerHTML = '';
  for (let tx = tx0; tx <= tx1; tx++) {
    for (let ty = ty0; ty <= ty1; ty++) {
      if (tx < 0 || ty < 0 || tx >= maxIdx || ty >= maxIdx) continue;
      const img = document.createElement('img');
      img.className = 'map-tile';
      img.src = `/tiles/${z}/${tx}/${ty}`;
      img.style.left = Math.round(tx * 256 - left) + 'px';
      img.style.top = Math.round(ty * 256 - top) + 'px';
      img.onerror = () => { img.style.opacity = '0.08'; };
      canvas.appendChild(img);
    }
  }
  if (state.mapPin) {
    const px = lonToX(state.mapPin.lon, z) * 256 - left;
    const py = latToY(state.mapPin.lat, z) * 256 - top;
    const dot = document.createElement('div');
    dot.className = 'pin'; dot.style.left = px + 'px'; dot.style.top = py + 'px';
    canvas.appendChild(dot);
  }
}

function mapZoom(delta) {
  if (!state.mapInfo || !state.mapInfo.available) return;
  const nz = Math.max(state.mapInfo.minzoom, Math.min(state.mapInfo.maxzoom, state.mapCenter.z + delta));
  if (nz !== state.mapCenter.z) { state.mapCenter.z = nz; renderMapTiles(); }
}

function mapReset() {
  if (!state.mapInfo || !state.mapInfo.available) return;
  state.mapCenter = { lon: state.mapInfo.center[0], lat: state.mapInfo.center[1], z: state.mapInfo.center[2] };
  renderMapTiles();
}

function bindMapEvents() {
  const c = document.getElementById('mapCanvas');
  c.addEventListener('pointerdown', (e) => {
    state.mapDrag = { x: e.clientX, y: e.clientY, moved: false };
    c.setPointerCapture(e.pointerId);
  });
  c.addEventListener('pointermove', (e) => {
    if (!state.mapDrag) return;
    const dx = e.clientX - state.mapDrag.x, dy = e.clientY - state.mapDrag.y;
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) state.mapDrag.moved = true;
    const z = state.mapCenter.z;
    state.mapCenter.lon = xToLon(lonToX(state.mapCenter.lon, z) - dx / 256, z);
    state.mapCenter.lat = yToLat(latToY(state.mapCenter.lat, z) - dy / 256, z);
    state.mapDrag.x = e.clientX; state.mapDrag.y = e.clientY;
    renderMapTiles();
  });
  c.addEventListener('pointerup', (e) => {
    if (state.mapDrag && !state.mapDrag.moved) {
      const rect = c.getBoundingClientRect();
      const z = state.mapCenter.z;
      const px = lonToX(state.mapCenter.lon, z) + (e.clientX - rect.left - rect.width / 2) / 256;
      const py = latToY(state.mapCenter.lat, z) + (e.clientY - rect.top - rect.height / 2) / 256;
      state.mapPin = { lon: xToLon(px, z), lat: yToLat(py, z) };
      document.getElementById('mapPinText').textContent = `Pin: ${state.mapPin.lat.toFixed(5)}, ${state.mapPin.lon.toFixed(5)}`;
      renderMapTiles();
    }
    state.mapDrag = null;
  });
}

(async function boot() {
  try { applyTheme(localStorage.getItem(STORAGE_THEME) || 'light'); } catch (e) { applyTheme('light'); }
  loadConvs();
  syncSidebarBtn();
  initKeyboardDetector();
  await refreshStatus();
  loadMemory();
  renderChatArea();
  renderHistoryList();
  await loadAlerts();
  setTimeout(() => checkUpdates(true), 1500);
  setInterval(() => {
    refreshStatus();
    loadAlerts();
    if (document.getElementById('tab-proactive').classList.contains('active')) loadTasks();
  }, 5000);
})();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# 11. Threading HTTP Server & Request Handler
# ---------------------------------------------------------------------------


def make_handler(app: AgentApp, shutdown_cb: Any = None, restart_cb: Any = None):
    class AgentHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep terminal uncluttered on mobile/laptop
            pass

        def _send_bytes(
            self,
            status: int,
            data: bytes,
            content_type: str,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(status, raw, "application/json; charset=utf-8")

        def _read_body(self) -> bytes:
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                length = 0
            if length < 0 or length > MAX_UPLOAD_BYTES:
                raise ValueError("Ukuran request melebihi batas.")
            return self.rfile.read(length) if length > 0 else b""

        def _read_json(self) -> dict[str, Any]:
            raw = self._read_body()
            if not raw:
                return {}
            obj = json.loads(raw.decode("utf-8", errors="replace"))
            return obj if isinstance(obj, dict) else {}

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            try:
                if path in {"/", "/index.html"}:
                    self._send_bytes(HTTPStatus.OK, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                    return

                if path == "/favicon.ico":
                    ico = BASE_DIR / "assets" / "everydai.ico"
                    if ico.is_file():
                        self._send_bytes(HTTPStatus.OK, ico.read_bytes(), "image/x-icon", {"Cache-Control": "public, max-age=86400"})
                    else:
                        self._send_bytes(HTTPStatus.NO_CONTENT, b"", "image/x-icon")
                    return

                if path == "/api/status":
                    self._send_json(HTTPStatus.OK, app.status())
                    return

                if path == "/api/device":
                    self._send_json(HTTPStatus.OK, app.platform.device_check())
                    return

                if path == "/api/update/status":
                    self._send_json(HTTPStatus.OK, app.updater.status_payload())
                    return

                if path == "/api/changelog":
                    self._send_json(HTTPStatus.OK, app.updater.changelog_payload())
                    return

                if path == "/api/models":
                    self._send_json(HTTPStatus.OK, app.models_status())
                    return

                if path == "/api/alerts":
                    prof = qs.get("profile", [None])[0]
                    self._send_json(HTTPStatus.OK, {"ok": True, "alerts": app.watcher.list_alerts(profile=prof)})
                    return

                if path == "/api/tasks":
                    self._send_json(HTTPStatus.OK, {"ok": True, "tasks": app.tasks.list_tasks()})
                    return

                if path == "/api/memory":
                    self._send_json(HTTPStatus.OK, app.memory.get_state())
                    return

                if path == "/api/reminders":
                    prof = qs.get("profile", [app.active_profile])[0]
                    if prof not in PROFILES:
                        prof = app.active_profile
                    self._send_json(HTTPStatus.OK, {"ok": True, "reminders": app.watcher.list_reminders(prof)})
                    return

                if path == "/api/files":
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "profile": app.active_profile,
                            "docs": app.rag.list_docs(app.active_profile),
                            "output": app.list_output_files(),
                        },
                    )
                    return

                if path == "/api/map/info":
                    self._send_json(HTTPStatus.OK, app.maps.info())
                    return

                if path.startswith("/output/"):
                    fname = urllib.parse.unquote(path[len("/output/") :])
                    fpath = sanitize_path_under(OUTPUT_DIR, fname)
                    if not fpath.is_file():
                        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "File tidak ditemukan."})
                        return
                    ext = fpath.suffix.lower()
                    ctype = "text/csv; charset=utf-8" if ext == ".csv" else "text/html; charset=utf-8"
                    self._send_bytes(
                        HTTPStatus.OK,
                        fpath.read_bytes(),
                        ctype,
                        {"Content-Disposition": f'attachment; filename="{fpath.name}"'},
                    )
                    return

                if path.startswith("/tiles/"):
                    m = re.fullmatch(r"/tiles/(\d+)/(\d+)/(\d+)(?:\.(?:png|webp|jpg|jpeg))?", path, flags=re.IGNORECASE)
                    if not m:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Format tile tidak valid."})
                        return
                    z, x, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    tile = app.maps.get_tile(z, x, y)
                    if tile is None:
                        self._send_bytes(HTTPStatus.NOT_FOUND, b"", "image/png")
                        return
                    data, mime = tile
                    self._send_bytes(HTTPStatus.OK, data, mime, {"Cache-Control": "public, max-age=86400"})
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Endpoint tidak ditemukan: {path}"})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            try:
                if path == "/api/voice/transcribe":
                    ctype = (self.headers.get("Content-Type") or "").lower()
                    raw = self._read_body()
                    if "application/json" in ctype:
                        payload = json.loads(raw.decode("utf-8", errors="replace"))
                        b64 = str(payload.get("audio_base64", ""))
                        wav_bytes = base64.b64decode(b64) if b64 else b""
                    else:
                        wav_bytes = raw
                    result = app.voice.transcribe_wav(wav_bytes)
                    self._send_json(HTTPStatus.OK, result)
                    return

                if path == "/api/voice/speak":
                    body = self._read_json()
                    wav_bytes, reason = app.voice.synthesize_wav(str(body.get("text", "")))
                    if wav_bytes:
                        self._send_bytes(HTTPStatus.OK, wav_bytes, "audio/wav")
                    else:
                        self._send_json(HTTPStatus.OK, {"ok": False, "fallback": "browser", "reason": reason})
                    return

                body = self._read_json()

                if path == "/api/switch":
                    res = app.switch_profile(str(body.get("profile", "")))
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/chat":
                    msg = str(body.get("message", "")).strip()
                    if not msg:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Pesan kosong."})
                        return
                    prof = str(body.get("profile") or app.active_profile)
                    if prof not in PROFILES:
                        prof = app.active_profile
                    rag_on = bool(body.get("rag_enabled", True))
                    duet_bg = bool(body.get("duet_background", False))
                    if duet_bg:
                        task = app.tasks.submit(prof, msg, rag_enabled=rag_on)
                        self._send_json(HTTPStatus.OK, {"ok": True, "mode": "background", "task": task})
                        return
                    history = body.get("history") if isinstance(body.get("history"), list) else []
                    res = app.tools.run_agent_turn(prof, msg, rag_enabled=rag_on, history=history, priority="high")
                    res["ok"] = True
                    res["mode"] = "sync"
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/search":
                    q = str(body.get("query", "")).strip()
                    prof = str(body.get("profile") or app.active_profile)
                    if prof not in PROFILES:
                        prof = app.active_profile
                    hits = app.rag.search(prof, q, limit=6)
                    self._send_json(HTTPStatus.OK, {"ok": True, "profile": prof, "results": hits})
                    return

                if path == "/api/export":
                    fname = str(body.get("filename", "dokumen"))
                    content = str(body.get("content", ""))
                    fmt = str(body.get("format", "html"))
                    res = app.tools.tool_save_document(fname, content, fmt)
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/alerts/scan":
                    self._send_json(HTTPStatus.OK, app.watcher.scan_now(initial=False))
                    return

                if path == "/api/alerts/dismiss":
                    ok = app.watcher.dismiss_alert(str(body.get("id", "")))
                    self._send_json(HTTPStatus.OK, {"ok": ok})
                    return

                if path == "/api/memory/brief":
                    brief_val = body.get("brief") if "brief" in body else None
                    enabled_val = body.get("enabled") if "enabled" in body else None
                    self._send_json(HTTPStatus.OK, app.memory.set_brief(brief=brief_val, enabled=enabled_val))
                    return

                if path == "/api/memory/item":
                    res = app.memory.add_item(str(body.get("text", "")), str(body.get("category", "profil")))
                    code = HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST
                    self._send_json(code, res)
                    return

                if path == "/api/memory/delete":
                    clear_all = bool(body.get("clear_all", False))
                    item_id = str(body.get("id", "")).strip()
                    self._send_json(HTTPStatus.OK, app.memory.delete_item(item_id=item_id, clear_all=clear_all))
                    return

                if path == "/api/reminders":
                    prof = str(body.get("profile") or app.active_profile)
                    if prof not in PROFILES:
                        prof = app.active_profile
                    text = str(body.get("text", "")).strip()
                    due_at = str(body.get("due_at", "")).strip()
                    if not text or not due_at:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "text dan due_at wajib diisi."})
                        return
                    item = app.watcher.add_reminder(prof, text, due_at)
                    self._send_json(HTTPStatus.OK, {"ok": True, "reminder": item})
                    return

                if path == "/api/tasks":
                    prof = str(body.get("profile") or app.active_profile)
                    if prof not in PROFILES:
                        prof = app.active_profile
                    prompt = str(body.get("prompt", "")).strip()
                    if not prompt:
                        self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "prompt wajib diisi."})
                        return
                    task = app.tasks.submit(prof, prompt, rag_enabled=bool(body.get("rag_enabled", True)))
                    self._send_json(HTTPStatus.OK, {"ok": True, "task": task})
                    return

                if path == "/api/models/download":
                    mid = str(body.get("id", "")).strip()
                    self._send_json(HTTPStatus.OK, app.models.start_download(mid))
                    return

                if path == "/api/models/cancel":
                    mid = str(body.get("id", "")).strip()
                    self._send_json(HTTPStatus.OK, app.models.cancel_download(mid))
                    return

                if path == "/api/models/select":
                    fname = str(body.get("filename", "")).strip()
                    self._send_json(HTTPStatus.OK, app.select_model(fname))
                    return

                if path == "/api/backend/config":
                    updates = {
                        k: body[k]
                        for k in ("backend", "ollama_url", "ollama_model")
                        if k in body
                    }
                    self._send_json(HTTPStatus.OK, app.apply_backend_config(updates))
                    return

                if path == "/api/ollama/pull":
                    mname = str(body.get("model", "")).strip()
                    self._send_json(HTTPStatus.OK, app.pull_ollama_model(mname))
                    return

                if path == "/api/update/check":
                    self._send_json(HTTPStatus.OK, app.updater.check_update())
                    return

                if path == "/api/update/install":
                    self._send_json(HTTPStatus.OK, app.updater.install_update())
                    return

                if path == "/api/restart":
                    self._send_json(HTTPStatus.OK, {"ok": True, "message": "KitaPelita sedang dimulai ulang..."})
                    if callable(restart_cb):
                        threading.Timer(0.25, restart_cb).start()
                    return

                if path == "/api/shutdown":
                    self._send_json(HTTPStatus.OK, {"ok": True, "message": "KitaPelita sedang dimatikan..."})
                    if callable(shutdown_cb):
                        threading.Timer(0.25, shutdown_cb).start()
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Endpoint tidak ditemukan: {path}"})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                if path == "/api/reminders" or path.startswith("/api/reminders/"):
                    prof = qs.get("profile", [app.active_profile])[0]
                    rid = qs.get("id", [""])[0]
                    if not rid and path.startswith("/api/reminders/"):
                        rid = path[len("/api/reminders/") :].strip("/")
                    if not rid:
                        body = self._read_json()
                        rid = str(body.get("id", ""))
                        if body.get("profile") in PROFILES:
                            prof = body["profile"]
                    ok = app.watcher.delete_reminder(prof, rid)
                    self._send_json(HTTPStatus.OK, {"ok": ok})
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Endpoint tidak ditemukan: {path}"})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

    return AgentHTTPHandler


def find_app_browser() -> Path | None:
    """Locate an officially signed Chromium browser (Edge/Chrome) for standalone desktop app window mode."""
    candidates: list[str] = []
    if sys.platform.startswith("win"):
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pfx86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        local_app = os.environ.get("LOCALAPPDATA", "")
        candidates.extend([
            str(Path(pfx86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            str(Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            str(Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
            str(Path(pfx86) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        ])
        if local_app:
            candidates.append(str(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe"))
        for exe in ("msedge", "chrome"):
            found = shutil.which(exe)
            if found:
                candidates.append(found)
    elif sys.platform == "darwin":
        candidates.extend([
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ])
    else:
        for exe in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
            found = shutil.which(exe)
            if found:
                candidates.append(found)

    for c in candidates:
        p = Path(c)
        if p.is_file():
            return p
    return None


def open_desktop_window(url: str, fallback_browser: bool = True, prefer_tab: bool = False) -> bool:
    """Open KitaPelita as a standalone desktop window (no tabs/address bar), falling back to a normal browser tab."""
    if not prefer_tab:
        browser = find_app_browser()
        if browser is not None:
            profile_dir = LOGS_DIR / "app_window_profile"
            profile_dir.mkdir(parents=True, exist_ok=True)
            cmd = [
                str(browser),
                f"--app={url}",
                f"--user-data-dir={profile_dir}",
                "--window-size=1200,800",
                "--no-first-run",
                "--no-default-browser-check",
            ]
            kw: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if not sys.platform.startswith("win"):
                kw["start_new_session"] = True
            try:
                subprocess.Popen(cmd, **kw)
                return True
            except OSError:
                pass
    if fallback_browser:
        return bool(webbrowser.open(url))
    return False


def _try_reuse_existing_instance(host: str, port: int, profile: str, open_browser: bool, prefer_tab: bool = False) -> bool:
    """If KitaPelita is already running on host:port, switch its profile and open the app window instead of failing."""
    url = f"http://{host}:{port}"
    try:
        with urllib.request.urlopen(f"{url}/api/status", timeout=1.5) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if not data.get("ok"):
                return False
    except Exception:
        return False

    try:
        req = urllib.request.Request(
            f"{url}/api/switch",
            data=json.dumps({"profile": profile}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=2.0).close()
    except Exception:
        pass
    if open_browser:
        open_desktop_window(url, fallback_browser=True, prefer_tab=prefer_tab)
    print(f"[KitaPelita] Instance sudah aktif di {url} — profil dialihkan ke {profile}.")
    return True


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="KitaPelita — Portable Dual-Profile Offline AI Agent")
    p.add_argument("--profile", choices=list(PROFILES.keys()), default=DEFAULT_PROFILE, help="Profil awal")
    p.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1 untuk keamanan & izin mic)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port Web UI (default 3000)")
    p.add_argument("--llm-port", type=int, default=DEFAULT_LLM_PORT, help="Port internal llama-server (default 8081)")
    p.add_argument("--ctx-size", type=int, default=DEFAULT_CTX_SIZE, help="Context size model (default 4096)")
    p.add_argument("--backend", choices=["", "auto", "ollama", "llama"], default="", help="Backend LLM (auto/ollama/llama)")
    p.add_argument("--ollama-url", default="", help="URL Ollama lokal (default http://127.0.0.1:11434)")
    p.add_argument("--ollama-model", default="", help="Nama model Ollama default (misal qwen2.5:1.5b)")
    p.add_argument("--mock-llm", action="store_true", help="Mode simulasi LLM tanpa membutuhkan model")
    p.add_argument("--open-browser", action="store_true", help="Otomatis buka jendela aplikasi KitaPelita saat server siap")
    p.add_argument("--browser-tab", action="store_true", help="Buka di tab browser biasa, bukan jendela desktop mandiri")
    p.add_argument("--no-browser", action="store_true", help="Matikan auto-open jendela/browser")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    want_browser = bool(args.open_browser and not args.no_browser)
    prefer_tab = bool(args.browser_tab)
    url = f"http://{args.host}:{args.port}"

    # Pre-check single instance before spinning up llama-server or watcher threads
    if _try_reuse_existing_instance(args.host, args.port, args.profile, want_browser, prefer_tab=prefer_tab):
        return 0

    app = AgentApp(
        initial_profile=args.profile,
        llm_port=args.llm_port,
        ctx_size=args.ctx_size,
        mock_llm=args.mock_llm,
        backend_mode=args.backend,
        ollama_url=args.ollama_url,
        ollama_model=args.ollama_model,
    )

    server_ref: dict[str, ThreadingHTTPServer] = {}
    restart_flag = {"requested": False}

    def _trigger_shutdown() -> None:
        app.watcher.stop()
        app.llm.stop()
        srv = server_ref.get("srv")
        if srv is not None:
            threading.Thread(target=srv.shutdown, daemon=True).start()

    def _trigger_restart() -> None:
        restart_flag["requested"] = True
        _trigger_shutdown()

    try:
        server = ThreadingHTTPServer(
            (args.host, args.port),
            make_handler(app, shutdown_cb=_trigger_shutdown, restart_cb=_trigger_restart),
        )
    except OSError:
        app.watcher.stop()
        app.llm.stop()
        if _try_reuse_existing_instance(args.host, args.port, args.profile, want_browser, prefer_tab=prefer_tab):
            return 0
        raise

    server_ref["srv"] = server

    def _shutdown(signum: int, frame: Any) -> None:
        print("\nMenghentikan server offline KitaPelita...")
        _trigger_shutdown()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _shutdown)
        except (ValueError, OSError):
            pass

    if want_browser:
        threading.Timer(0.6, lambda: open_desktop_window(url, fallback_browser=True, prefer_tab=prefer_tab)).start()

    print(f"[KitaPelita] Web UI : {url}")
    print(f"[KitaPelita] Profil : {args.profile} | Platform: {app.platform.platform_key} | Threads: {app.platform.safe_threads}")
    print(f"[KitaPelita] LLM    : {app.llm.state} — {app.llm.detail}")
    try:
        server.serve_forever()
    finally:
        app.watcher.stop()
        app.llm.stop()
        server.server_close()
    if restart_flag["requested"]:
        clean_args = [a for a in (argv if argv is not None else sys.argv[1:]) if a != "--open-browser"]
        if "--no-browser" not in clean_args:
            clean_args.append("--no-browser")
        kw: dict[str, Any] = {"cwd": str(BASE_DIR)}
        if not sys.platform.startswith("win"):
            kw["start_new_session"] = True
        else:
            kw["creationflags"] = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
            kw.update({"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL})
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *clean_args], **kw)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
