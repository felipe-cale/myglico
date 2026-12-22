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

    // Patient view must NOT show the FHIR export button.
    const patUi = await browserSession("patientA");
    await patUi.authenticateWithApi();
    await patUi.page.goto(ROUTES.patientDetail(patient.patientId));
    await expect(patUi.page.getByRole("link", { name: tx("patientDetail.hero.downloadReport") })).toBeVisible();
    await expect(patUi.page.getByRole("button", { name: tx("fhirExport.action.button") })).toHaveCount(0);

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
    await dialog.press("Escape");
    await expect(dialog).toHaveCount(0);

    // Re-open: input must have been cleared.
    await fhirBtn.click();
    await expect(dialog).toBeVisible();
    await expect(input).toHaveValue("");

    // Submit with valid CPF but WITHOUT confirmation -> alert visible in viewport, focus + aria-invalid on checkbox
    const validCpf = makeCpf("529982247");
    await input.fill(validCpf);
    await submitBtn.click();

    const alert = dialog.getByRole("alert");
    const alertBox = await expectInViewport(alert, 844);
    const submitBoxAfter = await expectInViewport(submitBtn, 844);
    expect(alertBox.y + alertBox.height).toBeLessThanOrEqual(submitBoxAfter.y);
    await expect(checkbox).toHaveAttribute("aria-invalid", "true");
    await expect(checkbox).toBeFocused();

    // Invalid CPF -> sanitized error, focus + aria-invalid on textbox
    await input.fill("98765432101");
    await checkbox.check();
    await submitBtn.click();
    await expectInViewport(alert, 844);
    await expect(alert).not.toContainText("98765432101");
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(input).toBeFocused();

    // Valid CPF -> downloads myglico-fhir-*.json
    await input.fill(validCpf);
    await checkbox.check();
    const downloadPromise = docUi.page.waitForEvent("download");
    await submitBtn.click();
    const download = await downloadPromise;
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
    await dialog.getByRole("textbox").fill(validCns);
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
});
