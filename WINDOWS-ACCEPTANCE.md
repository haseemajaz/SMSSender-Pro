# Windows Acceptance Checklist — SMSSender Pro v1.4.0

Run this once on a real Windows PC before trusting campaign sends.
It is not yet run for v1.4.0 — that is stated in the README.

## Setup

1. Unzip the release into its own folder (not inside the zip).
2. `py --version` — Python 3.9+ from python.org, "Add Python to
   PATH" ticked.
3. Double-click `RUN.bat`. The app opens on the Dashboard tab.

## Checks

1. **Starts cleanly.** No error dialog; Dashboard shows
   "Segments sent: 0" and the first-run checklist.
2. **Add a gateway account.** Accounts tab: add your real HTTP
   gateway account (Twilio, Vonage, or generic HTTP) with your
   own credentials. Save — no warning. Set a small daily cap
   (e.g. 10) for this test.
3. **Import contacts.** Contacts tab: import `sample-contacts.csv`.
   Expect 3 contacts imported, 0 invalid, 0 duplicates.
4. **Template.** Templates tab: the sample template renders with
   `{first_name}` filled in the preview, and shows 1 segment.
5. **Dry run.** Campaigns tab: create a campaign from the sample
   list + template, then Dry run. Expect 3 recipients, 0
   suppressed, 3 segments. Nothing is sent.
6. **Send one real SMS to your own number.** Add your own number
   to a list, dry-run, then send a campaign to that list alone.
   Expect the message to arrive on your phone, and the Reports
   tab to show "accepted" with a provider message id — not
   "delivered", unless your provider reports a receipt.
7. **Cap stop.** With the daily cap at 1, send a 2-recipient
   campaign: the first sends, the second is skipped with a
   `daily_cap` reason, and nothing is sent past the cap.
8. **Suppression.** Blacklist tab: add a number, then run a
   campaign including it. Expect it skipped, never sent to.
9. **STOP opt-out.** Record a STOP for a number: it must appear
   in the Blacklist with reason "STOP opt-out".
10. **Theme.** Ctrl+T twice: Dark then Light, window stays usable.
11. **Tables fit.** At 900×600, no table shows a horizontal
    scrollbar; the Save settings button is visible.
12. **Close mid-campaign.** Start a campaign, close the window
    while it is still running. No error dialog and no traceback
    on the console; the data file is intact when the app is
    opened again.
13. **Backup.** Backup data, check a file appears in `backups/`.
14. **Restart.** Close and reopen: accounts, lists, templates
    and the send log persist.
15. **SMPP refusal.** Add an SMPP account (any host) and try to
    send a campaign with only that account enabled. Expect a
    clear refusal that SMPP transport is not implemented in
    v1.4.0 — and no message sent.
16. **Clamped settings.** In Settings, type 9999 for HTTP timeout
    and save: the entry must then read 120, and the dialog must
    say the value was clamped.

## Sign-off

- Date / PC / Windows version:
- Gateway provider used:
- Test message received (yes/no) / status shown:
- Any step that did not match:
