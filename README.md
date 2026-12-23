# ttec-usage

See and export your **T&TEC** (Trinidad and Tobago Electricity Commission) energy usage, with a Windows desktop app and a command-line CSV exporter.

![T&TEC Usage dashboard in dark mode](docs/screenshots/dashboard-dark.png)

Both log in to the [T&TEC customer portal](https://portal.ttec.co.tt/) with your own account and download the data shown on the portal's **Energy Usage** page:

- **Daily usage**: kWh per day, flagged when the reading is estimated
- **Billing cycles**: kWh, energy cost, other costs, total cost and days of service for each bill
- **Raw JSON** of each response, which also has yearly usage, rate schedule and averages

Each run merges new rows into the existing CSVs, so you build up a history beyond the roughly 2 months the portal shows.

> **Unofficial.** This project is not affiliated with or endorsed by T&TEC. It uses the portal's internal API, which can change without notice. Use it only with your own account, and check T&TEC's terms of service.

## Desktop app

`ttec_app.py` is a Windows app with a sign-in screen and a usage dashboard built around your day-to-day usage:

- **Daily usage chart** (14 days, 30 days or all), with your average marked, your highest day labeled, and estimated reads in a lighter color. Above it: your latest read, the last 7 days compared with the week before, your daily average and your highest day.
- **By day of the week:** your average kWh on each weekday, with a note on how weekends compare with weekdays
- **This billing cycle:** kWh so far, the estimated energy charge, how far through the cycle you are, the kWh you're on pace for, and roughly when the next bill is due
- **Bill history**, switchable between cost (TTD) and usage (kWh), with the current cycle so far shown as a dashed bar. Hover over any bar for its breakdown.
- **Table view** under each chart
- **CSV export** to a folder you choose, on demand or automatically on every refresh

It follows your Windows light or dark mode.

| Light mode | Sign in |
|---|---|
| ![Dashboard in light mode](docs/screenshots/dashboard-light.png) | ![Sign-in screen](docs/screenshots/sign-in.png) |

*Screenshots show the built-in sample data (`--demo`), not a real account.*

### Run it

Either build a single `.exe`:

```powershell
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
```

This creates `dist\TTEC Usage.exe`, which you can copy anywhere and pin to Start or the taskbar. Or run it from source:

```powershell
pip install -r requirements-app.txt
python ttec_app.py
```

To look around with sample data and no sign-in, run `"TTEC Usage.exe" --demo`. Add `--debug` to open the developer tools.

The app uses the Microsoft Edge WebView2 runtime, which comes with Windows 10 and 11. Sign-in works the same as in the CLI: email and password, then a verification code if T&TEC asks for one. "Keep me signed in" stores your login in Windows Credential Manager.

When the app runs as an `.exe`, its settings and token are stored in `%LOCALAPPDATA%\TTEC Usage`. When you run it from source, they sit next to the scripts, shared with the CLI.

## Command-line exporter

### Requirements

- Windows (credentials are stored in Windows Credential Manager)
- Python 3.9+ (standard library only, nothing to install)
- A T&TEC portal account that signs in with **email and password**. Google, Apple and Microsoft sign-in are not supported.
- At least one linked account with Energy Usage available in the portal

### Setup

```powershell
git clone https://github.com/ShirvonB-Dev/ttec-usage.git
cd ttec-usage
python ttec_usage.py --setup
```

`--setup` asks for:

1. Your T&TEC email and password. It checks the login and then saves it to Windows Credential Manager, never to a file.
2. A verification code, if T&TEC sends one by email.
3. **The output folder** where the data should go. This can be a local folder, a mapped drive or a network share (`\\server\share\TTEC`). The script checks that it can write there before saving it.

### Usage

```powershell
python ttec_usage.py                         # export to your saved folder
python ttec_usage.py --out D:\Energy         # use a different folder for this run only
python ttec_usage.py --out D:\Energy --save-out   # change the saved folder
python ttec_usage.py --forget                # remove saved login, token and settings
python ttec_usage.py -v                      # verbose logging
```

The output folder is chosen in this order: `--out`, then the `TTEC_OUT` environment variable, then the folder saved by `--setup`.

### Output

```
<output folder>/
  accounts_latest.json        # your linked accounts as the portal returns them
  <account number>/
    daily_usage.csv           # date, date_human, kwh, estimated
    billing_cycles.csv        # bill_date, kwh, energy_cost, other_cost, total_cost, days_of_service
    raw/usage_<timestamp>.json
```

`accounts_latest.json` and the CSVs contain your account details. Keep the output folder private.

### Run it daily

Run `--setup` first, then create a scheduled task as your own Windows user:

```powershell
schtasks /Create /TN "TTEC Usage Export" /SC DAILY /ST 07:00 /TR "python C:\path\to\ttec_usage.py"
```

Scheduled runs reuse the saved token, so they don't need a verification code. If the token expires and T&TEC asks for a new code, the run stops with a message. Run the script once by hand to enter the code.

## How it works

1. `POST https://portal-api.ttec.co.tt/api/identity/login` returns a bearer token. The token is refreshed with `/identity/refresh` and cached in `.ttec_token.json` next to the script.
2. `GET /accounts` lists your linked accounts. Accounts with usage data have a `verifiedData.screamingPowerId`.
3. `POST https://ttec.screamingpower.ca/usage` with that ID returns the usage data. This is the third-party service the portal's usage charts use.

## Files that stay local

These are listed in `.gitignore` and should never be committed:

| File | Contents |
|------|----------|
| `.ttec_token.json` | Cached access and refresh token |
| `config.json` | Your saved output folder |

## License

MIT
