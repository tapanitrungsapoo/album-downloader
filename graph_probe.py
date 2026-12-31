"""Local, read-only Meta Graph API experiment. Never relay the token to the browser."""

import argparse
import getpass
import json
import os
import re
import sys
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlencode, urlsplit
from urllib.request import Request, build_opener

from extract import (
    MAX_PHOTOS,
    ExtractionError,
    StopRedirect,
    image_url,
    post_number,
    resolve_post_url,
)

GRAPH = "https://graph.facebook.com/v26.0/"
ID = re.compile(r"[0-9]{1,24}")
MAX_RESPONSE = 8 * 1024 * 1024
BATCH_SIZE = 25


def page_post(link):
    url = resolve_post_url(link)
    parts = urlsplit(url)
    if parts.path in ("/story.php", "/permalink.php"):
        page = parse_qs(parts.query).get("id", [""])[0]
    else:
        page = parts.path.split("/")[1]
    if not ID.fullmatch(page):
        raise ExtractionError("ต้องใช้ลิงก์โพสต์ที่ระบุรหัสเพจและรหัสโพสต์ได้")
    return f"{page}_{post_number(url)}"


def check_status(status, data):
    error = data.get("error") if isinstance(data, dict) else None
    if status != 200 or error is not None:
        code = error.get("code") if isinstance(error, dict) else None
        code = code if isinstance(code, int) else "?"
        # Raw errors may include signed URLs or credentials.
        if code in (104, 190, 200, 10) or status in (401, 403):
            reason = "ตรวจสอบ Token และสิทธิ์ของแอปที่มีต่อเพจ"
        elif code in (4, 17, 32, 613, 80001) or status == 429:
            reason = "ถึงขีดจำกัดการเรียก API ให้รอก่อนทดสอบอีกครั้ง"
        else:
            reason = "อ่านข้อมูลไม่ได้ ตรวจสอบสิทธิ์ รหัส และฟิลด์ที่ขอ"
        raise ExtractionError(f"Graph API HTTP {status} (#{code}) {reason}")
    return data


def request_json(req):
    try:
        try:
            response = build_opener(StopRedirect).open(req, timeout=40)
        except HTTPError as err:
            response = err
        with response:
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise ExtractionError("Graph API ส่งข้อมูลเกินขนาดที่รองรับ")
            return check_status(response.code, json.loads(raw))
    except (OSError, HTTPException, ValueError, RecursionError):
        raise ExtractionError("ติดต่อ Graph API ไม่สำเร็จ หรือผลลัพธ์ไม่ถูกต้อง") from None


def read_node(node, fields, token):
    if not re.fullmatch(r"[0-9]{1,24}(?:_[0-9]{1,24})?", node):
        raise ExtractionError("รหัสไม่ถูกต้อง")
    req = Request(GRAPH + node + "?" + urlencode({"fields": fields}))
    if token:
        req.add_unredirected_header("Authorization", "Bearer " + token)
    data = request_json(req)
    if not isinstance(data, dict) or data.get("id") != node:
        raise ExtractionError("รหัสที่ Graph API ตอบกลับไม่ตรงกับคำขอ")
    return data


