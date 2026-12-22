// The window, driven like a person would: real buttons by their names, against
// the real backend and simulated board (see playwright.config.ts). The rules
// themselves are tested in tests/backend.rs; these check the window shows the
// view and sends the right commands.

import { expect, test, type Page } from "@playwright/test";

async function connect(page: Page) {
  await page.goto("/?ws=5179");
  // Pick the simulated board by name: a CI machine has real serial ports too
  // (/dev/ttyS0), and the app lists those first.
  await page.getByLabel("Port").selectOption("sim://flight-computer");
  await expect(page.getByLabel("Port")).toHaveValue("sim://flight-computer");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("status")).toHaveText("firmware simulated");
  await expect(page.locator(".topbar .chip")).toHaveText("IDLE");
}

const tab = (page: Page, name: string) => page.getByRole("tab", { name }).click();
const tabNames = (page: Page) => page.getByRole("tab").allTextContents();

test("status and live", async ({ page }) => {
  await connect(page);
  // Bench mode: said in the top bar, and only the bench's tabs.
  await expect(page.getByTestId("mode")).toHaveText("Bench: flight computer over USB");
  expect(await tabNames(page)).toEqual(["Status", "Live", "Config", "Flights", "Map"]);
  // Health first, a line per subsystem; the raw rows are folded away.
  await expect(page.getByTestId("health").locator("dt", { hasText: /^GNSS$/ }).locator("+ dd")).toHaveText("3D fix, 11 sats");
  await expect(page.getByTestId("raw-values")).not.toHaveAttribute("open");
  await expect(page.locator(".selftest li", { hasText: /^IMU/ })).toContainText("PASS");

  await tab(page, "Live");
  const accel = page.getByTestId("readings").locator(".reading", { hasText: "Accel (IMU)" });
  await expect(accel).not.toHaveClass(/stale/);
  await expect(accel.locator("b").nth(2)).toHaveText(/^\+(0\.9|1\.0)/); // z, resting: ~1 g
  // The readings are a sidebar left of the charts, and every box shows all of
  // its values (a long one wraps inside its box), at a narrow window too.
  const side = await page.getByTestId("readings").boundingBox();
  const charts = await page.locator(".live-charts").boundingBox();
  expect(side!.x + side!.width).toBeLessThanOrEqual(charts!.x);
  const clipped = () =>
    page.evaluate(() =>
      [...document.querySelectorAll<HTMLElement>(".reading")].filter((r) => r.scrollWidth > r.clientWidth + 1).map((r) => r.textContent),
    );
  await expect.poll(clipped).toEqual([]);
  await page.setViewportSize({ width: 960, height: 800 });
  await expect.poll(clipped).toEqual([]);
  // The charts are drawn: uPlot canvases with data in them.
  await expect(page.locator(".live-charts canvas")).toHaveCount(5);
  await expect.poll(() => page.evaluate(() => document.querySelectorAll(".live-charts .u-over").length)).toBe(5);
  // Hovering a chart shows the values under the cursor.
  const over = page.locator(".live-charts .u-over").first();
  await over.hover({ position: { x: 30, y: 20 } });
  await page.waitForTimeout(1500); // let the line reach the cursor
  await over.hover({ position: { x: 40, y: 20 } });
  const box = page.locator(".live-charts .chart-hover.show").first();
  await expect(box).toBeVisible();
  await expect(box).toContainText(/z [+-]?\d+\.\d{3} g/);
  // Every chart shows its value at that instant, to compare them.
  await expect(page.locator(".live-charts .chart-hover.show")).toHaveCount(5);

  // Stream off: the board says so in its stream_rate_hz row (Raw values).
  await page.getByLabel("Stream rate").selectOption({ label: "Off" });
  await tab(page, "Status");
  await page.getByTestId("raw-values").locator("summary").click();
  await expect(page.locator(".rows dt", { hasText: /^Stream rate$/ }).locator("+ dd")).toHaveText("0 Hz");
});

