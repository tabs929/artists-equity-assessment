import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { expect, test, type Page } from "@playwright/test";

const backend = fileURLToPath(new URL("../../backend/", import.meta.url));
const prosePDF = fileURLToPath(new URL("../../backend/tests/fixtures/synthetic/prose.pdf", import.meta.url));
const original = "INT. PARKED VAN - MORNING";
const editedDescription = "Reviewed opening scene <em>literal text</em>";
const inspectWorkbook = [
  "import json, sys",
  "from openpyxl import load_workbook",
  "with open(sys.argv[1], 'rb') as source:",
  "    workbook = load_workbook(source, read_only=True)",
  "    screenplay = workbook['Screenplay'].values",
  "    changes = workbook['Camera Changes'].values",
  "    header = next(changes)",
  "    print(json.dumps({'sheets': workbook.sheetnames, 'headers': next(screenplay), 'first': next(screenplay), 'change': next(changes)[header.index('Description')]}))",
].join("\n");

test("reviews the sample and exports the saved change and original screenplay", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Try sample" }).click();

  const firstRow = page.getByRole("button", { name: /Review change 1:/ });
  await expect(firstRow).toBeVisible({ timeout: 30_000 });
  await firstRow.click();
  const script = page.getByRole("region", { name: "Screenplay" });
  await expect(script.getByLabel("PDF page", { exact: true })).toHaveValue("1");
  await expect(script.locator("mark")).toHaveText(original);

  await page.getByRole("textbox", { name: "Camera change", exact: true }).fill(editedDescription);
  await expect(page.getByRole("button", { name: "Download Excel" })).toBeDisabled();
  const save = page.waitForResponse((response) => response.request().method() === "PATCH");
  await page.getByRole("button", { name: "Save changes" }).click();
  expect((await save).status()).toBe(200);

  await page.reload();
  const savedRow = page.getByRole("button", { name: /Review change 1: Reviewed opening scene/ });
  await expect(savedRow).toBeVisible();
  await expect(savedRow).toHaveText(editedDescription);
  await expect(savedRow.locator("em")).toHaveCount(0);
  await savedRow.click();
  await expect(page.getByRole("textbox", { name: "Camera change", exact: true })).toHaveValue(editedDescription);

  const pendingDownload = page.waitForEvent("download");
  await page.getByRole("link", { name: "Download Excel" }).click();
  const download = await pendingDownload;
  expect(download.suggestedFilename()).toBe("screenplay.xlsx");
  const path = await download.path();
  if (!path) throw new Error("Excel download did not produce a file.");
  const snapshot = JSON.parse(
    execFileSync("uv", ["run", "--locked", "python", "-c", inspectWorkbook, path], {
      cwd: backend,
      encoding: "utf8",
    }),
  );
  expect(snapshot).toEqual({
    sheets: ["Camera Changes", "Screenplay"],
    headers: ["S.No.", "PDF Page", "Script Line"],
    first: [1, 1, original],
    change: editedDescription,
  });

  const jobId = await page.evaluate(() => sessionStorage.getItem("artists-equity.workspace"));
  const job = await (await page.request.get("/api/jobs/" + jobId)).json();
  const editingPath = "/api/jobs/" + jobId + "/changes/" + job.rows[0].row_id;
  await page.getByRole("textbox", { name: "Camera change", exact: true }).fill("Unsaved local edit");
  const otherSave = await page.request.patch(editingPath, {
    data: {
      expected_revision: job.revision,
      description: "A newer camera change from another editor",
      reviewed_excerpt: job.rows[0].reviewed_excerpt ?? job.rows[0].original_excerpt ?? "",
    },
  });
  expect(otherSave.status()).toBe(200);
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Reset edits to load the latest saved row", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Save changes" })).toBeDisabled();
  await page.getByRole("button", { name: "Reset edits" }).click();
  await expect(page.getByRole("textbox", { name: "Camera change", exact: true }))
    .toHaveValue("A newer camera change from another editor");

  await page.getByRole("button", { name: "Clear script" }).click();
  await expect(page.getByRole("button", { name: "Try sample" })).toBeVisible();
});

