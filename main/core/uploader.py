"""
VoT Core Uploader — Pengunggahan Rekaman & Metadata ke Archive.org S3 API.

Menangani:
- Pembuatan identifier unik WITA (dengan suffix engine agar v1/v2 tidak bertabrakan).
- Pre-flight check antrean global Archive.org (s3_is_overloaded / check_limit).
- Retry 503 SlowDown berbasis library + backoff untuk gangguan jaringan lain.
- Metadata rekaman lokal + output GitHub Actions.
"""

import json
import os
import re
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

from internetarchive import get_session, upload

from core.config import IA_ACCESS_KEY, IA_SECRET_KEY, STATS_FILE
from core.logger import log, now_wita

S3_OVERLOAD_MESSAGE = "total_tasks_queued exceeds global_limit"
S3_OVERLOAD_POLL_SECONDS = 15


def make_archive_identifier(engine: str = "") -> str:
    """
    Buat identifier Archive.org berbasis waktu WITA.

    Jika engine diisi (misalnya "0" atau "1"), suffix ditambahkan agar dua
    engine yang berjalan paralel tidak pernah memakai identifier yang sama.
    """
    base = f"vot-denpasar-{now_wita().strftime('%Y%m%d-%H%M%S')}"
    suffix = re.sub(r"[^A-Za-z0-9_-]", "", (engine or "").strip())
    return f"{base}-{suffix}" if suffix else base


def _archive_is_overloaded(access_key: str, secret_key: str) -> bool:
    """Cek apakah antrean global Archive.org S3 sedang penuh (check_limit=1)."""
    try:
        session = get_session({"s3": {"access": access_key, "secret": secret_key}})
        return bool(session.s3_is_overloaded(access_key=access_key))
    except Exception as e:
        log(f"[WARN] Gagal cek overload Archive.org: {e}")
        return False


def wait_for_archive_capacity(
    access_key: str,
    secret_key: str,
    max_wait: int = 180,
    poll_interval: int = S3_OVERLOAD_POLL_SECONDS,
) -> bool:
    """
    Tunggu sampai antrean global Archive.org kembali tersedia.

    Return True jika kapasitas tersedia, False jika masih overload setelah max_wait.
    """
    waited = 0
    logged_wait = False
    while True:
        if not _archive_is_overloaded(access_key, secret_key):
            return True
        if waited >= max_wait:
            return False
        if not logged_wait:
            log(f"[WAIT] Antrean global Archive.org sedang overload; menunggu hingga {max_wait}s...")
            logged_wait = True
        time.sleep(poll_interval)
        waited += poll_interval


