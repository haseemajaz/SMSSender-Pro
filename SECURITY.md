# Security Policy

SMSSender Pro by Tetra Technology is a local desktop app: it sends
SMS only through the user's own gateway accounts, and stores
everything locally in `smssender_data.json` next to the app.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting on this
repository (Security tab → Report a vulnerability) rather than a
public issue. Do not include real gateway credentials, contact
lists, or your `smssender_data.json` in any report.

## Handling your data

- `smssender_data.json`, backups, and exported CSVs contain the
  phone numbers you messaged and your gateway credentials.
  **Never share or upload these files** unless you mean to share
  the list itself.
- API secrets and SMPP passwords are stored protected: Windows
  DPAPI encryption on Windows, base64 obfuscation elsewhere.
  Obfuscation is NOT encryption — treat the data file as
  sensitive on every platform.
- SMS is sent over HTTPS to the gateway endpoint you configure.
  The app never sends a message without an account you added,
  and never sends to a suppressed (blacklist / STOP) number.

## Supported versions

Only the latest release is supported. Sending SMS to numbers you
do not own or have no consent to contact is out of scope and
unsupported.
