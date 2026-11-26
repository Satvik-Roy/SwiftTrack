const { chromium } = require("playwright");

const URL = process.env.SWIFTTRACK_URL || "http://localhost:8000";

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();

  const pageErrors = [];
  const consoleErrors = [];

  page.on("pageerror", (err) => {
    pageErrors.push(err.message);
  });

  page.on("console", (msg) => {
    if (msg.type() === "error") {
      const text = msg.text();
      if (!text.includes("status of 404")) {
        consoleErrors.push(text);
      }
    }
  });

  console.log(`Navigating to ${URL}...`);
  await page.goto(URL, { waitUntil: "load" });
  await page.waitForTimeout(3000);

  // 1. Verify Leaflet pane & tiles mounted
  const mountCheck = await page.evaluate(() => {
    const mapEl = document.querySelector("#map");
    const paneEl = document.querySelector("#map .leaflet-pane");
    const tileCount = document.querySelectorAll(".leaflet-tile").length;
    return {
      hasMap: Boolean(mapEl),
      hasLeafletPane: Boolean(paneEl),
      tileCount,
    };
  });
  console.log("Leaflet mount check:", mountCheck);

  if (!mountCheck.hasMap || !mountCheck.hasLeafletPane || mountCheck.tileCount === 0) {
    throw new Error(`Leaflet failed to mount properly: ${JSON.stringify(mountCheck)}`);
  }

  // 2. Verify dynamic hub presence (merged from verify.js & verify2.js)
  const hubCheck = await page.evaluate(() => {
    const locations = {};
    if (typeof hubMarkers !== "undefined") {
      for (const [key, marker] of Object.entries(hubMarkers)) {
        locations[key] = marker.getLatLng();
      }
    }
    const domHubs = Array.from(document.querySelectorAll(".custom-hub-icon")).map((el) => {
      const style = el.getAttribute("style") || "";
      const transform = style.match(/translate3d\(([^)]+)\)/);
      return {
        html: el.innerHTML,
        pos: transform ? transform[1] : "unknown",
      };
    });
    return {
      hubMarkerCount: Object.keys(locations).length,
      domHubCount: domHubs.length,
      locations,
    };
  });
  console.log("Dynamic hub check:", {
    hubMarkerCount: hubCheck.hubMarkerCount,
    domHubCount: hubCheck.domHubCount,
  });

  if (hubCheck.hubMarkerCount < 5 || hubCheck.domHubCount < 5) {
    throw new Error(
      `Expected >= 5 dynamic hubs in DOM, found hubMarkers=${hubCheck.hubMarkerCount}, .custom-hub-icon=${hubCheck.domHubCount}`
    );
  }

  // 3. Verify real-time order marker mounting without page.reload()
  const initialInteractiveCount = await page.evaluate(
    () => document.querySelectorAll(".leaflet-interactive").length
  );

  const realtimeResult = await page.evaluate(() => {
    const testId = "AUTO-E2E-SMOKE-1";
    const center = map.getCenter();
    processTelemetry(testId, `${center.lat.toFixed(5)},${center.lng.toFixed(5)},MED`);
    const marker = manualMarkers[testId];
    return {
      exists: Boolean(marker),
      cargoType: marker ? marker.cargoType : null,
      onMap: marker ? map.hasLayer(marker) : false,
      interactiveCount: document.querySelectorAll(".leaflet-interactive").length,
    };
  });
  console.log("Real-time order mount check (no reload):", {
    initialInteractiveCount,
    afterInteractiveCount: realtimeResult.interactiveCount,
    exists: realtimeResult.exists,
    cargoType: realtimeResult.cargoType,
    onMap: realtimeResult.onMap,
  });

  if (
    !realtimeResult.exists ||
    realtimeResult.cargoType !== "MED" ||
    !realtimeResult.onMap ||
    realtimeResult.interactiveCount <= initialInteractiveCount
  ) {
    throw new Error(`Real-time order marker mounting failed: ${JSON.stringify(realtimeResult)}`);
  }

  // 4. Verify 0 JS errors
  console.log("Page errors:", pageErrors.length);
  console.log("Console errors (non-404):", consoleErrors.length);

  await browser.close();

  if (pageErrors.length > 0 || consoleErrors.length > 0) {
    throw new Error(
      `Browser errors detected. pageErrors=${JSON.stringify(pageErrors)} consoleErrors=${JSON.stringify(consoleErrors)}`
    );
  }

  console.log("SMOKE TEST PASSED");
})().catch((err) => {
  console.error("SMOKE TEST FAILED:", err);
  process.exit(1);
});
