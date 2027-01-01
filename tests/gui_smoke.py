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

# v1.3 L10: Dark-mode log status colours must use the dark
# palette, not the light one -- STATUS_COLOURS_DARK was
# defined but never used. (tag_configure returns a Tcl
# colour object, so compare str(...) of it.)
app.store.data["log"].append(ss._log_row(
    "+15559876543", "failed", "Gateway refused the message",
    account_id=account["id"], campaign="Launch", segments=1,
    provider_message_id=None))
app.refresh_all()
app.update()
app._toggle_theme()
app.update()
assert app._theme == "Dark"
assert str(app.log_tree.tag_configure("accepted", "foreground")) == \
    ss.STATUS_COLOURS_DARK["accepted"], \
    "Dark log 'accepted' still uses the light colour"
assert str(app.log_tree.tag_configure("failed", "foreground")) == \
    ss.STATUS_COLOURS_DARK["failed"], \
    "Dark log 'failed' still uses the light colour"
app._toggle_theme()
app.update()
assert app._theme == "Light"
assert str(app.log_tree.tag_configure("accepted", "foreground")) == \
    ss.STATUS_COLOURS["accepted"], \
    "Light log 'accepted' lost the light colour"
app.store.data["log"] = app.store.data["log"][:1]
app.refresh_all()
app.update()

# v1.3 L13: the Dashboard checklist must wrap inside the
# window at minimum size -- its fixed 900px wraplength used
# to run off the right edge at 860px wide. Select the
# Dashboard tab first so the label is mapped and measurable.
app.nb.select(0)
app.update()
app.geometry("860x540")
app.update()
assert int(app.dash_checklist_label.cget("wraplength")) < 860, \
    f"checklist wraplength {app.dash_checklist_label.cget('wraplength')} " \
    "still wider than the 860px minimum window"
assert app.dash_checklist_label.winfo_width() <= 860, \
    "checklist label is wider than the minimum window"
# v1.4 L1: the Dashboard "Caps:" line had the same defect --
# a long account name ran it off the right edge at 900x600.
# It tracks the window width like the checklist now.
assert int(app.dash_caps_label.cget("wraplength")) < 860, \
    f"caps wraplength {app.dash_caps_label.cget('wraplength')} " \
    "still wider than the 860px minimum window"
assert app.dash_caps_label.winfo_width() <= 860, \
    "caps label is wider than the minimum window"
app.geometry("980x640")
app.update()
assert int(app.dash_checklist_label.cget("wraplength")) > 860, \
    "checklist wraplength did not track the wider window"
assert int(app.dash_caps_label.cget("wraplength")) > 860, \
    "caps wraplength did not track the wider window"

# v1.4 L2: the Dashboard per-day summary must agree with
# Reports -- it used to omit queued and "other" rows.
_today = ss.datetime.now().strftime("%Y-%m-%d")
app.store.data["log"].append(ss._log_row(
    "+15550001111", "queued", "Queued",
    account_id=account["id"], campaign="Launch", segments=1,
    provider_message_id=None))
app.store.data["log"].append(ss._log_row(
    "+15550002222", "delivered", "Delivered by the provider",
    account_id=account["id"], campaign="Launch", segments=1,
    provider_message_id="SM2"))
app.refresh_all()
app.update()
_dash_day = [line for line in
             app.dash_stats_text.get("1.0", "end").splitlines()
             if line.startswith(_today)]
assert _dash_day and "queued 1" in _dash_day[0], \
    f"Dashboard day line omits queued rows: {_dash_day}"
assert _dash_day and "other 1" in _dash_day[0], \
    f"Dashboard day line omits 'other' rows: {_dash_day}"
assert "queued 1" in app.report_text.get("1.0", "end"), \
    "Reports lost the queued row"
app.store.data["log"] = app.store.data["log"][:1]
app.refresh_all()
app.update()

# v1.3 L7/L6 (GUI layer): Send refuses a campaign with no
# sendable recipients, and one whose every message would be
# only the placeholder fallback -- before any runner starts.
_seen_warnings = []
_real_showwarning = ss.messagebox.showwarning
ss.messagebox.showwarning = lambda title, *a, **k: _seen_warnings.append(title)
_empty_list = ss.new_list("Empty", [])
app.store.data["lists"].append(_empty_list)
_empty_campaign = ss.new_campaign(
    "Empty", _empty_list["id"], app.store.data["templates"][0]["id"])
