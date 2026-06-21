// Auto-capture UI screenshots for the submission.
//
// Prereq:  frontend (5173) + backend (8077) running, and Playwright installed:
//            cd frontend && npm i --no-save playwright
// Run:     node frontend/screenshots.mjs
//
// Uses the system-installed Google Chrome (channel: "chrome"), so no Playwright
// browser download is needed. Output -> docs/screenshots/.
import { chromium } from "playwright";
import { mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const __dirname = dirname(fileURLToPath(import.meta.url));
const OUT = join(__dirname, "..", "docs", "screenshots");
mkdirSync(OUT, { recursive: true });

const BASE = process.env.FRONTEND_URL || "http://localhost:5173";

const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage({
  viewport: { width: 1100, height: 900 },
  deviceScaleFactor: 2, // crisp/retina screenshots
});

async function shot(name) {
  const path = join(OUT, name);
  await page.screenshot({ path });
  console.log("saved", path);
}

await page.goto(BASE, { waitUntil: "networkidle" });
await page.waitForTimeout(800);

// 1) Landing page (trending loaded, empty search)
await shot("01-home.png");

// 2) Typeahead dropdown open
const input = page.locator(".search-input");
await input.click();
await input.type("ip", { delay: 60 });
await page.waitForSelector(".dropdown .suggestion", { timeout: 5000 });
await page.waitForTimeout(400);
await shot("02-suggestions.png");

// 3) Submit a search a few times so it trends, then show the "Searched" state
await input.fill("iphone 15");
for (let i = 0; i < 6; i++) {
  await page.locator(".search-btn").click();
  await page.waitForTimeout(120);
}
await page.waitForTimeout(600);
await shot("03-searched.png");

// give the batch flush time to land so the new query shows in trending
await page.waitForTimeout(2500);

// 4) Trending — recency mode
await page.locator(".toggle button", { hasText: "Recency-aware" }).click();
await page.waitForTimeout(1200);
await shot("04-trending-recency.png");

// 5) Trending — basic mode (count) for the side-by-side comparison
await page.locator(".toggle button", { hasText: "Basic" }).click();
await page.waitForTimeout(1200);
await shot("05-trending-basic.png");

await browser.close();
console.log("\nAll screenshots written to docs/screenshots/");
