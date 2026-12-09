"""Assemble the web page into _site/: the files in app/ plus python/labels.py.

Used by the GitHub Pages workflow (.github/workflows/pages.yml) and for local
testing, so the published page and the local test page are built the same way:

    python tools/build_site.py
    python -m http.server 8765 --directory _site

Every "__BUILD__" in the HTML and JavaScript files is replaced by a hash of all
site files. The page loads its files as e.g. "app.js?v=<hash>", so after a
change browsers fetch the new files instead of mixing cached old ones with new
ones (GitHub Pages lets browsers cache files for 10 minutes).
"""

import hashlib
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "_site"
PLACEHOLDER = "__BUILD__"

sources = sorted((ROOT / "app").iterdir()) + [ROOT / "python" / "labels.py"]
digest = hashlib.sha256()
for path in sources:
    digest.update(path.name.encode() + b"\0" + path.read_bytes())
build_id = digest.hexdigest()[:12]

if SITE.exists():
    shutil.rmtree(SITE)
SITE.mkdir()
for path in sources:
    target = SITE / path.name
    if path.suffix in (".html", ".js"):
        text = path.read_text(encoding="utf-8")
        target.write_text(text.replace(PLACEHOLDER, build_id), encoding="utf-8", newline="\n")
    else:
        shutil.copy2(path, target)

leftover = [p.name for p in SITE.iterdir() if p.suffix in (".html", ".js") and PLACEHOLDER in p.read_text(encoding="utf-8")]
assert not leftover, f"{PLACEHOLDER} left in {leftover}"
print(f"Built {SITE} (build {build_id}): {sorted(p.name for p in SITE.iterdir())}")
