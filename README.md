# EverydAI — Portable Dual-Profile Offline AI Agent

Asisten AI lokal 100% **offline (air-gapped)** dengan tampilan modern ala ChatGPT/Claude/Gemini (zero CDN, mode Gelap & Terang, riwayat chat tersimpan lokal, responsif untuk laptop Windows & HP Samsung).

## Cara Install di Windows 11 (Smart App Control Tetap ON!)
Gunakan paket **`EverydAI-Windows-SAC-Safe.zip`** (tidak berisi `.exe`, `.dll`, atau `.bat` unsigned sehingga aman terhadap Smart App Control):
1. Extract `EverydAI-Windows-SAC-Safe.zip` ke folder mana saja (misal `C:\Users\<Nama>\Projects\EverydAI`).
2. Pastikan **Python 3.10+ resmi** (`python.org`) sudah terpasang.
3. Buka folder hasil extract → klik address bar → ketik `cmd` (atau PowerShell) → Enter → jalankan:
   ```cmd
   python setup_everydai.py
   ```
   Script ini otomatis:
   - Memasang **Ollama resmi** (via `winget` bila belum ada; atau memberi link resmi `ollama.com/download/windows`).
   - Menyalakan layanan Ollama & mengunduh model **`qwen2.5:1.5b`** (~1,0 GB, sekali saja).
   - Mengindeks seluruh dokumen lokal ke **SQLite FTS5**.
   - Membuat 2 ikon shortcut Desktop (**EverydAI - Office Work** & **EverydAI - Daily Life**) yang langsung memanggil `pythonw.exe` bertanda tangan resmi (tanpa jendela hitam console).
   - Membuka **jendela aplikasi desktop mandiri** (Edge/Chrome App mode, tanpa tab & tanpa address bar; 100% SAC-Safe).
4. Untuk menutup server & jendela sekaligus, klik tombol **Keluar** di kiri bawah sidebar.
   *(Kalau ingin membuka sebagai tab browser biasa, tambahkan flag `--browser-tab`.)*

> **Catatan tentang Smart App Control & Ollama:** Installer/binary Ollama (`ollama.com`) dari rilis tertentu juga kadang terkena flag SAC di beberapa build Windows 11. Bila muncul blokir saat install Ollama, kamu bisa cek status update Windows 11 terbaru atau memakai alternatif mesin `llama-server` di bawah.

## Fitur Utama
- **Dual Profile Terpisah:**
  - **`Daily Life`** (`profiles/daily_life/`) — P3K & kesehatan dasar, troubleshooting rumah/kendaraan, dapur, utilitas/keuangan harian, dan siaga darurat.
  - **`Office Work`** (`profiles/office/`) — Analisa CSV stok & kas toko, rumus Excel siap-tempel, draf Invoice/Surat Jalan/PO/SOP siap-Word (tanpa PPT).
- **Dual Inference Engine:** Switch instan antara **Auto**, **Ollama (SAC-Safe)**, dan **llama-server (GGUF)** langsung di menu **Models & Setup**.
- **Local RAG (SQLite FTS5):** Pencarian instan dokumen `.md`, `.txt`, dan `.csv` lokal tanpa vector DB eksternal.
- **Proactive Watcher:** Deteksi otomatis stok menipis (`stok <= min_stok`), perubahan dokumen, dan pengingat lokal offline.
- **Duet Background Queue + Async Voice:** Kirim tugas berat ke background sambil tetap ngobrol, rekam suara Mic (WAV 16 kHz murni Web Audio API) dengan `whisper-cli` & `piper` TTS (fallback otomatis ke suara browser).
- **Offline Area Map Viewer:** Peta raster lokal `maps/map.mbtiles` (pure Vanilla JS, TMS Y-flip otomatis).
- **Ekspor Excel & Word:** Salin kode/teks, ekspor `.csv` (UTF-8 BOM), dan `.html` (siap dibuka & Save As `.docx` di Word).

## Mode Alternatif (Linux / macOS / Samsung Termux / Non-SAC Windows)
- **Windows (bundle `EverydAI-Setup.exe`):** Sudah termasuk Python 3.12 Embeddable + `llama-server.exe` + `whisper-cli.exe` + `piper.exe`.
- **Linux / macOS / Samsung Termux:** Jalankan `./run.sh daily_life` atau `./run.sh office`.
- **Mode uji tanpa model:** `python app.py --profile office --mock-llm --open-browser`.

## Pengujian Otomatis
```bash
python3 tests/smoke_test.py
```
