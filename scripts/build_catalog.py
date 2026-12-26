#!/usr/bin/env python3
"""Build a PS5 Payload Manager (pldmgr) custom repository catalog.

Reads sources.json and writes:
  - site/payloads.json
  - site/icons.json (when icons are resolved)
  - site/index.html (human-friendly landing page)
  - site/.nojekyll
"""

from __future__ import annotations

import base64
import datetime as dt
import email.utils
import fnmatch
import hashlib
import html
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Limits from itsPLK/ps5-payload-manager (include/repository.h & CUSTOM_REPOSITORIES.md)
MAX_ID_BYTES = 127
MAX_NAME_BYTES = 127
MAX_FILENAME_BYTES = 255
MAX_URL_BYTES = 1023
MAX_DESC_BYTES = 1023
MAX_DATE_BYTES = 63
MAX_VERSION_BYTES = 63
MAX_CATEGORY_BYTES = 127
MAX_AUTHOR_BYTES = 127
MAX_ICON_KEY_BYTES = 127
MAX_ICON_URI_CHARS = 12288
MAX_ICON_CATALOG_BYTES = 4 * 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_PAYLOAD_DOWNLOAD_BYTES = 512 * 1024 * 1024
MAX_ITEMS = 4096

ID_RE = re.compile(r"^[a-z0-9._-]+$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
USER_AGENT = "ps5-payload-source-builder/1.0"
SKIP_ASSET_SUFFIXES = (".sha256", ".sha512", ".md5", ".sig", ".asc", ".txt", ".json", ".zip", ".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".gz")


def warn(msg: str) -> None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning::{msg}", file=sys.stderr)
    else:
        print(f"WARNING: {msg}", file=sys.stderr)


def utf8_truncate(value: str, max_bytes: int) -> str:
    raw = value.encode("utf-8")
    if len(raw) <= max_bytes:
        return value
    suffix = "…"
    budget = max(0, max_bytes - len(suffix.encode("utf-8")))
    cut = raw[:budget].decode("utf-8", errors="ignore").rstrip()
    return cut + suffix if cut else raw[:max_bytes].decode("utf-8", errors="ignore")


def slugify(value: str) -> str:
    s = re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-._")
    return utf8_truncate(s or "payload", MAX_ID_BYTES)


def iso_date(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%d")
    except ValueError:
        m = re.match(r"^(\d{4}-\d{2}-\d{2})", raw.strip())
        return m.group(1) if m else ""


def parse_timestamp(raw: str | None) -> float:
    if not raw:
        return 0.0
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.timestamp()
    except ValueError:
        return 0.0


def parse_http_date(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        parsed = email.utils.parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""


def is_http_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def format_bytes(size: int | None) -> str:
    if size is None or size < 0:
        return "—"
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KiB"
    return f"{size / (1024 * 1024):.2f} MiB"


def http_get_bytes(url: str, *, github_api: bool = False, max_bytes: int = 16 * 1024 * 1024, timeout: int = 30) -> tuple[bytes, dict[str, str]]:
    headers = {"User-Agent": USER_AGENT}
    if github_api:
        headers["Accept"] = "application/vnd.github+json"
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    host = urllib.parse.urlparse(url).netloc.lower()
    if token and (github_api or host == "api.github.com"):
        headers["Authorization"] = f"Bearer {token}"

    last_err: Exception | None = None
    for attempt in range(3):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"Response from {url} exceeded {max_bytes} bytes")
                    chunks.append(chunk)
                return b"".join(chunks), resp_headers
        except urllib.error.HTTPError as exc:
            last_err = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise
        except urllib.error.URLError as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise
    assert last_err is not None
    raise last_err


def http_get_json(url: str, *, github_api: bool = False) -> Any:
    raw, _ = http_get_bytes(url, github_api=github_api, max_bytes=MAX_MANIFEST_BYTES)
    return json.loads(raw.decode("utf-8"))


def stream_sha256(url: str, max_bytes: int = MAX_PAYLOAD_DOWNLOAD_BYTES) -> tuple[str, int, str]:
    headers = {"User-Agent": USER_AGENT}
    req = urllib.request.Request(url, headers=headers)
    h = hashlib.sha256()
    total = 0
    with urllib.request.urlopen(req, timeout=120) as resp:
        last_modified = parse_http_date(resp.headers.get("Last-Modified"))
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"Payload download exceeded {max_bytes} bytes: {url}")
            h.update(chunk)
    return h.hexdigest(), total, last_modified


def fetch_previous_json(url: str) -> Any | None:
    if not url:
        return None
    try:
        return http_get_json(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        warn(f"Could not fetch previous cache {url}: HTTP {exc.code}")
        return None
    except Exception as exc:
        warn(f"Could not fetch previous cache {url}: {exc}")
        return None


def match_asset(assets: list[dict[str, Any]], pattern: str | None) -> dict[str, Any] | None:
    valid_assets = [a for a in assets if isinstance(a, dict) and a.get("name") and a.get("browser_download_url")]
    if pattern:
        for a in valid_assets:
            if a["name"] == pattern or fnmatch.fnmatchcase(a["name"], pattern):
                return a
        lower_pat = pattern.lower()
        for a in valid_assets:
            if a["name"].lower() == lower_pat or fnmatch.fnmatchcase(a["name"].lower(), lower_pat):
                return a
        return None

    for ext in (".elf", ".bin"):
        for a in valid_assets:
            low = a["name"].lower()
            if low.endswith(ext) and not low.endswith(SKIP_ASSET_SUFFIXES):
                return a
    return None


def parse_checksum_text(text: str, asset_name: str) -> str:
    target = asset_name.lower()
    hex_only: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^([0-9a-fA-F]{64})(?:\s+\*?(.+))?$", line)
        if not m:
            continue
        digest = m.group(1).lower()
        fname = (m.group(2) or "").strip()
        if fname:
            base = Path(fname).name.lower()
            if base == target:
                return digest
        else:
            hex_only.append(digest)
    if len(hex_only) == 1:
        return hex_only[0]
    return ""


def resolve_asset_checksum(asset: dict[str, Any], release_assets: list[dict[str, Any]]) -> str:
    digest = asset.get("digest") or ""
    if isinstance(digest, str) and digest.lower().startswith("sha256:"):
        candidate = digest.split(":", 1)[1].strip().lower()
        if SHA256_RE.match(candidate):
            return candidate

    asset_name = asset["name"]
    sidecar_names = (
        f"{asset_name}.sha256",
        f"{asset_name}.sha256sum",
        "SHA256SUMS.txt",
        "sha256sums.txt",
        "SHA256SUMS",
        "checksums.txt",
    )
    for target_name in sidecar_names:
        for other in release_assets:
            if other.get("name") == target_name and other.get("browser_download_url"):
                try:
                    raw, _ = http_get_bytes(other["browser_download_url"], max_bytes=256 * 1024)
                    parsed = parse_checksum_text(raw.decode("utf-8", errors="ignore"), asset_name)
                    if SHA256_RE.match(parsed):
                        return parsed
                except Exception as exc:
                    warn(f"Failed reading checksum asset {target_name}: {exc}")

    sha, _, _ = stream_sha256(asset["browser_download_url"])
    return sha


def build_svg_data_uri(raw: bytes) -> str:
    text = raw.decode("utf-8").strip()
    if "<svg" not in text.lower():
        raise ValueError("SVG file does not contain an <svg> element")
    # Compact insignificant whitespace between tags and strip XML comments
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r">\s+<", "><", text).strip()
    # Ensure width/height exist if viewBox is square so browsers size consistently
    m_svg = re.match(r"^(?:<\?xml[^>]*>\s*)?(<svg\b[^>]*>)", text, flags=re.I)
    if m_svg:
        open_tag = m_svg.group(1)
        if not re.search(r'\bwidth\s*=', open_tag, flags=re.I) and not re.search(r'\bheight\s*=', open_tag, flags=re.I):
            vb = re.search(r'\bviewBox\s*=\s*["\']\s*[\d.-]+\s+[\d.-]+\s+([\d.]+)\s+([\d.]+)\s*["\']', open_tag, flags=re.I)
            if vb:
                new_tag = open_tag[:-1] + ' width="128" height="128">'
                text = text[:m_svg.start(1)] + new_tag + text[m_svg.end(1):]
    uri = "data:image/svg+xml;base64," + base64.b64encode(text.encode("utf-8")).decode("ascii")
    if len(uri) > MAX_ICON_URI_CHARS:
        raise ValueError(f"SVG data URI exceeds {MAX_ICON_URI_CHARS} chars ({len(uri)})")
    return uri


def build_raster_data_uri(raw: bytes) -> str:
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(raw)) as src:
        img = ImageOps.exif_transpose(src).convert("RGBA")
        # Pad non-square images cleanly without stretching
        w, h = img.size
        if w != h:
            side = max(w, h)
            canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            canvas.paste(img, ((side - w) // 2, (side - h) // 2))
            img = canvas

        for target_size in (128, 96):
            resized = img.resize((target_size, target_size), Image.LANCZOS)
            buf = io.BytesIO()
            resized.save(buf, format="PNG", optimize=True)
            uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
            if len(uri) <= MAX_ICON_URI_CHARS:
                return uri

            for colors in (128, 64, 32):
                q = resized.quantize(colors=colors, method=Image.FASTOCTREE)
                qbuf = io.BytesIO()
                q.save(qbuf, format="PNG", optimize=True)
                quri = "data:image/png;base64," + base64.b64encode(qbuf.getvalue()).decode("ascii")
                if len(quri) <= MAX_ICON_URI_CHARS:
                    return quri

            # Final fallback: JPEG on dark background
            bg = Image.new("RGB", (target_size, target_size), (17, 24, 39))
            bg.paste(resized, mask=resized.split()[3])
            for quality in (88, 78, 68):
                jbuf = io.BytesIO()
                bg.save(jbuf, format="JPEG", quality=quality, optimize=True)
                juri = "data:image/jpeg;base64," + base64.b64encode(jbuf.getvalue()).decode("ascii")
                if len(juri) <= MAX_ICON_URI_CHARS:
                    return juri

    raise ValueError(f"Could not compress raster icon under {MAX_ICON_URI_CHARS} data-URI chars")


def resolve_icon(spec: Any, repo_root: Path) -> str:
    if isinstance(spec, str):
        if is_http_url(spec):
            raw, headers = http_get_bytes(spec, max_bytes=4 * 1024 * 1024)
            ct = headers.get("content-type", "").lower()
            ext = Path(urllib.parse.urlparse(spec).path).suffix.lower()
        else:
            path = (repo_root / spec).resolve()
            if not str(path).startswith(str(repo_root.resolve())):
                raise ValueError(f"Icon path escapes repo root: {spec}")
            raw = path.read_bytes()
            ct = ""
            ext = path.suffix.lower()
    elif isinstance(spec, dict) and spec.get("repo") and spec.get("path"):
        repo = spec["repo"]
        icon_path = spec["path"].lstrip("/")
        ref = spec.get("ref")
        if not ref:
            repo_meta = http_get_json(f"https://api.github.com/repos/{repo}", github_api=True)
            ref = repo_meta.get("default_branch") or "main"
        url = f"https://raw.githubusercontent.com/{repo}/{urllib.parse.quote(ref)}/{urllib.parse.quote(icon_path, safe='/')}"
        raw, headers = http_get_bytes(url, max_bytes=4 * 1024 * 1024)
        ct = headers.get("content-type", "").lower()
        ext = Path(icon_path).suffix.lower()
    else:
        raise ValueError(f"Unsupported icon spec: {spec!r}")

    if ext == ".svg" or "image/svg" in ct or raw.lstrip().startswith((b"<svg", b"<?xml")):
        return build_svg_data_uri(raw)
    return build_raster_data_uri(raw)


def resolve_github_entry(entry: dict[str, Any], default_prereleases: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    repo = str(entry["repo"]).strip().strip("/")
    include_pre = bool(entry.get("include_prereleases", default_prereleases))
    asset_pattern = entry.get("asset")
    pinned_tag = entry.get("tag")

    repo_meta = http_get_json(f"https://api.github.com/repos/{repo}", github_api=True)
    if pinned_tag:
        rel_data = [http_get_json(f"https://api.github.com/repos/{repo}/releases/tags/{urllib.parse.quote(str(pinned_tag))}", github_api=True)]
    else:
        rel_data = http_get_json(f"https://api.github.com/repos/{repo}/releases?per_page=30", github_api=True)
        if not isinstance(rel_data, list):
            raise ValueError(f"Unexpected releases payload for {repo}")

    candidates: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    for rel in rel_data:
        if not isinstance(rel, dict) or rel.get("draft"):
            continue
        if rel.get("prerelease") and not include_pre:
            continue
        matched = match_asset(rel.get("assets") or [], asset_pattern)
        if not matched:
            continue
        ts = parse_timestamp(rel.get("published_at") or rel.get("created_at"))
        candidates.append((ts, rel, matched))

    if not candidates:
        raise ValueError(f"No matching release asset found in {repo} (asset={asset_pattern!r}, include_prereleases={include_pre})")

    candidates.sort(key=lambda item: item[0], reverse=True)
    _, release, asset = candidates[0]

    checksum = resolve_asset_checksum(asset, release.get("assets") or [])
    if not SHA256_RE.match(checksum):
        raise ValueError(f"Invalid SHA-256 computed for {repo}: {checksum!r}")

    version = str(entry.get("version") or release.get("tag_name") or "").strip()
    filename = str(entry.get("filename") or asset["name"]).strip()
    last_update = str(entry.get("last_update") or iso_date(release.get("published_at") or release.get("created_at"))).strip()
    name = str(entry.get("name") or repo_meta.get("name") or repo.split("/")[-1]).strip()
    author = str(entry.get("author") or (repo_meta.get("owner") or {}).get("login") or repo.split("/")[0]).strip()
    description = str(entry.get("description") if "description" in entry else (repo_meta.get("description") or "")).strip()
    category = str(entry.get("category") or "Uncategorized").strip()
    source_url = str(entry.get("source") or repo_meta.get("html_url") or f"https://github.com/{repo}").strip()

    details_url = ""
    if "details_url" in entry:
        details_url = str(entry["details_url"] or "").strip()
    else:
        try:
            readme = http_get_json(f"https://api.github.com/repos/{repo}/readme", github_api=True)
            if isinstance(readme, dict) and readme.get("download_url"):
                details_url = str(readme["download_url"]).strip()
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                warn(f"README lookup failed for {repo}: HTTP {exc.code}")
        except Exception as exc:
            warn(f"README lookup failed for {repo}: {exc}")

    payload: dict[str, Any] = {
        "id": str(entry.get("id") or slugify(name)).strip(),
        "name": name,
        "filename": filename,
        "url": str(asset["browser_download_url"]).strip(),
        "version": version,
        "last_update": last_update,
        "description": description,
        "category": category,
        "checksum": checksum,
        "author": author,
        "source": source_url,
    }
    if details_url:
        payload["details_url"] = details_url

    meta = {
        "repo": repo,
        "prerelease": bool(release.get("prerelease")),
        "release_url": str(release.get("html_url") or source_url),
        "size": asset.get("size"),
        "tag": str(release.get("tag_name") or version),
    }
    return payload, meta


def resolve_direct_entry(entry: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    url = str(entry["url"]).strip()
    if not is_http_url(url):
        raise ValueError(f"Invalid direct URL: {url!r}")

    parsed_path = Path(urllib.parse.urlparse(url).path).name
    filename = str(entry.get("filename") or parsed_path).strip()
    name = str(entry.get("name") or Path(filename).stem).strip()
    checksum = str(entry.get("checksum") or "").strip().lower()
    last_update = str(entry.get("last_update") or "").strip()
    size: int | None = None

    if not checksum and entry.get("compute_checksum", True):
        checksum, size, last_mod = stream_sha256(url)
        if not last_update and last_mod:
            last_update = last_mod
    elif checksum and not SHA256_RE.match(checksum):
        raise ValueError(f"Invalid SHA-256 checksum for {name}: {checksum!r}")

    payload: dict[str, Any] = {
        "id": str(entry.get("id") or slugify(name)).strip(),
        "name": name,
        "filename": filename,
        "url": url,
        "description": str(entry.get("description") or "").strip(),
        "category": str(entry.get("category") or "Uncategorized").strip(),
    }
    if entry.get("version"):
        payload["version"] = str(entry["version"]).strip()
    if last_update:
        payload["last_update"] = last_update
    if checksum:
        payload["checksum"] = checksum
    if entry.get("author"):
        payload["author"] = str(entry["author"]).strip()
    if entry.get("source"):
        payload["source"] = str(entry["source"]).strip()
    if entry.get("details_url"):
        payload["details_url"] = str(entry["details_url"]).strip()

    meta = {
        "repo": "",
        "prerelease": bool(entry.get("prerelease", False)),
        "release_url": str(entry.get("source") or url),
        "size": size,
        "tag": payload.get("version", ""),
    }
    return payload, meta


def validate_payload(p: dict[str, Any], seen_ids: set[str]) -> dict[str, Any]:
    out = dict(p)
    pid = out["id"].lower()
    if pid == "pldmgr":
        raise ValueError("Refusing id 'pldmgr': custom repositories cannot supply self-updates")
    if not ID_RE.match(pid):
        raise ValueError(f"Invalid payload id {out['id']!r}: must match [a-z0-9._-]+")
    if len(pid.encode("utf-8")) > MAX_ID_BYTES:
        raise ValueError(f"Payload id too long: {pid}")
    if pid in seen_ids:
        raise ValueError(f"Duplicate payload id: {pid}")
    seen_ids.add(pid)
    out["id"] = pid

    out["name"] = utf8_truncate(out["name"], MAX_NAME_BYTES)
    if not out["name"]:
        raise ValueError(f"Payload {pid} has empty name")
    if len(out["filename"].encode("utf-8")) > MAX_FILENAME_BYTES or not out["filename"]:
        raise ValueError(f"Payload {pid} has invalid filename: {out['filename']!r}")
    if not is_http_url(out["url"]) or len(out["url"].encode("utf-8")) > MAX_URL_BYTES:
        raise ValueError(f"Payload {pid} has invalid url: {out['url']!r}")

    if "description" in out:
        out["description"] = utf8_truncate(out["description"], MAX_DESC_BYTES)
    if "category" in out:
        out["category"] = utf8_truncate(out["category"], MAX_CATEGORY_BYTES)
    if "author" in out:
        out["author"] = utf8_truncate(out["author"], MAX_AUTHOR_BYTES)
    if "version" in out and len(out["version"].encode("utf-8")) > MAX_VERSION_BYTES:
        out["version"] = utf8_truncate(out["version"], MAX_VERSION_BYTES)
    if "last_update" in out and len(out["last_update"].encode("utf-8")) > MAX_DATE_BYTES:
        out["last_update"] = utf8_truncate(out["last_update"], MAX_DATE_BYTES)
    if "source" in out and out["source"] and (not is_http_url(out["source"]) or len(out["source"].encode("utf-8")) > MAX_URL_BYTES):
        out.pop("source", None)
    if "details_url" in out and out["details_url"] and (not is_http_url(out["details_url"]) or len(out["details_url"].encode("utf-8")) > MAX_URL_BYTES):
        out.pop("details_url", None)
    if out.get("checksum") and not SHA256_RE.match(out["checksum"]):
        raise ValueError(f"Payload {pid} has invalid SHA-256 checksum: {out['checksum']!r}")
    if out.get("icon_key") and len(out["icon_key"].encode("utf-8")) > MAX_ICON_KEY_BYTES:
        raise ValueError(f"Payload {pid} icon_key exceeds {MAX_ICON_KEY_BYTES} bytes")

    return {k: v for k, v in out.items() if v != "" and v is not None}


def render_index_html(
    catalog_name: str,
    catalog_url: str,
    payloads: list[dict[str, Any]],
    icons: dict[str, str],
    metas: dict[str, dict[str, Any]],
    generated_utc: str,
) -> str:
    esc = html.escape
    cards: list[str] = []
    for p in payloads:
        pid = p["id"]
        meta = metas.get(pid, {})
        icon_uri = icons.get(p.get("icon_key", ""), "")
        if icon_uri:
            icon_html = f'<img src="{esc(icon_uri, quote=True)}" alt="" width="52" height="52">'
        else:
            initials = esc(p["name"][:2].upper())
            icon_html = f'<div class="fallback-icon">{initials}</div>'

        pre_badge = ' <span class="badge pre">pre-release</span>' if meta.get("prerelease") else ""
        ver = esc(p.get("version", "—"))
        cat = esc(p.get("category", "Uncategorized"))
        author = esc(p.get("author", ""))
        desc = esc(p.get("description", ""))
        updated = esc(p.get("last_update", "—"))
        size = esc(format_bytes(meta.get("size")))
        checksum = p.get("checksum", "")
        checksum_short = esc(f"{checksum[:12]}…{checksum[-6:]}") if checksum else "—"
        dl_url = esc(p["url"], quote=True)
        rel_url = esc(meta.get("release_url") or p.get("source") or p["url"], quote=True)
        filename = esc(p["filename"])

        author_html = f'<span>by {author}</span>' if author else ""
        cards.append(
            f"""<article class="card">
  <div class="card-head">
    <div class="icon">{icon_html}</div>
    <div class="title-wrap">
      <h2>{esc(p["name"])}{pre_badge}</h2>
      <div class="meta"><span class="pill">{cat}</span><span>{ver}</span>{author_html}</div>
    </div>
  </div>
  <p class="desc">{desc}</p>
  <dl class="facts">
    <div><dt>File</dt><dd><code>{filename}</code></dd></div>
    <div><dt>Size</dt><dd>{size}</dd></div>
    <div><dt>Updated</dt><dd>{updated}</dd></div>
    <div><dt>SHA-256</dt><dd><code title="{esc(checksum, quote=True)}">{checksum_short}</code></dd></div>
  </dl>
  <div class="actions">
    <a class="btn primary" href="{dl_url}">Download ELF</a>
    <a class="btn" href="{rel_url}" target="_blank" rel="noopener noreferrer">Release / Source</a>
  </div>
</article>"""
        )

    display_url = catalog_url or "payloads.json"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(catalog_name)} — PS5 Payload Source</title>
<style>
  :root {{ color-scheme: dark; --bg: #0b0f1a; --card: #121826; --border: #243047; --text: #e5eaf4; --muted: #94a3b8; --accent: #38bdf8; --accent2: #818cf8; --pre: #f59e0b; }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font: 15px/1.55 system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: radial-gradient(circle at top, #172036 0%, var(--bg) 52%); color: var(--text); min-height: 100vh; }}
  main {{ max-width: 1040px; margin: 0 auto; padding: 36px 20px 64px; }}
  header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 16px; margin-bottom: 24px; }}
  h1 {{ margin: 0 0 6px; font-size: 28px; letter-spacing: -0.02em; }}
  .sub {{ margin: 0; color: var(--muted); }}
  .url-box {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px; margin-bottom: 24px; }}
  .url-box code {{ flex: 1 1 280px; color: #bae6fd; word-break: break-all; font-size: 13.5px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 16px; }}
  .card {{ background: rgba(18, 24, 38, 0.92); border: 1px solid var(--border); border-radius: 14px; padding: 18px; display: flex; flex-direction: column; gap: 12px; }}
  .card-head {{ display: flex; gap: 14px; align-items: center; }}
  .icon img, .fallback-icon {{ width: 52px; height: 52px; border-radius: 12px; display: grid; place-items: center; background: #1e293b; object-fit: cover; border: 1px solid var(--border); flex: 0 0 auto; }}
  .fallback-icon {{ font-weight: 700; color: #bae6fd; }}
  .title-wrap h2 {{ margin: 0 0 4px; font-size: 17px; line-height: 1.25; }}
  .meta {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; color: var(--muted); font-size: 12.5px; }}
  .pill {{ background: rgba(56, 189, 248, 0.14); color: #7dd3fc; border: 1px solid rgba(56, 189, 248, 0.3); padding: 1px 8px; border-radius: 999px; }}
  .badge.pre {{ font-size: 11px; font-weight: 600; vertical-align: middle; background: rgba(245, 158, 11, 0.18); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.4); border-radius: 999px; padding: 1px 7px; margin-left: 4px; }}
  .desc {{ margin: 0; color: #cbd5e1; font-size: 14px; flex: 1; }}
  .facts {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 12px; margin: 0; padding: 10px 12px; background: rgba(11, 15, 26, 0.6); border: 1px solid rgba(36, 48, 71, 0.7); border-radius: 10px; font-size: 12.5px; }}
  .facts dt {{ color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; }}
  .facts dd {{ margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  .actions {{ display: flex; gap: 8px; }}
  .btn {{ display: inline-flex; align-items: center; justify-content: center; padding: 8px 12px; border-radius: 9px; border: 1px solid var(--border); background: #172033; color: var(--text); text-decoration: none; font-size: 13px; font-weight: 600; cursor: pointer; }}
  .btn:hover {{ border-color: var(--accent); }}
  .btn.primary {{ background: linear-gradient(135deg, #0284c7, #4f46e5); border-color: transparent; color: #fff; }}
  footer {{ margin-top: 32px; color: var(--muted); font-size: 13px; display: flex; flex-wrap: wrap; gap: 12px; justify-content: space-between; }}
  footer a {{ color: #7dd3fc; text-decoration: none; }}
</style>
</head>
<body>
<main>
  <header>
    <div>
      <h1>{esc(catalog_name)}</h1>
      <p class="sub">Custom repository for PS5 Payload Manager (<code>pldmgr</code>) — {len(payloads)} payload(s), auto-updated from GitHub releases (including pre-releases).</p>
    </div>
    <div class="actions">
      <a class="btn" href="payloads.json">payloads.json</a>
      {"<a class=\"btn\" href=\"icons.json\">icons.json</a>" if icons else ""}
    </div>
  </header>
  <section class="url-box">
    <code id="src-url">{esc(display_url)}</code>
    <button class="btn primary" type="button" onclick="copyUrl(this)">Copy Source URL</button>
  </section>
  <section class="grid">
    {"".join(cards)}
  </section>
  <footer>
    <span>Add this URL in <code>pldmgr</code>: <strong>Settings → Manage Sources → Add Source</strong></span>
    <span>Last updated: {esc(generated_utc)}</span>
  </footer>
</main>
<script>
  function copyUrl(btn) {{
    const url = document.getElementById('src-url').textContent;
    if (navigator.clipboard && window.isSecureContext) {{
      navigator.clipboard.writeText(url).then(() => {{ btn.textContent = 'Copied!'; setTimeout(() => btn.textContent = 'Copy Source URL', 1500); }});
    }} else {{
      window.prompt('Copy this URL into pldmgr:', url);
    }}
  }}
</script>
</body>
</html>
"""


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    sources_path = repo_root / "sources.json"
    out_dir = Path(os.environ.get("PLDMGR_OUT_DIR", str(repo_root / "site")))
    prev_catalog_url = os.environ.get("PLDMGR_PREV_CATALOG_URL", "").strip()
    prev_icons_url = os.environ.get("PLDMGR_PREV_ICONS_URL", "").strip()
    site_url = os.environ.get("PLDMGR_SITE_URL", "").strip().rstrip("/")

    config = json.loads(sources_path.read_text(encoding="utf-8"))
    catalog_name = str(config.get("name") or "Custom PS5 Payloads").strip()
    default_prereleases = bool(config.get("default_include_prereleases", True))
    entries = config.get("payloads")
    if not isinstance(entries, list) or not entries:
        raise ValueError("sources.json must contain a non-empty 'payloads' array")
    if len(entries) > MAX_ITEMS:
        raise ValueError(f"Too many payloads ({len(entries)} > {MAX_ITEMS})")

    prev_payloads_by_id: dict[str, dict[str, Any]] = {}
    prev_catalog = fetch_previous_json(prev_catalog_url)
    if isinstance(prev_catalog, dict) and isinstance(prev_catalog.get("payloads"), list):
        for item in prev_catalog["payloads"]:
            if isinstance(item, dict) and item.get("id"):
                prev_payloads_by_id[str(item["id"]).lower()] = item

    prev_icons: dict[str, str] = {}
    prev_icons_doc = fetch_previous_json(prev_icons_url)
    if isinstance(prev_icons_doc, dict) and isinstance(prev_icons_doc.get("icons"), dict):
        for k, v in prev_icons_doc["icons"].items():
            if isinstance(k, str) and isinstance(v, str):
                prev_icons[k] = v

    payloads: list[dict[str, Any]] = []
    icons: dict[str, str] = {}
    metas: dict[str, dict[str, Any]] = {}
    seen_ids: set[str] = set()
    failures: list[str] = []

    for entry in entries:
        if not isinstance(entry, dict) or entry.get("enabled", True) is False:
            continue
        label = str(entry.get("id") or entry.get("name") or entry.get("repo") or entry.get("url") or "unknown")
        fallback_id = str(entry.get("id") or slugify(str(entry.get("name") or label))).lower()
        try:
            if entry.get("repo"):
                payload, meta = resolve_github_entry(entry, default_prereleases)
            elif entry.get("url"):
                payload, meta = resolve_direct_entry(entry)
            else:
                raise ValueError("Entry must define either 'repo' or 'url'")
        except Exception as exc:
            if fallback_id in prev_payloads_by_id:
                warn(f"Failed refreshing '{label}' ({exc}); keeping previous cached entry")
                payload = dict(prev_payloads_by_id[fallback_id])
                meta = {"prerelease": False, "release_url": payload.get("source") or payload.get("url"), "size": None, "tag": payload.get("version", "")}
            else:
                warn(f"Skipping '{label}': {exc}")
                failures.append(f"{label}: {exc}")
                continue

        icon_key = str(entry.get("icon_key") or payload["id"]).strip()
        if entry.get("icon"):
            if icon_key not in icons:
                try:
                    icons[icon_key] = resolve_icon(entry["icon"], repo_root)
                except Exception as exc:
                    if icon_key in prev_icons:
                        warn(f"Icon update failed for '{icon_key}' ({exc}); keeping cached icon")
                        icons[icon_key] = prev_icons[icon_key]
                    else:
                        warn(f"Icon skipped for '{icon_key}': {exc}")
            if icon_key in icons:
                payload["icon_key"] = icon_key
        elif payload.get("icon_key") and payload["icon_key"] in prev_icons:
            icons[payload["icon_key"]] = prev_icons[payload["icon_key"]]
        else:
            payload.pop("icon_key", None)

        validated = validate_payload(payload, seen_ids)
        payloads.append(validated)
        metas[validated["id"]] = meta

    if not payloads:
        raise RuntimeError("No valid payloads were resolved — aborting publish")

    catalog: dict[str, Any] = {"name": catalog_name}
    if icons:
        catalog["icons_url"] = str(config.get("icons_url") or "icons.json")
    catalog["payloads"] = payloads

    catalog_bytes = json.dumps(catalog, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
    if len(catalog_bytes) >= MAX_MANIFEST_BYTES:
        raise ValueError(f"payloads.json exceeds {MAX_MANIFEST_BYTES} bytes")

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "payloads.json").write_bytes(catalog_bytes)
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    if icons:
        icons_bytes = json.dumps({"icons": icons}, indent=2, ensure_ascii=False).encode("utf-8") + b"\n"
        if len(icons_bytes) >= MAX_ICON_CATALOG_BYTES:
            raise ValueError(f"icons.json exceeds {MAX_ICON_CATALOG_BYTES} bytes")
        (out_dir / "icons.json").write_bytes(icons_bytes)

    generated_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    catalog_url = f"{site_url}/payloads.json" if site_url else ""
    (out_dir / "index.html").write_text(
        render_index_html(catalog_name, catalog_url, payloads, icons, metas, generated_utc),
        encoding="utf-8",
    )

    lines = [
        f"Built {len(payloads)} payload(s) and {len(icons)} icon(s) -> {out_dir}",
        "",
        "| ID | Version | Pre-release | Filename | Updated | Icon chars |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for p in payloads:
        m = metas.get(p["id"], {})
        icon_len = len(icons[p["icon_key"]]) if p.get("icon_key") in icons else 0
        lines.append(
            f"| `{p['id']}` | `{p.get('version', '—')}` | {'yes' if m.get('prerelease') else 'no'} | `{p['filename']}` | `{p.get('last_update', '—')}` | {icon_len or '—'} |"
        )
    if failures:
        lines.extend(["", "Skipped entries:"] + [f"- {f}" for f in failures])
    summary = "\n".join(lines)
    print(summary)

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(summary + "\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
