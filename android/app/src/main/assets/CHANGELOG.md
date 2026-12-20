# Changelog KitaPelita

## v0.6.1 (2026-12-20)
- **Dasar Putih Cerah & Ambient Wash LearnersFam:** Menghilangkan warna *paper white*/krem ala Claude dan menggantinya dengan dasar **putih bersih (`#FFFFFF`)** + pendar cahaya lembut ala `learnersfam.my.id` (violet, rose, teal — tanpa oranye/krem) serta kartu kaca *frosted* ringan.
- **Ruang Napas Top Bar Android Lebih Aman:** Menambahkan `LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES`, pemicu ulang `WindowInsets` saat *attach* dan *resume* agar status bar Android 15 tidak pernah menempel ke konten, serta menambah padding atas di topbar, drawer sidebar, modal, dan seluruh halaman tab.

## v0.6.0 (2026-12-20)
- **Fix Top Bar & Keyboard di Android 15:** Menambahkan *edge-to-edge WindowInsets* native (status bar, cutout, nav bar, dan IME/keyboard) serta layout `welcome` scrollable + deteksi `kb-open` agar tombol atas & sapaan tidak lagi mepet atau bertabrakan dengan jam/baterai saat membuka menu maupun mengetik.
- **Animasi Typing AI Cepat:** Jawaban AI kini tampil dengan efek ketik cepat dan halus (kursor plum berkedip, animasi ikon *sunburst* saat berpikir, plus tombol *Tampilkan semua* jika ingin langsung loncat ke teks penuh).
- **Menu Model & Unduhan Lebih Rapi:** Daftar model diringkas menjadi 1 daftar terpadu (tanpa duplikasi Ollama vs GGUF maupun tabel kompatibilitas ganda), dengan *Pengaturan Lanjutan & Detail Perangkat* terlipat rapi secara default.
- **Memori & Brief AI (100% Lokal):** Tab baru **Memori & Brief** di Android & Windows untuk menyimpan instruksi tetap (*brief*) dan fakta pribadi secara lokal (`memory.json`), lengkap dengan preset cepat dan toggle ON/OFF yang otomatis disuntikkan ke setiap percakapan.
- **Sinkronisasi Status Bar Mode Gelap:** Saat mengganti tema Terang/Gelap di HP, warna status bar dan ikon sistem Android ikut berubah otomatis.

## v0.5.1 (2026-12-20)
- **Palet Warna LearnersFam (Android & Windows):** Mengganti aksen oranye/terakota dengan sistem warna editorial **LearnersFam** (`learnersfam.my.id`) — **Ivory** (`#FAF7F2`), **Paper** (`#FCFBF8`), **Obsidian** (`#141311`), dan aksen utama **Plum** (`#7C3A52` terang / **Rose-Plum** `#D97A94` gelap).
- **Indikator Mode Tanpa Oranye:** Indikator profil sekarang memakai **Emerald Wing** (`#0F766E`) untuk `Daily Life` dan **Indigo Wing** (`#4338CA`) untuk `Office Work`, serta status bar Android disinkronkan ke `#FAF7F2` / `#FCFBF8`.

## v0.5.0 (2026-12-20)
- **Redesign UI/UX ala Claude (Android & Windows):** Tampilan baru yang jauh lebih bersih, lapang, dan tenang — tema default **Warm Alabaster** (terang hangat) dengan opsi **Warm Charcoal** (mode gelap).
- **Layar Awal Minimalis:** Sapaan tipografi serif editorial dengan ikon *sunburst* terakota, tanpa tumpukan kartu di layar HP agar fokus langsung ke percakapan.
- **Single-Pill Composer + Tombol `+`:** Semua kontrol (`Dokumen/RAG`, `Duet`, `Suara`, ganti mode `Daily Life`/`Office Work`, dan `Prompt Cepat`) dirapikan ke menu popover `+` di dalam satu pill composer yang bersih.
- **Navigasi Bawah 4 Ikon di Mobile:** Bottom navigation bar minimalis (Chat, Proactive & Tasks, Knowledge & Files, Models & Device) yang nyaman dijangkau satu tangan di HP Samsung.

## v0.4.0 (2026-12-20)
- **Rebrand ke KitaPelita:** Nama aplikasi untuk Windows & Android sekarang resmi menjadi **KitaPelita** (shortcut Desktop otomatis diperbarui menjadi `KitaPelita.lnk`).
- **Android 1–2 Klik Check & Install Update:** Versi APK sekarang otomatis mengecek **GitHub Releases** (`sikhsanf/EverydAI`), menampilkan **catatan Changelog versi terbaru** di dalam modal sebelum update, mengunduh APK langsung, dan membuka installer bawaan Android tanpa menghapus model Qwen yang sudah tersimpan di HP.
- **Tampilan Update Terpadu:** Baik Windows maupun Android sama-sama menampilkan tombol **`Update Tersedia`** di pojok kanan atas dan changelog terbaru.

## v0.3.1 (2026-12-20)
- **Device Check & Rekomendasi Model LLM (Windows & Android):** Otomatis membaca spesifikasi perangkat (RAM total & bebas, CPU cores, GPU/VRAM di Windows, storage bebas) dan langsung memberi saran model paling pas plus badge kecocokan tiap model (`★ Direkomendasikan` / `Bisa Jalan` / `Agak Berat` / `Tidak Disarankan`).
- **Katalog 4 Tier Qwen 2.5:** Tambahan opsi **Qwen 2.5 0.5B** (~0,40 GB, untuk perangkat RAM terbatas) dan **Qwen 2.5 7B** (~4,68 GB, untuk PC/laptop RAM 16 GB+ atau GPU VRAM 6 GB+), di samping **1.5B** dan **3B**.
- **1-Klik Unduh Rekomendasi:** Tombol **"Unduh Rekomendasi"** di tab Models & Setup dan banner awal langsung mengunduh model yang paling cocok untuk perangkat kamu.
- **CLI Device Check:** `setup_everydai.py` kini menampilkan ringkasan `[DEVICE]` beserta saran model (dan mendukung `--model auto`).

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
