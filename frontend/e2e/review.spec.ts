import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";

const backend = fileURLToPath(new URL("../../backend/", import.meta.url));
const original = "INT. PARKED VAN - MORNING";
const editedDescription = "Reviewed opening scene";
const editedExcerpt = "=1+1";
const inspectWorkbook = [
  "import json, sys",
  "from openpyxl import load_workbook",
  "with open(sys.argv[1], 'rb') as source:",
  "    sheet = load_workbook(source, read_only=True)['Camera Changes']",
  "    rows = sheet.iter_rows()",
  "    headers = [cell.value for cell in next(rows)]",
  "    first = dict(zip(headers, next(rows), strict=True))",
  "    print(json.dumps({",
  "        'description': first['Description'].value,",
  "        'original': first['Original excerpt'].value,",
  "        'reviewed': first['Reviewed excerpt'].value,",
  "        'reviewed_type': first['Reviewed excerpt'].data_type,",
  "    }))",
].join("\n");

test("reviews the sample, saves an edit, and exports the saved workbook", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Try sample" }).click();

  const firstRow = page.getByRole("button", { name: /Review change 1:/ });
  await expect(firstRow).toBeVisible({ timeout: 30_000 });
  await firstRow.click();
  const script = page.getByRole("region", { name: "Extracted script" });
  await expect(script.getByLabel("PDF page", { exact: true })).toHaveValue("1");
  await expect(script.locator("mark")).toHaveText(original);

  await page.getByRole("textbox", { name: "Description", exact: true }).fill(editedDescription);
  await page.getByRole("textbox", { name: "Reviewed excerpt", exact: true }).fill(editedExcerpt);
  const save = page.waitForResponse((response) => response.request().method() === "PATCH");
  await page.getByRole("button", { name: "Save changes" }).click();
  expect((await save).status()).toBe(200);

  await page.reload();
  const savedRow = page.getByRole("button", { name: /Review change 1: Reviewed opening scene/ });
  await expect(savedRow).toBeVisible();
  await savedRow.click();
  await expect(page.getByRole("textbox", { name: "Reviewed excerpt", exact: true })).toHaveValue(editedExcerpt);

  const pendingDownload = page.waitForEvent("download");
  await page.getByRole("link", { name: "Download Excel" }).click();
  const download = await pendingDownload;
  expect(download.suggestedFilename()).toBe("camera-changes.xlsx");
  const path = await download.path();
  if (!path) throw new Error("Excel download did not produce a file.");
  const snapshot = JSON.parse(
    execFileSync("uv", ["run", "--locked", "python", "-c", inspectWorkbook, path], {
      cwd: backend,
      encoding: "utf8",
    }),
  );
  expect(snapshot).toEqual({
    description: editedDescription,
    original,
    reviewed: editedExcerpt,
    reviewed_type: "s",
  });

  const jobId = await page.evaluate(() => sessionStorage.getItem("artists-equity.workspace"));
  const job = await (await page.request.get("/api/jobs/" + jobId)).json();
  const editingPath = "/api/jobs/" + jobId + "/changes/" + job.rows[0].row_id;
  await page.getByRole("textbox", { name: "Description", exact: true }).fill("Unsaved local edit");
  const otherSave = await page.request.patch(editingPath, {
    data: {
      expected_revision: job.revision,
      description: editedDescription,
      reviewed_excerpt: "A newer excerpt from another editor",
    },
  });
  expect(otherSave.status()).toBe(200);
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Reset edits to load the latest saved row", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Save changes" })).toBeDisabled();
  await page.getByRole("button", { name: "Reset edits" }).click();
  await expect(page.getByRole("textbox", { name: "Reviewed excerpt", exact: true }))
    .toHaveValue("A newer excerpt from another editor");

  await page.getByRole("button", { name: "Clear script" }).click();
  await expect(page.getByRole("button", { name: "Try sample" })).toBeVisible();
});

test("uploads another PDF and shows its text without mock suggestions", async ({ page }) => {
  await page.goto("/");
  const fixture = fileURLToPath(
    new URL("../../backend/tests/fixtures/synthetic/prose.pdf", import.meta.url),
  );
  await page.getByLabel("Screenplay PDF").setInputFiles(fixture);
  await page.getByRole("button", { name: "Upload PDF" }).click();

  await expect(page.getByText("Demo suggestions are available", { exact: false }))
    .toBeVisible({ timeout: 30_000 });
  const script = page.getByRole("region", { name: "Extracted script" });
  await expect(script.getByText("Morning light fills the parked van.")).toBeVisible();
  await expect(page.getByRole("button", { name: /Review change / })).toHaveCount(0);

  const jobId = await page.evaluate(() => sessionStorage.getItem("artists-equity.workspace"));
  expect((await page.request.delete("/api/jobs/" + jobId)).status()).toBe(204);
  await page.getByRole("link", { name: "Download Excel" }).click();
  await expect(page.getByRole("alert")).toHaveText("This script workspace is unavailable.");
  await expect(page).toHaveURL("/");

  await page.getByRole("button", { name: "Clear script" }).click();
  await expect(page.getByRole("button", { name: "Try sample" })).toBeVisible();
});
