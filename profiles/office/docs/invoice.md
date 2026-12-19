# Template Dokumen Operasional Toko & Bisnis (Siap-Word)

Gunakan template ini saat diminta membuat **Invoice**, **Surat Jalan**, **Purchase Order (PO)**, atau **SOP** offline. Saat menyimpan via `save_document`, gunakan format `"html"` agar bisa langsung dibuka dan di-Save As `.docx` di Microsoft Word.

---

## 1. Template Invoice Penjualan
- **Kop Toko:** [NAMA TOKO / USAHA] | [Alamat Lengkap] | Telp/WA: [No. HP]
- **Judul:** INVOICE PENJUALAN
- **Metadata:** No. Invoice (`INV/YYYY/MM/NNN`), Tanggal, Jatuh Tempo, Kepada (Nama Pelanggan / Perusahaan & Alamat).
- **Tabel Item:** `No | Nama Barang | Qty | Satuan | Harga Satuan | Subtotal`
- **Ringkasan Bawah:** Subtotal, Diskon, Ongkir, **TOTAL BAYAR**, Metode Pembayaran (Tunai / Transfer ke `[Bank - No. Rekening - a.n.]`).
- **Tanda Tangan:** Hormat Kami (`[Nama Pemilik/Admin]`) dan Penerima.

---

## 2. Template Surat Jalan
- **Kop Toko:** [NAMA TOKO / USAHA] | [Alamat Lengkap] | Telp/WA: [No. HP]
- **Judul:** SURAT JALAN
- **Metadata:** No. SJ (`SJ/YYYY/MM/NNN`), Ref. Invoice/PO, Tanggal Kirim, Tujuan Pengiriman, Nama Kurir / No. Kendaraan.
- **Tabel Barang:** `No | SKU | Nama Barang | Qty | Satuan | Keterangan Kondisi`
- **Catatan:** Barang telah diperiksa dan diterima dalam kondisi baik & lengkap.
- **Blok Tanda Tangan (3 kolom):** Pengirim | Kurir / Driver | Penerima (Nama & Cap).

---

## 3. Template Purchase Order (PO) Restock
- **Kop Toko:** [NAMA TOKO / USAHA] | [Alamat Gudang] | Telp/WA: [No. HP]
- **Judul:** PURCHASE ORDER (PO)
- **Metadata:** No. PO (`PO/YYYY/MM/NNN`), Tanggal Order, Kepada Supplier (`[Nama Supplier]`), Target Kirim.
- **Tabel Pesanan:** `No | SKU | Nama Barang | Qty Order | Satuan | Harga Beli Est. | Subtotal Est.`
- **Ringkasan:** Estimasi Total PO, Syarat Pembayaran (COD / Tempo 14 hari), Catatan Pengiriman.
- **Otorisasi:** Dibuat oleh (`[Admin]`) | Disetujui oleh (`[Owner]`).

---

## 4. Template SOP Operasional Ringkas
- **Header:** Judul SOP | Kode Dokumen | Berlaku Efektif | Penanggung Jawab (PIC).
- **1. Tujuan:** 1–2 kalimat sasaran operasional.
- **2. Ruang Lingkup:** Siapa dan proses apa yang diatur.
- **3. Peralatan / Dokumen Terkait:** Misal `stok_toko.csv`, buku kas, nota rangkap.
- **4. Langkah Kerja (Bernomor):** Maksimal 8 langkah konkret dan terukur.
- **5. Kontrol / Ceklis:** Kriteria selesai & penanganan kendala.

---

## 5. Rumus Excel / Calc Andalan Toko
- **Cek status stok menipis:** `=IF(D2<=E2,"RESTOCK","AMAN")`
- **Total nilai stok (modal):** `=SUMPRODUCT(D2:D100,G2:G100)`
- **Total kas masuk:** `=SUMIF(C2:C100,"Masuk",F2:F100)`
- **Total kas keluar:** `=SUMIF(C2:C100,"Keluar",F2:F100)`
- **Saldo kas bersih:** `=SUMIF(C2:C100,"Masuk",F2:F100)-SUMIF(C2:C100,"Keluar",F2:F100)`
- **Cari harga barang by SKU:** `=VLOOKUP(A2,Stok!A:H,8,FALSE)`