test("corrects a passage and moves reviewed evidence without changing original evidence", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Try sample" }).click();
  const firstRow = page.getByRole("button", { name: /Review change 1:/ });
  await expect(firstRow).toBeVisible({ timeout: 30_000 });
  await firstRow.click();
  await page.getByText("Change details", { exact: true }).click();
  await page.getByLabel("Reviewer notes").fill("Check the revised heading.");
  await page.getByRole("button", { name: "Save and confirm" }).click();
  await expect(page.getByText("Changes saved.")).toBeVisible();

  const script = page.getByRole("region", { name: "Screenplay" });
  await script.getByRole("button", { name: /Correct passage, page 1: INT\. PARKED VAN/ }).click();
  await script.getByLabel("Corrected script text").fill("INT. 🚐 PARKED VAN - DAY");
  await expect(page.getByRole("button", { name: "Download Excel" })).toBeDisabled();
  await script.getByRole("button", { name: "Save correction" }).click();
  await expect(page.getByText("Script text saved.")).toBeVisible();
  await expect(firstRow.locator("xpath=ancestor::tr")).toContainText("Needs review");

  await script.getByRole("button", { name: /Move selected change here, page 1: INT\. PARKED VAN/ }).click();
  const passage = script.getByLabel("Evidence text");
  await passage.evaluate((input: HTMLTextAreaElement) => {
    const start = input.value.indexOf("PARKED VAN");
    input.setSelectionRange(start, start + "PARKED VAN".length);
  });
  await script.getByRole("button", { name: "Save new evidence" }).click();
  await expect(script.locator("mark")).toHaveText("PARKED VAN");

  const jobId = await page.evaluate(() => sessionStorage.getItem("artists-equity.workspace"));
  const job = await (await page.request.get("/api/jobs/" + jobId)).json();
  expect(job.rows[0]).toMatchObject({
    original_excerpt: original,
    reviewed_excerpt: "PARKED VAN",
    reviewer_notes: "Check the revised heading.",
    reviewed_spans: [{ block_id: job.blocks[0].block_id, text_revision: 1, start: 7, end: 17 }],
  });

  // A conflict refresh must never silently rebase an older row draft.
  await script.getByRole("button", { name: /Correct passage, page 1: INT\. PARKED VAN/ }).click();
  const rowPath = `/api/jobs/${jobId}/changes/${job.rows[0].row_id}`;
  const otherSave = await page.request.patch(rowPath, { data: {
    expected_revision: job.revision,
    description: "Saved in another tab",
    reviewed_excerpt: "PARKED VAN",
  } });
  expect(otherSave.status()).toBe(200);
  await script.getByLabel("Corrected script text").fill("Another local correction");
  await script.getByRole("button", { name: "Save correction" }).click();
  await expect(script.getByRole("alert")).toContainText("Cancel and reopen the passage");
  await expect(page.getByRole("button", { name: /Review change .*Saved in another tab/ })).toBeVisible();
  await script.getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText(/Reset edits to load the latest saved row/)).toBeVisible();
  const latest = await (await page.request.get(`/api/jobs/${jobId}`)).json();
  expect(latest.rows[0].description).toBe("Saved in another tab");
});

