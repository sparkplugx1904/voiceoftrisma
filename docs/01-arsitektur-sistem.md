# 01 — Arsitektur & Peta Alur Sistem

Dokumen ini menjelaskan arsitektur menyeluruh dari sistem Voice of Trisma (VOT), bagaimana data audio mengalir dari radio siaran langsung hingga tersimpan sebagai arsip digital publik.

---

## 🗺️ Diagram Alur Menyeluruh (End-to-End Pipeline)

```mermaid
flowchart TD
    subgraph Stream_Source ["1. Sumber Siaran"]
        Icecast["Server Icecast/Shoutcast Klikhost\n(http://i.klikhost.com:8502/stream)"]
    end

    subgraph Trigger ["2. Penjadwalan & Pemicu"]
        CFCron["Cloudflare Worker Cron\n(Setiap 07:00 UTC / ~15:00 WITA)"]
        GHA["GitHub Actions Workflow\n(main.yml — engine v1 + v2)"]
    end

    subgraph Core_Pipeline ["3. Pipeline Eksekusi Runner"]
        Recorder["Mesin Perekam paralel: record_v1.py & record_v2.py\n- Deteksi status siaran via polling\n- FFmpeg capture audio feed (.mp3)\n- Cutoff pukul 18:30 WITA\n- Backup langsung ke Hugging Face"]
        Merger["Merger Upload Runner (serial)\n- main/upload_recordings.py\n- Unduh artifact v1 + v2 via checkout/download-artifact\n- Upload engine pertama selesai → baru engine kedua"]
        Whisper["Transkripsi AI (transcribe.py)\n- Sumber: Archive.org, fallback Hugging Face\n- Whisper.cpp native engine\n- Hasil: transcript.srt & transcript.txt"]
        Gemini["AI Descriptor (descriptor.py)\n- Qwen lokal / Gemini fallback\n- Hasil: description.json (judul & topik)"]
    end

    subgraph Storage ["4. Penyimpanan Permanen"]
        ArchiveOrg["Archive.org S3 Storage (utama)\n- Item: vot-denpasar-YYYYMMDD-HHMMSS-0/1\n- File: .mp3, .srt, description.json, stats.json"]
        HuggingFace["Hugging Face Dataset (fallback)\n- Sparkplugx1904/voiceoftrisma\n- records/{identifier}/*"]
    end

    subgraph Presentation ["5. Presentasi & Akses Publik"]
        CFWorker["Cloudflare Worker (voiceoftrisma)\n- /stats : Proxy CORS live status\n- /archive : Cache katalog arsip\n- /api : Kelola jadwal siaran (D1)"]
        PagesWeb["Web Player Publik (PWA)\n- https://voiceoftrisma.pages.dev/\n- https://voiceoftrisma.github.io/"]
    end

    CFCron -->|Dispatch API| GHA
    GHA --> Recorder
    Icecast -->|Stream Audio Feed| Recorder
    Recorder -->|Backup langsung| HuggingFace
    Recorder -->|Artifact audio| Merger
    Merger -->|Upload serial| ArchiveOrg
    Merger -->|Trigger transkripsi| Whisper
    HuggingFace -.->|Fallback audio| Whisper
    Whisper -->|Hasil SRT| Gemini
    Whisper -->|Backup transkrip| HuggingFace
    Gemini -->|Upload metadata & transkrip| ArchiveOrg
    Gemini -->|Backup deskripsi| HuggingFace
    ArchiveOrg -->|Data Sync| CFWorker
    CFWorker --> PagesWeb
```

---

## 🧩 Komponen-Komponen Utama

### 1. Sumber Audio Siaran (Klikhost Icecast)
* **Endpoint Audio**: `http://i.klikhost.com:8502/stream`
* **Endpoint Status**: `http://i.klikhost.com:8502/stats?json=1`
* Server streaming berbasis Shoutcast/Icecast yang memancarkan siaran radio secara analog/digital.

### 2. Orkestrasi Pemicu (Cloudflare Cron Trigger)
* Setiap hari pukul **07:00 UTC** (~15:00 WITA), Worker `voiceoftrisma` mengeksekusi modul `workflow.ts` untuk memicu (*dispatch*) satu alur kerja GitHub Actions:
  * `main.yml` yang menjalankan **dua engine perekaman paralel** (`record_v1.py` untuk engine 0 dan `record_v2.py` untuk engine 1), lalu **satu runner merger** (`main/upload_recordings.py`) yang mengunggah kedua rekaman ke Archive.org secara serial.

### 3. Mesin Perekam (`main/record_v1.py` & `main/record_v2.py`)
* Menggunakan paket modular `main/core/`.
* Polling status siaran adaptif (3 detik hingga 90 detik).
* Menghentikan rekaman secara otomatis tepat pukul **18:30 WITA**.

### 4. Transkripsi AI (`main/transcribe.py`)
* Menjalankan biner native `whisper-cli` berarsitektur `x86-64`.
* Mengubah rekaman audio menjadi teks berwaktu (*timestamped subtitle*) berformat `.srt` dan `.txt`.

### 5. AI Descriptor (`main/descriptor.py`)
* Membaca berkas `.srt`, lalu mengirimkannya ke Google Gemini API.
* Gemini menghasilkan ringkasan siaran, topik pembicaraan, dan metadata dalam bentuk `description.json`.

### 6. Pengarsipan S3 Archive.org (`main/archive.py`)
* Menggunakan library `internetarchive` dengan kredensial S3 `IA_ACCESS_KEY` dan `IA_SECRET_KEY`.
* Upload audio dijalankan **serial di satu runner merger** (`main/upload_recordings.py`) setelah kedua runner perekaman selesai; item ID mengikuti format:
  `vot-denpasar-YYYYMMDD-HHMMSS-0` / `vot-denpasar-YYYYMMDD-HHMMSS-1` (suffix engine mencegah tabrakan antar-runner).
* Transkrip dan deskripsi disuntikkan ke item yang sama via `main/archive.py` dengan retry 503 SlowDown.
* **Fallback Hugging Face**: setiap runner perekaman langsung mencadangkan audio + stats ke dataset `Sparkplugx1904/voiceoftrisma` (`records/{identifier}/...`) sebelum/jika Archive.org gagal. Tahap transkripsi/deskripsi juga mencadangkan hasilnya ke Hugging Face dan dapat mengunduh audio dari Hugging Face bila Archive.org tidak tersedia.

### 7. Distribusi Web & CDN (Cloudflare Worker & Pages)
* **Cloudflare Worker** bertindak sebagai backend API, proxy CORS, penyimpan jadwal di Cloudflare D1, dan cache katalog rekaman.
* **Cloudflare Pages** (`voiceoftrisma.pages.dev`) dan **GitHub Pages** (`voiceoftrisma.github.io`) menyajikan antarmuka pengguna berbasis web statis dan Progressive Web App (PWA).
