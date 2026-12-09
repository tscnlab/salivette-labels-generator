"""Assemble the web page into _site/: the files in app/ plus python/labels.py.

Used by the GitHub Pages workflow (.github/workflows/pages.yml) and for local
testing, so the published page and the local test page are built the same way:

    python tools/build_site.py
    python -m http.server 8765 --directory _site
"""

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "_site"

if SITE.exists():
    shutil.rmtree(SITE)
shutil.copytree(ROOT / "app", SITE)
shutil.copy2(ROOT / "python" / "labels.py", SITE / "labels.py")
print(f"Built {SITE}: {sorted(p.name for p in SITE.iterdir())}")
