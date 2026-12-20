# Contributing

SMSSender Pro is a single-file Python 3.9+ Tkinter app, standard
library only. Please keep it that way: no new dependencies, no
network calls outside the gateway send path, no SMS sent in tests.

## How to contribute

1. Fork the repo and create a branch for your change.
2. Add or update tests in `tests/` first for behaviour changes.
   Tests must run with `python -m unittest discover -s tests`
   with no network and no GUI.
3. Run the gate before opening a pull request:
   `python -m py_compile smssender-pro.py`,
   `python -m unittest discover -s tests`,
   `python -m ruff check smssender-pro.py tests/ tools/`
   (ruff 0.17.7, bug-catching subsets in `pyproject.toml`).
4. Keep the docs honest: if a status, cap, or limit changes,
   update `README.md`, `SETTINGS.txt`, `SEND-LIMITS.txt`, and
   the changelog in the same change.
5. Never commit `smssender_data.json`, backups, zips, or real
   gateway credentials. The example data file uses fake
   credentials only.

## Honesty rules (non-negotiable)

- Never report a message as "delivered" unless a provider
  delivery receipt says so. "Accepted by the gateway" is the
  honest status for a 2xx with a message id.
- Never silently retry an uncertain send.
- Never send to a suppressed number, and never fake an SMPP send.
- Caps are checked before sending, never after.
