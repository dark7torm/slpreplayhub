"""The menu-bar icon (macOS) or tray icon (Windows, Linux).

Both show the same menu, built from a list of entries (and an optional count next to the icon, from badge()):
  ("status", fn)        greyed-out line whose text fn() returns; refreshed every few seconds
  ("action", label, fn) clickable; label may be a function for text that changes
  ("separator",)
On macOS the icon is made with AppKit directly, because pywebview already owns the main thread there.
"""
import subprocess
import sys
import threading
import time
import traceback

REFRESH_SECONDS = 3


def _text(x):
    return x() if callable(x) else x


def _run_bg(fn):
    threading.Thread(target=fn, daemon=True).start()


class Tray:
    def __init__(self, name, entries, image_path=None, badge=None):
        self.name, self.entries, self.image_path, self.badge = name, entries, image_path, badge
        self.impl = None
        self.ok = False                          # the icon is showing

    def badge_text(self):
        try:
            n = self.badge() if self.badge else 0
        except Exception:
            return ""
        return str(n) if n else ""

    def notify(self, title, text):
        """A system notification. Never raises: a missed notification isn't worth an error."""
        try:
            if sys.platform == "darwin":
                q = lambda s: '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
                subprocess.Popen(["osascript", "-e", f"display notification {q(text)} with title {q(title)}"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif self.impl:
                self.impl.notify(title, text)
        except Exception as e:
            print(f"notification: {e!r}")

    def start(self):
        if sys.platform == "darwin":
            self.impl = _MacTray(self)
        else:
            self.impl = _PystrayTray(self)
        try:
            self.impl.start()
            self.ok = True
        except Exception:
            # without a tray icon a hidden window can't be brought back, so closing it quits instead
            traceback.print_exc()
            return
        threading.Thread(target=self._refresh_loop, daemon=True).start()

    def _refresh_loop(self):
        while True:
            time.sleep(REFRESH_SECONDS)
            try:
                self.impl.refresh()
            except Exception:
                pass

    def stop(self):
        if self.impl:
            self.impl.stop()


# ---------------------------------------------------------------- macOS

class _MacTray:
    def __init__(self, tray):
        self.tray = tray
        self.items = []                      # (NSMenuItem, entry)

    def start(self):
        from PyObjCTools import AppHelper
        AppHelper.callAfter(self._build)     # AppKit objects must be made on the main thread

    def _build(self):
        import AppKit
        target = _mac_target()
        bar = AppKit.NSStatusBar.systemStatusBar()
        self.status_item = bar.statusItemWithLength_(AppKit.NSVariableStatusItemLength)
        button = self.status_item.button()
        img = None
        if hasattr(AppKit.NSImage, "imageWithSystemSymbolName_accessibilityDescription_"):
            img = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("gamecontroller.fill", self.tray.name)
        if img:
            img.setTemplate_(True)           # follows light/dark menu bar
            button.setImage_(img)
        else:
            button.setTitle_("SRH")
        button.setToolTip_(self.tray.name)

        menu = AppKit.NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)
        for i, entry in enumerate(self.tray.entries):
            if entry[0] == "separator":
                menu.addItem_(AppKit.NSMenuItem.separatorItem())
                continue
            item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("", "act:", "")
            if entry[0] == "status":
                item.setEnabled_(False)
            else:
                item.setTarget_(target)
                item.setTag_(i)
            menu.addItem_(item)
            self.items.append((item, entry))
        target.entries = self.tray.entries
        self.status_item.setMenu_(menu)
        self._apply(badge=self.tray.badge_text())
        print("menu bar icon ready")

    def _labels(self):
        return [(item, _text(entry[1])) for item, entry in self.items]

    def _apply(self, labels=None, badge=None):
        for item, label in labels or self._labels():
            item.setTitle_(label)
        if badge is not None:
            self.status_item.button().setTitle_(f" {badge}" if badge else "")

    def refresh(self):
        from PyObjCTools import AppHelper
        if self.items:
            labels, badge = self._labels(), self.tray.badge_text()   # work out the text off the main thread...
            AppHelper.callAfter(self._apply, labels, badge)           # ...and only touch AppKit on it

    def stop(self):
        pass


_target_class = None


def _mac_target():
    global _target_class
    if _target_class is None:
        import objc
        from Foundation import NSObject

        class SRHTrayTarget(NSObject):
            entries = []

            @objc.typedSelector(b"v@:@")
            def act_(self, sender):
                entry = self.entries[sender.tag()]
                _run_bg(entry[2])

        _target_class = SRHTrayTarget
    return _target_class.alloc().init()


# ---------------------------------------------------------------- Windows / Linux

class _PystrayTray:
    def __init__(self, tray):
        self.tray = tray
        self.icon = None

    def start(self):
        import pystray
        from PIL import Image

        def item(entry):
            if entry[0] == "separator":
                return pystray.Menu.SEPARATOR
            label = entry[1]

            def text(_item):
                return _text(label)
            if entry[0] == "status":
                return pystray.MenuItem(text, None, enabled=False)
            fn = entry[2]

            def act(_icon, _item):                 # pystray wants exactly 0, 1 or 2 parameters, no extras
                _run_bg(fn)
            return pystray.MenuItem(text, act, default=entry is self._first_action())

        image = Image.open(self.tray.image_path) if self.tray.image_path else Image.new("RGB", (64, 64), "#3b6fd4")
        self.icon = pystray.Icon("slippi-replay-hub", image, self.tray.name,
                                 menu=pystray.Menu(*[item(e) for e in self.tray.entries]))
        threading.Thread(target=self.icon.run, daemon=True).start()
        print("tray icon ready")

    def _first_action(self):
        return next((e for e in self.tray.entries if e[0] == "action"), None)

    def refresh(self):
        if self.icon:
            badge = self.tray.badge_text()
            self.icon.title = f"{self.tray.name} · {badge} to review" if badge else self.tray.name
            self.icon.update_menu()

    def notify(self, title, text):
        if self.icon:
            self.icon.notify(text, title)

    def stop(self):
        if self.icon:
            self.icon.stop()
