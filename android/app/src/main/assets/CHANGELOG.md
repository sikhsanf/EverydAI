# Changelog EverydAI

## v0.3.0 (2026-12-20)
- **Mesin AI Bawaan di Android APK (`llama.cpp` ARM64):** APK sekarang sudah menyertakan engine `llama-server` native (`arm64-v8a`), jadi **tidak perlu Termux dan tidak perlu Ollama** di HP Samsung.
- **1-Klik Download Qwen 2.5 di Dalam APK:** Begitu aplikasi dibuka, cukup klik **"Unduh Sekarang"** untuk menarik `Qwen 2.5 1.5B` (~1,04 GB) atau `Qwen 2.5 3B` (~1,96 GB) dengan progress bar real-time, dukungan Cancel, dan otomatis langsung aktif offline.
- **Offline Fallback Tetap Siap:** Sebelum model selesai diunduh, mode **Offline RAG & CSV** tetap bisa langsung menjawab dari dokumen lokal & analisa CSV.

## v0.2.0 (2026-12-19)
- **Cek & Install Update 1-Klik:** Cek pembaruan langsung dari repo GitHub `sikhsanf/EverydAI` dan install dengan 1–2 klik tanpa menimpa model, binary, atau dokumen toko/pribadi kamu.
- **Changelog di Dalam Aplikasi:** Tambahan menu & modal Changelog di topbar dan tab Models & Setup agar perubahan tiap versi selalu terlihat (bisa dibaca offline).
- **Indikator Berpikir + Timer & Batal:** Saat AI memproses di CPU lokal, sekarang tampil status progres, hitungan detik berjalan, dan tombol **Batal**.
- **Perbaikan Setup Windows 11 (SAC-Safe):** Perbaikan timeout `winget` (60 menit), deteksi Ollama yang lebih lengkap, dan waktu tunggu startup Ollama 60 detik.

## v0.1.0 (2026-12-19)
- **Dual Profile Terisolasi:** Mode **Daily Life** (P3K, troubleshooting rumah/motor, dapur, keuangan, darurat) dan **Office Work** (analisis CSV stok & kas, rumus Excel, draf PO/Invoice/Surat Jalan siap-Word).
- **Dual Backend Lokal:** Dukungan **Ollama** (aman untuk Windows 11 Smart App Control) dan **llama.cpp** (`llama-server`) untuk laptop CPU-only 8 GB RAM.
- **Local RAG SQLite FTS5:** Pencarian dokumen lokal cepat tanpa database vektor eksternal & 100% Zero-CDN.
- **Proactive Watcher, Duet & Voice:** Deteksi stok menipis otomatis, antrian tugas background Duet, pengingat offline, rekam suara + TTS lokal/browser.
- **Offline Map & Standalone Window:** Viewer peta `.mbtiles` offline dan mode jendela aplikasi mandiri (Edge/Chrome `--app`).