def checked_ids(ids, expected):
    if (
        not 1 <= len(ids) <= MAX_PHOTOS
        or any(not isinstance(i, str) or not ID.fullmatch(i) for i in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ExtractionError("ต้องมีรหัสรูป 1 ถึง 300 รายการที่ไม่ซ้ำกัน")
    if expected and len(ids) != expected:
        raise ExtractionError(f"พบ {len(ids)} รูป คาดไว้ {expected} รูป จึงหยุดก่อนขอลิงก์")
    return ids


def report_ids(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    rows = report["rows"]
    if (
        not isinstance(rows, list)
        or not rows
        or report.get("albumCount", report["requested"]) != len(rows)
        or report["requested"] != len(rows)
        or any(row.get("seq") != i for i, row in enumerate(rows, 1))
    ):
        raise ExtractionError("โปรดใช้ผลตรวจ JSON ที่มีรหัสและลำดับครบทั้งชุด")
    return [row["id"] for row in rows]


def post_ids(link, token):
    post = page_post(link)
    ids = []
    after = ""
    seen = set()
    # Expand subattachments in place. Never follow paging URLs that may carry credentials.
    for _ in range(MAX_PHOTOS):
        cursor = f".after({after})" if after else ""
        fields = (
            "id,attachments{media_type,target,subattachments.limit(100)"
            + cursor
            + "{media_type,target}}"
        )
        attachments = read_node(post, fields, token).get("attachments", {})
        parents = attachments.get("data", [])
        if attachments.get("paging", {}).get("next"):
            raise ExtractionError("พบไฟล์แนบระดับบนหลายหน้า ยังไม่รองรับโพสต์ลักษณะนี้")
        after = ""
        for parent in parents:
            children = parent.get("subattachments") or {}
            for photo in children.get("data") or [parent]:
                if photo.get("media_type") == "photo":
                    ids.append(photo["target"]["id"])
            paging = children.get("paging", {})
            if paging.get("next"):
                after = paging.get("cursors", {}).get("after", "")
                if (
                    len(parents) != 1
                    or not re.fullmatch(r"[A-Za-z0-9_=-]{1,2048}", after)
                    or after in seen
                ):
                    raise ExtractionError("อ่านหน้าถัดไปไม่ได้ จึงหยุดเพื่อป้องกันรายการไม่ครบ")
                seen.add(after)
        if not after:
            return ids
        if len(ids) >= MAX_PHOTOS:
            break
    raise ExtractionError("จำนวนรายการหรือจำนวนหน้าเกินขีดจำกัด")


def candidate(photo, token):
    images = photo.get("images", [])
    for image in images:
        width, height = image.get("width"), image.get("height")
        url = image.get("source")
        if (
            type(width) is int
            and type(height) is int
            and min(width, height) > 0
            and max(width, height) == 2048
            and image_url(url)
        ):
            decoded = unquote(url)
            if (token and token in decoded) or "access_token" in decoded.lower():
                raise ExtractionError("ไม่ส่งลิงก์ที่อาจมี Token ไปยังเบราว์เซอร์")
            return url
    return None


def batch_photos(ids, token):
    calls = [
        {"method": "GET", "relative_url": pid + "?fields=id,images"} for pid in ids
    ]
    # The top-level token is sent in the HTTPS POST body, never in a URL.
    body = urlencode(
        {"batch": json.dumps(calls), "include_headers": "false", "access_token": token}
    ).encode()
    results = request_json(Request(GRAPH, data=body))
    if not isinstance(results, list) or len(results) != len(ids):
        raise ExtractionError("จำนวนผลลัพธ์จาก Graph API ไม่ตรงกับคำขอ")
    for pid, entry in zip(ids, results):
        if not entry or not isinstance(entry.get("code"), int):
            raise ExtractionError("Graph API ส่งผลลัพธ์ไม่ครบ")
        photo = check_status(entry["code"], json.loads(entry["body"]))
        if photo.get("id") != pid:
            raise ExtractionError("รหัสรูปไม่ตรงกับลำดับที่ขอ")
        yield photo


def probe(ids, token, expected=None):
    ids = checked_ids(ids, expected)
    # Validate access with one photo before issuing batches.
    first = read_node(ids[0], "id,images", token)
    photos = [first]
    if not token or not first.get("images"):
        raise ExtractionError("รูปแรกไม่คืนข้อมูล images ที่ใช้งานได้ จึงหยุดก่อนเรียกชุดถัดไป")
    for i in range(1, len(ids), BATCH_SIZE):
        photos.extend(batch_photos(ids[i : i + BATCH_SIZE], token))
    return {
        "kind": "graph-2048",
        "items": [{"id": p["id"], "url": candidate(p, token)} for p in photos],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report",
        type=Path,
        help="Use the ordered IDs from an existing browser result.json",
    )
    parser.add_argument(
        "--expected",
        type=int,
        choices=range(1, MAX_PHOTOS + 1),
        metavar="N",
        help="Stop if the photo count differs",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="Optional private manifest for the local browser. Must be a new file",
    )
    args = parser.parse_args()
    token = os.environ.pop("META_GRAPH_TOKEN", "").strip()
    if not token and sys.stdin.isatty():
        token = getpass.getpass("Meta Access Token (hidden): ").strip()
    if not re.fullmatch(r"[!-~]+", token):
        parser.error("ต้องใช้ Meta Access Token ของแอปที่ได้รับอนุญาต")
    try:
        ids = (
            report_ids(args.report)
            if args.report
            else post_ids(input("Facebook post URL: ").strip(), token)
        )
        manifest = probe(ids, token, args.expected)
        found = sum(bool(item["url"]) for item in manifest["items"])
        print(
            f"Graph API ระบุด้านยาว 2048px จำนวน {found}/{len(ids)} รูป ต้องตรวจไฟล์จริงในเบราว์เซอร์อีกครั้ง"
        )
        if args.out and found:
            fd = os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(manifest, f)
            print("เปิดไฟล์ JSON ที่บันทึกไว้ในหน้าเว็บเพื่อวัดขนาดจริง")
        return 0 if found == len(ids) else 1
    except ExtractionError as e:
        parser.error(str(e))
    except FileExistsError:
        parser.error("มีไฟล์นี้แล้ว โปรดเลือกชื่อไฟล์ใหม่")
    except (TypeError, ValueError, KeyError, AttributeError, EOFError, OSError):
        parser.error("ตรวจสอบลิงก์ ไฟล์ หรือรูปแบบข้อมูลจาก API")


if __name__ == "__main__":
    sys.exit(main())
