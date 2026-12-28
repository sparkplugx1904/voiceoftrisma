# 04 — Pengunggahan & Pengarsipan S3 (Archive.org)

Bab ini menjelaskan bagaimana sistem berinteraksi dengan API S3 **Internet Archive (Archive.org)** untuk menyimpan rekaman secara permanen dan gratis, serta bagaimana mekanisme *self-healing* dijalankan oleh **Pipeline Guard**.

---

## ☁️ Integrasi S3 Archive.org

Internet Archive menyediakan antarmuka kompatibel S3 yang memungkinkan pengunggahan file dan metadata tanpa batas kuota penyimpanan.

### Kredensial yang Digunakan:
* **`IA_ACCESS_KEY`**: S3 Access Key Archive.org akun pengunggah.
* **`IA_SECRET_KEY`**: S3 Secret Key Archive.org akun pengunggah.

Kedua variabel ini otomatis dimuat dari berkas root `.ENV` saat lokal atau dari **GitHub Secrets** saat di cloud.

---

## 📦 Struktur Item Arsip

Setiap sesi rekaman dibuatkan satu "Item" terpisah di Archive.org dengan konvensi penamaan berbasis waktu WITA:

$$\text{Item ID} = \texttt{vot-denpasar-YYYYMMDD-HHMMSS-0}$$

*Contoh:* `vot-denpasar-20261027-183000-0` (engine v1) dan `vot-denpasar-20261027-183000-1` (engine v2)

Suffix `-0` / `-1` menjamin dua runner yang selesai pada detik yang sama tidak pernah membuat item/berkas transkrip yang saling menimpa. Regex web player tetap membaca `YYYYMMDD-HHMMSS` dari identifier.

### Daftar Berkas di Dalam Satu Item:
1. `VOT-Denpasar_DD-MM-YY.mp3` — Berkas rekaman audio siaran utuh.
2. `transcript.srt` — Teks subtitle bersinkronisasi waktu.
3. `transcript.txt` — Naskah teks lengkap siaran.
4. `description.json` — Metadata judul, penyiar, topik, dan ringkasan dari Gemini AI.
5. `stats.json` *(Opsional)* — Log histori metrik koneksi proxy dan server selama perekaman.
6. `raw/*.mp3` *(Opsional di v1.0 jika `--with-raw` aktif)* — Potongan chunk mentah sebelum penggabungan.

---

## 🔄 Modul Pengunggah: `main/core/uploader.py`, `main/upload_recordings.py` & `main/archive.py`

* **`uploader.py`**: Helper inti upload Archive.org (identifier WITA, pre-flight `s3_is_overloaded`, retry 503 SlowDown via `retries`/`retries_sleep` library, metadata rekaman). Dipakai oleh recorder untuk penggunaan lokal dan oleh runner merger.
* **`upload_recordings.py`**: Entrypoint runner **merger serial**. Menerima artifact rekaman v1/v2, mengurutkan engine `0` lalu `1`, memberi jeda senyap 10 detik, lalu mengunggah satu per satu ke Archive.org. Upload kedua baru dimulai setelah upload pertama selesai/gagal.
* **`archive.py`**: Menyuntikkan transkrip dan deskripsi ke item Archive.org yang sudah ada, dengan retry 503 SlowDown dan fail-fast (`sys.exit(1)`) jika gagal.

### Alur Upload di GitHub Actions
1. Dua job `record` (engine v1 & v2) berjalan paralel. Masing-masing menjalankan recorder dengan `--no-upload`, menulis `recordings/recording_metadata.json`, mengunggah artifact audio, lalu langsung mencadangkan audio + `stats.json` ke Hugging Face (`main/backup.py --upload-local`).
2. Satu job `upload_archive` mengunduh kedua artifact, lalu menjalankan `main/upload_recordings.py` yang mengunggah keduanya ke Archive.org secara serial. Job ini melakukan pre-flight check antrean global Archive.org; jika overload, menunggu hingga batas waktu lalu menyerahkan fallback ke Hugging Face.
3. Job `transcribe` memakai URL Archive.org jika upload sukses; jika tidak, memakai URL Hugging Face (`records/{identifier}/{filename}`). `transcribe.py --fallback-url` juga mencoba Hugging Face jika unduhan Archive.org gagal di tengah jalan.
4. Hasil transkripsi & deskripsi dicadangkan ke Hugging Face selalu, dan ke Archive.org hanya jika item Archive.org berhasil dibuat.
5. **Fallback manual GitHub Actions**: artifact `recording-<engine>`, `vot-transcript-<engine>`, dan `vot-description-<engine>` dipertahankan 30 hari; artifact guard/retranscribe juga 30 hari. Jika unduhan dari Archive.org dan Hugging Face sama-sama gagal, tahap transkripsi otomatis melakukan checkout audio dari artifact `recording-<engine>` di run yang sama, dan pengguna tetap dapat mengunduh artifact tersebut secara manual dari halaman GitHub Actions run.

