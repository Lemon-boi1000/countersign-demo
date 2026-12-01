"""Build site/assets/diagrams/diagram-page.js: the diagram script as a plain script with its icons inside.

The design kit's diagram.js is a JavaScript module that fetches its icons. Browsers block both when a
page is opened as a file (file://), so the systems diagram on the home page would not show. This wraps
it as a plain script and puts the icons from site/assets/icons in it, so it works from a file too.

Run it after changing diagram.js or the icons:
    python scripts/build_diagram.py
"""

import json
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
SRC = SITE / "assets/diagrams/diagram.js"
OUT = SITE / "assets/diagrams/diagram-page.js"


def main() -> None:
    js = SRC.read_text()
    js = js.replace("const HERE = import.meta.url;", "const HERE = CURRENT_SRC;")
    js = js.replace("export default api;\n", "").replace("export { mount, auto, presets, ready };\n", "")
    # look in the icons kept inside this file before fetching one
    js = js.replace("    for (const url of src.urls) {\n",
                    "    for (const url of src.urls) {\n"
                    "      const inside = ICONS[url.split('/').pop()];\n"
                    "      if (inside) return { ...src, svg: inside };\n", 1)
    icons = {p.name: p.read_text().strip() for p in sorted((SITE / "assets/icons").glob("*.svg"))}
    OUT.write_text(
        "/* Built by scripts/build_diagram.py from diagram.js. Don't edit by hand. */\n"
        "(function () {\n"
        "const CURRENT_SRC = document.currentScript ? document.currentScript.src : location.href;\n"
        f"const ICONS = {json.dumps(icons)};\n"
        + js +
        "\nconst go = () => auto(document);\n"
        "if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', go, { once: true });\n"
        "else go();\n"
        "})();\n")
    print(f"Wrote {OUT.relative_to(SITE.parent)} with {len(icons)} icons.")


if __name__ == "__main__":
    main()
