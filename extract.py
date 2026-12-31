"""Local experiment for public Facebook post galleries. No account or saved browser profile."""

import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

FACEBOOK = "https://www.facebook.com"
MAX_PHOTOS = 300
PUBLIC_HOSTS = {"www.facebook.com", "facebook.com", "m.facebook.com"}
NEXT = re.compile(r"^(Next photo|รูปภาพถัดไป)$", re.IGNORECASE)


class ExtractionError(Exception):
    """A safe-to-display error. Never include signed URLs or browser traces."""


def https_host(url):
    if (
        not isinstance(url, str)
        or len(url) > 8192
        or re.search(r"[\s\\\x00-\x1f]", url)
    ):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme == "https" and parsed.hostname == parsed.netloc.lower():
            return parsed.hostname
    except ValueError:
        pass
    return None


def post_number(url):
    if https_host(url) not in PUBLIC_HOSTS:
        raise ValueError("ต้องใช้ลิงก์ HTTPS ของ Facebook")
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    if parts.path.rstrip("/") == "/media/set":
        match = re.fullmatch(r"pcb\.([0-9]{1,24})", query.get("set", [""])[0])
    elif parts.path in ("/story.php", "/permalink.php"):
        match = re.fullmatch(r"([0-9]{1,24})", query.get("story_fbid", [""])[0])
    else:
        match = re.fullmatch(r"/[A-Za-z0-9._-]+/posts/([0-9]{1,24})/?", parts.path)
    return match[1] if match else None


class StopRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def resolve_post_url(url):
    if post_number(url):
        return url
    match = re.fullmatch(r"/share/p/([A-Za-z0-9_-]{1,128})/?", urlsplit(url).path)
    if not match:
        raise ValueError("รองรับลิงก์แชร์ /share/p/ หรืออัลบั้มของโพสต์แบบ pcb เท่านั้น")
    # Resolve the public share link once. Never follow an arbitrary redirect or a login link.
    share = f"{FACEBOOK}/share/p/{match[1]}/"
    try:
        with build_opener(StopRedirect).open(share, timeout=20):
            pass
    except HTTPError as error:
        with error:
            target = error.headers.get("Location", "")
            if (
                error.code in {301, 302, 303, 307, 308}
                and https_host(target) in PUBLIC_HOSTS
                and post_number(target)
            ):
                return target
    except (TimeoutError, URLError) as error:
        raise ExtractionError("ติดต่อ Facebook ไม่สำเร็จ") from error
    raise ExtractionError("ลิงก์แชร์ไม่แสดงรหัสโพสต์สาธารณะที่รองรับ")


def resolve_post(url):
    return post_number(resolve_post_url(url))


def image_url(url):
    return (https_host(url) or "").endswith((".fbcdn.net", ".fbsbx.com"))


def route_request(route):
    # Read the rendered links only. The client, not the extractor, requests JPEG bytes.
    req = route.request
    host = https_host(req.url) or ""
    if req.resource_type in {"image", "media", "font"} or not (
        host in PUBLIC_HOSTS
        or host.endswith((".facebook.com", ".fbcdn.net", ".fbsbx.com"))
    ):
        route.abort()
    else:
        route.continue_()


def login_required(page):
    return (
        urlsplit(page.url).path.startswith(("/login", "/checkpoint"))
        or page.locator('[role="dialog"] input[type="password"]:visible').count() > 0
    )


def gallery_snapshot(page, number):
    # Facebook lays out the grid in columns. Read the visual order, not the DOM order.
    return page.locator('a[href*="fbid="]').evaluate_all(
        """(links, number) => {
        const items = [];
        for (const a of links) {
            const url = new URL(a.href);
            const id = url.searchParams.get('fbid');
            if (url.searchParams.get('set') !== 'pcb.' + number || !/^[0-9]{1,24}$/.test(id)) continue;
            const {x,y,width,height} = a.getBoundingClientRect();
            if (!width || !height) continue;
            const img = a.querySelector('img');
            items.push({id, x: x + scrollX, y: y + scrollY, src:img?.currentSrc || img?.src || ''});
        }
        return items;
    }""",
        number,
    )


def ordered_photos(positions, sources):
    ordered = sorted(positions, key=lambda k: positions[k])
    # Treat sub-pixel differences within a row as a tie.
    start = 0
    while start < len(ordered):
        end = start + 1
        while (
            end < len(ordered)
            and positions[ordered[end]][0] - positions[ordered[start]][0] < 1.0
        ):
            end += 1
        ordered[start:end] = sorted(ordered[start:end], key=lambda k: positions[k][1])
        start = end
    return [{"id": k, "previewUrl": sources.get(k)} for k in ordered[:MAX_PHOTOS]]


