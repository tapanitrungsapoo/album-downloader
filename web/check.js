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
  $("demo").onclick = async () => {
    if (running) return;
    $("start").disabled = true;
    $("manifest").value = "";
    source = null;
    resetResult();
    $("app").dataset.state = "idle";
    try {
      const data = await (await fetch("/fixture.json")).json();
      source = parse(data);
      $("status").textContent = "ทดสอบจากไฟล์ในเครื่อง " + source.length + " รูป โดยใช้เซิร์ฟเวอร์จำลอง";
      $("start").disabled = false;
    } catch (e) {
      $("status").textContent = "อ่านรายการทดสอบไม่ได้";
    }
  };
}
