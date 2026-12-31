# SMSSender Pro

**A desktop SMS sender that sends only through your own gateway accounts — with provider caps enforced, rotation, and honest delivery reporting.**

SMSSender Pro v1.3.0 by **Tetra Technology** is a single-file Python desktop app (Tkinter, standard library only — no pip installs). Add your own SMS gateway accounts (Twilio-style, Vonage/Nexmo-style, or generic HTTP JSON/form providers), import contacts, write a template, dry-run a campaign, and send — with per-account daily/monthly caps, a global daily cap, and a per-minute rate limit checked *before* every send.

> **Copyright © 2026 Tetra Technology.** Licensed under the [Apache License 2.0](LICENSE) — free to use, copy, modify, and distribute under its terms.

## Highlights

- **Your accounts only** — no SMS is ever sent without your own configured gateway credentials. There is no demo account and no built-in credential.
- **Honest delivery status** — an HTTP 2xx with a provider message id means **accepted by the gateway**; delivery stays **uncertain** unless a provider status / delivery receipt says otherwise. The app never invents a "delivered" status. A non-2xx is **failed** with the provider's message, except a 429 rate-limit, a 408 timeout, a 5xx, or a 3xx, which are transient or unparseable and reported **uncertain** (retryable — try again later, honouring `Retry-After` when the provider sends a valid one); a 5xx keeps the provider's detail. A timeout or network error is **uncertain** and is never silently retried as a new send. A provider response over 1 MB is reported **uncertain** instead of being read in full.
- **SMPP is config-only** — SMPP host/port/system ID/password can be stored and validated (port and TLS are editable in the account dialog), but the SMPP wire transport is not implemented, so an SMPP account refuses to send with a clear message. An SMPP send is never faked.
- **Caps enforced before sending** — per-account daily and monthly caps, a global daily cap, and a per-minute rate limit. The queue stops honestly at a cap with a named reason (e.g. `daily_cap: account 'Twilio' reached its daily cap of 100`), and every remaining recipient is recorded as skipped — none is left unaccounted for, including when a campaign is cancelled. Negative caps are refused instead of silently disabling the cap, and future-dated per-minute stamps (clock skew) no longer throttle sends. Closing the app mid-send waits for the in-flight send to finish (bounded by the HTTP timeout, with a failsafe) so its record is saved before the app exits. The per-minute window is persisted, so it survives restarts and applies across campaigns. The dry run is cap-aware — including the per-minute limit — and reports how many segments are sendable within the caps.
- **Rotation with failover** — round-robin across enabled HTTP accounts; a failed attempt moves to the next account for the next recipient. Disabled, unconfigured, SMPP-only, and capped-out accounts are skipped.
- **Selection by record, not by row** — sorting a table and then selecting a row acts on the record you can see (v1.1 fix: v1.0 used the visual row index against the unsorted list and could edit or delete the wrong record).
- **Corrupt data file recovery** — a corrupt or truncated data file no longer crashes the app at startup; it refuses with a named message and offers to restore from a backup or start fresh (v1.1). A file with the right shape but a wrong-typed value inside it (e.g. `"segments": "abc"`, a cap of `"lots"`) is refused the same way, with the bad value named (v1.2). Wrong-typed *string* fields (an account name of `123`, an int template) are refused the same way (v1.3), and a bad record that still reaches the campaign fails it honestly instead of hanging the UI at "Sending...". A schema version of 0, a negative rotation index, and a counts entry with a non-text account id are refused too. Restoring a backup applies its theme at once (v1.3).
- **Cancelling accounts for everyone** — cancelling a campaign (or closing the app) mid-send records every remaining recipient as skipped, so none is left unaccounted for (v1.2). Closing waits for the in-flight send to finish so its record is saved (v1.3).
- **Phone numbers** — E.164 validation and normalisation, optional default country code, invalid numbers refused with a named reason before any send attempt. Trunk-zero numbers are refused, not guessed — including a trunk zero after the country code (`+44 020...`, `+1 0123...`); genuine cases such as `+1 202...` and Italian `+39 02...` still validate (v1.3).
- **Message encoding** — GSM-7 vs UCS-2 detection, character/segment counting (160 GSM-7 / 70 UCS-2 single, 153 / 67 concatenated), shown before sending. UCS-2 is counted in UTF-16 code units, so an emoji counts as 2 (v1.3).
- **Contacts** — CSV import (`,` `;` and tab delimiters, phone column detected by header or by content), dedupe by normalised number, validation report. A CSV with a duplicate column header is refused, not silently imported with the wrong number (v1.3).
- **Templates** — `{first_name}` / `{last_name}` / custom fields, preview with a sample contact; a missing field is shown as `[missing]`, never silently blank. A message that would be only the fallback (`[missing]`) is refused, not sent (v1.3); a hyphenated placeholder such as `{first-name}` is reported as missing, since it is never substituted (v1.3).
- **Campaigns** — compose from a list + template, dry-run/preview (recipient count, segments, estimated cost in segments), queue with pause/resume/cancel, per-recipient status. A STOP added mid-campaign is honoured for the remaining recipients. Re-running a finished campaign warns that it re-sends to everyone, and the confirm shows the dry-run numbers (sendable / suppressed / segments). When `dry_run_default` is on (the default), Send shows the dry-run estimate first and only sends after you confirm it. A campaign with no sendable recipients is refused, not recorded "done" (v1.3).
- **Blacklist / suppression** — numbers list, import/export, and STOP opt-out handling: STOPs are added by hand or by CSV import (there is no inbound SMS receiver in the app, so it cannot receive a STOP by itself).
- **Reports** — per-campaign, per-account, per-day; formula-safe CSV export of the send log. Per-campaign counts are rendered, and per-account rows show the account name, not a raw id. An unknown status in a hand-edited log is shown as "other" instead of being counted silently (v1.3).
- **Secrets** — Windows DPAPI encryption via ctypes when on Windows; elsewhere credentials are stored obfuscated and the app says so plainly (obfuscation, not encryption, outside Windows DPAPI). All three secret fields — API key, API secret, SMPP password — are protected at rest (the API key is the Bearer token on a generic profile, so it is a secret too); secret fields are masked in dialogs and show blank on edit, a DPAPI failure that falls back to obfuscation warns instead of downgrading silently, and a legacy plain-text secret warns on load.
- **Light and dark themes** — complete palettes for both, tables that fit 900×600 with scrollbars only when the content needs them (no dead scrollbar tracks), one tooltip per tree. The log uses the dark status palette in Dark mode, restoring a Dark backup applies the theme at once, and the Dashboard checklist wraps to the window width so it stays readable at the 860px minimum (v1.3).
- **Local data, backup/restore** — everything lives in `smssender_data.json` next to the app; Dashboard/Settings back it up (rotating backups, keep 7). Atomic saves.

