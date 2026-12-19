# Folder /bin — Binary Lintas OS (Terisolasi per Mesin)

Penting: `llama.cpp` dan `whisper.cpp` sama-sama memiliki `ggml.dll` dengan versi berbeda.
Karena itu, tiap mesin disimpan di subfolder terpisah agar tidak pernah bentrok DLL:

1. Windows 64-bit (`bin/win-x64/`) — SUDAH DIBUNDEL di `EverydAI-Setup.exe`:
   - `python/`  -> Python 3.12.8 Embeddable (`python.exe`, `pythonw.exe`, `_sqlite3.pyd`, `_ssl.pyd`)
   - `llama/`   -> `llama-server.exe` + seluruh DLL CPU (`llama.cpp` b13504)
   - `whisper/` -> `whisper-cli.exe` + seluruh DLL (`whisper.cpp` b5907)
   - `piper/`   -> `piper.exe` + DLL + `espeak-ng-data/` (`piper` 2023.11.14-2)

2. Linux 64-bit (`bin/linux-x64/`):
   - Taruh di `llama/llama-server`, `whisper/whisper-cli`, `piper/piper` (atau langsung di `bin/linux-x64/`).

3. macOS Apple Silicon (`bin/macos-arm64/`):
   - Taruh di `llama/llama-server`, `whisper/whisper-cli`, `piper/piper`.

4. Android Termux ARM64 (`bin/android-arm64/`):
   - Taruh di `llama/llama-server` (atau install di `$PREFIX/bin`).
   - Jika dijalankan dari SD card yang `noexec`, `app.py` otomatis menyalin binary ke `$PREFIX/tmp/offline_ai_bin/`.
