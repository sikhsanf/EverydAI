#!/usr/bin/env python3
"""End-to-end automated smoke test suite (pure Python stdlib)."""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import app as agent_app  # noqa: E402

# Minimal valid 1x1 transparent PNG
SAMPLE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)

TEST_PORT = 3199
TEST_BASE = f"http://127.0.0.1:{TEST_PORT}"


def http_get(path: str) -> tuple[int, bytes, dict[str, str]]:
    try:
        with urllib.request.urlopen(f"{TEST_BASE}{path}", timeout=5) as resp:
            return resp.status, resp.read(), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), {k.lower(): v for k, v in exc.headers.items()}


def http_req(method: str, path: str, payload: dict | bytes | None = None, content_type: str = "application/json") -> tuple[int, bytes, dict[str, str]]:
    data = None
    if isinstance(payload, dict):
        data = json.dumps(payload).encode("utf-8")
    elif isinstance(payload, (bytes, bytearray)):
        data = bytes(payload)
    req = urllib.request.Request(
        f"{TEST_BASE}{path}",
        data=data,
        headers={"Content-Type": content_type} if data is not None else {},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read(), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), {k.lower(): v for k, v in exc.headers.items()}


def run_unit_tests() -> None:
    print("[1/5] Unit tests: FTS5 RAG, sanitizer, parse_number, CSV, save_document, tool parser...")

    # FTS5 indexing & punctuation-heavy query sanitization
    rag = agent_app.LocalRAGIndexer(BASE_DIR)
    s_daily = rag.sync_profile("daily_life")
    s_office = rag.sync_profile("office")
    assert s_daily["total_files"] >= 6, f"Expected >=6 daily_life docs, got {s_daily}"
    assert s_office["total_files"] >= 3, f"Expected >=3 office docs, got {s_office}"

    hits = rag.search("daily_life", "luka bakar: air/suhu? (ringan) -10 menit!")
    assert any("p3k_kesehatan.md" in h["filename"] for h in hits), f"Expected p3k_kesehatan hit, got {hits}"
    hits_off = rag.search("office", "template: invoice/surat jalan??")
    assert any("invoice.md" in h["filename"] for h in hits_off), f"Expected invoice.md hit, got {hits_off}"

    # Indonesian number parsing
    assert agent_app.parse_number("Rp 15.000") == 15000.0
    assert agent_app.parse_number("1.250,50") == 1250.5
    assert agent_app.parse_number("15,000.25") == 15000.25
    assert agent_app.parse_number("485000") == 485000.0
    assert agent_app.parse_number("abc") is None

    # CSV analyzer + path traversal protection
    llm_dummy = agent_app.LlamaServerManager(agent_app.PlatformManager(BASE_DIR), mock_llm=True)
    tools = agent_app.LocalToolsEngine(BASE_DIR, rag, llm_dummy)

    res_sum = tools.tool_analyze_csv("office", "stok_toko.csv", "summary")
    assert res_sum["ok"] and res_sum["row_count"] == 8, res_sum

    res_low = tools.tool_analyze_csv("office", "stok_toko.csv", "filter:stok<=min_stok")
    assert res_low["ok"] and res_low["match_count"] == 4, res_low

    res_kas_sum = tools.tool_analyze_csv("office", "kas_harian.csv", "sum:nominal")
    assert res_kas_sum["ok"] and abs(res_kas_sum["value"] - 3840000.0) < 1e-6, res_kas_sum

    res_kas_in = tools.tool_analyze_csv("office", "kas_harian.csv", "filter:tipe=Masuk")
    assert res_kas_in["ok"] and res_kas_in["match_count"] == 4, res_kas_in

    # Path traversal MUST be rejected
    trav = tools.execute_tool("office", "analyze_csv", {"filename": "../../etc/passwd", "operation": "summary"})
    assert not trav["ok"], f"Path traversal should fail: {trav}"
    trav_win = tools.execute_tool("office", "analyze_csv", {"filename": "..\\system.txt", "operation": "summary"})
    assert not trav_win["ok"], f"Windows path traversal should fail: {trav_win}"

    # save_document sanitization + UTF-8-BOM CSV + Word-ready HTML
    created_files: list[Path] = []
    try:
        saved_html = tools.tool_save_document("../evil:name*.html", "# Test Invoice\n\n| Item | Qty |\n|---|---|\n| Kertas | 2 |", "html")
        p_html = Path(saved_html["path"])
        created_files.append(p_html)
        assert p_html.is_file() and p_html.parent.resolve() == (BASE_DIR / "output").resolve()
        html_text = p_html.read_text(encoding="utf-8")
        assert "<!DOCTYPE html>" in html_text and "<table>" in html_text and "evil_name" in p_html.name

        saved_csv = tools.tool_save_document("CON", "| SKU | Nama |\n|---|---|\n| A1 | Kopi |", "csv")
        p_csv = Path(saved_csv["path"])
        created_files.append(p_csv)
        assert p_csv.name == "file_CON.csv", p_csv.name
        raw_csv = p_csv.read_bytes()
        assert raw_csv.startswith(b"\xef\xbb\xbf"), "CSV should start with UTF-8 BOM for Excel"
        assert b"A1,Kopi" in raw_csv

        # Tool parser robustness tests
        assert tools.parse_tool_calls('<tool_call>{"name":"search_docs","args":{"query":"mcb"}}</tool_call>')[0]["args"]["query"] == "mcb"
        assert tools.parse_tool_calls('<tool_call>```json\n{"name":"analyze_csv","arguments":{"filename":"stok_toko.csv"}}\n```</tool_call>')[0]["name"] == "analyze_csv"
        assert tools.parse_tool_calls('<tool_call>{"name":"search_docs","args":{"query":"unclosed"}}')[0]["name"] == "search_docs"
        assert tools.parse_tool_calls('<tool_call>{"name":"evil_exec","args":{}}</tool_call>') == []
    finally:
        for f in created_files:
            f.unlink(missing_ok=True)

    print("      PASS")


