"""
Regression test: the app must not need Ctrl+Shift+R after an update.

Bug: index.html was served without Cache-Control, so browsers reused an old
copy that named the previous build's hashed scripts; those requests fell
through to the SPA catch-all and got index.html back (HTML served as a
script), leaving a broken page until a hard reload.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from fastapi.testclient import TestClient

import main


class FrontendCachingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        dist = Path(self.tmp.name)
        (dist / "assets").mkdir()
        (dist / "index.html").write_text("<html>app</html>")
        (dist / "assets" / "index-NEW123.js").write_text("console.log(1)")
        (dist / "favicon.svg").write_text("<svg/>")
        self.patch = patch.object(main, "FRONTEND_DIST", dist)
        self.patch.start()
        self.client = TestClient(main.app)

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_page_is_always_revalidated(self):
        for path in ("/", "/browse", "/settings"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers["cache-control"], "no-cache", path)

    def test_hashed_assets_are_cached_long(self):
        r = self.client.get("/assets/index-NEW123.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("immutable", r.headers["cache-control"])

    def test_missing_old_asset_is_404_not_the_page(self):
        r = self.client.get("/assets/index-OLD999.js")
        self.assertEqual(r.status_code, 404)
        self.assertNotIn("<html>", r.text)
        self.assertEqual(self.client.get("/old-logo.png").status_code, 404)

    def test_other_files_are_revalidated(self):
        r = self.client.get("/favicon.svg")
        self.assertEqual(r.headers["cache-control"], "no-cache")


if __name__ == "__main__":
    unittest.main()
