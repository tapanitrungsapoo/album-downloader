"use strict";
// This probe only tests whether a browser is allowed to read the supplied page.
function pageURL(value) {
  const url = new URL(value);
  if (
    url.protocol !== "https:" ||
    url.port ||
    url.username ||
    url.password ||
    !(url.hostname === "facebook.com" || url.hostname.endsWith(".facebook.com"))
  ) {
    throw new Error("ใช้ลิงก์ HTTPS ของ Facebook เท่านั้น");
  }
  return url.href;
}

$("probeForm").onsubmit = async (event) => {
  event.preventDefault();
  const inputs = [
    ["ลิงก์แชร์", $("postUrl").value.trim()],
    ["หน้าอัลบั้ม", $("albumUrl").value.trim()],
  ];
  const targets = inputs.filter(([, url]) => url);
  if (!targets.length) {
    $("probeResult").textContent = "กรอกลิงก์อย่างน้อยหนึ่งรายการ";
    return;
  }
  let validated;
  try {
    validated = targets.map(([label, value]) => [label, pageURL(value)]);
  } catch {
    $("probeResult").textContent = "กรุณากรอกลิงก์ HTTPS ของ Facebook ที่ถูกต้อง";
    return;
  }
  $("probe").disabled = true;
  $("probeResult").textContent = "กำลังทดสอบ";
  try {
    const outcomes = await Promise.all(
      validated.map(async ([label, url]) => {
        try {
          const response = await fetch(url, {
            mode: "cors",
            credentials: "omit",
            referrerPolicy: "no-referrer",
            cache: "no-store",
            signal: AbortSignal.timeout(30000),
          });
          return (
            label +
            " • HTTP " +
            response.status +
            " อ่านข้อมูลได้ " +
            (await response.blob()).size +
            " ไบต์"
          );
        } catch (error) {
          return label + " • " + error.name + " กรุณาดู Console เพื่อแยก CORS จากปัญหาเครือข่าย";
        }
      }),
    );
    $("probeResult").textContent = outcomes.join("\n");
  } finally {
    $("probe").disabled = false;
  }
};
if (location.origin === "http://127.0.0.1:8112" && $("app").dataset.demo === "1") {
  $("demo").hidden = false;
  $("demo").onclick = () =>
    loadSource(async () => {
      $("manifest").value = "";
      const response = await fetch("/fixture.json");
      if (!response.ok) throw Error("อ่านรายการทดสอบไม่ได้");
      return response.json();
    }, "ชุดทดสอบในเครื่อง");
}

// The server returns URL candidates only. The client measures the decoded JPEG.
let postItems = [];
function releasePost() {
  postItems = [];
  $("extracted").hidden = true;
}
function selectCandidates(viewerOnly) {
  $("useViewer").setAttribute("aria-pressed", String(viewerOnly));
  $("useGrid").setAttribute("aria-pressed", String(!viewerOnly));
  $("quality").textContent = viewerOnly
    ? postItems.some((item) => item.viewerUrl)
      ? "ตรวจขนาดจริงตอนดาวน์โหลด เก็บเฉพาะภาพด้านยาว 2048px เท่านั้น"
      : "ไม่พบลิงก์รูปเต็ม เลือกใช้ภาพย่อได้หากต้องการ"
    : "ใช้ภาพจากตารางอัลบั้ม ซึ่งอาจมีความละเอียดต่ำกว่ารูปเต็ม";
  const rows = postItems
    .map((item, i) => ({
      id: item.id,
      position: i + 1,
      albumCount: postItems.length,
      url: viewerOnly ? item.viewerUrl : item.previewUrl,
    }))
    .filter((item) => item.url);
  return rows.length ? rows : null;
}
$("postForm").onsubmit = (event) => {
  event.preventDefault();
  const url = $("shareLink").value.trim();
  loadSource(
    async () => {
      releasePost();
      $("manifest").value = "";
      const response = await fetch("/api/extract", {
        method: "POST",
        credentials: "omit",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
        signal: AbortSignal.timeout(21 * 60 * 1000),
      });
      if (!response.headers.get("content-type")?.includes("application/json"))
        throw Error("ไม่พบ API โปรดเปิดเซิร์ฟเวอร์ด้วย --extract");
      const result = await response.json();
      if (!response.ok) throw Error(result.error || "อ่านโพสต์ไม่ได้");
      postItems = result.items;
      const previews = postItems.filter((item) => item.previewUrl).length;
      const viewer = postItems.filter((item) => item.viewerUrl).length;
      const stopped =
        result.gridStop === "login_required" || result.viewerStop === "login_required";
      const warning = stopped
        ? " • หยุดเมื่อ Facebook ขอให้เข้าสู่ระบบ"
        : result.gridStop === "limit" || result.gridStop === "timeout" || viewer < postItems.length
          ? " • อาจได้รายการไม่ครบ"
          : "";
      $("summary").textContent =
        "พบ " + postItems.length + " รายการ ได้ลิงก์จากตัวดูรูป " + viewer + " รายการ" + warning;
      $("useViewer").textContent = "ตรวจ 2048px จากตัวดูรูป (" + viewer + ")";
      $("useViewer").disabled = !viewer;
      $("useGrid").textContent = "ใช้ภาพย่อ (" + previews + ")";
      $("useGrid").disabled = !previews;
      $("extracted").hidden = false;
      return selectCandidates(true);
    },
    "ลิงก์รอตรวจขนาด",
    true,
  );
};
$("useViewer").onclick = () => loadSource(() => selectCandidates(true), "ลิงก์รอตรวจขนาด", true);
$("useGrid").onclick = () => loadSource(() => selectCandidates(false), "รายการภาพย่อ", true);
