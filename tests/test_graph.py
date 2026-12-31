"""No live network or credentials. Use synthetic Graph responses only."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from extract import ExtractionError
from graph_probe import BATCH_SIZE, candidate, check_status, post_ids, probe, report_ids

TOKEN = "dummy-local-test"
LINK = "https://www.facebook.com/story.php?story_fbid=987&id=123"
CDN = "https://scontent.example.fbcdn.net/"


def photo(pid):
    return {
        "id": pid,
        "images": [
            {"width": 960, "height": 639, "source": CDN + "small.jpg"},
            {"width": 1363, "height": 2048, "source": CDN + pid + ".jpg"},
        ],
    }


class GraphTests(unittest.TestCase):
    def test_paginated_post_and_194_ordered_photos(self):
        ids = [str(i) for i in range(350, 156, -1)]
        batches = []

        def api(req):
            url = urlsplit(req.full_url)
            self.assertEqual(url.hostname, "graph.facebook.com")
            self.assertNotIn(TOKEN, req.full_url)
            if req.data:
                form = parse_qs(req.data.decode())
                self.assertEqual(form["access_token"], [TOKEN])
                calls = json.loads(form["batch"][0])
                self.assertLessEqual(len(calls), BATCH_SIZE)
                self.assertTrue(all(c["method"] == "GET" for c in calls))
                pids = [c["relative_url"].split("?")[0] for c in calls]
                batches.append(len(calls))
                return [{"code": 200, "body": json.dumps(photo(pid))} for pid in pids]
            self.assertEqual(req.get_header("Authorization"), "Bearer " + TOKEN)
            if url.path.endswith("/123_987"):
                second = ".after(page_two)" in parse_qs(url.query)["fields"][0]
                page_ids = ids[100:] if second else ids[:100]
                children = {
                    "data": [
                        {"media_type": "photo", "target": {"id": pid}}
                        for pid in page_ids
                    ]
                }
                if not second:
                    children["paging"] = {
                        "next": "https://invalid.example/",
                        "cursors": {"after": "page_two"},
                    }
                return {
                    "id": "123_987",
                    "attachments": {"data": [{"subattachments": children}]},
                }
            self.assertTrue(url.path.endswith("/" + ids[0]))
            return photo(ids[0])

        with patch("graph_probe.request_json", side_effect=api):
            result = probe(post_ids(LINK, TOKEN), TOKEN, expected=194)
        self.assertEqual(batches, [25] * 7 + [18])
        self.assertEqual([x["id"] for x in result["items"]], ids)
        self.assertEqual(
            [x["url"] for x in result["items"]], [CDN + pid + ".jpg" for pid in ids]
        )
        self.assertNotIn(TOKEN, json.dumps(result))

    def test_api_denial_stops_on_first_photo_and_hides_raw_message(self):
        def deny(req):
            return check_status(403, {"error": {"message": TOKEN, "code": 200}})

        with patch("graph_probe.request_json", side_effect=deny) as read:
            with self.assertRaisesRegex(ExtractionError, r"403 \(#200\)") as error:
                probe(["2", "1"], TOKEN)
            read.assert_called_once()
            self.assertNotIn(TOKEN, str(error.exception))

    def test_wrong_count_or_repeated_id_stops_before_graph_call(self):
        with patch("graph_probe.request_json") as api:
            for ids in (["1"], ["1", "1"], ["1", "2?bad"]):
                with self.assertRaises(ExtractionError):
                    probe(ids, TOKEN, expected=2)
            api.assert_not_called()

    def test_only_exact_sizes_and_trusted_sources(self):
        row = photo("21")
        image = row["images"][1]
        image.update(width=2048, height=1363)
        self.assertEqual(candidate(row, TOKEN), CDN + "21.jpg")
        image["width"] = 3000
        self.assertIsNone(candidate(row, TOKEN))
        image.update(width=2048, source="https://invalid.example/image.jpg")
        self.assertIsNone(candidate(row, TOKEN))
        image["source"] = CDN + "image.jpg?access_token=" + TOKEN
        with self.assertRaises(ExtractionError):
            candidate(row, TOKEN)

    def test_report_must_cover_whole_album_in_order(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.json"
            data = {
                "requested": 2,
                "albumCount": 2,
                "rows": [{"seq": 1, "id": "5"}, {"seq": 2, "id": "2"}],
            }
            path.write_text(json.dumps(data))
            self.assertEqual(report_ids(path), ["5", "2"])
            data["albumCount"] = 3
            path.write_text(json.dumps(data))
            with self.assertRaises(ExtractionError):
                report_ids(path)

    def test_batch_error_cannot_be_counted_as_success(self):
        for entry in [
            None,
            {"code": 200, "body": json.dumps(photo("987"))},
            {"code": 403, "body": json.dumps({"error": {"code": 200}})},
        ]:
            responses = [photo("1"), [entry]]
            api = patch("graph_probe.request_json", side_effect=responses)
            with self.subTest(entry=entry), api, self.assertRaises(ExtractionError):
                probe(["1", "2"], TOKEN)


if __name__ == "__main__":
    unittest.main()