test("download a flight and plot it", async ({ page }) => {
  await connect(page);
  await tab(page, "Flights");
  const rows = page.locator("table.flights tbody tr");
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText("#2"); // newest first
  await rows.first().click();
  await page.getByRole("button", { name: "Download", exact: true }).click();
  await expect(rows.first()).toContainText("downloaded", { timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Download again" })).toBeEnabled();
  await expect(page.getByTestId("flight-detail")).toContainText("Flight 2:");
  await expect(page.locator(".flight-charts canvas")).toHaveCount(3);
  await expect(page.locator("[data-flight-title='1']")).toContainText("Axial acceleration");
  // Only downloaded rows have a View button; it brings that flight back.
  await expect(page.getByRole("button", { name: "View #1" })).toHaveCount(0);
  await rows.nth(1).click();
  await page.getByRole("button", { name: "Download", exact: true }).click();
  await expect(page.getByTestId("flight-detail")).toContainText("Flight 1:", { timeout: 30_000 });
  await page.getByRole("button", { name: "View #2" }).click();
  await expect(page.getByTestId("flight-detail")).toContainText("Flight 2:");
  // The Map tab draws the viewed flight's GPS track.
  // On the bench, the Map tab draws the viewed flight's GPS track.
  await tab(page, "Map");
  await expect(page.getByTestId("map-track")).toHaveText("Track: the flight open on the Flights tab");
  await expect(page.getByTestId("map-summary")).toHaveText(/^\d+ fixes · highest [\d,]+ m MSL, [1-9][\d,]* m above the first fix · now \d+ m from it$/);
});

test("config: save to flash", async ({ page }) => {
  await connect(page);
  await tab(page, "Config");
  const sf = page.getByLabel("Spreading factor", { exact: true });
  await expect(sf).toBeEnabled();
  // SF8: at the default 500 kHz and 100 ms telemetry interval, SF10's frame
  // (~165 ms) would not fit and Save would be refused.
  await sf.selectOption({ label: "SF8" });
  const freq = page.getByLabel("Frequency", { exact: true });
  await freq.fill("903.5");
  await expect(page.locator("tr", { has: freq })).toHaveClass(/differs/);
  await page.getByRole("button", { name: "Save to flash" }).click();
  await expect(page.getByTestId("config-banner")).toHaveText(/^Saved\./);
  // The board now runs what was sent: no value repeated, a quiet tick.
  await expect(page.locator("tr", { has: freq }).locator(".board")).toHaveText("✓");
  await expect(page.locator("tr.differs")).toHaveCount(0);
});

test("config: a bad value disables Apply, and typing is not overwritten", async ({ page }) => {
  await connect(page);
  await tab(page, "Config");
  const apply = page.getByRole("button", { name: "Apply to board" });
  await expect(apply).toBeEnabled();
  const hb = page.getByLabel("Telemetry interval (armed / in flight)", { exact: true });
  await hb.pressSequentially("x", { delay: 30 }); // "100x" style garbage, typed key by key
  await expect(apply).toBeDisabled();
  await expect(page.getByRole("button", { name: "Save to flash" })).toBeDisabled();
  await expect(page.getByTestId("checks")).toContainText("not a whole number");
  await hb.fill("");
  await hb.pressSequentially("750", { delay: 15 });
  await expect(hb).toHaveValue("750");
  await expect(apply).toBeEnabled();
  // A signal hanging over the band edge.
  await page.getByLabel("Frequency", { exact: true }).fill("927.99");
  await expect(apply).toBeDisabled();
  await expect(page.getByTestId("checks")).toContainText("outside the 902-928 MHz band");
});

test("wipe needs the word", async ({ page }) => {
  await connect(page);
  await tab(page, "Flights");
  await expect(page.locator("table.flights tbody tr")).toHaveCount(2);
  await page.getByRole("button", { name: "Wipe card…" }).click();
  const dialog = page.getByRole("dialog", { name: "Wipe card" });
  await expect(dialog).toContainText("NOT been downloaded");
  const wipe = dialog.getByRole("button", { name: "Wipe" });
  await expect(wipe).toBeDisabled();
  await dialog.getByRole("textbox").fill("WIPE");
  await wipe.click();
  await expect(page.locator("table.flights tbody tr")).toHaveText(["No flights listed."]);
});

test("hovering a ? shows its help", async ({ page }) => {
  await connect(page);
  await tab(page, "Config");
  const help = page.locator("tr", { has: page.getByLabel("Spreading factor", { exact: true }) }).locator(".help");
  const text = await help.getAttribute("data-tip");
  expect(text?.length).toBeGreaterThan(10);
  const tip = page.getByRole("tooltip");
  await expect(tip).not.toHaveClass(/show/);
  await help.hover();
  await expect(tip).toHaveClass(/show/);
  await expect(tip).toHaveText(text!);
  await expect(tip).toHaveCSS("opacity", "1");
  await page.mouse.move(0, 0);
  await expect(tip).not.toHaveClass(/show/);
});

test("pausing leaves a gap, not a line across it", async ({ page }) => {
  await connect(page);
  await tab(page, "Live");
  // Accel's z values, null where the chart breaks.
  const z = () => page.evaluate(() => (window as any).live.charts[0].y[2] as (number | null)[]);
  await expect.poll(async () => (await z()).length).toBeGreaterThan(5);
  expect((await z()).includes(null)).toBe(false);
  await page.getByRole("button", { name: "Pause" }).click();
  await page.waitForTimeout(800);
  const before = (await z()).length;
  await page.getByRole("button", { name: "Resume" }).click();
  await expect.poll(async () => (await z()).length).toBeGreaterThan(before + 3);
  const after = await z();
  expect(after.indexOf(null)).toBe(before);
  expect(after.filter((v) => v === null)).toHaveLength(1);
});

test("a reconnect starts the charts afresh", async ({ page }) => {
  await connect(page);
  await tab(page, "Live");
  const x = () => page.evaluate(() => (window as any).live.charts[0].x as number[]);
  await expect.poll(async () => (await x()).at(-1) ?? 0).toBeGreaterThan(2);
  await page.getByRole("button", { name: "Disconnect" }).click();
  // Not connected: the Live tab goes (a mode without a board), and comes back.
  await expect(page.getByTestId("mode")).toHaveText("Not connected");
  expect(await tabNames(page)).toEqual(["Status", "Flights", "Map"]);
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByRole("status")).toHaveText("firmware simulated");
  await tab(page, "Live");
  await expect(page.locator(".live-charts .u-over")).toHaveCount(5); // the same charts, moved back in
  await expect.poll(async () => (await x()).length).toBeGreaterThan(3);
  const xs = await x();
  expect(xs[0]).toBeLessThan(1.5); // the new link's own seconds, not the old ones
  expect(xs.every((t, i) => i === 0 || t > xs[i - 1])).toBe(true);
});

test("two ground stations: merged, the yagi arms, no Flights tab", async ({ page }) => {
  await page.goto("/?ws=5179");
  await page.getByLabel("Port").selectOption("sim://ground-monopole");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("status")).toHaveText("heltec monopole");
  // Ground mode: one Rocket tab (state, Arm, telemetry, GPS, stations), the map, the radio settings.
  await expect(page.getByTestId("mode")).toHaveText("Ground station: rocket over radio");
  await expect.poll(() => tabNames(page)).toEqual(["Rocket", "Map", "Config"]);
  await expect(page.getByTestId("rocket")).toBeVisible(); // the mode's first tab, with no click
  await expect(page.getByRole("button", { name: /^Self-test/ })).toHaveCount(0);
  await expect(page.getByTestId("live-note")).toContainText("Telemetry starts when the rocket is armed");
  const stations = page.getByTestId("stations");
  // Alone, the monopole arms.
  await expect(page.getByTestId("arm-via")).toHaveText("Arm and Abort go out on the monopole station");
  await expect(page.getByRole("button", { name: "Arm", exact: true })).toBeEnabled();

  await stations.getByLabel("Second station").selectOption("sim://ground-yagi");
  await stations.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByTestId("arm-via")).toHaveText("Arm and Abort go out on the yagi station");
  await expect(stations.locator("tbody tr")).toHaveCount(2);
  await expect(stations.locator("tbody tr td:first-child", { hasText: /^yagi/ })).toContainText("arms");
  await expect(stations.locator("tbody tr td:first-child", { hasText: /^monopole/ })).not.toContainText("arms");
  await expect(page.getByTestId("merged")).toContainText("frames from the rocket");

  await page.getByRole("button", { name: "Arm", exact: true }).click();
  await page.getByRole("button", { name: "Confirm: arm the rocket" }).click();
  await expect(page.getByTestId("ground-command")).toContainText("Armed (the rocket confirmed it)");
  await expect(page.locator(".topbar .chip")).toHaveText(/^Rocket (ARMED|LAUNCHED)$/);
  // The telemetry draws the charts on the Rocket tab; a run of it is one log row.
  await expect.poll(() => page.evaluate(() => document.querySelectorAll("[data-testid=rocket] .live-charts .u-over").length)).toBe(5);
  await expect(page.locator(".ground-log tbody tr").first()).toContainText(/Telemetry ×\d+/);
  // The monopole heard the yagi's Arm: logged as ours.
  await expect(page.locator(".ground-log tbody tr", { hasText: "Arm (ours)" }).first()).toBeVisible();
  // Arming started a recording that is written to a file as it goes: Stop
  // closes it, and it is saved with no button to press.
  const rec = page.getByTestId("recording-text");
  await expect(rec).toHaveText(/^Recording: \d+ samples/);
  await expect(rec).toHaveAttribute("data-tip", /Flight data \d{4}-\d{2}-\d{2} \d{6}\.csv as it records$/);
  await page.getByTestId("recording").getByRole("button", { name: "Stop" }).click();
  await expect(rec).toHaveText(/^Saved \d+ samples, [\d.]+ s$/);
  await expect(page.getByTestId("recording").getByRole("button", { name: "Save a copy" })).toBeVisible();
});