def create_temp_mbtiles(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
    conn.execute("CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB)")
    conn.executemany(
        "INSERT INTO metadata VALUES (?, ?)",
        [
            ("name", "Test Jakarta Offline"),
            ("format", "png"),
            ("minzoom", "8"),
            ("maxzoom", "12"),
            ("center", "106.8456,-6.2088,10"),
        ],
    )
    # XYZ (z=10, x=818, y=530) -> TMS row = (1 << 10) - 1 - 530 = 493
    tms_y = (1 << 10) - 1 - 530
    conn.execute("INSERT INTO tiles VALUES (?, ?, ?, ?)", (10, 818, tms_y, SAMPLE_PNG))
    conn.commit()
    conn.close()


def run_http_tests() -> None:
    print("[2/5] Starting live server (mock-llm mode) on port", TEST_PORT, "...")
    maps_dir = BASE_DIR / "maps"
    temp_mbtiles = maps_dir / "_smoke_test.mbtiles"
    created_output_before = set((BASE_DIR / "output").glob("*"))
    rem_file_office = BASE_DIR / "profiles" / "office" / "reminders.json"
    rem_existed = rem_file_office.exists()
    rem_orig = rem_file_office.read_bytes() if rem_existed else None

    create_temp_mbtiles(temp_mbtiles)
    proc = subprocess.Popen(
        [sys.executable, str(BASE_DIR / "app.py"), "--profile", "daily_life", "--port", str(TEST_PORT), "--llm-port", "3299", "--mock-llm"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=str(BASE_DIR),
    )

    try:
        # Wait for server readiness
        ready = False
        for _ in range(30):
            try:
                code, _, _ = http_get("/api/status")
                if code == 200:
                    ready = True
                    break
            except Exception:
                time.sleep(0.2)
        assert ready, "Server did not become ready in time"

        print("[3/5] Testing UI zero-CDN check, status, profile switch, chat/tool loop, RAG...")
        code, body, hdrs = http_get("/")
        assert code == 200 and "text/html" in hdrs.get("content-type", "")
        html_str = body.decode("utf-8")
        # Strictly verify zero external http/https URLs anywhere in embedded HTML/JS
        ext_urls = re.findall(r"https?://[^\s'\"<>]+", html_str)
        assert not ext_urls, f"Found external URLs in Zero-CDN UI: {ext_urls}"

        # Verify /favicon.ico returns valid ICO when assets/everydai.ico exists
        code, ico_bytes, _ = http_get("/favicon.ico")
        if (BASE_DIR / "assets" / "everydai.ico").is_file():
            assert code == 200 and ico_bytes[:4] == b"\x00\x00\x01\x00", f"Invalid favicon: {code}"

        # Verify /api/models catalog endpoint (Option A downloader)
        code, mbody, _ = http_get("/api/models")
        mdata = json.loads(mbody)
        assert code == 200 and mdata["ok"] and len(mdata["catalog"]) == 6, mdata
        ids = {item["id"] for item in mdata["catalog"]}
        assert {"qwen25_0.5b", "qwen25_1.5b", "qwen25_3b", "qwen25_7b", "whisper_base", "piper_id"} == ids, ids

        # Verify standalone desktop window helpers exist and --browser-tab parses
        assert callable(agent_app.find_app_browser) and callable(agent_app.open_desktop_window)
        parsed_tab = agent_app.parse_args(["--profile", "office", "--open-browser", "--browser-tab"])
        assert parsed_tab.browser_tab is True and parsed_tab.open_browser is True

        # Status check
        code, body, _ = http_get("/api/status")
        st = json.loads(body)
        assert code == 200 and st["brand"] == "KitaPelita" and st["profile"] == "daily_life" and st["llm"]["state"] == "mock", st
        assert "device" in st and st["device"]["ram_total_gb"] > 0 and len(st["device"]["models"]) == 4, st.get("device")

        # Device check endpoint
        code, body, _ = http_get("/api/device")
        dev = json.loads(body)
        assert code == 200 and dev["ok"] is True and dev["cpu_cores"] >= 1, dev
        assert dev["recommended_gguf_id"] in {"qwen25_0.5b", "qwen25_1.5b", "qwen25_3b", "qwen25_7b"}, dev
        assert dev["recommended_ollama"] in {"qwen2.5:0.5b", "qwen2.5:1.5b", "qwen2.5:3b", "qwen2.5:7b"}, dev
        assert len(dev["models"]) == 4 and any(m["status"] == "recommended" for m in dev["models"]), dev

        # Switch profile -> office
        code, body, _ = http_req("POST", "/api/switch", {"profile": "office"})
        sw = json.loads(body)
        assert code == 200 and sw["profile"] == "office", sw

        # Chat tool loop (RAG ON + CSV filter + save_document PO HTML)
        code, body, _ = http_req(
            "POST",
            "/api/chat",
            {
                "message": "Cek barang stok menipis di stok_toko.csv dan buatkan draf PO restock HTML.",
                "rag_enabled": True,
                "history": [],
                "duet_background": False,
            },
        )
        chat = json.loads(body)
        assert code == 200 and chat["ok"], chat
        assert len(chat["tools"]) >= 2, f"Expected analyze_csv + save_document, got {chat['tools']}"
        assert chat["saved_files"], f"Expected saved PO file, got {chat}"

        # Verify download of saved output file
        dl_url = chat["saved_files"][0]["url"]
        code, dl_bytes, dl_hdrs = http_get(dl_url)
        assert code == 200 and b"PURCHASE ORDER" in dl_bytes
        assert "attachment" in dl_hdrs.get("content-disposition", "")

        # Direct export endpoint
        code, body, _ = http_req("POST", "/api/export", {"filename": "_smoke_export.csv", "content": "| A | B |\n|---|---|\n| 1 | 2 |", "format": "csv"})
        exp = json.loads(body)
        assert code == 200 and exp["ok"], exp

        print("[4/5] Testing Proactive Watcher, Duet Background Queue, Reminders, Voice Fallback...")
        # Proactive watcher low-stock alert for stok_toko.csv
        code, body, _ = http_req("POST", "/api/alerts/scan", {})
        assert code == 200
        code, body, _ = http_get("/api/alerts")
        alerts = json.loads(body)["alerts"]
        assert any(a["category"] == "low_stock" and "stok_toko.csv" in a["title"] for a in alerts), f"Missing low_stock alert: {alerts}"

        # Duet background task submission & completion
        code, body, _ = http_req(
            "POST",
            "/api/chat",
            {"message": "Berapa total transaksi di kas_harian.csv?", "rag_enabled": True, "duet_background": True},
        )
        bg = json.loads(body)
        assert code == 200 and bg["mode"] == "background", bg
        tid = bg["task"]["id"]
        done_task = None
        for _ in range(30):
            _, tbody, _ = http_get("/api/tasks")
            for t in json.loads(tbody)["tasks"]:
                if t["id"] == tid and t["status"] == "done":
                    done_task = t
                    break
            if done_task:
                break
            time.sleep(0.2)
        assert done_task is not None and "3.840.000" in done_task["answer"], f"Duet task failed or wrong sum: {done_task}"

        # Reminders CRUD
        code, body, _ = http_req("POST", "/api/reminders", {"profile": "office", "text": "Cek kas sore", "due_at": "2099-12-31 17:00"})
        rem = json.loads(body)["reminder"]
        assert code == 200
        code, body, _ = http_get("/api/reminders?profile=office")
        assert any(r["id"] == rem["id"] for r in json.loads(body)["reminders"])
        code, body, _ = http_req("DELETE", f"/api/reminders?profile=office&id={rem['id']}")
        assert code == 200 and json.loads(body)["ok"]

        # Voice graceful fallback (Whisper & Piper optional)
        code, body, _ = http_req("POST", "/api/voice/transcribe", b"RIFF" + b"\x00" * 60, content_type="audio/wav")
        tr = json.loads(body)
        assert code == 200 and ("ok" in tr)
        code, body, hdrs = http_req("POST", "/api/voice/speak", {"text": "Halo San"})
        assert code == 200
        if "application/json" in hdrs.get("content-type", ""):
            sp = json.loads(body)
            assert sp["fallback"] == "browser", sp

        print("[5/5] Testing Offline MBTiles map info & TMS Y-flip tile serving...")
        code, body, _ = http_get("/api/map/info")
        minfo = json.loads(body)
        assert code == 200 and minfo["available"] and minfo["tile_count"] == 1, minfo

        code, tbytes, thdrs = http_get("/tiles/10/818/530")
        assert code == 200 and thdrs.get("content-type") == "image/png" and tbytes == SAMPLE_PNG, (code, thdrs, len(tbytes))

        code, _, _ = http_get("/tiles/10/818/531")
        assert code == 404, f"Expected 404 for absent tile, got {code}"

        print("      PASS")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        temp_mbtiles.unlink(missing_ok=True)
        # Clean up any files written to /output during smoke test
        for p in (BASE_DIR / "output").glob("*"):
            if p not in created_output_before:
                p.unlink(missing_ok=True)
        # Restore reminders.json state
        if rem_existed and rem_orig is not None:
            rem_file_office.write_bytes(rem_orig)
        elif rem_file_office.exists():
            rem_file_office.unlink(missing_ok=True)


def run_ollama_adapter_tests() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    print("[6/6] Testing Native Ollama Adapter (fake Ollama HTTP server on 11499)...")
    pulled_models = [{"name": "qwen2.5:1.5b", "size": 986_000_000, "modified_at": "2026-12-19T00:00:00Z"}]
    ollama_port = 11499
    app_port = 3197
    app_base = f"http://127.0.0.1:{app_port}"
    cfg_path = BASE_DIR / "models" / "backend_config.json"
    cfg_existed = cfg_path.exists()
    cfg_orig = cfg_path.read_bytes() if cfg_existed else None

    class FakeOllamaHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_GET(self):
            if self.path == "/api/tags":
                raw = json.dumps({"models": pulled_models}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            ln = int(self.headers.get("Content-Length", "0") or "0")
            body = json.loads(self.rfile.read(ln).decode("utf-8")) if ln else {}
            if self.path == "/api/chat":
                msgs = body.get("messages") or []
                has_tool_res = any(str(m.get("content", "")).startswith("[TOOL_RESULT") for m in msgs)
                if not has_tool_res:
                    content = '<tool_call>{"name":"analyze_csv","args":{"filename":"stok_toko.csv","operation":"filter:stok<=min_stok"}}</tool_call>'
                else:
                    last_res = [m["content"] for m in msgs if str(m.get("content", "")).startswith("[TOOL_RESULT")][-1]
                    content = f"Ringkasan Ollama OK:\n{last_res}"
                raw = json.dumps({"model": body.get("model", "qwen2.5:1.5b"), "message": {"role": "assistant", "content": content}, "done": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if self.path == "/api/pull":
                mname = str(body.get("name", "qwen2.5:3b"))
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                for evt in (
                    {"status": "pulling manifest"},
                    {"status": "downloading", "completed": 500, "total": 1000},
                    {"status": "success", "completed": 1000, "total": 1000},
                ):
                    self.wfile.write((json.dumps(evt) + "\n").encode("utf-8"))
                    self.wfile.flush()
                if not any(m["name"] == mname for m in pulled_models):
                    pulled_models.append({"name": mname, "size": 1_900_000_000, "modified_at": "2026-12-19T01:00:00Z"})
                return
            self.send_response(404)
            self.end_headers()

    fake_srv = ThreadingHTTPServer(("127.0.0.1", ollama_port), FakeOllamaHandler)
    fake_thread = threading.Thread(target=fake_srv.serve_forever, daemon=True)
    fake_thread.start()

    proc = subprocess.Popen(
        [
            sys.executable, str(BASE_DIR / "app.py"),
            "--profile", "office",
            "--port", str(app_port),
            "--llm-port", "3397",
            "--backend", "ollama",
            "--ollama-url", f"http://127.0.0.1:{ollama_port}",
            "--no-browser",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=str(BASE_DIR),
    )
    try:
        def _req(method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
            data = json.dumps(payload).encode("utf-8") if payload is not None else None
            r = urllib.request.Request(
                f"{app_base}{path}",
                data=data,
                headers={"Content-Type": "application/json"} if data is not None else {},
                method=method,
            )
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        ready = False
        for _ in range(30):
            try:
                code, st = _req("GET", "/api/status")
                if code == 200:
                    ready = True
                    break
            except Exception:
                time.sleep(0.2)
        assert ready, "Ollama-mode EverydAI server failed to start"
        assert st["llm"]["active_backend"] == "ollama", st["llm"]
        assert st["llm"]["state"] == "ready", st["llm"]
        assert st["llm"]["model"] == "qwen2.5:1.5b", st["llm"]

        # Full <tool_call> round-trip through Ollama /api/chat
        code, chat = _req("POST", "/api/chat", {"message": "cek stok menipis", "rag_enabled": True})
        assert code == 200 and chat["ok"], chat
        assert len(chat["tools"]) == 1 and chat["tools"][0]["name"] == "analyze_csv", chat
        assert "Ringkasan Ollama OK" in chat["reply"] and "4 baris cocok" in chat["reply"], chat

        # /api/models includes reachable Ollama catalog
        code, mdata = _req("GET", "/api/models")
        assert code == 200 and mdata["ollama"]["reachable"] is True, mdata
        assert any(m["name"] == "qwen2.5:1.5b" and m["installed"] for m in mdata["ollama"]["catalog"]), mdata

        # /api/ollama/pull NDJSON streaming -> done & activates pulled model
        code, pull = _req("POST", "/api/ollama/pull", {"model": "qwen2.5:3b"})
        assert code == 200 and pull["ok"], pull
        pulled_ok = False
        for _ in range(30):
            _, md = _req("GET", "/api/models")
            c3 = [x for x in md["ollama"]["catalog"] if x["name"] == "qwen2.5:3b"]
            if c3 and c3[0]["installed"] and c3[0]["pull"]["state"] == "done":
                pulled_ok = True
                break
            time.sleep(0.15)
        assert pulled_ok, "Ollama pull qwen2.5:3b did not complete"

        # /api/backend/config switch test
        code, bc = _req("POST", "/api/backend/config", {"backend": "ollama", "ollama_model": "qwen2.5:1.5b"})
        assert code == 200 and bc["ok"] and bc["llm"]["model"] == "qwen2.5:1.5b", bc

        # setup_everydai.py MUST auto-skip downloading Ollama and qwen2.5:1.5b when already available
        setup_res = subprocess.run(
            [
                sys.executable, str(BASE_DIR / "setup_everydai.py"),
                "--ollama-url", f"http://127.0.0.1:{ollama_port}",
                "--no-launch",
                "--no-shortcuts",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        assert setup_res.returncode == 0, f"setup_everydai.py failed: {setup_res.stdout}\n{setup_res.stderr}"
        assert "[SKIP]  Ollama sudah terpasang" in setup_res.stdout, setup_res.stdout
        assert "[SKIP]  Model 'qwen2.5:1.5b' sudah tersedia" in setup_res.stdout, setup_res.stdout
        print("      PASS")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        fake_srv.shutdown()
        fake_srv.server_close()
        if cfg_existed and cfg_orig is not None:
            cfg_path.write_bytes(cfg_orig)
        elif cfg_path.exists():
            cfg_path.unlink(missing_ok=True)


def run_updater_tests() -> None:
    import io
    import shutil
    import tempfile
    import threading
    import zipfile
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    print("[7/7] Testing Repo Auto-Updater & Offline Changelog (fake GitHub API)...")
    tmp_root = Path(tempfile.mkdtemp(prefix="everydai_upd_test_"))
    try:
        # Prepare a fake local installation with a custom user CSV that MUST NOT be overwritten
        (tmp_root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        (tmp_root / "CHANGELOG.md").write_text("# Changelog\n\n## v0.1.0\n- Initial\n", encoding="utf-8")
        (tmp_root / "models").mkdir(parents=True, exist_ok=True)
        user_csv = tmp_root / "profiles" / "office" / "docs" / "stok_toko.csv"
        user_csv.parent.mkdir(parents=True, exist_ok=True)
        user_csv.write_text("CUSTOM_USER_DATA_DO_NOT_OVERWRITE\n", encoding="utf-8")

        # Build fake GitHub zipball payload
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("sikhsanf-EverydAI-abc1234/VERSION", "0.2.0\n")
            zf.writestr("sikhsanf-EverydAI-abc1234/CHANGELOG.md", "# Changelog\n\n## v0.2.0\n- **Auto-Update:** 1-klik!\n")
            zf.writestr("sikhsanf-EverydAI-abc1234/profiles/office/docs/stok_toko.csv", "DEFAULT_CSV_SHOULD_NOT_OVERWRITE\n")
            zf.writestr("sikhsanf-EverydAI-abc1234/profiles/office/docs/new_guide.md", "# New Guide\n")
        zip_bytes = zbuf.getvalue()

        class FakeGHHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):
                if self.path.startswith("/repos/sikhsanf/EverydAI/commits/main"):
                    raw = json.dumps({
                        "sha": "abc1234567890",
                        "commit": {"message": "feat: add 1-click updater", "committer": {"date": "2026-12-19T15:30:00Z"}},
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if self.path.startswith("/repos/sikhsanf/EverydAI/commits?"):
                    raw = json.dumps([{
                        "sha": "abc1234567890",
                        "commit": {"message": "feat: add 1-click updater", "committer": {"date": "2026-12-19T15:30:00Z"}},
                    }]).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if self.path.startswith("/repos/sikhsanf/EverydAI/zipball/main"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(zip_bytes)))
                    self.end_headers()
                    self.wfile.write(zip_bytes)
                    return
                self.send_response(404)
                self.end_headers()

        gh_srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeGHHandler)
        gh_port = gh_srv.server_address[1]
        threading.Thread(target=gh_srv.serve_forever, daemon=True).start()
        old_base = os.environ.get("EVERYDAI_GITHUB_API_BASE")
        os.environ["EVERYDAI_GITHUB_API_BASE"] = f"http://127.0.0.1:{gh_port}"
        try:
            upd = agent_app.UpdateManager(tmp_root)
            upd.state_path = tmp_root / "models" / "update_state.json"

            cl0 = upd.changelog_payload()
            assert cl0["version"] == "0.1.0" and len(cl0["sections"]) == 1, cl0

            st = upd.check_update()
            assert st["update_available"] is True and st["latest_sha"] == "abc1234567890", st

            inst = upd.install_update()
            assert inst["ok"] is True and inst["installed_version"] == "0.2.0" and inst["needs_restart"] is True, inst
            assert (tmp_root / "VERSION").read_text(encoding="utf-8").strip() == "0.2.0"
            assert user_csv.read_text(encoding="utf-8") == "CUSTOM_USER_DATA_DO_NOT_OVERWRITE\n", "User CSV was overwritten!"
            assert (tmp_root / "profiles" / "office" / "docs" / "new_guide.md").is_file(), "New doc was not added!"

            st2 = upd.check_update()
            assert st2["update_available"] is False, st2
            cl1 = upd.changelog_payload()
            assert cl1["version"] == "0.2.0" and "v0.2.0" in cl1["sections"][0]["title"], cl1
            print("      PASS")
        finally:
            if old_base is None:
                os.environ.pop("EVERYDAI_GITHUB_API_BASE", None)
            else:
                os.environ["EVERYDAI_GITHUB_API_BASE"] = old_base
            gh_srv.shutdown()
            gh_srv.server_close()
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def run_memory_tests() -> None:
    import shutil, threading
    from http.server import ThreadingHTTPServer
    print("[8/8] Testing Local MemoryStore & Brief prompt injection...")
    tmp_root = Path(tempfile.mkdtemp(prefix="kitapelita_mem_"))
    try:
        mem = agent_app.MemoryStore(tmp_root)
        st0 = mem.get_state()
        assert st0["ok"] is True and st0["enabled"] is True and st0["count"] == 0, st0
        assert mem.build_prompt_block() == ""

        st1 = mem.set_brief(brief="Panggil aku San, jawab singkat dan jelas.")
        assert "Panggil aku San" in st1["brief"], st1
        st2 = mem.add_item("Suka format tabel rapi dengan satuan Rupiah.", category="preferensi")
        assert st2["ok"] is True and st2["count"] == 1, st2
        item_id = st2["item"]["id"]

        # Reload from disk to verify persistence
        mem2 = agent_app.MemoryStore(tmp_root)
        block = mem2.build_prompt_block()
        assert "[BRIEF & MEMORI LOKAL PENGGUNA]" in block, block
        assert "Panggil aku San" in block and "Rupiah" in block and "(Preferensi)" in block, block

        # Disable toggle suppresses prompt injection
        mem2.set_brief(enabled=False)
        assert mem2.build_prompt_block() == ""
        mem2.set_brief(enabled=True)
        assert "Panggil aku San" in mem2.build_prompt_block()

        st3 = mem2.delete_item(item_id=item_id)
        assert st3["count"] == 0, st3
        mem2.add_item("Catatan A", category="harian")
        mem2.add_item("Catatan B", category="kerja")
        st4 = mem2.delete_item(clear_all=True)
        assert st4["count"] == 0, st4

        # Live HTTP round-trip check
        app_inst = agent_app.AgentApp("daily_life", llm_port=18099, ctx_size=2048, mock_llm=True)
        orig_mem = app_inst.memory
        app_inst.memory = mem2
        app_inst.tools.memory = mem2
        srv = ThreadingHTTPServer(("127.0.0.1", 0), agent_app.make_handler(app_inst))
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            def call_json(method: str, url: str, body=None):
                data = json.dumps(body).encode("utf-8") if body is not None else None
                req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method=method)
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            r_brief = call_json("POST", f"http://127.0.0.1:{port}/api/memory/brief", {"brief": "Ringkas & praktis", "enabled": True})
            assert r_brief["ok"] is True and r_brief["brief"] == "Ringkas & praktis", r_brief
            r_item = call_json("POST", f"http://127.0.0.1:{port}/api/memory/item", {"text": "Bekerja di ParagonCorp", "category": "kerja"})
            assert r_item["ok"] is True and r_item["count"] == 1, r_item
            r_get = call_json("GET", f"http://127.0.0.1:{port}/api/memory")
            assert r_get["ok"] is True and r_get["count"] == 1 and "ParagonCorp" in r_get["items"][0]["text"], r_get
            r_del = call_json("POST", f"http://127.0.0.1:{port}/api/memory/delete", {"id": r_item["item"]["id"]})
            assert r_del["ok"] is True and r_del["count"] == 0, r_del
        finally:
            srv.shutdown()
            srv.server_close()
            app_inst.watcher.stop()
            app_inst.memory = orig_mem
            app_inst.tools.memory = orig_mem
        print("      PASS")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def main() -> int:
    run_unit_tests()
    run_http_tests()
    run_ollama_adapter_tests()
    run_updater_tests()
    run_memory_tests()
    print("=== ALL SMOKE TESTS PASSED ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
