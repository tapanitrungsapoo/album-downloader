"use strict";
zip.configure({ useWebWorkers: false });
const $ = (id) => document.getElementById(id);
const bytes = (n) => (n / 1e6).toFixed(2) + " MB";
const hosts = new Set(["fbcdn.net", "fbsbx.com"]);
let source,
  running = false,
  job,
  saved,
  reportUrl;
function parse(input) {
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
      seq: i + 1,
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
    row.bytes = file.size;
    row.sha256 = await digest(file);
    if (expected) row.identical = row.sha256 === expected;
    row.name = String(seq).padStart(3, "0") + "_" + id + ".jpg";
    return { row, file };
  } catch (e) {
    row.error = e.name === "TypeError" ? "อ่านไฟล์ไม่ได้ ตรวจ CORS และเครือข่ายใน DevTools" : e.message;
    return { row };
  }
}
function resetResult() {
  if (saved) URL.revokeObjectURL(saved);
  if (reportUrl) URL.revokeObjectURL(reportUrl);
  saved = reportUrl = null;
  for (const id of ["save", "report"]) {
    $(id).hidden = true;
    $(id).removeAttribute("href");
  }
  $("progress").value = 0;
  $("ok").textContent = "0";
  $("size").textContent = "0.00 MB";
  $("fail").textContent = "0";
  $("log").textContent = "";
}
async function run() {
  if (!source || running) return;
  resetResult();
  running = true;
  $("demo").disabled = true;
  job = new AbortController();
  $("start").disabled = $("manifest").disabled = true;
  $("cancel").hidden = false;
  $("progress").max = source.length;
  $("app").dataset.state = "running";
  const start = performance.now(),
    rows = [];
  let bytesIn = 0,
    count = 0;
  const writer = new zip.ZipWriter(new zip.BlobWriter("application/zip"), {
    level: 0,
    useWebWorkers: false,
  });
  try {
    for (let i = 0; i < source.length; i += 3) {
      const batch = await Promise.all(
        source.slice(i, i + 3).map((item) => fetchOne(item, job.signal)),
      );
      for (const { row, file } of batch) {
        job.signal.throwIfAborted();
        if (file) {
          if (bytesIn + file.size > 250000000) throw Error("เกิน 250 MB กรุณาแบ่งเป็นชุดเล็กลง");
          await writer.add(row.name, new zip.BlobReader(file), { level: 0 });
          bytesIn += file.size;
          count++;
        } else $("log").textContent += row.id + "  " + row.error + "\n";
        rows.push(row);
        $("progress").value = rows.length;
        $("ok").textContent = count;
        $("size").textContent = bytes(bytesIn);
        $("fail").textContent = rows.length - count;
        $("status").textContent = "ตรวจแล้ว " + rows.length + " / " + source.length + " รูป";
      }
    }
    const archive = await writer.close();
    job.signal.throwIfAborted();
    const done = count === source.length;
    const report = {
      origin: location.origin,
      requested: source.length,
      success: count,
      failed: source.length - count,
      distinctFiles: new Set(rows.filter((r) => r.sha256).map((r) => r.sha256)).size,
      matches: rows.filter((r) => r.identical).length,
      bytesIn,
      zipBytes: count ? archive.size : 0,
      ms: Math.round(performance.now() - start),
      rows,
    };
    if (count) {
      saved = URL.createObjectURL(archive);
      $("save").href = saved;
      $("save").download = "album-" + count + (done ? "" : "-partial") + ".zip";
      $("save").textContent = "บันทึก ZIP · " + bytes(archive.size);
      $("save").hidden = false;
    }
    reportUrl = URL.createObjectURL(
      new Blob([JSON.stringify(report, null, 2)], { type: "application/json" }),
    );
    $("report").href = reportUrl;
    $("report").hidden = false;
    $("status").textContent =
      (done ? "ครบ " : "ได้ ") +
      count +
      " / " +
      source.length +
      " รูป • " +
      (report.ms / 1000).toFixed(1) +
      " วินาที";
    $("app").dataset.state = done ? "complete" : "partial";
  } catch (e) {
    $("status").textContent = job.signal.aborted ? "ยกเลิกแล้ว" : "เกิดข้อผิดพลาด " + e.message;
    $("app").dataset.state = "error";
  } finally {
    $("demo").disabled = $("manifest").disabled = $("start").disabled = running = false;
    $("cancel").hidden = true;
  }
}
$("manifest").onchange = async (e) => {
  source = null;
  $("start").disabled = true;
  resetResult();
  $("app").dataset.state = "idle";
  try {
    const file = e.target.files[0];
    if (!file || file.size > 2000000) throw Error("เลือกไฟล์ JSON ไม่เกิน 2 MB");
    source = parse(JSON.parse(await file.text()));
    $("status").textContent = "พร้อมโหลด " + source.length + " รูป";
    $("start").disabled = false;
  } catch (e) {
    $("status").textContent =
      "ตรวจไฟล์ JSON และลิงก์อีกครั้ง" +
      (e instanceof SyntaxError || e instanceof TypeError ? "" : " • " + e.message);
  }
};
$("start").onclick = run;
$("cancel").onclick = () => job?.abort();
