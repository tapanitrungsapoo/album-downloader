"""Public gallery extraction checks. No network calls or credentials."""

import io
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from extract import (
    FACEBOOK,
    ExtractionError,
    collect_viewer,
    image_url,
    ordered_photos,
    resolve_post,
    route_request,
)


class ExtractTests(unittest.TestCase):
    def test_numeric_post_urls_and_untrusted_inputs(self):
        with patch("extract.build_opener") as opener:
            for url in (
                f"{FACEBOOK}/media/set/?set=pcb.123",
                f"{FACEBOOK}/example/posts/123/",
                "https://m.facebook.com/story.php?story_fbid=123&id=456",
            ):
                self.assertEqual(resolve_post(url), "123")
            for url in (
                "http://www.facebook.com/share/p/example/",
                "https://www.facebook.com.evil.example/share/p/example/",
                "https://user@www.facebook.com/share/p/example/",
                "https://www.facebook.com:9999/share/p/example/",
                f"{FACEBOOK}/login/?next=/story.php?story_fbid=123",
                f"{FACEBOOK}/media/set/?set=pcb.text",
                f"{FACEBOOK}/share/p/example%2Fother/",
            ):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    resolve_post(url)
            opener.assert_not_called()

    @patch("extract.build_opener")
    def test_share_uses_only_the_first_public_redirect(self, opener):
        share = f"{FACEBOOK}/share/p/example/"
        fetch = opener.return_value.open
        for location in (
            f"{FACEBOOK}/story.php?story_fbid=987",
            "https://invalid.example/story.php?story_fbid=987",
            f"{FACEBOOK}/login/?next=/story.php?story_fbid=987",
        ):
            fetch.reset_mock()
            fetch.side_effect = HTTPError(
                share, 302, "Found", {"Location": location}, io.BytesIO()
            )
            with self.subTest(location=location):
                if "/login/" in location or "invalid.example" in location:
                    with self.assertRaises(ExtractionError):
                        resolve_post(share)
                else:
                    self.assertEqual(resolve_post(share + "?tracking=drop"), "987")
                fetch.assert_called_once_with(share, timeout=20)

    def test_order_by_visual_row_then_column(self):
        positions = {"2": (10.1, 200), "75": (99, 0), "901": (10.4, 0)}
        items = ordered_photos(positions, {"2": "preview"})
        self.assertEqual([item["id"] for item in items], ["901", "2", "75"])
        self.assertIsNone(items[0]["previewUrl"])

    def test_extractor_does_not_relay_photos(self):
        self.assertFalse(image_url("https://example.fbcdn.net.evil.example/i.jpg"))
        for kind, url, allowed in (
            ("image", "https://example.fbcdn.net/i.jpg", False),
            ("script", "https://example.fbcdn.net/f.js", True),
            ("document", "https://invalid.example/", False),
            ("document", FACEBOOK, True),
        ):
            with self.subTest(kind=kind, url=url):
                route = Mock()
                route.request.resource_type = kind
                route.request.url = url
                route_request(route)
                self.assertEqual(route.continue_.called, allowed)
                self.assertEqual(route.abort.called, not allowed)

    @patch("extract.visible_candidate", return_value="full")
    @patch("extract.login_required", side_effect=[False, False, True])
    def test_viewer_stops_before_reading_behind_login(self, login, candidate):
        page = Mock()
        page.url = f"{FACEBOOK}/photo/?fbid=901"
        button = page.get_by_role.return_value
        button.count.return_value = 1
        items = [{"id": pid, "previewUrl": "small"} for pid in ["901", "2"]]
        stop = collect_viewer(page, items, time.monotonic() + 30)
        self.assertEqual(stop, "login_required")
        self.assertEqual(items[0]["viewerUrl"], "full")
        self.assertNotIn("viewerUrl", items[1])
        candidate.assert_called_once()
        button.click.assert_called_once()


if __name__ == "__main__":
    unittest.main()
