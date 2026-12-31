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
