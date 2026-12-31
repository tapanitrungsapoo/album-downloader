"use strict";
const $ = (id) => document.getElementById(id);
const bytes = (n) => (n / 1e6).toFixed(2) + " MB";
const hosts = new Set(["fbcdn.net", "fbsbx.com"]);
let source = [];
let job;
let loading = false;
let entries = [];
let bytesIn = 0;
let startedAt;

function filename({ seq, id }) {
  return String(seq).padStart(3, "0") + "_" + id + ".jpg";
}

function parse(input, preservePositions = false, viewerOnly = false) {
  if (!Array.isArray(input) || !input.length || input.length > 300)
    throw Error("ต้องมี 1 ถึง 300 รายการ");
  const seen = new Set();
  return input.map((row, i) => {
    if (typeof row.id !== "string" && !Number.isSafeInteger(row.id))
      throw Error("กรุณาระบุรหัสภาพเป็นข้อความ ลำดับ " + (i + 1));
    if (
      row.sha256 !== undefined &&
      (typeof row.sha256 !== "string" || !/^[a-f0-9]{64}$/i.test(row.sha256))
    )
      throw Error("ค่า SHA-256 ไม่ถูกต้อง ลำดับ " + (i + 1));
    const id = String(row.id),
      url = new URL(row.url);
    if (!/^\d{1,24}$/.test(id) || seen.has(id)) throw Error("รหัสภาพไม่ถูกต้องหรือซ้ำ ลำดับ " + (i + 1));
    const local =
      $("app").dataset.demo === "1" &&
      location.origin === "http://127.0.0.1:8112" &&
      url.origin === "http://127.0.0.1:8113";
    if (
      !local &&
      (url.protocol !== "https:" ||
        url.username ||
        url.password ||
        url.port ||
        ![...hosts].some((h) => url.hostname.endsWith("." + h)))
    )
      throw Error("ลิงก์ต้องเป็น HTTPS จาก Facebook CDN ลำดับ " + (i + 1));
    seen.add(id);
    return {
      id,
      url: url.href,
      host: url.hostname,
      seq: preservePositions ? row.position : i + 1,
      albumCount: preservePositions ? row.albumCount : input.length,
      viewerOnly,
      expected: row.sha256?.toLowerCase(),
    };
  });
}
async function digest(blob) {
  const hash = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
  return [...new Uint8Array(hash)].map((x) => x.toString(16).padStart(2, "0")).join("");
}
async function fetchOne(item, signal) {
  const { id, seq, url, host, expected } = item;
  const row = { seq, id, host };
  try {
    const response = await fetch(url, {
      mode: "cors",
      credentials: "omit",
      cache: "no-store",
      referrerPolicy: "no-referrer",
      redirect: "error",
      signal: AbortSignal.any([signal, AbortSignal.timeout(45000)]),
    });
    row.status = response.status;
    row.type = response.type;
    if (!response.ok || response.type !== "cors") throw Error("HTTP " + response.status);
    if (!/^image\/jpeg\b/i.test(response.headers.get("Content-Type") || ""))
      throw Error("ต้องเป็น JPEG");
    const file = await response.blob();
    if (!file.size || file.size > 15000000) throw Error("ขนาดรูปไม่ถูกต้องหรือเกิน 15 MB");
    const im = await createImageBitmap(file);
    row.width = im.width;
    row.height = im.height;
    im.close();
    if (item.viewerOnly && Math.max(row.width, row.height) !== 2048)
      throw Error("ข้ามรูปนี้ ขนาดจริง " + row.width + " × " + row.height + " px");
    row.bytes = file.size;
    row.sha256 = await digest(file);
    if (expected) row.identical = row.sha256 === expected;
    row.name = filename(item);
    return { row, file };
  } catch (e) {
    row.error = e.name === "TypeError" ? "อ่านไฟล์ไม่ได้ ตรวจ CORS และเครือข่ายใน DevTools" : e.message;
    return { row };
  }
}

// Each row keeps its original position, including when an earlier photo failed.
function renderEntry(item) {
  const node = $("photoRow").content.firstElementChild.cloneNode(true);
  const button = node.querySelector("button");
  const link = node.querySelector("a");
  const message = node.querySelector(".result");
  node.querySelector(".filename").textContent = filename(item);
  link.download = filename(item);
  link.setAttribute("aria-label", "บันทึก " + link.download);
  button.setAttribute("aria-label", "โหลด " + link.download);
  button.hidden = !$("asJpg").checked;
  button.onclick = () => run(item);
  return { item, node, button, link, message, row: null };
}

function clearLink(link) {
  if (link.hasAttribute("href")) URL.revokeObjectURL(link.href);
  link.removeAttribute("href");
  link.hidden = true;
}

