import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import path from "node:path";

// A scanned Bluepeak EOB where OCR runs the modifier into the quantity ("99213-2511"): the rules
// read 11 units on an office visit, the E/M units rule stops it, and a person fixes it here.
const DOC = path.resolve(import.meta.dirname, "../../data/generated/dev/dev-bluepeak-01-scan");
const truth = JSON.parse(readFileSync(`${DOC}.json`, "utf8")).eob;

const LINE_LABEL: Record<string, string> = {
  date_of_service: "Service date", cpt: "CPT", modifier: "Mod", units: "Units", billed: "Billed",
  allowed: "Allowed", deductible: "Deductible", coinsurance: "Coinsurance", copay: "Copay", paid: "Paid",
  adjustment_codes: "Codes",
};

test("a reviewer fixes an OCR misread and approves the EOB", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("Reviewer").fill("Playwright reviewer");
  await page.getByLabel("Upload EOB PDFs").setInputFiles(`${DOC}.pdf`);
  await expect(page.getByRole("status")).toContainText("1 of 1 uploaded");

  const row = page.getByRole("row", { name: /dev-bluepeak-01-scan\.pdf/ });
  await expect(row.getByText("Needs review")).toBeVisible({ timeout: 60_000 });
  await row.getByRole("button", { name: "dev-bluepeak-01-scan.pdf" }).click();

  const review = page.getByRole("region", { name: "Review" });
  const alert = review.getByRole("alert");
  await expect(alert).toContainText("Fails");
  const flagged = await alert.locator("code").allInnerTexts();
  expect(flagged.length).toBeGreaterThan(0);

  // Correct each flagged field from the source document (here: the truth file).
  for (const field of flagged) {
    const m = field.match(/^lines\[(\d+)\]\.(\w+)$/);
    expect(m, `unexpected flagged field ${field}`).not.toBeNull();
    const [, i, key] = m!;
    const value = truth.lines[Number(i)][key];
    await review.getByLabel(`Line ${Number(i) + 1} ${LINE_LABEL[key]}`).fill(String(value));
  }
  await review.getByLabel("Note for the audit log").fill("OCR merged the modifier and the quantity");
  await review.getByRole("button", { name: "Save and approve" }).click();

  await expect(review.getByRole("status")).toHaveText("Approved for posting.");
  await expect(row.getByText("Approved")).toBeVisible();
});

test("the policy assistant shows its sources and refuses what it cannot answer", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Policy assistant" }).click();
  const ask = page.getByRole("region", { name: "Policy assistant" });

  await ask.getByLabel(/Ask about payer rules/).fill("How long do we have to appeal a Northwind denial?");
  await ask.getByRole("button", { name: "Ask" }).click();
  await expect(ask.locator("ol li").first()).toContainText("Northwind Health Plan");

  await ask.getByLabel(/Ask about payer rules/).fill("What is the dress code for the office?");
  await ask.getByRole("button", { name: "Ask" }).click();
  await expect(ask.getByText("The policy library doesn't cover this.")).toBeVisible();
});
