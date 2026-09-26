const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  
  await page.goto('http://localhost:8000');
  await page.waitForTimeout(5000); // 5 seconds of telemetry
  
  // Find all popups or something? The markers themselves.
  // Actually Leaflet mounts markers to the DOM directly.
  const markers = await page.$$eval('.leaflet-marker-icon', elements => {
      // Find ones that might be hubs. The hubIcon has a specific class maybe?
      return elements.map(el => el.className);
  });
  
  console.log("Marker classes on page:", markers);
  
  // We can just dump all leaflet-marker-icon elements innerHTML to see if they are hubs
  const hubHtmls = await page.$$eval('.custom-hub-icon', elements => {
      return elements.map(el => {
         const style = el.getAttribute('style') || "";
         const transform = style.match(/translate3d\(([^)]+)\)/);
         return {
            html: el.innerHTML,
            pos: transform ? transform[1] : "unknown"
         }
      });
  });
  
  console.log("Found Hub UIs:", hubHtmls);

  await browser.close();
})();
