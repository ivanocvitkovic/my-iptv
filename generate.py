#!/usr/bin/env python3
"""Build a categorized M3U from iptv-org's public metadata API.

This only indexes stream URLs published by iptv-org. It does not grant
redistribution rights; use streams only where you are authorized to view them.
"""
import json
import urllib.request
from collections import defaultdict

BASE = "https://iptv-org.github.io/api"
COUNTRIES = {
    "BA": "Bosnia and Herzegovina",
    "HR": "Croatia",
    "RS": "Serbia",
    "CA": "Canada (English)",
}
ENGLISH = {"eng", "en"}
EXCLUDED_COUNTRIES = set(COUNTRIES)
SECTIONS = [
    ("BA", "Bosnia and Herzegovina"),
    ("HR", "Croatia"),
    ("RS", "Serbia"),
    ("CA", "Canada (English)"),
    ("INT", "International (English)"),
    ("sports", "Sports"),
    ("movies_entertainment", "Movies & Entertainment"),
    ("documentary", "Documentary"),
]

def get_json(name):
    request = urllib.request.Request(
        f"{BASE}/{name}.json",
        headers={"User-Agent": "MyIPTVPlaylistBuilder/1.0"}
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.loads(response.read().decode("utf-8"))

def safe_attr(value):
    return str(value or "").replace('"', "'").replace("\\n", " ").strip()

def read_custom_entries(existing_urls):
    """Read user-maintained M3U entries without modifying custom.m3u."""
    try:
        with open("custom.m3u", "r", encoding="utf-8") as source:
            raw_lines = source.read().splitlines()
    except FileNotFoundError:
        return []

    entries = []
    pending = []
    for line in raw_lines:
        line = line.strip()
        if not line or line == "#EXTM3U":
            continue
        if line.startswith("#"):
            pending.append(line)
            continue
        if line.startswith(("http://", "https://", "rtmp://", "rtsp://")):
            if line not in existing_urls:
                entries.extend(pending)
                entries.append(line)
                existing_urls.add(line)
            pending = []
        else:
            pending = []
    return entries

def main():
    channels = get_json("channels")
    feeds = get_json("feeds")
    streams = get_json("streams")
    logos = get_json("logos")

    channel_map = {c.get("id"): c for c in channels if c.get("id")}
    feed_map = {(f.get("channel"), f.get("id")): f for f in feeds}
    logo_map = {}
    for logo in logos:
        if logo.get("in_use") and logo.get("url"):
            logo_map.setdefault((logo.get("channel"), logo.get("feed")), logo["url"])
            logo_map.setdefault((logo.get("channel"), None), logo["url"])

    grouped = defaultdict(list)
    seen = set()

    for stream in streams:
        channel_id = stream.get("channel")
        url = stream.get("url")
        channel = channel_map.get(channel_id)
        if not channel or not url:
            continue
        if channel.get("is_nsfw") or channel.get("closed") or channel.get("replaced_by"):
            continue
        labels = set(stream.get("labels") or [])
        if "Geo-blocked" in labels:
            continue

        feed = feed_map.get((channel_id, stream.get("feed")))
        languages = set((feed or {}).get("languages") or [])
        country = channel.get("country")
        categories = set(channel.get("categories") or [])
        name = stream.get("title") or channel.get("name") or channel_id
        logo = logo_map.get((channel_id, stream.get("feed"))) or logo_map.get((channel_id, None))

        targets = []
        if country in {"BA", "HR", "RS"}:
            targets.append(country)
        elif country == "CA" and languages.intersection(ENGLISH):
            targets.append("CA")

        if country not in EXCLUDED_COUNTRIES and languages.intersection(ENGLISH):
            targets.append("INT")

        if "sports" in categories:
            targets.append("sports")
        if categories.intersection({"movies", "entertainment"}):
            targets.append("movies_entertainment")
        if "documentary" in categories:
            targets.append("documentary")

        for group in targets:
            key = (group, url)
            if key in seen:
                continue
            seen.add(key)
            grouped[group].append({
                "name": name, "url": url, "id": channel_id, "logo": logo
            })

    lines = ["#EXTM3U"]
    total = 0
    for group_id, group_name in SECTIONS:
        entries = sorted(grouped[group_id], key=lambda item: item["name"].casefold())
        if not entries:
            continue
        lines.append("")
        for item in entries:
            attrs = [
                f'tvg-id="{safe_attr(item["id"])}"',
                f'group-title="{safe_attr(group_name)}"',
            ]
            if item["logo"]:
                attrs.append(f'tvg-logo="{safe_attr(item["logo"])}"')
            lines.append(f'#EXTINF:-1 {" ".join(attrs)},{safe_attr(item["name"])}')
            lines.append(item["url"])
            total += 1

    if total == 0:
        raise RuntimeError("No eligible streams found; playlist was not overwritten.")

    with open("playlist.m3u", "w", encoding="utf-8", newline="\n") as output:
        output.write("\n".join(lines) + "\n")

    print("Generated", total, "playlist entries")
    for group_id, group_name in SECTIONS:
        print(f"{group_name}: {len(grouped[group_id])}")

if __name__ == "__main__":
    main()