app.store.data["campaigns"].append(_empty_campaign)
_bare_list = ss.new_list("Bare", [{"phone": "+15551234567"}])
app.store.data["lists"].append(_bare_list)
_placeholder_template = ss.new_template("Bare", "{first_name}")
app.store.data["templates"].append(_placeholder_template)
_placeholder_campaign = ss.new_campaign(
    "Bare", _bare_list["id"], _placeholder_template["id"])
app.store.data["campaigns"].append(_placeholder_campaign)
app.refresh_all()
app.update()
app._runner = None
app.campaign_tree.selection_set(_empty_campaign["id"])
app._send_campaign()
assert _seen_warnings and _seen_warnings[-1] == "No recipients", \
    f"empty-list campaign was not refused in the GUI: {_seen_warnings}"
assert app._runner is None, "empty-list campaign started a runner"
app.campaign_tree.selection_set(_placeholder_campaign["id"])
app._send_campaign()
assert _seen_warnings and _seen_warnings[-1] == "Nothing to send", \
    f"placeholder-only campaign was not refused in the GUI: {_seen_warnings}"
assert app._runner is None, "placeholder-only campaign started a runner"
# Remove the probe campaigns/templates/list again so the
# close check below still sees the seeded data only.
app.store.data["campaigns"].remove(_empty_campaign)
app.store.data["campaigns"].remove(_placeholder_campaign)
app.store.data["templates"].remove(_placeholder_template)
app.store.data["lists"].remove(_empty_list)
app.store.data["lists"].remove(_bare_list)
ss.messagebox.showwarning = _real_showwarning
app.refresh_all()
app.update()

# v1.3 L11: restoring a Dark-themed backup must apply the
# theme at once, not leave the window Light until restart.
_dark_path = os.path.join(tmp, "dark_data.json")
_dark_data = ss.default_data()
_dark_data["settings"]["theme"] = "Dark"
# v1.4 M1: the restore must sync the Settings entries too,
# not only the theme picker -- the entries used to keep
# showing the pre-restore defaults, and saving then silently
# overwrote the restored settings with those defaults.
_dark_data["settings"]["http_timeout"] = 30
_dark_data["settings"]["global_daily_cap"] = 500
_dark_data["settings"]["sender_id"] = "Tetra"
_dark_data["settings"]["dry_run_default"] = False
with open(_dark_path + ".bak", "w", encoding="utf-8") as fh:
    json.dump(_dark_data, fh)
with open(_dark_path, "w", encoding="utf-8") as fh:
    fh.write("{not valid json")
_real_askyesno2 = ss.messagebox.askyesno
ss.messagebox.askyesno = lambda *a, **k: True  # restore, don't start fresh
_dark_app = ss.App(store_path=_dark_path)
_dark_app.update()
assert _dark_app._theme == "Dark", "restored settings did not say Dark"
assert _dark_app._theme_var.get() == "Dark", \
    "theme picker still shows the old theme after restore"
assert _dark_app.cget("background") == ss.THEMES["Dark"]["bg"], \
    f"window stayed Light after restoring a Dark backup: " \
    f"{_dark_app.cget('background')!r}"
assert _dark_app._setting_vars["http_timeout"].get() == "30", \
    "http_timeout entry still shows the pre-restore default after restore"
assert _dark_app._setting_vars["global_daily_cap"].get() == "500", \
    "global_daily_cap entry still shows the pre-restore default after restore"
assert _dark_app._setting_vars["sender_id"].get() == "Tetra", \
    "sender_id entry still shows the pre-restore default after restore"
assert _dark_app._dry_run_var.get() is False, \
    "dry-run checkbox still shows the pre-restore default after restore"
# Saving after a restore must keep the restored values, not
# write the stale defaults over them.
ss.messagebox.showinfo = lambda *a, **k: None
_dark_app._save_settings()
assert _dark_app.settings["http_timeout"] == 30, \
    "save after restore overwrote http_timeout with the stale default"
assert _dark_app.settings["sender_id"] == "Tetra", \
    "save after restore overwrote sender_id with the stale default"
assert _dark_app.settings["dry_run_default"] is False, \
    "save after restore overwrote dry_run_default with the stale default"