test("map: the ground track without a map pack, flat and in 3D", async ({ page }) => {
  await page.goto("/?ws=5179");
  await page.getByLabel("Port").selectOption("sim://ground-yagi");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByTestId("rocket")).toBeVisible();
  await page.getByRole("button", { name: "Arm", exact: true }).click();
  await page.getByRole("button", { name: "Confirm: arm the rocket" }).click();
  await expect(page.getByTestId("ground-command")).toContainText("Armed (the rocket confirmed it)");

  await tab(page, "Map");
  // The test backend's flights folder has no Maps: the grid, and how to make a pack.
  await expect(page.getByText("No map packs installed")).toBeVisible();
  await expect(page.getByLabel("Map pack")).toHaveValue("none");
  // 5 s on the pad, then it flies; the summary counts the fixes and the climb.
  await expect(page.getByTestId("map-summary")).toHaveText(/^\d+ fixes · highest .* m MSL, [1-9][\d,]{2,} m above the first fix/, { timeout: 30_000 });
  const camera = () =>
    page.evaluate(() => {
      const m = (window as unknown as { trackMap: { maplibre: import("maplibre-gl").Map } }).trackMap.maplibre;
      const track = m.getSource("track") as import("maplibre-gl").GeoJSONSource;
      return { pitch: m.getPitch(), three: m.getLayoutProperty("track-3d", "visibility"), loaded: !!track };
    });
  await expect.poll(camera).toMatchObject({ pitch: 0, three: "none", loaded: true });

  await page.getByRole("button", { name: "3D", exact: true }).click();
  await expect.poll(camera).toMatchObject({ pitch: 60, three: "visible" });
  await expect(page.getByText("3D without terrain")).toBeVisible();
  await page.getByRole("button", { name: "2D", exact: true }).click();
  await expect.poll(camera).toMatchObject({ pitch: 0, three: "none" });

  // Beside the red dot, the newest fix's coordinates and height, kept current.
  const label = page.getByTestId("now-label");
  const latest = () =>
    page.evaluate(() => (window as unknown as { trackMap: { latest: { lat: number; lon: number } | null } }).trackMap.latest);
  await expect(label).toBeVisible();
  await expect
    .poll(async () => {
      const p = await latest();
      const text = (await label.textContent()) ?? "";
      return p !== null && text.includes(`${p.lat.toFixed(6)}, ${p.lon.toFixed(6)}`);
    })
    .toBe(true);
  await expect(label).toContainText(/m MSL · [+-][\d.]+ m above the first fix/);

  // The ground station's set position is its own marker.
  await expect(page.locator(".station-pin")).toHaveCount(0);
  await tab(page, "Rocket");
  await page.getByRole("button", { name: "Use rocket's fix" }).click();
  await tab(page, "Map");
  await expect(page.locator(".station-pin")).toHaveCount(1);
  await expect(page.locator(".station-pin")).toContainText("Ground station");
});

