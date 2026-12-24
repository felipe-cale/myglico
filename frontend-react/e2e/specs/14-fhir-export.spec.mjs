import { expect, linkActive, test } from "../fixtures/test-fixtures.mjs";
import { ROUTES } from "../fixtures/routes.mjs";
import { tx } from "../fixtures/i18n.mjs";
import * as api from "../fixtures/api.mjs";

function makeCpf(nineDigits) {
  let d1 = (nineDigits.split("").reduce((acc, ch, i) => acc + Number(ch) * (10 - i), 0) * 10) % 11;
  if (d1 === 10) d1 = 0;
  const ten = `${nineDigits}${d1}`;
  let d2 = (ten.split("").reduce((acc, ch, i) => acc + Number(ch) * (11 - i), 0) * 10) % 11;
  if (d2 === 10) d2 = 0;
  return `${ten}${d2}`;
}

function makeCnsCadsus(fourteenDigits) {
  const partial = fourteenDigits.split("").reduce((acc, ch, i) => acc + Number(ch) * (15 - i), 0);
  const dv = (11 - (partial % 11)) % 11;
  return `${fourteenDigits}${dv}`;
}

async function expectInViewport(locator, viewportHeight) {
  await expect(locator).toBeVisible();
  const box = await locator.boundingBox();
  expect(box).not.toBeNull();
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.y + box.height).toBeLessThanOrEqual(viewportHeight);
  return box;
}

