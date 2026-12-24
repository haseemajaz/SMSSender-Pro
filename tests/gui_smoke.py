"""GUI smoke test: build the real window headlessly (xvfb in CI),
cycle every tab, toggle theme, assert tab content, table fit at
900x600, one tooltip per tree, and settings clamping.
No network, no SMS is ever sent, temp data."""
import importlib.util
import json
import os
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "smssender", os.path.join(ROOT, "smssender-pro.py"))
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)
assert ss.tk is not None, "Tkinter unavailable"

tmp = tempfile.mkdtemp()
ss.DATA_FILE = os.path.join(tmp, "smssender_data.json")
app = ss.App()
app.update_idletasks()
app.update()

# 8 tabs, each with content.
tabs = app.nb.tabs()
assert len(tabs) == 8, f"expected 8 tabs, got {len(tabs)}"
for tab in tabs:
    app.nb.select(tab)
    app.update()
    frame = app.nametowidget(tab)
    assert frame.winfo_children(), f"tab {tab} is empty"

# Dashboard content exists and reports the empty state honestly.
assert hasattr(app, "dash_total_label")
assert "Segments sent: 0" in app.dash_total_label.cget("text")
assert hasattr(app, "dash_stats_text")
assert "No sends yet." in app.dash_stats_text.get("1.0", "end")

# Theme toggle both ways keeps the window usable, and the
# Settings theme picker follows the active theme.
app._toggle_theme()
app.update()
assert app._theme == "Dark"
assert app._theme_var.get() == "Dark", "theme picker did not follow Ctrl+T"
app._toggle_theme()
app.update()
assert app._theme == "Light"
assert app._theme_var.get() == "Light"

# Sort is stable: equal keys keep their original row order.
frame, tree = app._make_tree(app.tab_dash, [
    ("name", "Name", 100, "w", True), ("n", "N", 50, "e", False)])
for name, n in (("b", "1"), ("a", "2"), ("a", "3"), ("c", "4")):
    tree.insert("", "end", values=(name, n))
app._sort_tree(tree, "name")
assert [tree.set(i, "n") for i in tree.get_children("")] == \
    ["2", "3", "1", "4"], "sort is not stable on equal keys"
app._sort_tree(tree, "name")
assert [tree.set(i, "n") for i in tree.get_children("")] == \
    ["4", "1", "2", "3"], "second click did not reverse the sort"
assert tree.heading("name")["text"].endswith("\u25bc"), "no descending arrow"
frame.destroy()

# Seed data so the trees populate.
account = ss.new_account(name="Test Gateway", provider_type="twilio")
account.update({"endpoint": "https://api.example.com/x",
                "api_key": "AC123", "api_secret": "tok",
                "sender_id": "+15550000000", "daily_cap": 100})
app.store.data["accounts"] = [account]
app.store.data["lists"] = [ss.new_list("Friends", [
    {"phone": "+15551234567", "first_name": "Sara", "last_name": "Ahmed"}])]
app.store.data["templates"] = [ss.new_template(
    "Welcome", "Hi {first_name}, welcome!")]
app.store.data["campaigns"] = [ss.new_campaign(
    "Launch", app.store.data["lists"][0]["id"],
    app.store.data["templates"][0]["id"])]
ss.add_suppression(app.store.data["blacklist"], "+15550009999",
                   reason="STOP opt-out")
app.store.data["log"] = [ss._log_row("+15551234567", "accepted",
                                     "Accepted by the gateway",
                                     account_id=account["id"],
                                     campaign="Launch", segments=1,
                                     provider_message_id="SM1")]
app.refresh_all()
app.update()
assert app.account_tree.get_children(), "account tree empty after adding one"
assert app.list_tree.get_children(), "list tree empty after adding one"
assert app.template_tree.get_children(), "template tree empty after adding one"
assert app.campaign_tree.get_children(), "campaign tree empty after adding one"
assert app.blacklist_tree.get_children(), "blacklist tree empty after adding one"
assert app.log_tree.get_children(), "log tree empty after adding one"
assert "Segments sent: 0" in app.dash_total_label.cget("text")
# Empty-state labels hide once their tables have rows.
for label in (app._accounts_empty_label, app._lists_empty_label,
              app._templates_empty_label, app._campaigns_empty_label,
              app._blacklist_empty_label):
    assert not label.winfo_ismapped(), "empty label still visible under populated table"
# Log row carries its status tag.
assert app.log_tree.tag_has("accepted", app.log_tree.get_children()[0]), \
    "accepted log row has no status tag"

# Tables fit at 900x600: no horizontal scroll on any tab tree.
app.geometry("900x600")
app.update()
for name, tree in (("accounts", app.account_tree),
                   ("lists", app.list_tree),
                   ("templates", app.template_tree),
                   ("campaigns", app.campaign_tree),
                   ("blacklist", app.blacklist_tree),
                   ("log", app.log_tree)):
    assert tree.xview() == (0.0, 1.0), \
        f"{name} tree scrolls horizontally at 900x600: {tree.xview()}"
# Settings buttons are visible at 900x600.
app.nb.select(7)
app.update()
btn_bottom = (app._settings_save_btn.winfo_rooty() - app.winfo_rooty()
              + app._settings_save_btn.winfo_height())
assert btn_bottom <= 600, \
    f"Save settings button is clipped at 900x600 (bottom {btn_bottom})"
app.geometry("980x640")
app.update()

# One tooltip per tree: each tree has exactly one shared tip
# dict, not one per column binding.
for tree in (app.account_tree, app.list_tree, app.template_tree,
             app.campaign_tree, app.blacklist_tree, app.log_tree):
    assert hasattr(tree, "_tooltip_tip"), "tree has no tooltip binding"
    assert tree._tooltip_tip["win"] is None, "tooltip window leaked at rest"
# Scrollbars auto-hide when content fits: no visible vertical
# scrollbar on a one-row table.
assert not app.account_tree._vsb.winfo_ismapped(), \
    "vertical scrollbar shown for a table that fits (dead track)"

# Settings save clamps out-of-range numbers and writes the
# clamped value back into the entry (never silently).
ss.messagebox.showinfo = lambda *a, **k: None
ss.messagebox.showwarning = lambda *a, **k: None
app._setting_vars["http_timeout"].set("9999")
app._setting_vars["global_daily_cap"].set("500")
app._save_settings()
assert app.settings["http_timeout"] == 120, "http_timeout was not clamped"
assert app._setting_vars["http_timeout"].get() == "120", \
    "entry still shows the un-clamped value after save"
assert app.settings["global_daily_cap"] == 500
app._setting_vars["http_timeout"].set("15")
app._save_settings()
assert app.settings["http_timeout"] == 15

# Template preview reports segments honestly.
app._preview_template()
app.update()

# Campaign dry run reports recipients without sending.
app.nb.select(4)
app.update()
app.campaign_tree.selection_set(app.campaign_tree.get_children()[0])
app._dry_run_campaign()
app.update()

# v1.1 H1: sorting a table then selecting a row acts on the
# record shown, not the unsorted row at that index. Accounts
# Zebra / Alpha / Mid, sorted by Name -> Alpha first; selecting
# the visible first row must return "Alpha Gateway".
app.store.data["accounts"] = [
    ss.new_account(name="Zebra Gateway", provider_type="twilio"),
    ss.new_account(name="Alpha Gateway", provider_type="twilio"),
    ss.new_account(name="Mid Gateway", provider_type="twilio"),
]
app.refresh_all()
app.update()
app._sort_tree(app.account_tree, "name")
assert [app.account_tree.set(i, "name")
        for i in app.account_tree.get_children("")] == \
    ["Alpha Gateway", "Mid Gateway", "Zebra Gateway"], \
    "accounts did not sort by name"
app.account_tree.selection_set(app.account_tree.get_children()[0])
ss.messagebox.showinfo = lambda *a, **k: None
selected = app._selected_account()
assert selected is not None and selected["name"] == "Alpha Gateway", \
    f"sort-then-select returned {selected and selected['name']!r}, not Alpha Gateway"
# Restore the single seeded account for the rest of the smoke test.
app.store.data["accounts"] = [account]
app.refresh_all()
app.update()

# v1.1 L7: Reports shows per-campaign counts and the account
# NAME, never a raw hex id.
assert "Per campaign:" in app.report_text.get("1.0", "end"), \
    "Reports has no per-campaign section"
assert "Test Gateway" in app.report_text.get("1.0", "end"), \
    "Reports shows the raw account id instead of its name"
assert account["id"] not in app.report_text.get("1.0", "end"), \
    "Reports still shows the raw account id"

# v1.1 I9: the close-path merge must not drop a genuinely
# identical second result (same phone + status).
app._runner = ss.CampaignRunner(
    ss.new_campaign("T", "l", "t"), [], "Hi", [account], [], dict(ss.DEFAULT_SETTINGS),
    [], lambda *a: {"status": "accepted"})
