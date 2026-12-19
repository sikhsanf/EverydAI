# Folder /models — Model LLM & Voice (Opsional Bersama)

## 1. Model LLM (GGUF) — Rekomendasi Qwen 2.5 Q4_K_M
Urutan pencarian model oleh `app.py`:
1. `profiles/<profil_aktif>/model.gguf` (atau file `*.gguf` pertama di folder profil)
2. `models/model.gguf` (atau file `*.gguf` pertama di folder ini — HEMAT STORAGE ±1–2 GB!)

Tips hemat flashdisk:
- Kalau profil `daily_life` dan `office` memakai model yang sama (misal
  `qwen2.5-1.5b-instruct-q4_k_m.gguf` atau `qwen2.5-3b-instruct-q4_k_m.gguf`),
  cukup taruh **1 file** di `models/model.gguf`. Switch profil jadi instan tanpa restart server!
- Untuk laptop 8 GB RAM + Voice aktif: disarankan **1.5B Q4_K_M** (~1.1 GB RAM).
- Untuk teks/dokumen saja tanpa Voice di laptop 8 GB RAM: **3B Q4_K_M** (~2.0 GB RAM) tetap aman.

## 2. Model Voice STT — `models/whisper/` (Opsional)
- Taruh 1 file model GGML Whisper, misalnya:
  `ggml-base.bin` atau `ggml-base-q5_1.bin` (~60–145 MB).
- Rekomendasi untuk Bahasa Indonesia: minimal `base` (jangan `tiny` agar akurasi lebih baik).

## 3. Model Voice TTS — `models/piper/` (Opsional)
- Taruh pasangan file suara Piper:
  - `id_ID-news_tts-medium.onnx` (atau suara `.onnx` lain)
  - `id_ID-news_tts-medium.onnx.json` (config wajib di sebelah file `.onnx`)
- Jika belum diisi, browser di Windows/Samsung akan otomatis memakai TTS bawaan sistem.
