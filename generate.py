
import json
import urllib.request

BASE = "https://iptv-org.github.io/api"

COUNTRIES = {
    "BA": "Bosnia and Herzegovina",
    "HR": "Croatia",
    "RS": "Serbia",
    "CA": "Canada - English",
}

def get_json(name):
    req = urllib.request.Request(
        f"{BASE}/{name}.json",
        headers={"User-Agent": "MyIPTV/1.0"}
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))

def main():
    channels = get_json("channels")
    feeds = get_json("feeds")
    streams = get_json("streams")

    channel_map = {c["id"]: c for c in channels}
    feed_map = {(f["channel"], f["id"]): f for f in feeds}

    output = ["#EXTM3U"]
    seen = set()

    for country, group in COUNTRIES.items():
        for stream in streams:
            channel_id = stream.get("channel")
            channel = channel_map.get(channel_id)

            if not channel or not stream.get("url"):
                continue

            feed = feed_map.get(
                (channel_id, stream.get("feed"))
            )

            if channel.get("country") != country:
                continue

            if country == "CA":
                if not feed or "eng" not in feed.get("languages", []):
                    continue

            if "Geo-blocked" in stream.get("labels", []):
                continue

            url = stream["url"]

            if url in seen:
                continue

            seen.add(url)

            name = stream.get("title") or channel["name"]
            logo = ""

            output.append(
                f'#EXTINF:-1 group-title="{group}" '
                f'tvg-id="{channel_id}",{name}'
            )
            output.append(url)

    if len(output) == 1:
        raise RuntimeError("No channels found")

    with open("playlist.m3u", "w", encoding="utf-8") as f:
        f.write("\n".join(output) + "\n")

    print(f"Generated {len(seen)} streams")

if __name__ == "__main__":
    main()