function resetResult() {
  clearLink($("save"));
  clearLink($("report"));
  for (const entry of entries) clearLink(entry.link);
  entries = source.map(renderEntry);
  $("photos").replaceChildren(...entries.map((entry) => entry.node));
  $("photos").scrollTop = 0;
  $("queue").hidden = !source.length;
  $("total").textContent = source.length + " รูป";
  $("progress").max = source.length || 1;
  $("app").dataset.state = "idle";
  $("zipHint").hidden = $("asJpg").checked;
  $("jpgHint").hidden = !$("asJpg").checked;
  bytesIn = 0;
  startedAt = null;
  updateProgress();
  updateControls();
}

function updateControls() {
  const busy = Boolean(job) || loading;
  const jpg = $("asJpg").checked;
  const ready = entries.filter((entry) => entry.row?.name).length;
  const pending = source.length - ready;
  $("demo").disabled = $("manifest").disabled = $("formats").disabled = busy;
  $("extractor").disabled = busy;
  $("cancel").hidden = !job;
  $("start").disabled = busy || !source.length || (jpg && !pending);
  $("start").textContent = jpg
    ? !pending && ready
      ? "ส่งคำขอครบแล้ว"
      : ready
        ? "โหลดที่เหลือ " + pending + " รูป"
        : "ดาวน์โหลด JPG ตามลำดับ"
    : "เตรียมไฟล์ ZIP";
  for (const entry of entries) entry.button.disabled = busy;
}

function updateProgress() {
  const rows = entries.map((entry) => entry.row).filter(Boolean);
  const count = rows.filter((row) => !row.error).length;
  $("progress").value = rows.length;
  $("ok").textContent = count;
  $("size").textContent = bytes(bytesIn);
  $("fail").textContent = rows.length - count;
  return { rows, count };
}

function updateReport(archive) {
  const { rows, count } = updateProgress();
  const pending = source.length - rows.length;
  const failed = rows.length - count;
  const albumCount = source[0].albumCount;
  const done = count === albumCount;
  const report = {
    origin: location.origin,
    mode: $("asJpg").checked ? "jpg" : "zip",
    albumCount,
    requested: source.length,
    success: count,
    failed,
    pending,
    distinctFiles: new Set(rows.filter((r) => r.sha256).map((r) => r.sha256)).size,
    at2048: rows.filter((r) => !r.error && Math.max(r.width, r.height) === 2048).length,
    matches: rows.filter((r) => r.identical).length,
    bytesIn,
    zipBytes: archive?.size ?? 0,
    ms: Math.round(performance.now() - startedAt),
    rows,
  };
  if (archive) {
    $("save").href = URL.createObjectURL(archive);
    $("save").download = "album-" + count + (done ? "" : "-partial") + ".zip";
    $("save").textContent = "บันทึก ZIP · " + bytes(archive.size);
    $("save").hidden = false;
  }
  clearLink($("report"));
  if (rows.length) {
    $("report").href = URL.createObjectURL(
      new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }),
    );
    $("report").hidden = false;
  }
  $("status").textContent = $("asJpg").checked
    ? "ส่งคำขอ " + count + " / " + source.length + " รูป • ตรวจไฟล์ในโฟลเดอร์ดาวน์โหลด"
    : (done ? "ครบ " : "ได้ ") +
      count +
      " / " +
      source.length +
      " รูป • " +
      (report.ms / 1000).toFixed(1) +
      " วินาที";
  if (source[0].viewerOnly)
    $("status").textContent =
      "ผ่านเกณฑ์ 2048px " +
      report.at2048 +
      " / " +
      albumCount +
      " รูปในรายการ • ตรวจแล้ว " +
      rows.length +
      " ลิงก์" +
      ($("asJpg").checked ? " • ตรวจไฟล์ในโฟลเดอร์ดาวน์โหลด" : "");
  else if (albumCount !== source.length)
    $("status").textContent += " • จากทั้งหมด " + albumCount + " รายการ";
  $("app").dataset.state = done ? "complete" : "partial";
}

async function accept(entry, { row, file }, writer) {
  entry.row = row;
  if (!file) {
    entry.node.dataset.state = "error";
    entry.message.textContent = row.error;
    entry.button.textContent = "ลองใหม่";
    return;
  }
  if (bytesIn + file.size > 250000000) {
    entry.row = null;
    throw Error("เกิน 250 MB กรุณาแบ่งเป็นชุดเล็กลง");
  }
  if (writer) {
    await writer.add(row.name, new zip.BlobReader(file), { level: 0 });
  } else {
    // A browser may decline automatic downloads without telling the page.
    // Keep a real, user-clickable link until this result is cleared.
    entry.link.href = URL.createObjectURL(file);
    entry.link.hidden = false;
    entry.button.hidden = true;
    entry.link.click();
  }
  bytesIn += file.size;
  entry.node.dataset.state = "ready";
  entry.message.textContent = row.width + " × " + row.height + " · " + bytes(file.size);
}

