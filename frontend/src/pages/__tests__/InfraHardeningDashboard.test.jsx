import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import InfraHardeningDashboard from "../InfraHardeningDashboard";

vi.mock("react-i18next", () => ({ useTranslation: () => ({ t: key => key }) }));
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
function setup(backup, sentry = {}) {
  const fetch = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ backup, observability: { sentry } }) });
  vi.stubGlobal("fetch", fetch);
  render(<InfraHardeningDashboard />);
  return fetch;
}
describe("Infrastructure recovery evidence", () => {
  it("refreshes metadata only and surfaces missing provider keys", async () => {
    const fetch = setup({ enabled: true, verification: { source: "atlas", verified: false } });
    const button = await screen.findByTestId("verify-backup-evidence-btn");
    fetch.mockResolvedValueOnce({ ok: false, json: async () => ({ detail: "Atlas snapshot doğrulama anahtarları sunucuda tanımlı değil." }) });
    fireEvent.click(button);
    expect(await screen.findByRole("status")).toHaveTextContent("anahtarları sunucuda tanımlı değil");
    expect(fetch.mock.calls[1][0]).toBe("/api/infra/backup/verify-evidence");
    expect(fetch.mock.calls[1][1].method).toBe("POST");
    expect(fetch.mock.calls.some(([url]) => url.includes("/trigger"))).toBe(false);
  });
  it("updates evidence only after the current provider verification succeeds", async () => {
    const fetch = setup({ enabled: true, verification: { source: "atlas", verified: false } });
    const button = await screen.findByTestId("verify-backup-evidence-btn");
    fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ attempt_verified: true, message: "Güncel snapshot kanıtı doğrulandı." }) });
    fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ backup: { enabled: true, verification: { source: "atlas", verified: true } } }) });
    fireEvent.click(button);
    expect(await screen.findByRole("status")).toHaveTextContent("Güncel snapshot kanıtı doğrulandı");
    expect(await screen.findByTestId("metric-backup")).toHaveTextContent("Doğrulandı");
  });
  it("does not present an enabled flag as verified backup or measured RPO", async () => {
    const fetch = setup({ enabled: true, rpo_target: "24 hours", rto_target: "4 hours",
      verification: { status: "enabled_unverified", verified: false, source: "local" } });
    expect(await screen.findByTestId("metric-backup")).toHaveTextContent("Kanıt yok");
    expect(screen.getByTestId("section-backup")).toHaveTextContent("RPO hedefi");
    expect(screen.getByTestId("section-backup")).toHaveTextContent("ölçülmüş kurtarma süresi değildir");
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][1].method).toBeUndefined();
  });
  it("shows verified Atlas evidence even when the local manager is disabled", async () => {
    setup({ enabled: false, verification: { status: "atlas_managed", verified: true, source: "atlas" } });
    expect(await screen.findByTestId("metric-backup")).toHaveTextContent("Doğrulandı");
    expect(screen.getByTestId("section-backup")).toHaveTextContent("Atlas");
  });
  it("distinguishes configured but failed Sentry initialization", async () => {
    setup({ enabled: false }, { dsn_configured: true, active: false,
      initialization_status: "failed", initialization_error_type: "ValueError" });
    expect(await screen.findByTestId("section-observability")).toHaveTextContent("Sentry başlatılamadı (ValueError)");
  });
  it("keeps unknown initialization unverified rather than claiming failure", async () => {
    setup({ enabled: false }, { active: false, dsn_configured: true });
    expect(await screen.findByTestId("section-observability")).toHaveTextContent("SDK başlangıcı doğrulanmadı");
    expect(screen.getByTestId("section-observability")).not.toHaveTextContent("başlatılamadı");
  });
  it("does not equate SDK initialization with verified delivery", async () => {
    setup({ enabled: false }, { active: true, dsn_configured: true, initialization_status: "initialized" });
    expect(await screen.findByTestId("section-observability")).toHaveTextContent("Uçtan uca alarm teslimi henüz doğrulanmadı");
  });
});
