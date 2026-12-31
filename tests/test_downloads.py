"""Local browser tests with synthetic JPEGs and intercepted CDN requests."""

import base64
import json
import os
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zipfile import ZipFile

from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
CDN = "https://scontent.example.fbcdn.net/"
IDS = ["901", "2", "75"]
NAMES = ["001_901.jpg", "002_2.jpg", "003_75.jpg"]


class DownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(WEB))
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.url = f"http://127.0.0.1:{server.server_port}/"
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch(
            executable_path=os.getenv("CHROMIUM_PATH")
        )
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(
            viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True
        )
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(8000)
        self.page.goto(self.url)
        encoded = self.page.evaluate("""() => {
          const canvas = document.createElement('canvas');
          canvas.width = 3;
          canvas.height = 2;
          return canvas.toDataURL('image/jpeg').split(',')[1];
        }""")
        self.image = base64.b64decode(encoded)
        self.downloads = []
        self.requested = []
        self.fail_once = set()
        self.page.on("download", lambda download: self.downloads.append(download))
        self.page.route(CDN + "**", self.respond)
        self.page.locator("#manifest").set_input_files(
            {
                "name": "manifest.json",
                "mimeType": "application/json",
                "buffer": json.dumps(
                    [{"id": i, "url": CDN + i + ".jpg"} for i in IDS]
                ).encode(),
            }
        )
        self.page.locator("#photos li").first.wait_for()
        self.assertEqual(self.page.locator(".filename").all_text_contents(), NAMES)

    def respond(self, route):
        photo = Path(route.request.url).stem
        self.requested.append(photo)
        missing = photo in self.fail_once
        self.fail_once.discard(photo)
        route.fulfill(
            status=404 if missing else 200,
            body=b"" if missing else self.image,
            content_type="image/jpeg",
            headers={"Access-Control-Allow-Origin": "*"},
        )

    def start(self, state="complete"):
        self.page.locator("#start").click()
        self.page.locator(f'#app[data-state="{state}"]').wait_for()

    def test_separate_files_retry_and_archive_order(self):
        p = self.page
        p.locator("#asJpg").check()
        self.fail_once.add(IDS[1])
        with p.expect_download(predicate=lambda d: d.suggested_filename == NAMES[2]):
            self.start("partial")
        self.assertEqual(self.requested, IDS)
        self.assertEqual(
            [d.suggested_filename for d in self.downloads], [NAMES[0], NAMES[2]]
        )
        self.assertTrue(p.locator("#save").is_hidden())
        with p.expect_download() as retry:
            self.start()
        self.assertEqual(retry.value.suggested_filename, NAMES[1])
        self.assertEqual(self.requested, IDS + [IDS[1]])
        self.assertTrue(
            all(d.path().read_bytes() == self.image for d in self.downloads)
        )
        with p.expect_download() as report:
            p.locator("#report").click()
        data = json.loads(report.value.path().read_text())
        self.assertEqual([row["name"] for row in data["rows"]], NAMES)
        self.assertEqual(data["zipBytes"], 0)
        self.assertEqual(data["failed"], 0)
        p.locator("#asZip").check()
        self.assertEqual(p.locator("#photos a[href]").count(), 0)
        self.start()
        with p.expect_download() as archive:
            p.locator("#save").click()
        with ZipFile(archive.value.path()) as saved:
            self.assertEqual(saved.namelist(), NAMES)
            self.assertTrue(all(saved.read(n) == self.image for n in NAMES))

    def open_post(self, items):
        p = self.page
        p.route(
            "**/api/extract",
            lambda route: route.fulfill(
                json={
                    "items": items,
                    "gridStop": "no_more_links",
                    "viewerStop": "login_required",
                }
            ),
        )
        p.locator("#extractor").evaluate("el => el.hidden = false")
        p.locator("#shareLink").fill("https://www.facebook.com/share/p/example/")
        p.locator("#postForm button").click()
        p.locator("#summary").wait_for()
        self.assertIn("เข้าสู่ระบบ", p.locator("#summary").inner_text())

    def test_partial_album_verifies_pixels_and_preserves_original_positions(self):
        p = self.page
        encoded = p.evaluate("""() => {
            const canvas = document.createElement('canvas');
            canvas.width = 2048;
            canvas.height = 32;
            return canvas.toDataURL('image/jpeg').split(',')[1];
        }""")
        full = base64.b64decode(encoded)
        p.route(
            CDN + "full.jpg",
            lambda route: route.fulfill(
                body=full,
                content_type="image/jpeg",
                headers={"Access-Control-Allow-Origin": "*"},
            ),
        )
        items = [{"id": pid, "previewUrl": CDN + pid + ".jpg"} for pid in IDS]
        items[1]["viewerUrl"] = CDN + "full.jpg"
        items[2]["viewerUrl"] = CDN + "too-small.jpg"
        self.open_post(items)
        self.assertEqual(p.locator(".filename").all_text_contents(), NAMES[1:])
        self.start("partial")
        self.assertIn("1 / 3", p.locator("#status").inner_text())
        with p.expect_download() as report:
            p.locator("#report").click()
        data = json.loads(report.value.path().read_text())
        self.assertEqual(
            (data["albumCount"], data["requested"], data["at2048"]), (3, 2, 1)
        )
        self.assertEqual(data["rows"][1]["width"], 3)
        with p.expect_download() as archive:
            p.locator("#save").click()
        self.assertTrue(archive.value.suggested_filename.endswith("-partial.zip"))
        with ZipFile(archive.value.path()) as saved:
            self.assertEqual(saved.namelist(), [NAMES[1]])
            self.assertEqual(saved.read(NAMES[1]), full)
        self.assertEqual(self.requested, ["too-small"])
        p.locator("#useGrid").click()
        self.assertTrue(p.locator("#save").is_hidden())
        self.assertEqual(p.locator(".filename").all_text_contents(), NAMES)
        self.start()
        self.assertCountEqual(self.requested[1:], IDS)

    def test_graph_manifest_does_not_accept_a_thumbnail(self):
        p = self.page
        manifest = {
            "kind": "graph-2048",
            "items": [
                {"id": IDS[0], "url": None},
                {"id": IDS[1], "url": CDN + "too-small.jpg"},
                {"id": IDS[2], "url": None},
            ],
        }
        p.locator("#manifest").set_input_files(
            {
                "name": "graph.json",
                "mimeType": "application/json",
                "buffer": json.dumps(manifest).encode(),
            }
        )
        p.locator("#status", has_text="Graph API").wait_for()
        self.assertEqual(p.locator(".filename").all_text_contents(), [NAMES[1]])
        self.start("partial")
        self.assertEqual(self.requested, ["too-small"])
        self.assertIn("0 / 3", p.locator("#status").inner_text())
        self.assertTrue(p.locator("#save").is_hidden())

    def test_no_viewer_links_requires_explicit_preview_selection(self):
        self.open_post([{"id": IDS[0]}, {"id": IDS[1], "previewUrl": CDN + "2.jpg"}])
        p = self.page
        self.assertTrue(p.locator("#useViewer").is_disabled())
        self.assertTrue(p.locator("#start").is_disabled())
        self.assertEqual(self.requested, [])
        p.locator("#useGrid").click()
        self.assertEqual(p.locator(".filename").all_text_contents(), [NAMES[1]])
        self.start("partial")
        self.assertEqual(self.requested, ["2"])

    def test_cancel_then_resume_does_not_repeat_the_first_photo(self):
        p = self.page
        p.locator("#asJpg").check()
        # Stop as soon as the first download is requested, without a timing race.
        p.evaluate("""() => document.querySelector('#photos').addEventListener('click', event => {
            if (event.target.matches('a')) document.querySelector('#cancel').click();
        }, {once:true})""")
        with p.expect_download() as first:
            self.start("error")
        self.assertEqual(first.value.suggested_filename, NAMES[0])
        self.assertEqual(self.requested, IDS[:1])
        self.assertEqual(p.locator("#photos a[href]").count(), 1)
        with p.expect_download(predicate=lambda d: d.suggested_filename == NAMES[-1]):
            self.start()
        self.assertEqual(self.requested, IDS)
        self.assertEqual([d.suggested_filename for d in self.downloads], NAMES)

    def test_manual_save_if_automatic_download_is_ignored(self):
        p = self.page
        p.locator("#asJpg").check()
        # Simulate a browser ignoring synthetic clicks. A trusted click must still work.
        p.evaluate("""() => document.addEventListener('click', event => {
            if (!event.isTrusted && event.target.matches('#photos a')) event.preventDefault();
        })""")
        second = p.locator("#photos li").nth(1)
        second.locator("button").click()
        second.locator("a").wait_for()
        self.assertEqual(self.requested, [IDS[1]])
        self.assertFalse(self.downloads)
        with p.expect_download() as link:
            second.locator("a").click()
        self.assertEqual(link.value.suggested_filename, NAMES[1])
        self.assertEqual(link.value.path().read_bytes(), self.image)
        self.start()
        self.assertEqual(self.requested, [IDS[1], IDS[0], IDS[2]])
        self.assertEqual(p.locator("#photos a[href]").count(), len(IDS))
        self.assertTrue(
            p.evaluate("document.documentElement.scrollWidth <= innerWidth")
        )


if __name__ == "__main__":
    unittest.main()