def upload_to_archive(
    file_path: str,
    access_key: Optional[str] = None,
    secret_key: Optional[str] = None,
    retries: int = 2,
    with_raw: bool = False,
    identifier: Optional[str] = None,
    extra_files: Optional[Dict[str, str]] = None,
    s3_retries: int = 4,
    retry_sleep: int = 30,
    overload_wait: int = 180,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Unggah file rekaman ke Archive.org.

    Args:
        file_path: Path file utama (audio) yang diunggah.
        retries: Jumlah percobaan ulang eksternal untuk error non-503.
        identifier: Item ID yang sudah ditentukan; jika kosong dibuat otomatis.
        extra_files: Mapping {nama_di_archive: path_lokal}, misal stats.json.
        s3_retries: Jumlah retry 503 SlowDown yang ditangani library internetarchive.
        retry_sleep: Jeda (detik) antar retry 503 / backoff eksternal.
        overload_wait: Batas waktu tunggu pre-flight jika antrean global overload.
    """
    acc_key = access_key or IA_ACCESS_KEY
    sec_key = secret_key or IA_SECRET_KEY

    if not acc_key or not sec_key:
        log("[ERROR] IA_ACCESS_KEY atau IA_SECRET_KEY tidak tersedia untuk upload.")
        return None, None

    if not os.path.isfile(file_path):
        log(f"[ERROR] File rekaman tidak ditemukan: {file_path}")
        return None, None

    item_identifier = (identifier or "").strip() or make_archive_identifier()
    filename = os.path.basename(file_path)

    log(f"[UPLOAD] Mulai upload {file_path} ke archive.org item {item_identifier}...")

    files_to_upload: Dict[str, str] = {filename: file_path}

    if extra_files:
        for remote_name, local_path in extra_files.items():
            if remote_name and local_path and os.path.isfile(local_path):
                files_to_upload[remote_name] = local_path
                log(f"[STATS] {remote_name} akan ikut diupload bersama rekaman.")

    # Sertakan stats.json default jika ada dan belum diberikan lewat extra_files.
    if os.path.exists(STATS_FILE) and "stats.json" not in files_to_upload:
        files_to_upload["stats.json"] = STATS_FILE
        log("[STATS] stats.json akan ikut diupload bersama rekaman.")

    # Sertakan chunk mentah dari folder raw/ jika ada.
    if with_raw:
        raw_dir = os.path.join("recordings", "raw")
        if os.path.exists(raw_dir):
            raw_files = sorted(
                f for f in os.listdir(raw_dir)
                if os.path.isfile(os.path.join(raw_dir, f))
            )
            if raw_files:
                for rf in raw_files:
                    files_to_upload[f"raw/{rf}"] = os.path.join(raw_dir, rf)
                log(f"[MERGE] {len(raw_files)} chunk mentah dari folder raw/ akan diupload.")

    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        # Cegah upload 127MB sia-sia saat antrean global Archive.org sedang penuh.
        if not wait_for_archive_capacity(acc_key, sec_key, max_wait=overload_wait):
            log(
                f"[ERROR] Archive.org S3 masih overload setelah {overload_wait}s "
                f"({S3_OVERLOAD_MESSAGE}). Upload dibatalkan; gunakan fallback Hugging Face."
            )
            return None, None

        try:
            upload(
                item_identifier,
                files=files_to_upload,
                metadata={
                    "mediatype": "audio",
                    "title": filename,
                    "creator": "VOT Radio Denpasar",
                },
                access_key=acc_key,
                secret_key=sec_key,
                verbose=True,
                retries=s3_retries,
                retries_sleep=retry_sleep,
            )

            details_url = f"https://archive.org/details/{item_identifier}"
            download_url = f"https://archive.org/download/{item_identifier}/{filename}"

            log(f"[DONE] Upload berhasil: {details_url}")
            log(f"[LINK] URL langsung: {download_url}")
            log(f"[ITEM] ID: {item_identifier}")

            return download_url, item_identifier

        except Exception as e:
            log(f"[WARN] Upload gagal percobaan {attempt}/{attempts}: {e}")
            if attempt < attempts:
                delay = min(retry_sleep * attempt, 120)
                log(f"[RETRY] Menunggu {delay} detik sebelum mencoba lagi...")
                time.sleep(delay)
            else:
                log("[ERROR] Semua percobaan upload gagal.")
                return None, None

    return None, None


def write_github_output(values: Dict[str, str]) -> None:
    """Tulis pasangan key=value ke $GITHUB_OUTPUT (jika berjalan di GitHub Actions)."""
    github_output = os.environ.get("GITHUB_OUTPUT")
    if not github_output:
        return
    try:
        with open(github_output, "a", encoding="utf-8") as f:
            for key, value in values.items():
                f.write(f"{key}={value}\n")
            f.flush()
    except Exception as e:
        log(f"[WARN] Gagal menulis GITHUB_OUTPUT: {e}")


def write_recording_metadata(item_id: str, file_path: str, engine: str = "") -> str:
    """
    Simpan metadata rekaman ke recordings/recording_metadata.json dan GITHUB_OUTPUT.

    Metadata ini menjadi kontrak antara runner perekam, merger uploader Archive.org,
    dan tahap transkripsi/deskripsi.
    """
    metadata_path = Path("recordings/recording_metadata.json")
    metadata_path.parent.mkdir(parents=True, exist_ok=True)

    payload = {
        "item_id": item_id,
        "filename": Path(file_path).name,
        "file": str(Path(file_path).as_posix()),
        "engine": (engine or "").strip(),
        "created_at": now_wita().isoformat(timespec="seconds"),
    }
    metadata_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    write_github_output({
        "item_id": item_id,
        "recording_file": payload["file"],
        "recording_filename": payload["filename"],
        "metadata_file": metadata_path.as_posix(),
    })
    return metadata_path.as_posix()


def write_env_variables(url: str, item_id: str):
    """Kirim ARCHIVE_URL dan ITEM_ID langsung ke environment GitHub Actions."""
    try:
        if (
            not url
            or not item_id
            or str(url).strip().lower() == "none"
            or str(item_id).strip().lower() == "none"
        ):
            log("[WARN] ARCHIVE_URL/ITEM_ID tidak valid; tidak ditulis ke GITHUB_ENV.")
            return

        github_env = os.environ.get("GITHUB_ENV")
        if github_env:
            with open(github_env, "a", encoding="utf-8") as f:
                f.write(f"ARCHIVE_URL={url}\n")
                f.write(f"ITEM_ID={item_id}\n")
                f.flush()
            log("[ENV] ARCHIVE_URL dan ITEM_ID dikirim ke environment GitHub.")
        else:
            log("[WARN] GITHUB_ENV tidak tersedia (mungkin bukan di workflow Actions).")
    except Exception as e:
        log(f"[ERROR] Gagal menulis environment: {e}")