### Ekspor ke Lingkungan CI/CD:
Setelah upload berhasil, `write_env_variables()` menuliskan identifier ke `$GITHUB_ENV` hanya jika nilainya valid (tidak pernah menulis string `"None"`). Metadata utama antar-job memakai `$GITHUB_OUTPUT` dan artifact `recording_metadata.json`:
```json
{
  "item_id": "vot-denpasar-20261027-183000-0",
  "filename": "VOT-Denpasar_27-10-26-0.mp3",
  "file": "recordings/VOT-Denpasar_27-10-26-0.mp3",
  "engine": "0"
}
```

---

## 🛡️ Mekanisme Self-Healing: Pipeline Guard (`main/guard.py`)

Jika sebuah job transkripsi di GitHub Actions gagal (misalnya karena kuota API Gemini habis atau timeout runner), rekaman audio tetap aman di Archive.org, tetapi item tersebut menjadi tidak lengkap (*incomplete*).

**Pipeline Guard** bertindak sebagai "dokter" otomatis yang memulihkan rekaman yang belum lengkap:

```mermaid
flowchart TD
    Cron["Pemeriksaan Terjadwal\n(Tiap Sabtu 13:00 UTC)"] --> Scan["1. Scan Seluruh Item\nvot-denpasar-* di Archive.org"]
    Scan --> Check{"2. Periksa Kelengkapan"}
    Check -->|Ada MP3, SRT, JSON| Complete["Status: COMPLETE\n(Lewati)"]
    Check -->|Ada MP3 & SRT, Belum Ada JSON| DescribeOnly["Status: NEEDS_DESCRIPTION\n(Jalankan descriptor.py -> Patch JSON)"]
    Check -->|Ada MP3, Belum Ada SRT & JSON| TranscribeDescribe["Status: NEEDS_TRANSCRIPT\n(Unduh MP3 -> Transkrip -> Deskripsi -> Upload)"]
```

### Cara Menjalankan Pipeline Guard Manual:
```bash
# Periksa status kesehatan 10 rekaman terakhir
python main/guard.py status --rows 10

# Perbaiki deskripsi item tertentu secara langsung
python main/guard.py fix-description --item-id vot-denpasar-20261027-183000
```
Pipeline Guard memastikan katalog siaran VOT di website selalu memiliki data transkrip dan ringkasan yang utuh.

---

## 🗄️ Backup & Fallback Hugging Face Dataset (`main/backup.py` & `auto-backup.yml`)

Untuk redundansi sekunder di luar Archive.org, sistem menyediakan dua jalur ke **Hugging Face Hub Dataset**:
- **Dataset Tujuan**: [`Sparkplugx1904/voiceoftrisma`](https://huggingface.co/datasets/Sparkplugx1904/voiceoftrisma)
- **Struktur Penyimpanan**: `records/{identifier}/*` (audio, transkrip SRT/TXT/JSON, deskripsi, SQLite, torrent, XML).
- **Jalur 1 — Backup langsung per runner (`--upload-local`)**:
  - Runner perekaman v1/v2 langsung mengunggah audio + `stats.json` begitu rekaman selesai.
  - Runner transkripsi mengunggah `transcripts/` (`transcript.srt`, `transcript.txt`, `transcript.json`).
  - Runner deskripsi mengunggah `transcripts/description.json`.
  - Berkas besar diunggah langsung via `HfApi.create_commit` (tanpa salin file sementara).
- **Jalur 2 — Rekonsiliasi mingguan (`auto-backup.yml`)**:
  - Mengunduh item Archive.org yang belum lengkap di Hugging Face secara paralel per batch (default: 100 identifier).
  - Identifier dianggap sudah tercadang hanya jika memiliki audio + `transcript.srt` + `description.json`; yang belum lengkap akan disinkronkan ulang.
  - Membersihkan ruang disk runner setelah setiap batch selesai.

```bash
# Backup lokal untuk 1 rekaman (dipakai runner CI)
python main/backup.py --upload-local --identifier vot-denpasar-20261027-183000-0 \
  --local-path recordings/VOT-Denpasar_27-10-26-0.mp3 --local-path recordings/stats.json

# Rekonsiliasi massal dari Archive.org (mingguan/manual)
python main/backup.py --batch-size 100
```