async function run(single) {
  if (!source.length || loading || job) return;
  const jpg = $("asJpg").checked;
  if (!jpg) resetResult();
  const targets = entries.filter(({ item, row }) => (!single || single === item) && !row?.name);
  if (!targets.length) return;
  job = new AbortController();
  const { signal } = job;
  clearLink($("report"));
  startedAt ??= performance.now();
  $("app").dataset.state = "running";
  updateControls();
  try {
    const writer = jpg
      ? null
      : new zip.ZipWriter(new zip.BlobWriter("application/zip"), {
          level: 0,
          useWebWorkers: false,
        });
    const width = jpg ? 1 : 3;
    for (let i = 0; i < targets.length; i += width) {
      signal.throwIfAborted();
      const batch = targets.slice(i, i + width);
      $("status").textContent =
        "กำลังโหลดรูปที่ " + batch[0].item.seq + " จาก " + batch[0].item.albumCount;
      const results = await Promise.all(
        batch.map((entry) => {
          entry.node.dataset.state = "loading";
          entry.message.textContent = "กำลังโหลด…";
          return fetchOne(entry.item, signal);
        }),
      );
      for (let n = 0; n < batch.length; n++) {
        signal.throwIfAborted();
        await accept(batch[n], results[n], writer);
        updateProgress();
      }
      // Space out browser download requests, even with a fast local source.
      if (jpg && i + 1 < targets.length) await new Promise((resolve) => setTimeout(resolve, 200));
    }
    signal.throwIfAborted();
    const archive = writer && bytesIn ? await writer.close() : null;
    signal.throwIfAborted();
    updateReport(archive);
  } catch (error) {
    for (const entry of targets) {
      if (entry.node.dataset.state !== "loading") continue;
      entry.node.dataset.state = "idle";
      entry.message.textContent = entry.row?.error ?? "รอโหลด";
    }
    if (jpg) updateReport(null);
    $("status").textContent = signal.aborted ? "ยกเลิกแล้ว" : "เกิดข้อผิดพลาด " + error.message;
    $("app").dataset.state = "error";
  } finally {
    job = null;
    updateControls();
  }
}

async function loadSource(read, label, fromPost = false) {
  if (loading || job) return;
  loading = true;
  if (!fromPost) {
    releasePost();
  }
  source = [];
  resetResult();
  $("status").textContent = fromPost ? "กำลังอ่านโพสต์และตรวจลิงก์ภาพ…" : "กำลังอ่านรายการ…";
  try {
    const data = await read();
    if (data === null && fromPost) {
      $("status").textContent = "ไม่พบลิงก์จากตัวดูรูป เลือกภาพย่อได้หากต้องการ";
      return;
    }
    if (!fromPost && data?.kind === "graph-2048") {
      const items = data.items;
      if (!Array.isArray(items) || !items.length || items.length > 300)
        throw Error("จำนวนรายการจาก Graph API ไม่ถูกต้อง");
      const candidates = items
        .map((item, i) => ({
          id: item.id,
          url: item.url,
          position: i + 1,
          albumCount: items.length,
        }))
        .filter((item) => item.url !== null);
      source = parse(candidates, true, true);
      label = "Graph API • รอตรวจ 2048px " + source.length + " จาก";
    } else {
      source = parse(
        data,
        fromPost,
        fromPost && $("useViewer").getAttribute("aria-pressed") === "true",
      );
    }
    resetResult();
    $("status").textContent =
      label + " " + (data?.kind === "graph-2048" ? source[0].albumCount : source.length) + " รูป";
  } catch (error) {
    $("status").textContent = fromPost
      ? error instanceof TypeError
        ? "ติดต่อเซิร์ฟเวอร์ไม่สำเร็จ"
        : error.message
      : "ตรวจไฟล์ JSON และลิงก์อีกครั้ง" +
        (error instanceof SyntaxError || error instanceof TypeError ? "" : " • " + error.message);
  } finally {
    loading = false;
    updateControls();
  }
}

$("manifest").onchange = (event) =>
  loadSource(async () => {
    const file = event.target.files[0];
    if (!file || file.size > 2000000) throw Error("เลือกไฟล์ JSON ไม่เกิน 2 MB");
    return JSON.parse(await file.text());
  }, "พร้อมโหลด");
$("formats").onchange = () => {
  resetResult();
  $("status").textContent = source.length
    ? "พร้อมโหลด " + source.length + " รูป"
    : "รอเลือกรายการรูปภาพ";
};
$("start").onclick = () => run();
$("cancel").onclick = () => job?.abort();
resetResult();