test("Abort: two clicks, a confirm that expires, and it ends a retrying Arm", async ({ page }) => {
  await page.goto("/?ws=5179");
  await page.getByLabel("Port").selectOption("sim://ground-yagi");
  await page.getByRole("button", { name: "Connect" }).click();
  await expect(page.locator(".topbar .chip")).toHaveText("Rocket IDLE", { timeout: 15_000 });
  const arm = page.getByRole("button", { name: "Arm", exact: true });
  const abort = page.getByRole("button", { name: "Abort", exact: true });
  const confirmAbort = page.getByRole("button", { name: "Confirm: abort" });
  const said = page.getByTestId("ground-command");
  // One click sends nothing, and the confirm goes away on its own.
  await abort.click();
  await expect(confirmAbort).toBeVisible();
  await expect(confirmAbort).toHaveCount(0, { timeout: 7_000 });
  await expect(said).toHaveCount(0);

  await arm.click();
  await page.getByRole("button", { name: "Confirm: arm the rocket" }).click();
  await expect(said).toContainText("Arm: try 1");
  await expect(arm).toBeDisabled();
  // Never disabled by the Arm in progress. Asked now: click() alone would wait for it.
  expect(await abort.isEnabled()).toBe(true);
  await abort.click();
  await confirmAbort.click();
  await expect(said).toContainText("Abort: try");
  await expect(said).toContainText("Aborted (the rocket confirmed it)", { timeout: 15_000 });

  // A state change drops a waiting confirm: here, the rocket arming.
  await arm.click();
  await page.getByRole("button", { name: "Confirm: arm the rocket" }).click();
  await abort.click();
  await expect(page.locator(".topbar .chip")).toHaveText("Rocket ARMED", { timeout: 15_000 });
  expect(await confirmAbort.count()).toBe(0); // at once, before its 5 s are up
});