test("adds a camera change next to the script with one field and supports undo", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Try sample" }).click();
  const script = page.getByRole("region", { name: "Screenplay" });
  const addHere = script.getByRole("button", { name: /Add camera change here, page 1: INT\. PARKED VAN/ });
  await expect(addHere).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("columnheader")).toHaveText(["Page", "Camera change", "Status"]);

  await addHere.click();
  const form = script.getByRole("form", { name: "Add camera change" });
  const direction = form.getByRole("textbox", { name: "What should the camera do?" });
  await expect(form.getByRole("textbox")).toHaveCount(1);
  await expect(direction).toBeFocused();
  await expect(form.getByRole("button", { name: "Add change", exact: true })).toBeDisabled();
  await form.getByRole("button", { name: "Cancel", exact: true }).click();
  await expect(form).toHaveCount(0);
  await expect(addHere).toBeFocused();

  await addHere.click();
  await direction.fill("Open on a shared view of the van");
  await form.getByRole("button", { name: "Add change", exact: true }).click();

  const selected = page.getByRole("row").filter({ hasText: "Open on a shared view of the van" });
  await expect(selected).toContainText("Needs review");
  await expect(selected.getByRole("cell").first()).toHaveText("1");
  await expect(script.getByText("Camera change added.", { exact: true })).toBeVisible();
  await expect(form).toHaveCount(0);
  const editor = page.getByRole("region", { name: "Edit camera change" });
  await expect(editor).toHaveCount(0);
  await expect(addHere).toBeFocused();

  await selected.getByRole("button", { name: /Review change .*Open on a shared view of the van/ }).click();
  await expect(script.locator("mark")).toHaveText(original);
  await expect(editor.getByRole("textbox")).toHaveCount(1);
  await editor.getByRole("button", { name: "Save and confirm" }).click();
  await expect(selected).toContainText("Confirmed");
  const openingChange = page.getByRole("button", { name: /Review change 1:/ });
  const openingText = (await openingChange.textContent())?.trim() ?? "";
  await openingChange.click();
  await selected.getByRole("button", { name: /Remove change .*Open on a shared view of the van/ }).click();
  await expect(selected).toHaveCount(0);
  await expect(editor.getByRole("textbox", { name: "Camera change" })).toHaveValue(openingText);
  await page.getByRole("button", { name: "Undo removal" }).click();
  await expect(selected).toContainText("Confirmed");
  await expect(editor.getByRole("textbox", { name: "Camera change" })).toHaveValue(openingText);
  await page.getByLabel("Needs review only").check();
  await expect(selected).toHaveCount(0);
});

test("analyzes an uploaded PDF and handles an unavailable workspace", async ({ page }) => {
  await mockQwenConfig(page);
  // Forward the PDF to the real intake without making a paid model call.
  await page.route("**/api/jobs", (route) => {
    const headers = { ...route.request().headers() };
    delete headers["x-analyze-screenplay"];
    return route.continue({ headers });
  });

  await page.goto("/");
  await page.getByLabel("Screenplay PDF").setInputFiles(prosePDF);
  await page.getByRole("button", { name: "Analyze PDF" }).click();

  const script = page.getByRole("region", { name: "Screenplay" });
  await expect(script.getByText("Morning light fills the parked van.")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("button", { name: /Review change / })).toHaveCount(0);

  const jobId = await page.evaluate(() => sessionStorage.getItem("artists-equity.workspace"));
  expect((await page.request.delete("/api/jobs/" + jobId)).status()).toBe(204);
  await page.getByRole("link", { name: "Download Excel" }).click();
  await expect(page.getByRole("alert")).toHaveText("This script workspace is unavailable.");
  await expect(page).toHaveURL("/");

  await page.getByRole("button", { name: "Clear script" }).click();
  await expect(page.getByRole("button", { name: "Try sample" })).toBeVisible();
});

async function mockQwenConfig(page: Page, accessCodeRequired = false) {
  await page.route("**/api/detection-config", (route) =>
    route.fulfill({
      json: {
        live_enabled: true,
        live_ready: true,
        model: "qwen/qwen4-35b-a3b",
        access_code_required: accessCodeRequired,
      },
    }),
  );
}

