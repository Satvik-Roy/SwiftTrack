const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  
  const errors = [];
  page.on('console', msg => {
    if (msg.type() === 'error') {
      errors.push(msg.text());
    }
  });
  
  page.on('pageerror', error => {
    errors.push(error.message);
  });

  console.log("Navigating to http://localhost:8000...");
  await page.goto('http://localhost:8000');
  
  // Wait a few seconds for engine telemetry
  await page.waitForTimeout(5000);
  
  console.log("Console Errors:", errors.length === 0 ? "None" : errors);
  
  const html = await page.content();
  
  // We can evaluate in the browser context to inspect markers
  const markersCount = await page.evaluate(() => {
    return Object.keys(window.hubMarkers || {}).length;
  });
  console.log("Total warehouse markers found in DOM:", markersCount);
  
  // Let's get distances if possible or just log them
  const hubPositions = await page.evaluate(() => {
    const positions = {};
    if (window.hubMarkers) {
      for (const [key, marker] of Object.entries(window.hubMarkers)) {
        const latlng = marker.getLatLng();
        positions[key] = latlng;
      }
    }
    return positions;
  });
  
  console.log("Dynamic Hub Geospatial Locations:", hubPositions);
  
  await browser.close();
})();
