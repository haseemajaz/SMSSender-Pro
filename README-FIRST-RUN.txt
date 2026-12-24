SMSSender Pro v1.2.0 - First Run
================================
Copyright (c) 2026 Tetra Technology. Licensed under the Apache License, Version 2.0.

1. PYTHON
   You need Python 3.9+ from python.org with "Add Python to PATH"
   ticked. Check with: py --version
   (The Microsoft Store version of Python does not include Tkinter
   reliably - use the python.org installer.)

2. START THE APP
   Double-click RUN.bat, or run: py smssender-pro.py

3. ADD A GATEWAY ACCOUNT (Accounts tab)
   The app sends ONLY through your own gateway accounts.
   - Twilio: endpoint is your account's Messages URL base
     (e.g. https://api.twilio.com/2010-04-01/Accounts/ACxxxx),
     API key is your Account SID, API secret is your Auth Token.
   - Vonage / Nexmo: endpoint https://rest.nexmo.com/sms/json,
     API key / API secret from your Vonage dashboard.
   - Generic HTTP (JSON or form): your provider's send endpoint
     and API key.
   - SMPP: you can store the config, but the app does NOT implement
     the SMPP wire transport - an SMPP account refuses to send.
     Use an HTTP gateway account to send. Port and TLS can be
     set in the account dialog.
   Set a daily cap per account (your provider's cap - see
   SEND-LIMITS.txt). The app enforces caps BEFORE sending.

4. IMPORT CONTACTS (Contacts tab)
   Import sample-contacts.csv to see the shape, or your own CSV
   with a phone column. Numbers are validated as E.164; invalid
   rows are reported, not silently dropped.

5. WRITE A TEMPLATE (Templates tab)
   Try sample-template.txt. Use {first_name} and {last_name};
   a missing field shows as [missing] in the preview, never blank.

6. DRY-RUN A CAMPAIGN (Campaigns tab)
   Create a campaign from a list + template, then Dry run: it
   shows recipients, suppressed numbers, and total segments.
   Nothing is sent by a dry run.

7. SEND
   Send campaign asks once, then sends with caps enforced and
   rotation across your accounts. Watch the Reports tab: a 2xx
   with a message id is "accepted by the gateway" - delivery is
   still uncertain unless your provider reports a receipt.
   A timeout is "uncertain", never silently retried.

8. STOP OPT-OUTS (Blacklist tab)
   Numbers you add here are never sent to. If someone replies
   STOP, add their number here (or record it as a STOP opt-out).

YOUR DATA
---------
smssender_data.json is created next to the app. Keep it private:
it holds your gateway credentials (protected: Windows DPAPI on
Windows, obfuscated elsewhere) and your contact lists.