## Quick start (Windows)

1. Unzip the release into its own folder, e.g. `Documents\SMSSender\` — don't run the app from inside the zip.
2. Check Python: press `Win+R`, type `cmd`, run `py --version`. You need **Python 3.9+** from [python.org](https://www.python.org/downloads/) with "Add Python to PATH" ticked (not the Microsoft Store version — the python.org installer includes Tkinter).
3. Double-click `RUN.bat`, or run:

   ```bat
   py smssender-pro.py
   ```

4. Follow the Dashboard first-run checklist: **add a gateway account in Accounts** (your own credentials), import contacts, write a template, then dry-run a campaign before sending.

On macOS/Linux: `python3 smssender-pro.py` (Python 3.9+ with Tkinter).

Sample files to test with: [sample-contacts.csv](sample-contacts.csv) (fictional numbers only) and [sample-template.txt](sample-template.txt). [smssender_data.example.json](smssender_data.example.json) shows the shape of the data file the app creates — example only, with fake credentials.

## Responsible use

Send only to numbers you own or have consent to contact, respect provider terms and local law, and honour STOP opt-outs. Sending unsolicited SMS can get your gateway account suspended and may be illegal where you operate. Tetra Technology is not responsible for a provider blocking a send, or for decisions you make from delivery reports.

## Status and honest limits

- **Version 1.3.0** (26 Dec 2026) — see [CHANGELOG-v1.3.txt](CHANGELOG-v1.3.txt). 287 unit tests plus ruff (bug-catching subsets) and GUI smoke tests run in CI on 11 legs: Ubuntu 3.9/3.12/3.13/3.14/3.15, Windows 3.9/3.12/3.13/3.14/3.15, macOS 3.12. Data schema v1. Single file, stdlib only. Release zips are built by one deterministic script, `tools/package_release.py` (same script the tag workflow runs).
- **"Accepted by the gateway" is not "delivered".** A 2xx with a message id means the provider took the message. Delivery depends on the carrier and the handset; unless your provider reports a delivery receipt, the app reports the status honestly as accepted, not delivered.
- **SMPP transport is not implemented.** SMPP accounts store and validate config only, and refuse to send. Use an HTTP gateway account to send.
- **Not yet verified on a real Windows PC in this build: a live gateway send, or the GUI on Windows.** Run the one-page checklist in [WINDOWS-ACCEPTANCE.md](WINDOWS-ACCEPTANCE.md) — add a real gateway account, dry-run, then send one real SMS to your own number and check the status matches — before trusting campaign sends. The shipped `screenshot.png` is a headless (xvfb) capture, not a real Windows screenshot; a real Windows screenshot will be added from a real Windows run.

## Licence

Apache License 2.0 — Copyright © 2026 Tetra Technology. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Companion to [MailForge Pro](https://github.com/haseemajaz/MailForge-Pro) and [EmailVerifier Pro](https://github.com/haseemajaz/EmailVerifier-Pro) by the same author; the three apps share data-file, theme, packaging and CI conventions but no code or data.