app._runner.results = [
    {"phone": "+15551234567", "status": "accepted", "reason": "ok",
     "provider_message_id": "SM1", "account_id": account["id"], "segments": 1},
    {"phone": "+15551234567", "status": "accepted", "reason": "ok",
     "provider_message_id": "SM2", "account_id": account["id"], "segments": 1},
]
app._logged_results = 0
before = len(app.store.data["log"])
app._finish_campaign_on_close()
assert len(app.store.data["log"]) == before + 2, \
    "close-path merge dropped an identical second result"
app._runner = None
app.store.data["log"] = app.store.data["log"][:1]

# v1.1 L9: saving settings with one invalid field must apply
# NOTHING -- the valid values stay as they were, in memory
# and on disk, until every field is valid.
app._setting_vars["http_timeout"].set("not-a-number")
app._setting_vars["global_daily_cap"].set("777")
app._save_settings()
assert app.settings["http_timeout"] == 15, \
    "invalid settings save applied the valid values anyway"
assert app.settings["global_daily_cap"] == 500, \
    "invalid settings save applied the valid values anyway"
app._setting_vars["http_timeout"].set("15")
app._setting_vars["global_daily_cap"].set("500")
app._save_settings()
assert app.settings["global_daily_cap"] == 500

# v1.2 L3: the sort indicator must stay true after a refresh.
# Sorting accounts by name, then refreshing, used to revert
# the rows to data order while the Name arrow stayed.
app.store.data["accounts"] = [
    ss.new_account(name="Zebra Gateway", provider_type="twilio"),
    ss.new_account(name="Alpha Gateway", provider_type="twilio"),
    ss.new_account(name="Mid Gateway", provider_type="twilio"),
]
app.refresh_all()
app.update()
app._sort_tree(app.account_tree, "name")
_sorted_order = [app.account_tree.set(i, "name")
                 for i in app.account_tree.get_children("")]
_sorted_arrow = app.account_tree.heading("name")["text"]
app.refresh_all()
app.update()
assert [app.account_tree.set(i, "name")
        for i in app.account_tree.get_children("")] == _sorted_order, \
    "refresh unsorted the table while the arrow stayed"
assert app.account_tree.heading("name")["text"] == _sorted_arrow, \
    "sort arrow changed after refresh"
app.store.data["accounts"] = [account]
app.refresh_all()
app.update()

# v1.2 L6: the Theme combobox field must follow the Dark theme
# -- the clam map left the readonly field light grey.
app._toggle_theme()
app.update()
assert app._theme == "Dark"
import tkinter.ttk as _ttk
_readonly_bg = None
for _entry in _ttk.Style(app).map("TCombobox", "fieldbackground"):
    _states, _value = _entry[:-1], _entry[-1]
    if "readonly" in _states and "focus" not in _states:
        _readonly_bg = _value
assert _readonly_bg == ss.THEMES["Dark"]["input_bg"], \
    f"combobox readonly field is {_readonly_bg!r}, not the dark input colour"
app._toggle_theme()
app.update()
assert app._theme == "Light"

# v1.2 I3: the cell tooltip follows the theme -- in Dark mode
# its window is dark, not the hardcoded light yellow. The
# endpoint must be long enough to clip at this window width,
# or no tooltip appears at all.
app._toggle_theme()
app.update()
app.nb.select(1)  # Accounts tab
app.update()
_long_endpoint = ("https://api.example.com/very/long/endpoint/path/"
                  "that/does/not/fit/anywhere")
account["endpoint"] = _long_endpoint
app.refresh_all()
app.update()
_row = app.account_tree.get_children()[0]
_bbox = app.account_tree.bbox(_row, column="#3")  # endpoint column
assert _bbox, "no bbox for the account row"
app.account_tree.event_generate("<Motion>", x=_bbox[0] + 5, y=_bbox[1] + 5)
app.update()
_tip = app.account_tree._tooltip_tip["win"]
assert _tip is not None, "no cell tooltip appeared on hover"
_tip_label = _tip.winfo_children()[0]
assert _tip_label.cget("background") == ss.THEMES["Dark"]["surface"], \
    f"tooltip window is {_tip_label.cget('background')!r}, not the dark surface"
assert _long_endpoint in _tip_label.cget("text"), \
    "tooltip does not show the clipped cell text"
app.account_tree.event_generate("<Leave>", x=0, y=0)
app.update()
account["endpoint"] = "https://api.example.com/x"
app.refresh_all()
app.update()
app._toggle_theme()
app.update()
assert app._theme == "Light"

# v1.2 L7: the status bar must make a long load warning
# readable -- click shows the full text in a dialog.
_long_warning = "Load warning: " + "; ".join(
    f"account 'Gateway {i}' api_key is stored unprotected" for i in range(3))
app._set_status(_long_warning)
assert app.status_label.bind("<Button-1>"), "status bar has no click binding"
assert app.status_label.bind("<Enter>"), "status bar has no hover tooltip"
_seen_status = []
ss.messagebox.showinfo = lambda title, text, *a, **k: _seen_status.append((title, text))
app.status_label.event_generate("<Button-1>", x=5, y=5)
app.update()
assert _seen_status and _seen_status[0][1] == _long_warning, \
    "clicking the status bar did not show the full warning"

# v1.2 I6: campaign-result refreshes are coalesced -- two
# results in one event-loop turn schedule one refresh, not two.
app._runner = None
app._logged_results = 0
_calls = []
_real_after = app.after
app.after = lambda ms, func=None, *a: (_calls.append(func), None)[1]
app._on_campaign_result({"phone": "+15551234567", "status": "accepted",
                         "reason": "ok", "account_id": account["id"],
                         "segments": 1, "provider_message_id": "SM1"})
app._on_campaign_result({"phone": "+15551234568", "status": "accepted",
                         "reason": "ok", "account_id": account["id"],
                         "segments": 1, "provider_message_id": "SM2"})
assert len(_calls) == 1, f"two results scheduled {len(_calls)} refreshes, not 1"
assert getattr(app, "_refresh_pending", False), "refresh was not marked pending"
app.after = _real_after
_calls[0]()  # run the scheduled refresh
app.update()
assert not getattr(app, "_refresh_pending", False), "refresh flag stuck on"
app.store.data["log"] = app.store.data["log"][:1]  # restore seeded log
app.refresh_all()
app.update()

# v1.2 M1: a data file with the right shape but wrong-typed
# values must not crash the app at startup -- it refuses with
# a named load error and offers a restore.
_bad_path = os.path.join(tmp, "bad_data.json")
_bad = ss.default_data()
_bad["counts"] = [{"account_id": "a", "date": "2026-12-24",
                   "month": "2026-12", "segments": "abc"}]
with open(_bad_path, "w", encoding="utf-8") as fh:
    json.dump(_bad, fh)
ss.messagebox.askyesno = lambda *a, **k: False  # start fresh, no restore
_bad_app = ss.App(store_path=_bad_path)
_bad_app.update()
assert _bad_app.load_error, "wrong-typed data file produced no load error"
assert "whole number" in _bad_app.load_error, \
    f"load error does not name the bad value: {_bad_app.load_error!r}"
_bad_app.destroy()

# v1.1 M4: dry_run_default is honoured. With it on, sending a
# campaign first shows the dry-run estimate as the confirm;
# with it off, the plain send confirm is shown. Nothing is
# really sent: send_via_http is stubbed to a fake.
seen_titles = []
real_askyesno = ss.messagebox.askyesno
ss.messagebox.askyesno = lambda title, *a, **k: (seen_titles.append(title), True)[1]
real_send = ss.send_via_http
ss.send_via_http = lambda a, to, body, sid, timeout=15: {
    "status": "accepted", "provider_message_id": "SM9",
    "reason": "Accepted by the gateway", "account_id": a["id"],
    "to": to, "segments": 1}
app.settings["dry_run_default"] = True
app.campaign_tree.selection_set(app.campaign_tree.get_children()[0])
app._send_campaign()
assert seen_titles and seen_titles[-1].startswith("Dry run"), \
    f"dry_run_default on did not show the dry-run confirm: {seen_titles}"
if app._runner is not None and app._runner._thread is not None:
    app._runner._thread.join(timeout=5)
app.settings["dry_run_default"] = False
app._send_campaign()
assert seen_titles[-1] == "Send campaign", \
    f"dry_run_default off did not show the plain confirm: {seen_titles}"
if app._runner is not None and app._runner._thread is not None:
    app._runner._thread.join(timeout=5)
ss.messagebox.askyesno = real_askyesno
ss.send_via_http = real_send
app._runner = None
# The two M4 test campaigns each logged a row; restore the
# seeded single-row log before the close check below.
app.update()
app.store.data["log"] = app.store.data["log"][:1]
app.refresh_all()
app.update()

# Closing saves the data file intact.
app._on_close()
reopened = ss.Store()
assert len(reopened.data["accounts"]) == 1, "close lost the account"
assert len(reopened.data["log"]) == 1, "close lost the log row"
try:
    app.destroy()
except Exception:
    pass

print("GUI smoke OK: 8 tabs cycled, theme toggled, sort stable, "
      "trees populated, tables fit at 900x600, settings clamped")