_dark_app.destroy()
ss.messagebox.askyesno = _real_askyesno2

# v1.3 L12: closing mid-send with a slow in-flight send must
# not lose that send's record. The old close joined 5s, saved
# and destroyed -- a 6s send was accepted but recorded
# nowhere. Now the window hides until the runner calls back
# with the result saved, then exits.
import time as _time
_slow_path = os.path.join(tmp, "slow_data.json")
_slow_data = ss.default_data()
_slow_account = ss.new_account(name="Slow Gateway", provider_type="twilio")
_slow_account.update({"endpoint": "https://api.example.com/x",
                      "api_key": "AC123", "api_secret": "tok",
                      "sender_id": "+15550000000"})
_slow_data["accounts"] = [_slow_account]
_slow_list = ss.new_list("One", [{"phone": "+15551234567",
                                  "first_name": "Sara"}])
_slow_data["lists"] = [_slow_list]
_slow_template = ss.new_template("Hi", "Hi {first_name}")
_slow_data["templates"] = [_slow_template]
_slow_data["campaigns"] = [ss.new_campaign(
    "Slow", _slow_list["id"], _slow_template["id"])]
with open(_slow_path, "w", encoding="utf-8") as fh:
    json.dump(_slow_data, fh)
_real_send2 = ss.send_via_http
ss.send_via_http = lambda a, to, body, sid, timeout=15: (
    _time.sleep(6),
    {"status": "accepted", "provider_message_id": "SMslow",
     "reason": "Accepted by the gateway", "account_id": a["id"],
     "to": to, "segments": 1})[1]
_slow_app = ss.App(store_path=_slow_path)
_slow_app.update()
_real_askyesno3 = ss.messagebox.askyesno
ss.messagebox.askyesno = lambda title, *a, **k: True
_slow_app.nb.select(4)
_slow_app.update()
_slow_app.campaign_tree.selection_set(
    _slow_app.campaign_tree.get_children()[0])
_slow_app._send_campaign()
assert _slow_app._runner is not None, "slow campaign did not start"
_time.sleep(0.5)  # let the worker thread reach the slow send
_slow_app._on_close()
assert _slow_app.winfo_exists(), "close destroyed the app mid-send"
assert not _slow_app.winfo_ismapped(), \
    "close neither destroyed nor hid the app mid-send"
_deadline = _time.time() + 15
def _slow_exists():
    # winfo_exists raises TclError once the whole
    # application has been destroyed; that means "gone".
    try:
        return bool(_slow_app.winfo_exists())
    except Exception:
        return False
while _slow_exists() and _time.time() < _deadline:
    _slow_app.update()
    _time.sleep(0.1)
assert not _slow_exists(), \
    "app did not exit after the in-flight send finished"
_reopened_slow = ss.Store(_slow_path)
assert len(_reopened_slow.data["log"]) == 1, \
    f"slow send left {len(_reopened_slow.data['log'])} log rows on disk, not 1"
assert _reopened_slow.data["log"][0]["status"] == "accepted", \
    "slow send was not recorded as accepted"
assert _reopened_slow.data["log"][0]["provider_message_id"] == "SMslow", \
    "slow send lost its provider message id"
ss.messagebox.askyesno = _real_askyesno3
ss.send_via_http = _real_send2
try:
    _slow_app.destroy()
except Exception:
    pass

# v1.4 L7: closing while the save fails must warn, not
# destroy silently with the in-memory results and log rows
# gone and no message. The old close swallowed the error
# with a bare `except: pass`.
_seen_close_warnings = []
_real_showwarning2 = ss.messagebox.showwarning
ss.messagebox.showwarning = lambda title, text, *a, **k: \
    _seen_close_warnings.append((title, text))
_real_store_save = app.store.save


def _failing_save(*a, **k):
    raise OSError("disk full (simulated)")


app.store.save = _failing_save
app._on_close()
assert _seen_close_warnings, \
    "close-time save failure showed no warning"
assert "Could not save data" in _seen_close_warnings[0][0], \
    f"close warning has the wrong title: {_seen_close_warnings[0][0]!r}"
assert app.winfo_exists(), \
    "close destroyed the app even though the save failed"
app.store.save = _real_store_save
ss.messagebox.showwarning = _real_showwarning2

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
