"""Compare the Cloudflare ranges here with Cloudflare's published list (MIP-3088).

    python scripts/check_cloudflare_ranges.py

Exit 0 when they match, 1 when they differ (update CLOUDFLARE_RANGES in utils/cloudflare.py,
and genos-api's copy), 2 when the list could not be fetched. Read-only: it fetches two public
URLs and prints ranges, nothing else.
"""

import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.cloudflare import CLOUDFLARE_RANGES  # noqa: E402

URLS = ("https://www.cloudflare.com/ips-v4", "https://www.cloudflare.com/ips-v6")


def fetch_live():
    live = set()
    for url in URLS:
        # Cloudflare answers 403 to urllib's default User-Agent.
        req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})  # noqa: S310
        with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310 - fixed https URLs
            live |= {line.strip() for line in resp.read().decode().splitlines() if line.strip()}
    return live


def main():
    try:
        live = fetch_live()
    except Exception as exc:  # noqa: BLE001
        sys.stdout.write(f"could not fetch the Cloudflare ranges: {exc}\n")
        return 2
    ours = set(CLOUDFLARE_RANGES)
    if live == ours:
        sys.stdout.write(f"ok: {len(ours)} ranges match\n")
        return 0
    sys.stdout.write(f"added by Cloudflare: {sorted(live - ours)}\n")
    sys.stdout.write(f"no longer published: {sorted(ours - live)}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