test.describe("Group 14 - FHIR clinical export", () => {
  test("CA-15 / CA-16 - mobile modal keeps confirmation and error in viewport with focus and aria-invalid", async ({ actor, browserSession }) => {
    const patient = await actor("patientA");
    const doctor = await actor("doctorA");
    await linkActive(patient, doctor);

    const today = new Date().toISOString().slice(0, 10);
    const added = await api.addGlucoseRecord(patient.request, patient.patientId, {
      measured_at: `${today}T10:15:00`,
      glucose_mg_dl: 124,
      context_label: "pre_breakfast"
    });
    expect(added.status).toBe(201);

    // Patient view shows patient FHIR button (not doctor button).
    const patUi = await browserSession("patientA");
    await patUi.authenticateWithApi();
    await patUi.page.goto(ROUTES.patientDetail(patient.patientId));
    await expect(patUi.page.getByRole("link", { name: tx("patientDetail.hero.downloadReport") })).toBeVisible();
    await expect(patUi.page.getByRole("button", { name: tx("fhirExport.action.button") })).toHaveCount(0);
    await expect(patUi.page.getByRole("button", { name: tx("fhirExport.action.patientButton") })).toBeVisible();

    // Doctor view on mobile (390x844)
    const docUi = await browserSession("doctorA");
    await docUi.authenticateWithApi();
    await docUi.page.setViewportSize({ width: 390, height: 844 });
    await docUi.page.goto(ROUTES.patientDetail(patient.patientId));

    const fhirBtn = docUi.page.getByRole("button", { name: tx("fhirExport.action.button") });
    await expect(fhirBtn).toBeVisible();
    await fhirBtn.click();

    const dialog = docUi.page.getByRole("dialog");
    await expect(dialog).toBeVisible();

    const input = dialog.getByRole("textbox");
    const checkbox = dialog.getByRole("checkbox");
    const submitBtn = dialog.getByRole("button", { name: tx("fhirExport.dialog.submit") });

    // Confirmation checkbox must be visible inside the 390x844 viewport without hidden overflow.
    const checkboxBox = await expectInViewport(checkbox, 844);
    const submitBox = await expectInViewport(submitBtn, 844);
    expect(checkboxBox.y + checkboxBox.height).toBeLessThanOrEqual(submitBox.y);

    // Escape clears input
    await input.fill("11111111111");
    await expect(input).toHaveValue("111.111.111-11");
    await dialog.press("Escape");
    await expect(dialog).toHaveCount(0);

    // Re-open: input must have been cleared.
    await fhirBtn.click();
    await expect(dialog).toBeVisible();
    await expect(input).toHaveValue("");

    // Excess digits and punctuation are truncated/masked to 11 CPF digits
    await input.fill("529.982.247-25999");
    await expect(input).toHaveValue("529.982.247-25");

    // Submit with valid CPF but WITHOUT confirmation -> alert visible in viewport, focus + aria-invalid on checkbox
    const validCpf = makeCpf("529982247");
    const maskedValidCpf = `${validCpf.slice(0, 3)}.${validCpf.slice(3, 6)}.${validCpf.slice(6, 9)}-${validCpf.slice(9)}`;
    await input.fill("");
    await input.pressSequentially(validCpf);
    await expect(input).toHaveValue(maskedValidCpf);
    await submitBtn.click();

    const alert = dialog.getByRole("alert");
    const alertBox = await expectInViewport(alert, 844);
    const submitBoxAfter = await expectInViewport(submitBtn, 844);
    expect(alertBox.y + alertBox.height).toBeLessThanOrEqual(submitBoxAfter.y);
    await expect(checkbox).toHaveAttribute("aria-invalid", "true");
    await expect(checkbox).toBeFocused();

    // Invalid CPF -> blocked client-side with sanitized error, focus + aria-invalid on textbox
    let csrfCalls = 0;
    let reportCalls = 0;
    let lastReportPayload = null;
    await docUi.page.route("**/api/patients/fhir-export/csrf", (route) => {
      csrfCalls += 1;
      return route.continue();
    });
    await docUi.page.route("**/api/patients/*/report.fhir.json", (route) => {
      reportCalls += 1;
      lastReportPayload = route.request().postDataJSON();
      return route.continue();
    });

    await input.fill("98765432101");
    await expect(input).toHaveValue("987.654.321-01");
    await checkbox.check();
    await submitBtn.click();
    await expectInViewport(alert, 844);
    await expect(alert).not.toContainText("98765432101");
    await expect(alert).not.toContainText("987.654.321-01");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(input).toBeFocused();
    expect(csrfCalls).toBe(0);
    expect(reportCalls).toBe(0);

    // Caret stability around CPF separators and non-digit insertion in the middle
    await input.fill("52998224725");
    await expect(input).toHaveValue("529.982.247-25");
    await input.evaluate((el) => el.setSelectionRange(4, 4));
    await input.press("Backspace");
    await expect(input).toHaveValue("529.822.472-5");
    expect(await input.evaluate((el) => el.selectionStart)).toBe(2);

    await input.evaluate((el) => el.setSelectionRange(3, 3));
    await input.press("Delete");
    await expect(input).toHaveValue("529.224.725");
    expect(await input.evaluate((el) => el.selectionStart)).toBe(3);

    await input.press("a");
    await expect(input).toHaveValue("529.224.725");
    expect(await input.evaluate((el) => el.selectionStart)).toBe(3);

    // Switching to CNS clears value, pending caret, and identifier error; invalid CNS is blocked client-side
    await dialog.getByRole("radio", { name: tx("fhirExport.dialog.typeCns") }).click({ force: true });
    await expect(input).toHaveValue("");
    await expect(alert).toHaveCount(0);

    await input.fill("700000000000006999");
    await expect(input).toHaveValue("700 0000 0000 0006");
    await submitBtn.click();
    await expectInViewport(alert, 844);
    await expect(alert).not.toContainText("700000000000006999");
    await expect(alert).not.toContainText("700000000000006");
    await expect(alert).not.toContainText("700 0000 0000 0006");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(input).toBeFocused();
    expect(csrfCalls).toBe(0);
    expect(reportCalls).toBe(0);

    // Caret stability around CNS space separator and non-digit insertion in the middle
    await input.evaluate((el) => el.setSelectionRange(4, 4));
    await input.press("Backspace");
    await expect(input).toHaveValue("700 0000 0000 006");
    expect(await input.evaluate((el) => el.selectionStart)).toBe(2);

    await input.evaluate((el) => el.setSelectionRange(3, 3));
    await input.press("Delete");
    await expect(input).toHaveValue("700 0000 0000 06");
    expect(await input.evaluate((el) => el.selectionStart)).toBe(3);

    await input.press("x");
    await expect(input).toHaveValue("700 0000 0000 06");
    expect(await input.evaluate((el) => el.selectionStart)).toBe(3);

    // Switch back to CPF -> valid CPF downloads myglico-fhir-*.json with normalized digits
    await dialog.getByRole("radio", { name: tx("fhirExport.dialog.typeCpf") }).click({ force: true });
    await expect(input).toHaveValue("");
    await input.fill(validCpf);
    await expect(input).toHaveValue(maskedValidCpf);
    await checkbox.check();
    const downloadPromise = docUi.page.waitForEvent("download");
    await submitBtn.click();
    const download = await downloadPromise;
    expect(reportCalls).toBe(1);
    expect(lastReportPayload).not.toBeNull();
    expect(lastReportPayload.identifier_value).toMatch(/^\d+$/);
    expect(lastReportPayload.identifier_value).toBe(validCpf);
    expect(download.suggestedFilename()).toMatch(/^myglico-fhir-\d{4}-\d{2}-\d{2}-\d{4}-\d{2}-\d{2}\.json$/);

    const stream = await download.createReadStream();
    const chunks = [];
    for await (const chunk of stream) chunks.push(chunk);
    const jsonText = Buffer.concat(chunks).toString("utf-8");
    const bundle = JSON.parse(jsonText);
    expect(bundle.resourceType).toBe("Bundle");
    expect(bundle.type).toBe("collection");
    expect(bundle.entry[0].resource.identifier[0].value).toBe(validCpf);
    expect(jsonText.split(validCpf).length - 1).toBe(1);
  });

  test("CA-02 / web - doctor exports CNS (temp) from Glico PDF card", async ({ actor, browserSession }) => {
    const patient = await actor("patientA");
    const doctor = await actor("doctorA");
    await linkActive(patient, doctor);

    const yesterday = new Date(Date.now() - 86400000).toISOString().slice(0, 10);
    const added = await api.addGlucoseRecord(patient.request, patient.patientId, {
      measured_at: `${yesterday}T09:00:00`,
      glucose_mg_dl: 118,
      context_label: "pre_breakfast"
    });
    expect(added.status).toBe(201);

    const docUi = await browserSession("doctorA");
    await docUi.authenticateWithApi();
    await docUi.page.setViewportSize({ width: 1280, height: 800 });
    await docUi.page.goto("/glico");

    await docUi.page.getByRole("button", { name: tx("glicoAssistant.selectPatient") }).click();
    await docUi.page.getByRole("option", { name: patient.profile?.display_name || "Paciente A (E2E)" }).click();

    await docUi.page.getByRole("button", { name: tx("glicoAssistant.chips.reportMonths_one", "pt-BR", { count: 1 }) }).click();
    const fhirBtn = docUi.page.getByRole("button", { name: tx("fhirExport.action.button") });
    await expect(fhirBtn).toBeVisible();
    await fhirBtn.click();

    const dialog = docUi.page.getByRole("dialog");
    await expect(dialog).toBeVisible();

    await dialog.getByRole("radio", { name: tx("fhirExport.dialog.typeCns") }).click({ force: true });
    await dialog.getByRole("radio", { name: tx("fhirExport.dialog.cnsTemp") }).click({ force: true });

    const validCns = makeCnsCadsus("70000000000002");
    const groupedCns = `${validCns.slice(0, 3)} ${validCns.slice(3, 7)} ${validCns.slice(7, 11)} ${validCns.slice(11)}`;
    const cnsInput = dialog.getByRole("textbox");
    await cnsInput.fill(validCns);
    await expect(cnsInput).toHaveValue(groupedCns);
    await dialog.getByRole("checkbox").check();

    const downloadPromise = docUi.page.waitForEvent("download");
    await dialog.getByRole("button", { name: tx("fhirExport.dialog.submit") }).click();
    const download = await downloadPromise;

    const stream = await download.createReadStream();
    const chunks = [];
    for await (const chunk of stream) chunks.push(chunk);
    const bundle = JSON.parse(Buffer.concat(chunks).toString("utf-8"));
    expect(bundle.entry[0].resource.identifier[0].system).toBe("https://saude.gov.br/fhir/sid/cns");
    expect(bundle.entry[0].resource.identifier[0].use).toBe("temp");
    expect(bundle.entry[0].resource.identifier[0].value).toBe(validCns);
  });

  test("patient exports own data from Minhas leituras and Glico PDF card", async ({ actor, browserSession }) => {
    const patient = await actor("patientA");

    const yesterday = new Date(Date.now() - 86400000).toISOString().slice(0, 10);
    const added = await api.addGlucoseRecord(patient.request, patient.patientId, {
      measured_at: `${yesterday}T08:30:00`,
      glucose_mg_dl: 112,
      context_label: "pre_breakfast"
    });
    expect(added.status).toBe(201);

    const patUi = await browserSession("patientA");
    await patUi.authenticateWithApi();
    await patUi.page.setViewportSize({ width: 1280, height: 800 });
    await patUi.page.goto(ROUTES.patientDetail(patient.patientId));

    const detailBtn = patUi.page.getByRole("button", { name: tx("fhirExport.action.patientButton") });
    await expect(detailBtn).toBeVisible();
    await detailBtn.click();

    const dialog = patUi.page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("heading", { name: tx("fhirExport.dialog.patientTitle") })).toBeVisible();
    await expect(dialog.getByText(tx("fhirExport.dialog.patientLabel"))).toHaveCount(0);

    const validCpf = makeCpf("529982247");
    await dialog.getByRole("textbox").fill(validCpf);
    await dialog.getByRole("checkbox").check();

    const downloadPromise1 = patUi.page.waitForEvent("download");
    await dialog.getByRole("button", { name: tx("fhirExport.dialog.patientSubmit") }).click();
    const download1 = await downloadPromise1;
    expect(download1.suggestedFilename()).toMatch(/^myglico-fhir-\d{4}-\d{2}-\d{2}-\d{4}-\d{2}-\d{2}\.json$/);

    // Glico PDF card on mobile viewport
    await patUi.page.setViewportSize({ width: 390, height: 844 });
    await patUi.page.goto("/glico");
    await patUi.page.getByRole("button", { name: tx("glicoAssistant.chips.reportMonths_one", "pt-BR", { count: 1 }) }).click();
    const glicoFhirBtn = patUi.page.getByRole("button", { name: tx("fhirExport.action.patientButton") });
    await expect(glicoFhirBtn).toBeVisible();
    await glicoFhirBtn.click();

    const glicoDialog = patUi.page.getByRole("dialog");
    await expect(glicoDialog).toBeVisible();
    await glicoDialog.getByRole("textbox").fill(validCpf);
    await glicoDialog.getByRole("checkbox").check();
    const downloadPromise2 = patUi.page.waitForEvent("download");
    await glicoDialog.getByRole("button", { name: tx("fhirExport.dialog.patientSubmit") }).click();
    const download2 = await downloadPromise2;
    expect(download2.suggestedFilename()).toMatch(/^myglico-fhir-\d{4}-\d{2}-\d{2}-\d{4}-\d{2}-\d{2}\.json$/);
  });
});
