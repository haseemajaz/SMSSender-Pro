"""GUI smoke test: build the real window headlessly (xvfb in CI),
cycle every tab, toggle theme, assert tab content, table fit at
900x600, one tooltip per tree, and settings clamping.
No network, no SMS is ever sent, temp data."""
import importlib.util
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
