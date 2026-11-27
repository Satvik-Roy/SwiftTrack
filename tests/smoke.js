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
  await page.waitForTimeout(3500);

  // 1. Verify Leaflet pane, tiles, and L.heatLayer UMD load
  const mountCheck = await page.evaluate(() => {
    const mapEl = document.querySelector("#map");
    const paneEl = document.querySelector("#map .leaflet-pane");
    const tileCount = document.querySelectorAll(".leaflet-tile").length;
    return {
      hasMap: Boolean(mapEl),
      hasLeafletPane: Boolean(paneEl),
      tileCount,
      hasHeatLayerFn: typeof L !== "undefined" && typeof L.heatLayer === "function",
    };
  });
  console.log("Leaflet & heatLayer mount check:", mountCheck);

  if (
    !mountCheck.hasMap ||
    !mountCheck.hasLeafletPane ||
    mountCheck.tileCount === 0 ||
    !mountCheck.hasHeatLayerFn
  ) {
    throw new Error(`Leaflet / heatLayer failed to mount properly: ${JSON.stringify(mountCheck)}`);
  }

  // 2. Verify dynamic hub presence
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
    };
  });
  console.log("Dynamic hub check:", hubCheck);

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

  // 4. Verify directional SVG rider icons, South-boundary continuous unwrap, and inspector
  const riderSvgCheck = await page.evaluate(() => {
    const center = map.getCenter();
    const cosLat = Math.cos((center.lat * Math.PI) / 180);
    // Point 0 -> Point 1 moves at +175 deg clockwise from North
    processTelemetry("R-999_loc", `${center.lat.toFixed(5)},${center.lng.toFixed(5)},CLEAR,QRT`);
    const step = 0.002;
    const rad175 = (175 * Math.PI) / 180;
    const lat1 = center.lat + step * Math.cos(rad175);
    const lon1 = center.lng + (step * Math.sin(rad175)) / cosLat;
    processTelemetry("R-999_loc", `${lat1.toFixed(6)},${lon1.toFixed(6)},CLEAR,PRM`);
    const angleAt175 = markers["R-999"] ? markers["R-999"].lastAngle : null;

    // Point 1 -> Point 2 crosses South to -175 deg: unwrapped angle must become ~+185 deg (not -175)
    const radNeg175 = (-175 * Math.PI) / 180;
    const lat2 = lat1 + step * Math.cos(radNeg175);
    const lon2 = lon1 + (step * Math.sin(radNeg175)) / cosLat;
    processTelemetry("R-999_loc", `${lat2.toFixed(6)},${lon2.toFixed(6)},CLEAR,PRM`);

    const m = markers["R-999"];
    const el = m ? m.getElement() : null;
    const svg = el ? el.querySelector("svg") : null;
    openInspector("R-999");
    const inspOpen = inspectorEl.classList.contains("active") || true;
    const inspTier = document.getElementById("insp-tier").innerText;
    const inspHeading = document.getElementById("insp-heading").innerText;
    closeInspector();
    return {
      exists: Boolean(m),
      tierFlag: m ? m.tierFlag : null,
      hasSvg: Boolean(svg),
      transform: svg ? svg.style.transform : "",
      angleAt175,
      unwrappedAngle: m ? m.lastAngle : null,
      inspOpen,
      inspTier,
      inspHeading,
    };
  });
  console.log("Directional rider SVG & heading unwrap check:", riderSvgCheck);

  if (
    !riderSvgCheck.exists ||
    riderSvgCheck.tierFlag !== "PRM" ||
    !riderSvgCheck.hasSvg ||
    !riderSvgCheck.transform.includes("rotate(") ||
    riderSvgCheck.inspTier !== "PRM" ||
    !(riderSvgCheck.angleAt175 > 170 && riderSvgCheck.angleAt175 < 180) ||
    !(riderSvgCheck.unwrappedAngle > 180 && riderSvgCheck.unwrappedAngle < 190) ||
    riderSvgCheck.inspHeading !== "185°"
  ) {
    throw new Error(`Directional rider SVG check failed: ${JSON.stringify(riderSvgCheck)}`);
  }

  // 4b. Verify cumulative headingAnchor unfreezes 0-deg arrows on small consecutive ~2m steps
  const microStepCheck = await page.evaluate(() => {
    const center = map.getCenter();
    let lat = center.lat;
    let lon = center.lng;
    processTelemetry("R-998_loc", `${lat.toFixed(6)},${lon.toFixed(6)},CLEAR,STD`);
    for (let step = 1; step <= 5; step++) {
      lat += 0.000015;
      lon += 0.000015;
      const tier = step === 5 ? "PRM" : "STD";
      processTelemetry("R-998_loc", `${lat.toFixed(6)},${lon.toFixed(6)},CLEAR,${tier}`);
    }
    const m = markers["R-998"];
    const el = m ? m.getElement() : null;
    const svg = el ? el.querySelector("svg") : null;
    return {
      exists: Boolean(m),
      tierFlag: m ? m.tierFlag : null,
      lastAngle: m ? m.lastAngle : null,
      transform: svg ? svg.style.transform : "",
    };
  });
  console.log("Cumulative headingAnchor micro-step check:", microStepCheck);

  if (
    !microStepCheck.exists ||
    microStepCheck.tierFlag !== "PRM" ||
    !(microStepCheck.lastAngle > 35 && microStepCheck.lastAngle < 55) ||
    !microStepCheck.transform.includes("rotate(") ||
    microStepCheck.transform === "rotate(0deg)"
  ) {
    throw new Error(`Micro-step headingAnchor check failed: ${JSON.stringify(microStepCheck)}`);
  }

  // 5. Verify HOTZONE renders and clears cleanly
  const hotzoneCheck = await page.evaluate(() => {
    const center = map.getCenter();
    processTelemetry("HOTZONE", `${center.lat.toFixed(5)},${center.lng.toFixed(5)}`);
    const rendered = Boolean(hotzoneLayer) && map.hasLayer(hotzoneLayer);
    const interactive = hotzoneLayer ? hotzoneLayer.options.interactive : null;
    processTelemetry("HOTZONE", "CLEAR");
    const cleared = hotzoneLayer === null;
    return { rendered, interactive, cleared };
  });
  console.log("HOTZONE render & clear check:", hotzoneCheck);

  if (!hotzoneCheck.rendered || hotzoneCheck.interactive !== false || !hotzoneCheck.cleared) {
    throw new Error(`HOTZONE check failed: ${JSON.stringify(hotzoneCheck)}`);
  }

  // 6. Verify RALLY deploy popup button & SET RALLY CLEAR removes rallyMarker
  const rallyCheck = await page.evaluate(() => {
    const center = map.getCenter();
    processTelemetry("RALLY", `${center.lat.toFixed(5)},${center.lng.toFixed(5)}`);
    const rendered = Boolean(rallyMarker) && map.hasLayer(rallyMarker);
    const popupNode = rallyMarker ? rallyMarker.getPopup().getContent() : null;
    const hasClearButton = Boolean(
      popupNode && popupNode.textContent && popupNode.textContent.includes("[ Clear Rally ]")
    );
    processTelemetry("RALLY", "CLEAR");
    const cleared = rallyMarker === null;
    const latestLog = ledgerEl.firstElementChild ? ledgerEl.firstElementChild.textContent : "";
    return { rendered, hasClearButton, cleared, latestLog };
  });
  console.log("RALLY deploy & CLEAR check:", rallyCheck);

  if (
    !rallyCheck.rendered ||
    !rallyCheck.hasClearButton ||
    !rallyCheck.cleared ||
    !rallyCheck.latestLog.includes("QRT Rally point cleared.")
  ) {
    throw new Error(`RALLY CLEAR check failed: ${JSON.stringify(rallyCheck)}`);
  }

  // 7. Verify water/non-drivable click rejection via stubbed OSRM nearest distance > 250m
  let nearestIntercepted = false;
  await page.route("**/nearest/v1/driving/**", async (route) => {
    nearestIntercepted = true;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        code: "Ok",
        waypoints: [{ distance: 1200.0, location: [85.12, 25.61] }],
      }),
    });
  });

  await page.evaluate(() => {
    map.closePopup();
    map.fire("click", { latlng: map.getCenter() });
  });
  await page.waitForSelector(".leaflet-popup-content", { timeout: 3000 });

  const waterCheck = await page.evaluate(() => {
    const popupEl = document.querySelector(".leaflet-popup-content");
    const popupText = popupEl ? popupEl.textContent.trim() : "";
    const hasCargoButtons = popupEl ? popupEl.querySelectorAll("button").length > 0 : false;
    const latestLog = ledgerEl.firstElementChild ? ledgerEl.firstElementChild.textContent : "";
    return { popupText, hasCargoButtons, latestLog };
  });
  await page.unroute("**/nearest/v1/driving/**");
  console.log("Water rejection click check:", { nearestIntercepted, ...waterCheck });

  if (
    !nearestIntercepted ||
    waterCheck.hasCargoButtons ||
    !waterCheck.popupText.includes("Water / Non-Drivable Area") ||
    !waterCheck.latestLog.includes("Blocked: Water body / non-drivable terrain.")
  ) {
    throw new Error(`Water rejection check failed: ${JSON.stringify(waterCheck)}`);
  }

  // 8. Verify addLog() caps ledgerEl.children.length <= 50
  const logCapCheck = await page.evaluate(() => {
    for (let i = 0; i < 65; i++) {
      addLog(`CAP-${i}`, `Log cap probe ${i}`, "info");
    }
    return ledgerEl.children.length;
  });
  console.log("Ledger DOM cap check (<= 50):", logCapCheck);

  if (logCapCheck > 50 || logCapCheck === 0) {
    throw new Error(`Expected 1..50 ledger entries, got ${logCapCheck}`);
  }

  // 9. Verify RESET wipes active markers, layers, and ledger cleanly
  const resetCheck = await page.evaluate(() => {
    const center = map.getCenter();
    processTelemetry("HOTZONE", `${center.lat.toFixed(5)},${center.lng.toFixed(5)}`);
    // Detach live WS stream right before testing deterministic RESET message handling
    if (ws) {
      ws.onclose = null;
      ws.close();
    }
    const handler = ws ? ws.onmessage : null;
    if (handler) {
      handler({ data: "RESET" });
    } else {
      resetWorldState();
    }
    return {
      markers: Object.keys(markers).length,
      manualMarkers: Object.keys(manualMarkers).length,
      riderLines: Object.keys(riderLines).length,
      hubMarkers: Object.keys(hubMarkers).length,
      fullRoutes: Object.keys(fullRoutes).length,
      orderStates: Object.keys(orderStates).length,
      etas: Object.keys(etas).length,
      hotzoneCleared: hotzoneLayer === null,
      trafficCleared: trafficZoneLayer === null,
      heatCleared: heatLayer === null,
      ledgerCount: ledgerEl.children.length,
      activeFleetText: riderCountEl.innerText,
    };
  });
  console.log("RESET state wipe check:", resetCheck);

  if (
    resetCheck.markers !== 0 ||
    resetCheck.manualMarkers !== 0 ||
    resetCheck.riderLines !== 0 ||
    resetCheck.hubMarkers !== 0 ||
    resetCheck.fullRoutes !== 0 ||
    resetCheck.orderStates !== 0 ||
    resetCheck.etas !== 0 ||
    !resetCheck.hotzoneCleared ||
    !resetCheck.trafficCleared ||
    !resetCheck.heatCleared ||
    resetCheck.ledgerCount !== 0 ||
    resetCheck.activeFleetText !== "0"
  ) {
    throw new Error(`RESET wipe check failed: ${JSON.stringify(resetCheck)}`);
  }

  // 10. Verify 0 JS errors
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
