// Synthetic sample data for previewing the UI in a browser (index.html?mock).
// Not used by the app itself.
(function () {
  const day = (d) => d.toISOString().slice(0, 10);
  const today = new Date(); today.setHours(12, 0, 0, 0);
  const daily = [];
  for (let i = 64; i >= 1; i--) {
    const d = new Date(today); d.setDate(d.getDate() - i);
    const weekend = d.getDay() === 0 || d.getDay() === 6;
    const kwh = 14 + 5 * Math.sin(i / 6) + (weekend ? 4 : 0) + ((i * 7919) % 13) / 4;
    daily.push({ date: day(d), kwh: Math.round(kwh * 100) / 100, estimated: i === 3 || i === 4 });
  }
  const bills = [];
  for (let k = 17; k >= 0; k--) {
    const d = new Date(today); d.setDate(d.getDate() - 40 - k * 63);
    const kwh = 1000 + 250 * Math.sin(k / 2.5) + ((k * 31) % 7) * 20;
    const ec = kwh * (0.32 + (k < 6 ? 0.03 : 0)), oc = 55 + (k % 3) * 6;
    bills.push({ date: day(d), kwh: Math.round(kwh), energy_cost: +ec.toFixed(2), other_cost: +oc.toFixed(2),
      total: +(ec + oc).toFixed(2), days: 63, price: +(ec / kwh).toFixed(4) });
  }
  const avg = daily.slice(-30).reduce((s, r) => s + r.kwh, 0) / 30;
  const accounts = [{ label: "1234567", daily, daily_error: null, bills, rolling_avg: +avg.toFixed(2) }];
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  let signedIn = !location.search.includes("login");
  window.mockApi = {
    startup: async () => ({ saved_email: "", remembered: false, export_dir: "", auto_export: false }),
    login: async (e, p) => { await wait(400); if (p !== "pw") return { error: "T&TEC did not accept that email or password." }; return { need_code: true, email: e }; },
    submit_code: async (c) => { await wait(300); if (c !== "123456") return { error: "That code wasn't accepted. Check the latest email from T&TEC." }; signedIn = true; return { ok: true }; },
    load: async () => { await wait(500); return signedIn ? { accounts, fetched_at: new Date().toLocaleString("en-GB"), auto_exported_to: null } : { need_login: true }; },
    logout: async () => { signedIn = false; return { ok: true }; },
    export: async () => ({ path: "D:\\Energy\\TTEC" }),
    choose_folder: async () => ({ path: "D:\\Energy\\TTEC" }),
    set_auto_export: async () => ({ ok: true }),
    open_folder: async () => ({ ok: true }),
  };
})();
