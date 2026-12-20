#!/usr/bin/env python3
"""SAC-Safe Windows & Cross-Platform Setup Script for KitaPelita (Ollama Backend).

Runs strictly via the user's officially signed Python interpreter (ZERO unsigned .exe/.dll/.bat).
Automatically skips downloading Ollama or models when they already exist on the machine.

Usage:
    python setup_everydai.py
    python setup_everydai.py --model qwen2.5:3b
    python setup_everydai.py --ollama-url http://127.0.0.1:11434
    python setup_everydai.py --check          # dry-run self-check (no install/pull/launch)
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen2.5:1.5b"


def is_windows() -> bool:
    return platform.system().lower() == "windows"


def normalize_url(raw: str) -> str:
    u = (raw or DEFAULT_OLLAMA_URL).strip()
    if not u.startswith(("http://", "https://")):
        u = "http://" + u
    return u.rstrip("/")


def check_python_and_fts5() -> bool:
    if sys.version_info < (3, 10):
        print(f"[ERROR] Butuh Python 3.10+, terdeteksi {sys.version.split()[0]}.")
        return False
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE _t USING fts5(x)")
        conn.close()
        return True
    except Exception as exc:
        print(f"[ERROR] SQLite FTS5 tidak tersedia: {exc}")
        return False


def find_ollama_cli() -> Path | None:
    """Locate ollama executable across PATH, standard Windows folders, Registry Path, and Uninstall keys."""
    found = shutil.which("ollama")
    if found:
        return Path(found)
    if not is_windows():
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


def is_ollama_in_winget() -> bool:
    """Return True if Ollama.Ollama is already registered as installed in Windows winget."""
    if not is_windows() or not shutil.which("winget"):
        return False
    try:
        proc = subprocess.run(
            ["winget", "list", "--exact", "--id", "Ollama.Ollama", "--accept-source-agreements"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        return "ollama.ollama" in (proc.stdout or "").lower()
    except Exception:
        return False


def ollama_tags(url: str = DEFAULT_OLLAMA_URL, timeout: float = 1.5) -> list[str] | None:
    try:
        with urllib.request.urlopen(f"{normalize_url(url)}/api/tags", timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return [str(m.get("name") or "") for m in (data.get("models") or []) if m.get("name")]
    except Exception:
        return None


def install_ollama_windows() -> Path | None:
    if not shutil.which("winget"):
        print("[INFO] winget tidak ditemukan di Windows ini.")
        return None
    print("[SETUP] Ollama BELUM terpasang di laptop ini. Mengunduh installer resmi (~1,93 GB) lewat winget...")
    print("        (Catatan: tulisan 'Found Ollama' di bawah = paket ditemukan di server Microsoft, BUKAN sudah terpasang di laptop.)")
    cmd = [
        "winget", "install", "-e", "--id", "Ollama.Ollama",
        "--accept-package-agreements", "--accept-source-agreements",
    ]
    try:
        proc = subprocess.run(cmd, timeout=3600)
        if proc.returncode != 0:
            print(f"[WARN]  winget keluar dengan kode {proc.returncode}.")
            print("        Jika Smart App Control memblokir OllamaSetup.exe atau koneksi putus, instalasi tidak selesai.")
    except Exception as exc:
        print(f"[WARN] Gagal menjalankan winget: {exc}")
    return find_ollama_cli()


def start_ollama_server(cli: Path, url: str = DEFAULT_OLLAMA_URL, wait_sec: int = 60) -> bool:
    if ollama_tags(url) is not None:
        return True
    print(f"[SETUP] Menyalakan layanan Ollama ({cli})...")
    kw: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if is_windows():
        kw["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    else:
        kw["start_new_session"] = True
    try:
        proc = subprocess.Popen([str(cli), "serve"], **kw)
    except OSError as exc:
        print(f"[ERROR] Gagal menyalakan ollama serve: {exc}")
        return False

    deadline = time.monotonic() + wait_sec
    tried_app = False
    while time.monotonic() < deadline:
        if ollama_tags(url, timeout=1.0) is not None:
            return True
        if proc.poll() is not None and not tried_app and is_windows():
            tried_app = True
            app_exe = cli.with_name("ollama app.exe")
            if app_exe.is_file():
                try:
                    subprocess.Popen(
                        [str(app_exe)],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                    )
                except OSError:
                    pass
        time.sleep(0.6)
    return False


def pull_model(cli: Path, model_name: str) -> bool:
    print(f"[SETUP] Mengunduh model '{model_name}' via Ollama (sekali saja)...")
    try:
        proc = subprocess.run([str(cli), "pull", model_name], timeout=1800)
        return proc.returncode == 0
    except Exception as exc:
        print(f"[ERROR] Gagal mengunduh model: {exc}")
        return False


def save_backend_config(model_name: str, url: str = DEFAULT_OLLAMA_URL) -> Path:
    cfg_path = BASE_DIR / "models" / "backend_config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = {
        "backend": "ollama",
        "ollama_url": normalize_url(url),
        "ollama_model": model_name,
    }
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg_path


def rebuild_rag_indexes() -> None:
    sys.path.insert(0, str(BASE_DIR))
    import app as agent_app

    indexer = agent_app.LocalRAGIndexer(BASE_DIR)
    for prof in ("daily_life", "office"):
        stats = indexer.sync_profile(prof)
        print(f"[RAG]   {prof:10s}: {stats['total_files']} file, {stats['total_chunks']} chunks terindeks.")


def get_python_gui_executable() -> Path:
    exe = Path(sys.executable)
    if is_windows():
        pyw = exe.with_name("pythonw.exe")
        if pyw.is_file():
            return pyw
    return exe


def _ps_escape(val: str) -> str:
    return val.replace("'", "''")


def create_windows_shortcuts() -> None:
    if not is_windows():
        return
    py_exe = str(get_python_gui_executable())
    app_py = str(BASE_DIR / "app.py")
    work_dir = str(BASE_DIR)
    icon_path = str(BASE_DIR / "assets" / "everydai.ico")

    specs = [
        ("KitaPelita.lnk", f'"{app_py}" --open-browser'),
    ]
    for old_lnk in ("KitaPelita.lnk", "KitaPelita - Office Work.lnk", "KitaPelita - Daily Life.lnk"):
        ps_del = (
            "$desk = [Environment]::GetFolderPath('Desktop'); "
            f"$p = Join-Path $desk '{_ps_escape(old_lnk)}'; "
            "if (Test-Path $p) { Remove-Item -Force $p }"
        )
        try:
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", ps_del],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except Exception:
            pass
    for lnk_name, args in specs:
        ps = (
            "$ws = New-Object -ComObject WScript.Shell; "
            "$desk = [Environment]::GetFolderPath('Desktop'); "
            f"$s = $ws.CreateShortcut((Join-Path $desk '{_ps_escape(lnk_name)}')); "
            f"$s.TargetPath = '{_ps_escape(py_exe)}'; "
            f"$s.Arguments = '{_ps_escape(args)}'; "
            f"$s.WorkingDirectory = '{_ps_escape(work_dir)}'; "
            + (f"$s.IconLocation = '{_ps_escape(icon_path)},0'; " if Path(icon_path).is_file() else "")
            + "$s.Save()"
        )
        try:
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", ps],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
            print(f"[ICON]  Shortcut Desktop dibuat: {lnk_name}")
        except Exception as exc:
            print(f"[WARN]  Gagal membuat shortcut {lnk_name}: {exc}")


def launch_everydai(profile: str = "office", ollama_url: str = DEFAULT_OLLAMA_URL) -> None:
    py_exe = str(get_python_gui_executable())
    cmd = [py_exe, str(BASE_DIR / "app.py"), "--profile", profile, "--open-browser"]
    if normalize_url(ollama_url) != DEFAULT_OLLAMA_URL:
        cmd.extend(["--ollama-url", normalize_url(ollama_url)])
    kw: dict = {"cwd": str(BASE_DIR), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if is_windows():
        kw["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)
    print(f"[RUN]   KitaPelita ({profile}) diluncurkan sebagai jendela aplikasi mandiri (Edge/Chrome App mode).")


def detect_device_spec() -> dict:
    """Quick stdlib hardware check returning RAM, CPU cores, free disk, and suggested Ollama model."""
    ram_total, ram_avail = 8.0, 4.0
    try:
        if is_windows():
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
                ram_total = round(stat.ullTotalPhys / (1024 ** 3), 1)
                ram_avail = round(stat.ullAvailPhys / (1024 ** 3), 1)
        elif Path("/proc/meminfo").is_file():
            info: dict[str, int] = {}
            for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace").splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    toks = v.strip().split()
                    if toks and toks[0].isdigit():
                        info[k.strip()] = int(toks[0])
            if info.get("MemTotal", 0) > 0:
                ram_total = round(info["MemTotal"] / (1024 ** 2), 1)
                ram_avail = round(info.get("MemAvailable", info.get("MemFree", 0)) / (1024 ** 2), 1)
    except Exception:
        pass
    try:
        disk_free = round(shutil.disk_usage(BASE_DIR).free / (1024 ** 3), 1)
    except Exception:
        disk_free = 0.0
    cores = os.cpu_count() or 4
    if ram_total >= 15.0 and ram_avail >= 6.0:
        suggested = "qwen2.5:7b"
    elif ram_total >= 11.0 or (ram_total >= 7.5 and ram_avail >= 3.8 and cores >= 6):
        suggested = "qwen2.5:3b"
    elif ram_total >= 5.5:
        suggested = "qwen2.5:1.5b"
    else:
        suggested = "qwen2.5:0.5b"
    return {
        "ram_total_gb": ram_total,
        "ram_avail_gb": ram_avail,
        "cpu_cores": cores,
        "storage_free_gb": disk_free,
        "suggested_model": suggested,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    p = argparse.ArgumentParser(description="Setup SAC-Safe KitaPelita (Ollama Backend)")
    p.add_argument("--model", default=DEFAULT_MODEL, help=f"Model Ollama yang diunduh (default: {DEFAULT_MODEL}, atau 'auto' sesuai spek)")
    p.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL, help=f"URL API Ollama (default: {DEFAULT_OLLAMA_URL})")
    p.add_argument("--skip-pull", action="store_true", help="Lewati unduh model Ollama")
    p.add_argument("--no-shortcuts", action="store_true", help="Lewati pembuatan shortcut Desktop")
    p.add_argument("--no-launch", action="store_true", help="Jangan otomatis membuka KitaPelita setelah setup")
    p.add_argument("--dry-run", "--check", dest="dry_run", action="store_true", help="Mode cek saja tanpa install/ubah file")
    args = p.parse_args(argv)

    ollama_url = normalize_url(args.ollama_url)

    print("=== KitaPelita Setup (Windows 11 Smart App Control Safe — Ollama) ===")
    print(f"Folder : {BASE_DIR}")
    print(f"Python : {sys.version.split()[0]} ({sys.executable})")

    if not check_python_and_fts5():
        return 1
    print("[OK]    Python & SQLite FTS5 siap.")

    spec = detect_device_spec()
    if str(args.model).strip().lower() == "auto":
        args.model = spec["suggested_model"]
    print(
        f"[DEVICE] RAM {spec['ram_total_gb']} GB ({spec['ram_avail_gb']} GB bebas) | "
        f"{spec['cpu_cores']} core CPU | Disk bebas {spec['storage_free_gb']} GB | "
        f"Saran model: {spec['suggested_model']}"
    )

    cli = find_ollama_cli()
    tags = ollama_tags(ollama_url)
    print(f"[INFO]  Ollama CLI : {cli if cli else 'belum ditemukan di PATH/folder umum'}")
    print(f"[INFO]  Ollama API : {'aktif (' + str(len(tags)) + ' model) di ' + ollama_url if tags is not None else 'belum aktif'}")

    if args.dry_run:
        rebuild_rag_indexes()
        print("[CHECK] Dry-run selesai. Tidak ada instalasi atau perubahan config dilakukan.")
        return 0

    # --- Bulletproof Ollama detection (never re-download 1.93 GB if already installed!) ---
    if tags is not None:
        print(f"[SKIP]  Ollama sudah terpasang (API aktif di {ollama_url}) — melewati unduhan Ollama.")
    elif cli is not None:
        print(f"[SKIP]  Ollama sudah terpasang ({cli}) — melewati unduhan Ollama.")
    else:
        if is_ollama_in_winget():
            print("[SKIP]  Ollama tercatat sudah terpasang di Windows (winget) — melewati unduhan ulang.")
            print("        Buka aplikasi Ollama dari Start Menu lalu jalankan ulang python setup_everydai.py.")
            return 2
        if is_windows():
            cli = install_ollama_windows()
        if not cli and ollama_tags(ollama_url) is None:
            print()
            print("[ACTION REQUIRED] Ollama belum terpasang di komputer ini.")
            print("Silakan download & install Ollama resmi dari:")
            print("  https://ollama.com/download/windows")
            print("Setelah selesai install Ollama, jalankan lagi perintah:")
            print("  python setup_everydai.py")
            return 2

    if tags is None and cli:
        if not start_ollama_server(cli, url=ollama_url):
            print(f"[WARN]  Ollama belum merespons di {ollama_url}. Coba buka aplikasi Ollama lalu ulangi setup.")
            return 2
        tags = ollama_tags(ollama_url) or []

    # --- Bulletproof model detection (never re-download if model already exists!) ---
    tags = tags or []
    chosen = ""
    for m in tags:
        if m == args.model or m == f"{args.model}:latest":
            chosen = m
            break
    if not chosen:
        for m in tags:
            if "qwen2.5" in m.lower():
                chosen = m
                break

    if chosen:
        print(f"[SKIP]  Model '{chosen}' sudah tersedia di Ollama — melewati unduhan model.")
    elif not args.skip_pull:
        if cli:
            if pull_model(cli, args.model):
                chosen = args.model
            else:
                print(f"[WARN]  Gagal pull {args.model}. Kamu tetap bisa mengunduhnya dari menu Models & Setup.")
        else:
            print("[WARN]  Ollama CLI tidak ditemukan di PATH; kamu bisa mengunduh model lewat menu Models & Setup di UI.")
    else:
        chosen = args.model

    cfg_path = save_backend_config(chosen or args.model, url=ollama_url)
    print(f"[OK]    Config disimpan: {cfg_path.relative_to(BASE_DIR)} (model: {chosen or args.model})")

    rebuild_rag_indexes()
    if not args.no_shortcuts:
        create_windows_shortcuts()

    if not args.no_launch:
        launch_everydai("office", ollama_url=ollama_url)

    print("=== Setup selesai! KitaPelita terbuka di jendela aplikasi mandiri (Smart App Control tetap ON). ===")
    return 0


if __name__ == "__main__":
    _code = main()
    if _code != 0 and is_windows() and sys.stdin and sys.stdin.isatty() and "--dry-run" not in sys.argv and "--check" not in sys.argv:
        try:
            input("\nTekan Enter untuk menutup...")
        except EOFError:
            pass
    raise SystemExit(_code)
