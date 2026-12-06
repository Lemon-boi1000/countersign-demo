"""Stamp each link to the website's own files with a short fingerprint of that file.

GitHub Pages lets browsers keep a saved copy of each file for 10 minutes. After a new version is
published, a browser could load the new page with an old data.js and show the wrong data. With
`data.js?v=1a2b3c4d`, the address changes whenever the file changes, so the browser fetches it again.

Run it after changing anything in site/ (scripts/demo_local.sh runs it for you):
    python scripts/stamp_site.py            # update the stamps
    python scripts/stamp_site.py --check    # fail if a stamp is out of date (the tests do this)
"""

import argparse
import hashlib
import re
import sys
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
# src="data.js", href="home.css?v=…" and so on: links to .js and .css files next to the page.
LINK = re.compile(r'((?:src|href)=")([A-Za-z0-9_-]+\.(?:js|css))(?:\?v=[0-9a-f]*)?(")')


def fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def stamped(html: str, site: Path) -> str:
    def swap(m: re.Match) -> str:
        target = site / m.group(2)
        if not target.is_file():
            return m.group(0)
        return f"{m.group(1)}{m.group(2)}?v={fingerprint(target)}{m.group(3)}"
    return LINK.sub(swap, html)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only report stamps that are out of date")
    parser.add_argument("--site", type=Path, default=SITE)
    args = parser.parse_args()
    stale = []
    for page in sorted(args.site.glob("*.html")):
        html = page.read_text()
        new = stamped(html, args.site)
        if new != html:
            stale.append(page.name)
            if not args.check:
                page.write_text(new)
    if args.check and stale:
        print("Out-of-date file stamps in: " + ", ".join(stale) + ". Run: python scripts/stamp_site.py")
        return 1
    print(("Updated stamps in: " + ", ".join(stale)) if stale else "All stamps are current.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
