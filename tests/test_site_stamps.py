"""The website's links to its own files carry a fingerprint of each file, so a browser never mixes a
new page with an old saved data.js. This fails if a file changed and the stamps weren't updated."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_site_file_stamps_are_current():
    run = subprocess.run([sys.executable, str(ROOT / "scripts/stamp_site.py"), "--check"], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr


def test_every_local_script_and_style_is_stamped():
    for page in (ROOT / "site").glob("*.html"):
        html = page.read_text()
        for name in ("data.js", "transitions.js", "fonts.css", "home.css"):
            assert f'"{name}"' not in html, f"{page.name} links {name} without a stamp"
