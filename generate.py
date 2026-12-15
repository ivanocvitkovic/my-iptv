import json
import urllib.request

BASE = "https://iptv-org.github.io"

COUNTRIES = {
    "ba": "Bosnia and Herzegovina",
    "hr": "Croatia",
    "rs": "Serbia",
    "ca": "Canada",
}

def fetch(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "MyIPTV/1.0"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")

def main():
    channels = json.loads(fetch(
        BASE + "/api/channels.json"
    ))

    languages = json.loads(fetch(
        BASE + "/api/languages.json"
    ))

    english = {
        item["code"]
        for item in languages
        if item.get("code") == "eng"
    }

    selected = {}

    for country, group in COUNTRIES.items():
        data = fetch(
            f"{BASE}/countries/{country}.m3u"
        )

        lines = data.splitlines()
        current = None

        for line in lines:
            if line.startswith("#EXTINF"):
                current = line
            elif line.startswith("http") and current:
                channel_name = current.split(",")[-1].strip()

                metadata = next(
                    (c for c in channels
                     if c.get("name") == channel_name
                     and c.get("country") == country),
                    {}
                )

                if country == "ca":
                    if not (set(metadata.get("languages", [])) & english):
                        current = None
                        continue

                key = (country, channel_name)
                selected[key] = (current, line)
                current = None

    output = ["#EXTM3U"]

    for country, group in COUNTRIES.items():
        for (code, name), (info, url) in sorted(selected.items()):
            if code == country:
                output.append(
                    info.replace(
                        "group-title=",
                        f'group-title="{group}",' 
                    ) if "group-title=" not in info
                    else info
                )
                output.append(url)

    with open("playlist.m3u", "w", encoding="utf-8") as file:
        file.write("\n".join(output) + "\n")

    print(f"Generated {len(selected)} channels")

if __name__ == "__main__":
    main()

