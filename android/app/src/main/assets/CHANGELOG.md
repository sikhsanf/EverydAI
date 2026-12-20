# Changelog EverydAI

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