def collect_grid(page, number, deadline):
    positions = {}
    sources = {}
    changed = time.monotonic()
    reason = "timeout"
    while time.monotonic() < deadline:
        if login_required(page):
            reason = "login_required"
            break
        grid = gallery_snapshot(page, number)
        old = (len(positions), len(sources))
        for row in grid:
            pid = row["id"]
            positions[pid] = (row["y"], row["x"])
            if image_url(row["src"]):
                sources[pid] = row["src"]
        if len(positions) >= MAX_PHOTOS:
            reason = "limit"
            break
        if old != (len(positions), len(sources)):
            changed = time.monotonic()
        elif time.monotonic() - changed > 12:
            reason = "no_more_links"
            break
        page.mouse.wheel(0, 1200)
        page.wait_for_timeout(850)
    return ordered_photos(positions, sources), reason


def photo_id(url):
    if https_host(url) in PUBLIC_HOSTS:
        return parse_qs(urlsplit(url).query).get("fbid", [""])[0]
    return ""


def visible_candidate(page, preview):
    name = urlsplit(preview).path.rsplit("/", 1)[-1]
    images = page.locator('[role="dialog"] img:visible').evaluate_all(
        """imgs => imgs.map(i=>i.currentSrc || i.src)"""
    )
    for url in images:
        if (
            image_url(url)
            and url != preview
            and urlsplit(url).path.rsplit("/", 1)[-1] == name
        ):
            return url
    return None


def collect_viewer(page, items, deadline):
    by_id = {item["id"]: item for item in items}
    visited = set()
    first = next((item for item in items if item["previewUrl"]), None)
    if not first:
        return "no_image"
    first_id = first["id"]
    page.locator(
        f'a[href*="fbid={first_id}&"], a[href$="fbid={first_id}"]'
    ).first.click(timeout=6000)
    previous = None
    while time.monotonic() < deadline:
        # Give any login dialog a chance to appear before accepting a viewer result.
        page.wait_for_timeout(1500)
        started = time.monotonic()
        while True:
            if login_required(page):
                return "login_required"
            pid = photo_id(page.url)
            if pid in visited and pid != previous:
                return "end"
            # On a slow navigation the previous photo can still be visible.
            item = by_id.get(pid) if pid != previous else None
            if item and item["previewUrl"]:
                src = visible_candidate(page, item["previewUrl"])
                if src and photo_id(page.url) == pid:
                    if login_required(page):
                        return "login_required"
                    item["viewerUrl"] = src
                    break
            if time.monotonic() - started > 10 or time.monotonic() >= deadline:
                return "viewer_unavailable"
            page.wait_for_timeout(300)
        previous = pid
        visited.add(pid)
        if len(visited) == len(by_id):
            return "all_links"
        button = page.get_by_role("button", name=NEXT)
        if button.count() != 1 or not button.is_enabled():
            return "end"
        button.click(timeout=5000)
    return "timeout"


def extract(url):
    number = resolve_post(url)
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        raise ExtractionError("ต้องติดตั้ง Playwright และ Chromium ก่อน") from error
    with sync_playwright() as driver:
        options = {}
        if os.getenv("CHROMIUM_PATH"):
            options["executable_path"] = os.environ["CHROMIUM_PATH"]
        if os.getenv("HTTPS_PROXY"):
            options["proxy"] = {"server": os.environ["HTTPS_PROXY"]}
        try:
            browser = driver.chromium.launch(**options)
        except Error as error:
            raise ExtractionError(
                "เปิด Chromium ไม่สำเร็จ ตรวจสอบการติดตั้ง Playwright"
            ) from error
        try:
            context = browser.new_context(
                service_workers="block", accept_downloads=False
            )
            context.route("**/*", route_request)
            page = context.new_page()
            page.set_default_timeout(6500)
            page.goto(
                f"{FACEBOOK}/media/set/?set=pcb.{number}",
                wait_until="domcontentloaded",
                timeout=60000,
            )
            page.locator(
                'a[href*="fbid="], [role="dialog"] input[type="password"]'
            ).first.wait_for(state="attached", timeout=30000)
            page.wait_for_timeout(1200)
            # Use the site's normal Close button on a dismissible welcome invitation only.
            close = page.get_by_role(
                "button", name=re.compile("^(Close|ปิด)$", re.IGNORECASE)
            )
            if close.count() == 1 and page.locator('a[href*="fbid="]').count():
                close.click()
                page.wait_for_timeout(1200)
            if login_required(page):
                raise ExtractionError("Facebook ต้องการให้เข้าสู่ระบบก่อนแสดงอัลบั้ม")
            items, grid_reason = collect_grid(page, number, time.monotonic() + 150)
            if not items:
                raise ExtractionError("ไม่พบรูปที่เปิดดูได้ในอัลบั้มนี้")
            viewer_reason = "not_started"
            if grid_reason != "login_required":
                try:
                    # Allow for the per-photo wait even when the whole album is public.
                    budget = max(120, 3 * len(items))
                    viewer_reason = collect_viewer(
                        page, items, time.monotonic() + budget
                    )
                except Error:
                    viewer_reason = "viewer_unavailable"
            return {
                "postId": number,
                "gridStop": grid_reason,
                "viewerStop": viewer_reason,
                "items": items,
            }
        except Error as error:
            raise ExtractionError(
                "โหลดหน้าอัลบั้มไม่สำเร็จ หรือหน้าเว็บไม่แสดงรายการรูป"
            ) from error
        finally:
            browser.close()