test("Qwen4 analysis sends the invite code and explicit fresh-run choice", async ({ page }) => {
  await mockQwenConfig(page, true);
  await page.route("**/api/jobs", (route) =>
    route.fulfill({ status: 422, json: { message: "Test upload intercepted." } }),
  );

  await page.goto("/");
  const analyze = page.getByRole("button", { name: "Analyze PDF" });
  await expect(analyze).toBeDisabled();
  await expect(page.getByText(/Qwen4 analysis sends extracted text to OpenRouter/)).toBeVisible();
  await page.getByLabel("Screenplay PDF").setInputFiles(prosePDF);
  await expect(analyze).toBeDisabled();
  await page.getByLabel("Analysis access code").fill("synthetic-invite-code-for-tests");
  await page.getByText("Analysis settings", { exact: true }).click();
  await page.getByLabel("Start a new paid analysis if results already exist").check();
  const submitted = page.waitForResponse((response) =>
    response.url().endsWith("/api/jobs") && response.request().method() === "POST",
  );
  await analyze.click();
  const headers = (await submitted).request().headers();
  expect(headers["x-analyze-screenplay"]).toBe("true");
  expect(headers["x-analysis-access-code"]).toBe("synthetic-invite-code-for-tests");
  expect(headers["x-refresh-analysis"]).toBe("true");
  expect(headers["x-detection-profile"]).toBeUndefined();
});

test("the sample is available when PDF analysis is disabled", async ({ page }) => {
  await page.route("**/api/detection-config", (route) =>
    route.fulfill({ json: { live_enabled: false, live_ready: false } }),
  );
  await page.goto("/");
  await page.getByLabel("Screenplay PDF").setInputFiles(prosePDF);
  await expect(page.getByRole("button", { name: "Analyze PDF" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Try sample" })).toBeEnabled();
  await expect(page.getByText(/PDF analysis is unavailable/)).toBeVisible();
});

test("analysis opens the review smoothly and keeps only an actionable coverage notice", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await mockQwenConfig(page);
  const fixture = {
    job_id: "review-fixture",
    revision: 1,
    status: "detecting",
    total: 3,
    completed: 2,
    failed: 0,
    blocks: [{ block_id: "p163-b1", order: 0, page: 163, original_text: "Someone enters.", revision: 0 }],
    rows: [],
    detection_source: "openrouter",
    detection_summary: {
      model: "qwen/qwen4-35b-a3b",
      provider: "deepinfra/fp4",
      total_windows: 3,
      completed_windows: 2,
      failed_windows: 0,
      skipped_windows: 0,
      unreviewed_pages: [163, 164],
      reported_cost_usd: "0.38",
    },
  };
  let finished = false;
  await page.route(/\/api\/jobs(?:\/review-fixture)?$/, (route) => {
    if (route.request().method() === "POST") {
      return route.fulfill({ status: 202, json: { ...fixture, status: "queued", completed: 0 } });
    }
    return route.fulfill({
      json: finished ? { ...fixture, revision: 2, status: "partial", failed: 1 } : fixture,
    });
  });

  await page.goto("/");
  await page.getByLabel("Screenplay PDF").setInputFiles(prosePDF);
  await page.getByRole("button", { name: "Analyze PDF" }).click();
  const meter = page.getByRole("progressbar", { name: "Analysis progress" });
  await expect(page.getByText("Finding camera changes…", { exact: true })).toBeVisible();
  await expect(meter).toHaveAttribute("aria-valuenow", "77");
  await expect(page.getByText(/script windows analyzed/)).toHaveCount(0);

  finished = true;
  await expect(page.getByText("Opening your review…", { exact: true })).toBeVisible();
  await expect(meter).toHaveAttribute("aria-valuenow", "100");
  await expect(page.getByRole("region", { name: "Screenplay" })).toBeVisible();
  await expect(meter).toHaveCount(0);
  await expect(page.getByText(/OpenRouter reported cost/)).toHaveCount(0);
  const notice = page.getByRole("complementary", { name: "Pages to review" });
  await expect(notice.getByText("Some pages need review")).toBeVisible();
  await notice.getByText("Show affected pages").click();
  await expect(notice).toContainText("PDF pages 163–164");
  await notice.getByRole("button", { name: "Open first page" }).click();
  await expect(page.getByLabel("PDF page", { exact: true })).toHaveValue("163");
});
