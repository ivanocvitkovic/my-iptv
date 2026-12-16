#!/usr/bin/env python3
"""Build a TiviMate playlist from broadcaster-published and opt-in custom streams."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import unescape
from http.client import HTTPException
import ipaddress
import hashlib
import shutil
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen

SOURCE = "https://broadcastatlas.com/official.m3u"
WRAPPER_BASE = "https://raw.githubusercontent.com/ivanocvitkovic/my-iptv/main/hls/"
GUIDE = "https://broadcastatlas.com/guide.xml"
FEEDS = "https://iptv-org.github.io/api/feeds.json"
COUNTRIES = dict(BA="Bosnia and Herzegovina", HR="Croatia", RS="Serbia",
                 CA="Canada", US="USA", GB="United Kingdom", DE="Germany",
                 FR="France", IT="Italy", ES="Spain")
CATEGORIES = ("Sports", "Movies", "Entertainment", "Documentary", "News", "Kids")
ALIASES = {"Animation": "Kids", "Classic": "Movies", "Comedy": "Entertainment",
           "Series": "Entertainment", "Business": "News", "Science": "Documentary"}
GROUPS = [*COUNTRIES.values(), "International", *CATEGORIES]
CODECS = ("h264", "hevc", "mpeg2video", "vp9", "av1")
ATTR = re.compile(r'([\w-]+)="([^"]*)"')
SENSITIVE = re.compile(r"(?i)(?:^|[?&])(?:token|access_token|auth|sig|signature|hdnea|hdnts|expires|exp|jwt|hls_ctx|session|sessionid|session_id|wmsauthsign|key-pair-id|x-amz-[^=]+)=")


def session_url(url):
    p = urlsplit(url)
    return bool(SENSITIVE.search(p.query)
                or re.search(r"(?i)/chunklist_w\d+(?:[_./]|$)", p.path)
                or (p.hostname == "stream.ads.ottera.tv" and p.path.startswith("/cl/")))


def text(value):
    return " ".join(unescape(str(value or "")).replace('"', "'").split())


def public(url):
    try:
        p = urlsplit(url)
        if (p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password
                or p.port not in {None, 80, 443, 8080, 8443, 1935, 3412}
                or "." not in p.hostname or p.hostname.endswith((".localhost", ".local", ".internal"))
                or any(c.isspace() or ord(c) < 32 for c in url)):
            return False
        try:
            return ipaddress.ip_address(p.hostname).is_global
        except ValueError:
            return bool(re.fullmatch(r"[a-zA-Z0-9.-]+", p.hostname)) and not p.hostname[-1].isdigit()
    except ValueError:
        return False


def fetch(url, seconds=20, limit=12_000_000, manifest_only=False):
    deadline = time.monotonic() + seconds
    with urlopen(url, timeout=seconds) as response:
        prefix = response.read(16) if manifest_only else b""
        if manifest_only and not prefix.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"#EXTM3U"):
            return "", response.geturl()  # Let FFmpeg handle direct video.
        body = bytearray(prefix)
        while len(body) <= limit:
            if time.monotonic() >= deadline:
                raise TimeoutError("HTTP response deadline")
            chunk = response.read1(min(65536, limit + 1 - len(body)))
            if not chunk:
                break
            body.extend(chunk)
        if len(body) > limit:
            raise ValueError("source exceeds size limit")
        return body.decode("utf-8-sig"), response.geturl()


def get_source(url):
    for attempt in range(3):
        try:
            return fetch(url)[0]
        except (OSError, HTTPException, ValueError):
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def parse(content, source):
    attrs = None
    for raw in content.splitlines():
        line = raw.strip()
        if line.startswith("#EXTINF:"):
            attrs = dict(ATTR.findall(line))
            name = re.sub(ATTR, "", line).partition(",")[2]
            attrs["name"] = text(attrs.get("tvg-name") or name)
        elif line and not line.startswith("#") and attrs is not None:
            if attrs["name"]:
                channel = attrs.get("tvg-id", "").partition("@")[0]
                country = channel.rsplit(".", 1)[-1].upper() if "." in channel else ""
                yield dict(name=attrs["name"], id=channel, logo=attrs.get("tvg-logo", ""),
                           tag=attrs.get("group-title", ""), genre=attrs.get("tvg-category", ""), country=country, source=source, url=line,
                           epg=attrs.get("tvg-id", ""))
            attrs = None


def identity(item):
    return item["id"].casefold() or item["country"] + ":" + item["name"].casefold()


def reason(stderr):
    s = stderr.lower()
    if any(x in s for x in ("403 forbidden", "401 unauthorized", "451 unavailable")):
        return "access denied or geographically restricted"
    if "404 not found" in s or "410 gone" in s:
        return "stream not found"
    if any(x in s for x in ("timed out", "timeout")):
        return "connection/read timeout"
    if any(x in s for x in ("resolve hostname", "connection refused", "network is unreachable")):
        return "endpoint unavailable"
    if any(x in s for x in ("matches no streams", "does not contain any stream")):
        return "no video track"
    if any(x in s for x in ("invalid data", "unspecified pixel format")):
        return "invalid media or video not decodable"
    return "playback failed"


def decode(url, frames=30, manifest=None):
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info", "-xerror",
           "-rw_timeout", "7000000", "-protocol_whitelist", "http,https,tcp,tls,crypto,httpproxy" + (",pipe" if manifest else ""),
           "-threads", "2", *(["-f", "hls"] if manifest else []),
           "-i", "pipe:0" if manifest else url, "-map", "0:V:0",
           *(["-map", "0:a:0"] if manifest else ["-an"]), "-sn", "-dn",
           "-vf", "showinfo", "-frames:v", str(frames), "-f", "null", "-"]
    try:
        p = subprocess.run(cmd, input=manifest, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           encoding="utf-8", errors="replace", timeout=20)
    except subprocess.TimeoutExpired:
        return None, "playback timeout"
    sizes = [(int(w), int(h)) for w, h in re.findall(r"\bn:\s*\d+.*?\bs:(\d+)x(\d+)", p.stderr)]
    codec = re.search(r"Stream #0:.*?Video: ([\w-]+)", p.stderr)
    if p.returncode or not codec:
        return None, reason(p.stderr)
    if len(sizes) < frames:
        return None, "insufficient decoded frames"
    w, h = min(a for a, _ in sizes), min(b for _, b in sizes)
    if w < 1280 or h < 720:
        return None, f"below 720p ({w}x{h})"
    if codec[1] not in CODECS:
        return None, f"unsupported video codec ({codec[1]})"
    return (w, h, codec[1]), None


def variants(url):
    # Only publish a media playlist (not a master that can silently switch to SD).
    try:
        body, effective = fetch(url, seconds=7, limit=400_000, manifest_only=True)
    except UnicodeError:
        return [(url, None, 0)], None  # Non-HLS video; FFmpeg can inspect it directly.
    except ValueError:
        if not urlsplit(url).path.lower().endswith((".m3u", ".m3u8")):
            return [(url, None, 0)], None
        return [], "oversized HLS playlist"
    except (OSError, HTTPException) as exc:
        if getattr(exc, "code", None) in {401, 403, 451}:
            return [], "access denied or geographically restricted"
        if getattr(exc, "code", None) in {404, 410}:
            return [], "stream not found"
        return [], "connection/read failure"
    if not public(effective):
        return [], "non-public redirect"
    if not body.lstrip().startswith("#EXTM3U"):
        return [(url, None, 0)], None
    if "#EXT-X-PLAYLIST-TYPE:VOD" in body or "#EXT-X-ENDLIST" in body:
        return [], "not a live stream"
    if re.search(r'(?m)^#EXT-X-(?:SESSION-)?KEY:.*(?:KEYFORMAT="(?!identity")|METHOD=SAMPLE-AES)', body):
        return [], "DRM or protected format"
    if "#EXT-X-STREAM-INF:" not in body:
        return [(url, None, 0)], None
    # Pin one verified rendition. Pair separately delivered audio in a tiny
    # M3U8 pointer file; publishing it does not proxy or rehost the media.
    audio_groups = defaultdict(list)
    for entry in re.findall(r"(?m)^#EXT-X-MEDIA:(.*)$", body):
        fields = dict(re.findall(r'([A-Z-]+)=("[^"]*"|[^,]+)', entry))
        val = lambda key: fields.get(key, "").strip('"')
        if val("TYPE") == "AUDIO" and val("URI"):
            audio_groups[val("GROUP-ID")].append((val("LANGUAGE"), val("DEFAULT") == "YES",
                                                   urljoin(effective, val("URI"))))
    choices = {}
    renditions = re.findall(r"(?m)^#EXT-X-STREAM-INF:([^\n]+)\r?\n([^#\s][^\r\n]*)", body)
    for attrs, uri in renditions:
        child = urljoin(effective, uri.strip())
        if not public(child):
            continue
        group = re.search(r'(?:^|,)AUDIO="([^"]+)"', attrs)
        size = re.search(r"(?:^|,)RESOLUTION=(\d+)x(\d+)", attrs)
        rank = int(size[1]) * int(size[2]) if size else 0
        bandwidth = re.search(r"(?:^|,)BANDWIDTH=(\d+)", attrs)
        audio = audio_groups.get(group[1], []) if group else []
        if session_url(child):
            if len(renditions) == 1:
                return [(url, None, rank)], None
            continue
        manifest = None
        if audio:
            language, _, audio_url = max(audio, key=lambda a: (a[0] in {"en","eng"}, a[1]))
            if public(audio_url) and session_url(audio_url) and len(renditions) == 1:
                return [(url, None, rank)], None
            if not public(audio_url) or session_url(audio_url) or '"' in audio_url:
                continue
            manifest = ('#EXTM3U\n#EXT-X-VERSION:4\n'
                        '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="Audio",DEFAULT=YES,'
                        f'AUTOSELECT=YES,URI="{audio_url}"\n'
                        f'#EXT-X-STREAM-INF:BANDWIDTH={bandwidth[1] if bandwidth else 8000000},AUDIO="audio"\n'
                        f'{child}\n')
        choices.setdefault(child, (rank, manifest))
    ranked = sorted(choices.items(), key=lambda x: x[1][0], reverse=True)
    return [(child, manifest, rank) for child, (rank, manifest) in ranked], (None if choices else "no stable public HLS rendition")


def validate(item):
    url = item["url"]
    if not public(url) or session_url(url):
        return dict(item, result="rejected", reason="non-public, credentialed or unsupported URL", attempts=0)
    last = "playback failed"
    for attempt in range(1, 3):
        urls, load_error = variants(url)
        last = load_error or last
        best = None
        for child, manifest, rank in urls:
            first, error = decode(child, manifest=manifest)
            if error:
                last = error
                continue
            second, error = decode(child, manifest=manifest)
            if error:
                last = "unstable: " + error
                continue
            w, h = min(first[0], second[0]), min(first[1], second[1])
            if first[2] != second[2]:
                last = "unstable: video codec changed between samples"
                continue
            result = (w * h, w, h, first[2], child)
            if best is None or result > best:
                best = result
                best_manifest = manifest
            if w >= 3840 and h >= 2160 or rank and w * h >= rank:
                break
        if best:
            _, w, h, codec, child = best
            return dict(item, result="passed", width=w, height=h, codec=codec,
                        playback_url=child, manifest=best_manifest, attempts=attempt)
        if last.startswith(("below 720p", "DRM", "not a live", "unsupported video", "no stable")):
            break
        if attempt < 2:
            time.sleep(1)
    return dict(item, result="rejected", reason=last, attempts=attempt)


def write(path, payload):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--workers", type=int, default=16)
    cli.add_argument("--source-file", type=Path)
    cli.add_argument("--output-dir", type=Path, default=Path("."))
    args = cli.parse_args()
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=True)
    guide = GUIDE
    official = args.source_file.read_text() if args.source_file else get_source(SOURCE)
    if not official.lstrip().startswith("#EXTM3U"):
        raise RuntimeError("official catalog did not return an M3U")
    catalog = list(parse(official, "Broadcast Atlas Official"))
    if len(catalog) < 100 and not args.source_file:
        raise RuntimeError("official catalog appears incomplete")

    languages = defaultdict(set)
    if any(i["country"] == "CA" for i in catalog) and not args.source_file:
        for feed in json.loads(get_source(FEEDS)):
            if feed.get("channel"):
                languages[feed["channel"].casefold()].update(feed.get("languages") or [])
    for path, origin in ((Path("official-supplement.m3u"), "Broadcaster supplement"),
                         (Path("custom.m3u"), "Custom (owner-authorized)")):
        if path.is_file():
            catalog.extend(parse(path.read_text(encoding="utf-8-sig"), origin))

    rejected = []
    unique = {}
    for item in catalog:
        group = COUNTRIES.get(item["country"], "International")
        if item["country"] == "CA":
            lang = languages[item["id"].casefold()]
            explicit_english = item["source"] != "Broadcast Atlas Official" and item["tag"] == "Canada"
            if not ((lang and lang <= {"eng", "en"} and item["id"] != "StingrayTodaysKPop.ca") or explicit_english):
                rejected.append(dict(item, result="rejected", reason="English not verified for Canada", attempts=0))
                continue
        tags = [group]
        raw_genre = item["genre"] or item["tag"]
        genre = ALIASES.get(raw_genre, raw_genre)
        if genre in CATEGORIES and genre not in tags:
            tags.append(genre)
        if item["source"].startswith("Custom"):
            group = text(item["tag"]) or "My Channels"
            if group not in tags:
                tags.insert(0, group)
        item["groups"] = tags
        if item["url"] in unique:
            previous = unique[item["url"]]
            if identity(previous) == identity(item):
                previous["groups"] = list(dict.fromkeys(previous["groups"] + tags))
            rejected.append(dict(item, result="rejected", reason="duplicate candidate URL", attempts=0))
        else:
            unique[item["url"]] = item
    print(f"Validating {len(unique)} candidate URLs", flush=True)
    results = []
    with ThreadPoolExecutor(max_workers=max(1, min(args.workers, 32))) as pool:
        for number, result in enumerate(pool.map(validate, unique.values()), 1):
            results.append(result)
            if number % 100 == 0:
                passed_count = sum(r["result"] == "passed" for r in results)
                print(f"Processed {number}/{len(unique)} URLs; {passed_count} passed playback", flush=True)
    passed = sorted((i for i in results if i["result"] == "passed"),
                    key=lambda i: (i["width"] * i["height"], i["playback_url"].startswith("https://"),
                                   i["source"].startswith("Custom")), reverse=True)
    accepted = []
    seen_id, seen_url, seen_names = set(), set(), set()
    for item in passed:
        ident = identity(item)
        name_key = (item["country"], re.sub(r"[^\w]", "", item["name"].casefold()))
        url = item["playback_url"]
        if ident in seen_id or name_key in seen_names or url in seen_url:
            rejected.append(dict(item, result="rejected", reason="duplicate channel or validated playback URL"))
            continue
        seen_id.add(ident)
        seen_url.add(url)
        seen_names.add(name_key)
        accepted.append(item)
    rejected.extend(i for i in results if i["result"] == "rejected")
    by_group = defaultdict(Counter)
    resolutions = Counter()
    for item in accepted:
        resolution = f'{item["width"]}x{item["height"]}'
        resolutions[resolution] += 1
        for group in item["groups"]:
            by_group[group][resolution] += 1
    ordered = list(dict.fromkeys(GROUPS + sorted(by_group)))
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(), source=SOURCE,
                  candidates=len(catalog), attempted=len(unique), playable_candidates=len(passed),
                  published=len(accepted), rejected=len(rejected), resolutions=dict(resolutions),
                  by_category={g: dict(by_group[g]) for g in ordered},
                  rejection_reasons=dict(Counter(i["reason"] for i in rejected)))
    prior = out / "validation-report.json"
    # Preserve a previously validated list across catalog/probe outages.
    baseline = json.loads(prior.read_text()).get("published", 0) if prior.is_file() else 0
    if not accepted or (baseline >= 20 and len(accepted) < baseline * 0.5):
        report["publication_blocked"] = "zero survivors or more than 50% below last good count"
    # Never publish URLs with credentials from rejected custom entries.
    for i in rejected:
        try:
            parts = urlsplit(i["url"])
            if parts.username or parts.password or SENSITIVE.search(parts.query):
                i["url"] = "[redacted credentialed URL]"
        except ValueError:
            i["url"] = "[invalid URL]"
    stamp = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    write(out / "validation-attempt.json", stamp)
    write(out / "rejected-streams.json", json.dumps(rejected, ensure_ascii=False, indent=2) + "\n")
    print(stamp, flush=True)
    if "publication_blocked" in report:
        raise SystemExit("Validation did not produce a safe update; existing playlist unchanged.")

    wrappers = out / "hls"
    if wrappers.exists():
        shutil.rmtree(wrappers)
    for item in accepted:
        manifest = item.pop("manifest", None)
        if manifest:
            wrappers.mkdir(exist_ok=True)
            name = hashlib.sha256(manifest.encode()).hexdigest()[:24] + ".m3u8"
            write(wrappers / name, manifest)
            item["video_url"] = item["playback_url"]
            item["playback_url"] = WRAPPER_BASE + name
    lines = [f'#EXTM3U url-tvg="{guide}" x-tvg-url="{guide}"']
    for group in ordered:
        for item in sorted((i for i in accepted if group in i["groups"]), key=lambda i: i["name"].casefold()):
            epg = item["epg"] if item["source"] == "Broadcast Atlas Official" else item["id"]
            attrs = f'tvg-id="{text(epg)}" tvg-name="{text(item["name"])}" group-title="{text(group)}"'
            if public(item["logo"]):
                attrs += f' tvg-logo="{text(item["logo"])}"'
            lines.extend((f'#EXTINF:-1 {attrs},{text(item["name"])}', item["playback_url"]))
    write(out / "playlist.m3u", "\n".join(lines) + "\n")
    write(prior, stamp)
    write(out / "validated-streams.json", json.dumps(accepted, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
