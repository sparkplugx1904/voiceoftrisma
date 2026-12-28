"""
VoT Core Hugging Face — Helper unggah langsung ke Dataset & URL fallback.

Dataset tujuan: https://huggingface.co/datasets/Sparkplugx1904/voiceoftrisma
Struktur: records/{identifier}/{files}
"""

import os
import time
import urllib.parse
from typing import Dict, Optional

try:
    from core.logger import log
except ImportError:
    def log(msg: str):
        print(msg, flush=True)

try:
    from huggingface_hub import CommitOperationAdd, HfApi
except ImportError:
    CommitOperationAdd = None
    HfApi = None

DEFAULT_HF_REPO_ID = "Sparkplugx1904/voiceoftrisma"


def sanitize_token(raw_token: Optional[str]) -> str:
    """Bersihkan whitespace, newline, dan tanda kutip dari token Hugging Face."""
    if not raw_token:
        return ""
    return raw_token.strip().strip("'\"").strip()


def build_hf_record_url(
    identifier: str,
    filename: str,
    repo_id: str = DEFAULT_HF_REPO_ID,
) -> str:
    """Bangun URL unduhan langsung berkas di dataset Hugging Face (records/{id}/...)."""
    repo_path = urllib.parse.quote(f"records/{identifier}/{filename}", safe="/")
    return f"https://huggingface.co/datasets/{repo_id}/resolve/main/{repo_path}"


def upload_files_to_hf(
    identifier: str,
    files: Dict[str, str],
    token: Optional[str] = None,
    repo_id: str = DEFAULT_HF_REPO_ID,
    commit_message: Optional[str] = None,
    retries: int = 3,
    retry_sleep: int = 10,
    api: Optional[object] = None,
) -> bool:
    """
    Unggah beberapa berkas lokal ke satu commit Hugging Face Dataset.

    Args:
        identifier: Folder tujuan di bawah records/, misal vot-denpasar-20261227-183010-0.
        files: Mapping {nama_berkas_di_repo: path_lokal}.
        token: Hugging Face token (fallback ke env HUGGINGFACE_TOKEN).
        repo_id: Dataset repo ID tujuan.
        commit_message: Pesan commit; default otomatis.
        retries: Jumlah percobaan ulang saat upload gagal.
        retry_sleep: Jeda dasar backoff (detik).
        api: Instance HfApi yang sudah terautentikasi (opsional).
    """
    if HfApi is None or CommitOperationAdd is None:
        log("[ERROR] Pustaka 'huggingface_hub' belum terpasang. Jalankan 'pip install huggingface_hub'.")
        return False

    identifier = (identifier or "").strip()
    if not identifier:
        log("[ERROR] Identifier tujuan Hugging Face kosong.")
        return False

    valid_files: Dict[str, str] = {}
    for remote_name, local_path in (files or {}).items():
        if not remote_name or not local_path:
            continue
        if not os.path.isfile(local_path):
            log(f"[WARN] Berkas lokal tidak ditemukan, dilewati: {local_path}")
            continue
        valid_files[remote_name.lstrip("/")] = local_path

    if not valid_files:
        log("[ERROR] Tidak ada berkas lokal valid untuk diunggah ke Hugging Face.")
        return False

    cleaned_token = sanitize_token(token or os.environ.get("HUGGINGFACE_TOKEN"))
    if api is None and not cleaned_token:
        log("[ERROR] HUGGINGFACE_TOKEN tidak tersedia untuk upload Hugging Face.")
        return False

    client = api if api is not None else HfApi(token=cleaned_token)
    message = commit_message or f"backup: {identifier} ({len(valid_files)} files)"
    tree_url = f"https://huggingface.co/datasets/{repo_id}/tree/main/records/{identifier}"

    log(f"[UPLOAD-HF] Mengunggah {len(valid_files)} berkas ke dataset '{repo_id}' → records/{identifier}...")

    attempts = max(1, retries)
    for attempt in range(1, attempts + 1):
        try:
            # Operation object dimutasi oleh create_commit, jadi buat ulang tiap percobaan.
            operations = [
                CommitOperationAdd(
                    path_in_repo=f"records/{identifier}/{remote_name}",
                    path_or_fileobj=local_path,
                )
                for remote_name, local_path in valid_files.items()
            ]
            client.create_commit(
                repo_id=repo_id,
                repo_type="dataset",
                operations=operations,
                commit_message=message,
            )
            log(f"[DONE] Backup Hugging Face berhasil: {tree_url}")
            return True
        except Exception as e:
            log(f"[WARN] Upload Hugging Face gagal percobaan {attempt}/{attempts}: {e}")
            if attempt < attempts:
                delay = min(retry_sleep * attempt, 60)
                time.sleep(delay)

    log(f"[ERROR] Semua percobaan upload Hugging Face gagal untuk {identifier}.")
    return False
