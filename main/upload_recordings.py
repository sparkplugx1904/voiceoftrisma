#!/usr/bin/env python3
"""
VoT Merger Uploader — Unggah hasil rekaman v1/v2 ke Archive.org secara serial.

Dijalankan pada SATU runner merger setelah kedua runner perekaman selesai.
Urutan upload deterministik (engine 0 lalu engine 1); upload kedua baru dimulai
setelah upload pertama selesai/gagal, sehingga tidak ada dua upload besar yang
berjalan bersamaan ke Archive.org.

Output utama:
- $GITHUB_OUTPUT: matrix JSON untuk job transcribe/describe + flag has_items.
- Ringkasan Markdown ke $GITHUB_STEP_SUMMARY.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Dict, List

_MAIN_DIR = Path(__file__).resolve().parent
if str(_MAIN_DIR) not in sys.path:
    sys.path.insert(0, str(_MAIN_DIR))

from core.config import IA_ACCESS_KEY, IA_SECRET_KEY
from core.huggingface import DEFAULT_HF_REPO_ID, build_hf_record_url
from core.logger import log
from core.uploader import upload_to_archive, write_github_output


def discover_recordings(incoming_dir: Path) -> List[Dict[str, str]]:
    """Temukan semua recording_metadata.json dari artifact yang sudah didownload."""
    items: List[Dict[str, str]] = []
    if not incoming_dir.is_dir():
        return items

    for meta_path in sorted(incoming_dir.rglob("recording_metadata.json")):
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as e:
            log(f"[WARN] Gagal membaca metadata {meta_path}: {e}")
            continue

        item_id = str(data.get("item_id") or "").strip()
        if not item_id:
            log(f"[WARN] Metadata tanpa item_id dilewati: {meta_path}")
            continue

        # Struktur artifact: incoming/recording-<engine>/recordings/recording_metadata.json
        artifact_root = meta_path.parent.parent
        rel_file = str(data.get("file") or f"recordings/{data.get('filename', '')}")
        file_path = artifact_root / rel_file
        if not file_path.is_file():
            file_path = meta_path.parent / str(data.get("filename") or "")
        if not file_path.is_file():
            log(f"[ERROR] Berkas audio untuk {item_id} tidak ditemukan di {artifact_root}")
            continue

        stats_path = artifact_root / "recordings" / "stats.json"
        engine = str(data.get("engine") or "").strip()
        items.append({
            "engine": engine,
            "item_id": item_id,
            "filename": file_path.name,
            "file_path": str(file_path),
            "stats_path": str(stats_path) if stats_path.is_file() else "",
        })

    items.sort(key=lambda x: (x["engine"], x["item_id"]))
    return items


def write_summary(summary_path: Path, results: List[Dict[str, str]]) -> None:
    """Tambahkan ringkasan hasil upload serial ke GitHub Step Summary."""
    lines = [
        "## 📤 Archive.org Serial Upload",
        "",
        "| Engine | Item ID | Status Archive.org | Fallback Hugging Face |",
        "| :---: | :--- | :---: | :--- |",
    ]
    for r in results:
        ia_status = "✅ Sukses" if r["upload_success"] == "true" else "❌ Gagal (pakai HF)"
        hf_url = r["hf_url"]
        lines.append(
            f"| {r['engine'] or '-'} | `{r['item_id']}` | {ia_status} | [audio HF]({hf_url}) |"
        )

    summary_path.parent.mkdir(parents=True, exist_ok=True)
    with open(summary_path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Upload serial rekaman v1/v2 ke Archive.org dari artifact merger runner."
    )
    parser.add_argument("--incoming-dir", default="incoming", help="Folder hasil download artifact.")
    parser.add_argument("--delay", type=float, default=10.0, help="Jeda senyap (detik) sebelum tiap upload.")
    parser.add_argument("--retries", type=int, default=2, help="Percobaan ulang eksternal untuk error non-503.")
    parser.add_argument("--s3-retries", type=int, default=4, help="Retry 503 SlowDown internal library.")
    parser.add_argument("--retry-sleep", type=int, default=30, help="Jeda retry (detik).")
    parser.add_argument("--overload-wait", type=int, default=180, help="Batas tunggu pre-flight overload (detik).")
    parser.add_argument("--github-output", action="store_true", help="Tulis matrix ke $GITHUB_OUTPUT.")
    parser.add_argument("--summary-file", default=None, help="Path file ringkasan Markdown.")
    parser.add_argument("--result-file", default=None, help="Path file JSON hasil upload.")
    parser.add_argument("--repo-id", default=DEFAULT_HF_REPO_ID, help="Repo Hugging Face untuk URL fallback.")
    args = parser.parse_args()

    if not (IA_ACCESS_KEY and IA_SECRET_KEY):
        log("[ERROR] IA_ACCESS_KEY / IA_SECRET_KEY tidak tersedia.")
        sys.exit(1)

    incoming_dir = Path(args.incoming_dir)
    items = discover_recordings(incoming_dir)

    results: List[Dict[str, str]] = []
    if not items:
        log("[ERROR] Tidak ditemukan rekaman (recording_metadata.json) di artifact.")
        matrix = [{"action": "skip"}]
        if args.github_output:
            write_github_output({
                "matrix": json.dumps(matrix, separators=(",", ":")),
                "has_items": "false",
                "any_archive_upload": "false",
            })
        sys.exit(1)

    for idx, item in enumerate(items, start=1):
        item_id = item["item_id"]
        engine = item["engine"]
        filename = item["filename"]
        log(f"[BATCH] ({idx}/{len(items)}) Upload serial ke Archive.org: engine={engine or '-'} item={item_id}")

        # Jeda senyap anti-race / spacing antar upload; tidak mencetak log.
        if args.delay > 0:
            time.sleep(args.delay)

        extra_files: Dict[str, str] = {}
        if item["stats_path"]:
            extra_files["stats.json"] = item["stats_path"]

        archive_url, uploaded_id = upload_to_archive(
            item["file_path"],
            identifier=item_id,
            extra_files=extra_files or None,
            retries=args.retries,
            s3_retries=args.s3_retries,
            retry_sleep=args.retry_sleep,
            overload_wait=args.overload_wait,
        )

        success = bool(archive_url and uploaded_id)
        hf_url = build_hf_record_url(item_id, filename, repo_id=args.repo_id)
        results.append({
            "engine": engine,
            "item_id": item_id,
            "filename": filename,
            "archive_url": archive_url or "",
            "hf_url": hf_url,
            "upload_success": "true" if success else "false",
        })

    any_success = any(r["upload_success"] == "true" for r in results)
    failed = [r["item_id"] for r in results if r["upload_success"] != "true"]

    if args.github_output:
        write_github_output({
            "matrix": json.dumps(results, separators=(",", ":")),
            "has_items": "true",
            "any_archive_upload": "true" if any_success else "false",
        })

    if args.result_file:
        result_path = Path(args.result_file)
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.summary_file:
        write_summary(Path(args.summary_file), results)

    if failed:
        log(f"[ERROR] Upload Archive.org gagal untuk: {', '.join(failed)}. Pipeline lanjut via HF fallback.")
        sys.exit(1)

    log(f"[DONE] Semua {len(results)} rekaman berhasil diunggah serial ke Archive.org.")


if __name__ == "__main__":
    main()
