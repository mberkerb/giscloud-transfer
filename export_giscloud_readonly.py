"""Export one GIS Cloud layer without sending any GIS Cloud write request.

Usage:
    python export_giscloud_readonly.py --inventory
    python export_giscloud_readonly.py --download

Only GET requests to api.giscloud.com are used. The API key is read from .env
and is never placed in output files or URLs.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import mimetypes
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from settings import ROOT, EXPORT as OUT, MAP_ID, LAYER_ID, api_key


BASE = "https://api.giscloud.com/1"
MEDIA_ROOT = OUT / "media"


def get(url: str, key: str, timeout: int = 120):
    if not url.startswith(BASE + "/"):
        raise ValueError("GIS Cloud dışı URL engellendi")
    return urlopen(Request(url, headers={"API-Key": key}, method="GET"), timeout=timeout)


def safe_name(value: object, fallback: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or "").strip())
    name = name.rstrip(". ")[:100]
    if name.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        name = "_" + name
    return name or fallback


def attachments(value: object) -> list[dict]:
    if not value:
        return []
    if not isinstance(value, str) or not value.startswith("___json"):
        raise ValueError("Beklenmeyen GIS Cloud medya alanı")
    parsed = json.loads(value[7:])
    if not isinstance(parsed, list):
        raise ValueError("Medya alanı liste değil")
    return parsed


def folder_map(rows: list[dict]) -> dict[int, tuple[str, str]]:
    """Give every feature its own stable owner/code folder, suffixing duplicates."""
    mapping = {}
    used = set()
    for row in sorted(rows, key=lambda r: int(r["__id"])):
        fid = int(row["__id"])
        owner = safe_name(row.get("__owner"), "owner_bilinmiyor")
        code = safe_name(row.get("data", {}).get("numune_kodu"), f"feature_{fid}")
        candidate = code
        number = 2
        while (owner.casefold(), candidate.casefold()) in used:
            candidate = f"{code[:96]}_{number}"
            number += 1
        used.add((owner.casefold(), candidate.casefold()))
        mapping[fid] = owner, candidate
    return mapping


def snapshot(key: str) -> list[dict]:
    if MAP_ID <= 0 or LAYER_ID <= 0:
        raise ValueError('Configure source_map_id and source_layer_id in config.json')
    with get(f"{BASE}/layers/{LAYER_ID}.json", key) as response:
        layer = json.load(response)
    if int(layer["map_id"]) != MAP_ID:
        raise ValueError("Katman istenen haritada değil")
    rows: list[dict] = []
    page = 1
    total = None
    while total is None or len(rows) < total:
        with get(f"{BASE}/layers/{LAYER_ID}/features.json?perpage=100&page={page}&epsg=3857", key) as response:
            body = json.load(response)
        batch = body.get("data", [])
        total = int(body["total"])
        if total == 0 and not batch:
            break
        if not batch:
            raise ValueError(f"Sayfa {page} boş döndü; {len(rows)}/{total} kayıt alındı")
        rows.extend(batch)
        page += 1
    if len(rows) != total or len({int(r["__id"]) for r in rows}) != total:
        raise ValueError("Kayıt sayısı veya kimlikleri tutarsız")
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "features.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return rows


def media_manifest(rows: list[dict]) -> list[dict]:
    result = []
    used_paths = set()
    folders = folder_map(rows)
    for row in rows:
        fid = int(row["__id"])
        owner, code = folders[fid]
        for field in ("foto", "video"):
            for index, item in enumerate(attachments(row.get("data", {}).get(field)), 1):
                remote = str(item["pathname"])
                if not remote.startswith('/') or '..' in Path(remote.replace('\\', '/')).parts:
                    raise ValueError(f"Beklenmeyen medya yolu: {fid}")
                title = safe_name(item.get("title") or Path(remote).name, f"{field}_{index}")
                suffix = Path(title).suffix.lower()
                if not suffix and item.get("ext"):
                    suffix = "." + str(item["ext"]).lower().lstrip(".")
                filename = f"feature_{fid}_{field}_{index}_{item['rid']}_{Path(title).stem}{suffix}"
                relative = str(Path(owner) / code / filename)
                if relative.lower() in used_paths:
                    raise ValueError("Dosya adı çakışması")
                used_paths.add(relative.lower())
                result.append({"feature_id": fid, "owner": owner, "numune_kodu": code,
                               "field": field, "index": index, "rid": int(item["rid"]),
                               "source_path": remote, "source_title": item.get("title"),
                               "relative_path": relative, "downloaded": False,
                               "drive_url": None})
    return result


def download_one(entry: dict, key: str) -> dict:
    url = BASE + "/storage/fs/" + quote(entry["source_path"].lstrip("/"), safe="/")
    target = MEDIA_ROOT / entry["relative_path"]
    if target.exists() and target.stat().st_size > 0:
        with target.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        entry.update(downloaded=True, size=target.stat().st_size, sha256=digest)
        return entry
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".partial")
    last_error = None
    for attempt in range(4):
        try:
            with get(url, key, timeout=240) as response, temp.open("wb") as out:
                mime = response.headers.get_content_type()
                digest = hashlib.sha256()
                size = 0
                first_bytes = b""
                while chunk := response.read(1024 * 1024):
                    if not first_bytes:
                        first_bytes = chunk[:32]
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            if size == 0:
                raise ValueError("Boş dosya")
            if not Path(target).suffix:
                ext = mimetypes.guess_extension(mime) or ""
                if mime == 'video/quicktime' or first_bytes[8:12] == b'qt  ':
                    ext = '.mov'
                elif mime == "video/mp4" or first_bytes[4:8] == b"ftyp":
                    ext = ".mp4"
                if ext:
                    target = target.with_name(target.name + ext)
                    entry["relative_path"] += ext
            temp.replace(target)
            entry.update(downloaded=True, size=size, mime_type=mime, sha256=digest.hexdigest())
            entry.pop('error', None)
            return entry
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            last_error = type(exc).__name__ + ': ' + str(getattr(exc, 'code', 'download failed'))
            if temp.exists():
                temp.unlink()
            if isinstance(exc, HTTPError) and exc.code not in (429, 500, 502, 503, 504):
                break
            time.sleep(2 ** attempt)
    entry["error"] = last_error
    return entry


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inventory", action="store_true")
    mode.add_argument("--download", action="store_true")
    args = parser.parse_args()
    key = api_key()
    rows = snapshot(key)
    folders = folder_map(rows)
    (OUT / "record_folders.json").write_text(
        json.dumps({str(fid): {"owner": owner, "folder": code}
                    for fid, (owner, code) in folders.items()}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    manifest = media_manifest(rows)
    manifest_path = OUT / "manifest.json"
    if manifest_path.exists():
        previous = {(int(m["feature_id"]), int(m["rid"])): m
                    for m in json.loads(manifest_path.read_text(encoding="utf-8"))}
        for item in manifest:
            old = previous.get((item["feature_id"], item["rid"]))
            if old and old.get("downloaded") and (MEDIA_ROOT / old["relative_path"]).exists():
                old_file = MEDIA_ROOT / old['relative_path']
                with old_file.open('rb') as stream:
                    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                if old.get('sha256') == digest and old.get('size') == old_file.stat().st_size:
                    item.update(old)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Records: {len(rows)}, media: {len(manifest)}; owners: {len({m['owner'] for m in manifest})}", flush=True)
    if args.inventory:
        return
    for owner, code in folders.values():
        (MEDIA_ROOT / owner / code).mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(download_one, item, key) for item in manifest]
        for i, future in enumerate(as_completed(futures), 1):
            item = future.result()
            if i % 25 == 0 or "error" in item or i == len(manifest):
                print(f"{i}/{len(manifest)}; last: feature {item['feature_id']} {item['field']} {item.get('error', 'OK')}", flush=True)
            if i % 25 == 0 or i == len(manifest):
                (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    failed = [m for m in manifest if not m["downloaded"]]
    print(f"Downloaded: {len(manifest)-len(failed)}; failed: {len(failed)}", flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
