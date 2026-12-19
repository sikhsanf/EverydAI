# Folder /maps — Peta Jalanan Offline (.mbtiles)

Taruh file peta raster SQLite di folder ini dengan nama:
- `maps/map.mbtiles` (atau file `*.mbtiles` pertama yang ditemukan)

## Spesifikasi Ringan yang Disarankan
- Format tile: PNG, WebP, atau JPEG raster (256x256 px) sesuai skema MBTiles standar (TMS Y-flip).
- Zoom maksimum: **14–15** agar ukuran file tetap kecil (~150–400 MB untuk satu area kota/Jabodetabek).
- `app.py` membaca tabel `metadata` (`bounds`, `center`, `minzoom`, `maxzoom`, `format`)
  dan tabel `tiles` (`zoom_level`, `tile_column`, `tile_row`, `tile_data`) secara langsung
  lewat `sqlite3` bawaan Python — tanpa server tambahan, tanpa Leaflet, tanpa internet.

## Status Jika Belum Ada File
Aplikasi tetap berjalan normal 100%. Tab **Offline Map** akan menampilkan petunjuk ini
sampai file `map.mbtiles` diletakkan di folder `maps/`.
