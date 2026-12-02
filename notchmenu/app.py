"""刘海菜单 (NotchMenu): every menu-bar icon, including the ones hidden behind the notch.

On a MacBook with a notch the menu bar only has room for so many icons; the rest are simply not
shown. Their status items still exist, and Accessibility can list them ("AXExtrasMenuBar" of each
app) and press them. So instead of screenshots and moving icons around (Bartender, Ice), this app:

* opens a panel under the notch when the mouse rests on the notch (or with ⌃⌥M),
* lists all menu-bar items, the hidden ones first, with the app's icon and name,
* presses the one you click: its menu opens (hidden items open theirs at the screen's left edge).

The app itself has no menu-bar icon (it would be hidden too) and no Dock icon.
Needs the Accessibility permission. Settings / quit: the footer of the panel.
"""
import os
import subprocess
import sys
import threading
import time

import objc
from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSBackingStoreBuffered,
    NSButton,
    NSColor,
    NSEvent,
    NSFont,
    NSImage,
    NSMakeRect,
    NSPanel,
    NSScreen,
    NSStackView,
    NSStatusWindowLevel,
    NSTextField,
    NSVisualEffectView,
    NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorFullScreenAuxiliary,
    NSWindowStyleMaskBorderless,
    NSWindowStyleMaskNonactivatingPanel,
    NSWorkspace,
)
from ApplicationServices import (
    AXIsProcessTrustedWithOptions,
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetMessagingTimeout,
    AXValueGetValue,
    kAXTrustedCheckOptionPrompt,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)
from Foundation import NSObject, NSTimer

ROW_H, WIDTH = 30, 300
HOVER_S = 0.25                      # rest this long on the notch to open the panel
AGENT_ID = "io.github.ziyang-xu.notchmenu"
AGENT = os.path.expanduser(f"~/Library/LaunchAgents/{AGENT_ID}.plist")
# system agents whose items are never pushed out (clock, Control Center ...): not worth listing
SKIP = {"MenuBarAgent", "SystemUIServer", "Control Center", "ControlCenter", "TextInputMenuAgent", "Spotlight"}

# key codes for the ⌃⌥M hotkey (M is 46 on QWERTY and AZERTY)
HOTKEY_CODE, CTRL, ALT = 46, 1 << 18, 1 << 19


def ax(el, attr):
    err, v = AXUIElementCopyAttributeValue(el, attr, None)
    return None if err else v


APP_DIRS = ["/Applications", os.path.expanduser("~/Applications"), "/System/Applications"]
_no_bar = {}          # pid -> time we last saw it without menu-bar items (re-checked every 30 s)


def candidates():
    """(pid, name, icon) of processes that may own menu-bar items: registered apps, plus app-like
    processes macOS does not list (apps whose launcher hands over to Python, for example)."""
    seen, out = set(), []
    for app in NSWorkspace.sharedWorkspace().runningApplications():
        pid = app.processIdentifier()
        seen.add(pid)
        out.append((pid, app.localizedName() or "", app.icon()))
    ps = subprocess.run(["ps", "-x", "-o", "pid=,comm="], capture_output=True, text=True).stdout
    for line in ps.splitlines():
        pid_s, _, comm = line.strip().partition(" ")
        if not pid_s.isdigit() or int(pid_s) in seen:
            continue
        base = os.path.basename(comm).lower()
        if ".app/Contents/MacOS/" in comm or base.startswith("python"):
            out.append((int(pid_s), "", None))
    return out


def app_icon(name):
    """Icon of /Applications/<name>.app etc., for processes macOS gives us no icon for."""
    for d in APP_DIRS:
        path = os.path.join(d, name + ".app")
        if os.path.exists(path):
            return NSWorkspace.sharedWorkspace().iconForFile_(path)
    return None


def menu_bar_items():
    """[(name, icon, item, x, width, label)] for every menu-bar item; x < 0 = hidden."""
    out, me, now = [], os.getpid(), time.time()
    for pid, name, icon in candidates():
        if pid == me or name in SKIP or now - _no_bar.get(pid, 0) < 30:
            continue
        el = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(el, 0.2)           # a hung app must not hold up the list
        bar = ax(el, "AXExtrasMenuBar")
        kids = (ax(bar, "AXChildren") or []) if bar is not None else []
        if not kids:
            _no_bar[pid] = now
            continue
        for i, item in enumerate(kids):
            pos, size = ax(item, "AXPosition"), ax(item, "AXSize")
            x = AXValueGetValue(pos, kAXValueCGPointType, None)[1].x if pos is not None else -1
            w = AXValueGetValue(size, kAXValueCGSizeType, None)[1].width if size is not None else 0
            desc = ax(item, "AXDescription") or ax(item, "AXTitle") or ax(item, "AXHelp") or ""
            who = name or desc or ax(el, "AXTitle") or f"进程 {pid}"
            label = who + (f" · {desc}" if desc and desc != who else (f" ({i + 1})" if len(kids) > 1 else ""))
            out.append((who, icon or app_icon(who), item, x, w, label))
    return out


class Scanner:
    """Keeps the list fresh in the background so the panel opens instantly."""
    def __init__(self):
        self.items, self.lock = [], threading.Lock()
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                items = menu_bar_items()
                with self.lock:
                    self.items = items
            except Exception as ex:
                print("scan failed:", ex, flush=True)
            time.sleep(3)

    def get(self):
        with self.lock:
            return list(self.items)


def notch_zone(screen):
    """(x0, x1, height) of the notch in screen coordinates, or a strip in the top middle."""
    f = screen.frame()
    top = screen.safeAreaInsets().top if hasattr(screen, "safeAreaInsets") else 0
    left, right = screen.auxiliaryTopLeftArea(), screen.auxiliaryTopRightArea()
    if top and left.size.width and right.size.width:
        return left.origin.x + left.size.width, right.origin.x, top
    return f.origin.x + f.size.width / 2 - 90, f.origin.x + f.size.width / 2 + 90, 24  # no notch


class Controller(NSObject):
    def init(self):
        self = objc.super(Controller, self).init()
        self.scanner = Scanner()
        self.panel = None
        self.items = []
        self.hover_ticks = 0
        self.away_ticks = 0
        self.entered = False      # mouse has been over the panel since it opened
        self.by_key = False       # opened with ⌃⌥M: don't close just because the mouse is elsewhere
        self.armed = True         # after closing, the mouse must leave the notch before it reopens
        return self

    # ------------------------------------------------------------ setup
    def applicationDidFinishLaunching_(self, _):
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0.08, self, "tick:", None, True)
        NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(1 << 10, self.keyDown_)      # key down
        NSEvent.addGlobalMonitorForEventsMatchingMask_handler_((1 << 1) | (1 << 3), self.clickElsewhere_)
        print("刘海菜单 running: rest the mouse on the notch, or press ⌃⌥M", flush=True)

    def applicationShouldHandleReopen_hasVisibleWindows_(self, _a, _b):
        self.show()                                        # opened again from Launchpad: show the panel
        return False

    @objc.python_method
    def keyDown_(self, event):
        flags = event.modifierFlags() & (CTRL | ALT | (1 << 20) | (1 << 17))
        if event.keyCode() == HOTKEY_CODE and flags == CTRL | ALT:
            self.performSelectorOnMainThread_withObject_waitUntilDone_("toggle:", None, False)
        elif event.keyCode() == 53:                        # Esc
            self.hide()

    @objc.python_method
    def clickElsewhere_(self, event):                      # clicks in other apps (not on our panel)
        self.hide()

    def toggle_(self, _):
        if self.panel is not None and self.panel.isVisible():
            self.hide()
        else:
            self.show(by_key=True)

    # ------------------------------------------------------------ hover on the notch
    def tick_(self, _):
        p = NSEvent.mouseLocation()
        screen = next((s for s in NSScreen.screens() if self.inside(s.frame(), p)), NSScreen.mainScreen())
        x0, x1, h = notch_zone(screen)
        top = screen.frame().origin.y + screen.frame().size.height
        on_notch = x0 <= p.x <= x1 and p.y >= top - h - 1
        visible = self.panel is not None and self.panel.isVisible()
        if not visible:
            if not on_notch:
                self.armed = True
            self.hover_ticks = self.hover_ticks + 1 if (on_notch and self.armed) else 0
            if self.hover_ticks * 0.08 >= HOVER_S:
                self.hover_ticks = 0
                self.show(screen)
            return
        f = self.panel.frame()
        near = self.inside(NSMakeRect(f.origin.x - 12, f.origin.y - 12, f.size.width + 24, f.size.height + 40), p)
        self.entered = self.entered or near
        if self.by_key and not self.entered:
            return
        self.away_ticks = 0 if (near or on_notch) else self.away_ticks + 1
        if self.away_ticks * 0.08 > 0.5:
            self.hide()

    @objc.python_method
    def inside(self, r, p):
        return r.origin.x <= p.x <= r.origin.x + r.size.width and r.origin.y <= p.y <= r.origin.y + r.size.height

    # ------------------------------------------------------------ panel
    @objc.python_method
    def show(self, screen=None, by_key=False):
        screen = screen or NSScreen.mainScreen()
        items = self.scanner.get()
        # hidden: no position, or "placed" left of the notch (only app menus live there)
        nx0, nx1, _ = notch_zone(NSScreen.mainScreen())
        has_notch = NSScreen.mainScreen().auxiliaryTopRightArea().size.width > 0
        cut = nx1 if has_notch else 0
        hidden = [t for t in items if t[3] < cut]
        shown = sorted([t for t in items if t[3] >= cut], key=lambda t: -t[3])
        self.items = hidden + shown
        rows = len(self.items) + 4
        height = rows * ROW_H + 24
        x0, x1, h = notch_zone(screen)
        fr = screen.frame()
        rect = NSMakeRect((x0 + x1) / 2 - WIDTH / 2, fr.origin.y + fr.size.height - h - height - 4, WIDTH, height)
        if self.panel is None:
            self.panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                rect, NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel, NSBackingStoreBuffered, False)
            self.panel.setLevel_(NSStatusWindowLevel + 1)
            self.panel.setOpaque_(False)
            self.panel.setBackgroundColor_(NSColor.clearColor())
            self.panel.setHasShadow_(True)
            self.panel.setHidesOnDeactivate_(False)
            self.panel.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces
                                              | NSWindowCollectionBehaviorFullScreenAuxiliary)
        self.panel.setFrame_display_(rect, False)
        bg = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, WIDTH, height))
        bg.setMaterial_(5)                                 # menu
        bg.setState_(1)                                    # active
        bg.setWantsLayer_(True)
        bg.layer().setCornerRadius_(12)
        bg.layer().setMasksToBounds_(True)
        stack = NSStackView.alloc().initWithFrame_(NSMakeRect(8, 8, WIDTH - 16, height - 16))
        stack.setOrientation_(1)                           # vertical
        stack.setAlignment_(1)                             # leading
        stack.setSpacing_(0)

        def header(text):
            t = NSTextField.labelWithString_(text)
            t.setFont_(NSFont.systemFontOfSize_weight_(11, 0.3))
            t.setTextColor_(NSColor.secondaryLabelColor())
            t.setFrameSize_((WIDTH - 24, ROW_H - 6))
            stack.addArrangedSubview_(t)

        header(f"被刘海挡住的图标 · {len(hidden)}" if hidden else "没有被挡住的图标")
        for i, (_who, icon, _item, _x, _w, label) in enumerate(self.items):
            if i == len(hidden):
                header("菜单栏上可见的图标")
            stack.addArrangedSubview_(self.row(i, icon, label))
        foot = NSStackView.alloc().init()
        foot.setOrientation_(0)
        for title, sel in (("开机启动" + (" ✓" if os.path.exists(AGENT) else ""), "toggleLogin:"), ("退出", "quit:")):
            b = NSButton.buttonWithTitle_target_action_(title, self, sel)
            b.setBordered_(False)
            b.setFont_(NSFont.systemFontOfSize_(11))
            b.setContentTintColor_(NSColor.secondaryLabelColor())
            foot.addArrangedSubview_(b)
        hint = NSTextField.labelWithString_("⌃⌥M")
        hint.setFont_(NSFont.systemFontOfSize_(11))
        hint.setTextColor_(NSColor.tertiaryLabelColor())
        foot.addArrangedSubview_(hint)
        stack.addArrangedSubview_(foot)
        bg.addSubview_(stack)
        self.panel.setContentView_(bg)
        self.panel.orderFrontRegardless()
        self.away_ticks = 0
        self.entered = False
        self.by_key = by_key

    @objc.python_method
    def row(self, i, icon, label):
        b = NSButton.buttonWithTitle_target_action_("  " + label, self, "pick:")
        b.setTag_(i)
        b.setBordered_(False)
        b.setAlignment_(0)                                 # left
        b.setFont_(NSFont.systemFontOfSize_(13))
        icon = icon or NSImage.imageNamed_("NSApplicationIcon")
        icon.setSize_((18, 18))
        b.setImage_(icon)
        b.setImagePosition_(2)                             # image left of title
        b.setFrameSize_((WIDTH - 24, ROW_H))
        b.widthAnchor().constraintEqualToConstant_(WIDTH - 24).setActive_(True)
        b.heightAnchor().constraintEqualToConstant_(ROW_H).setActive_(True)
        return b

    @objc.python_method
    def hide(self):
        self.armed = False
        if self.panel is not None:
            self.panel.orderOut_(None)

    def pick_(self, sender):
        i = sender.tag()
        self.hide()
        if 0 <= i < len(self.items):
            item = self.items[i][2]
            # pressing an item blocks until its menu closes: never on the main thread
            threading.Thread(target=lambda: (time.sleep(0.05), AXUIElementPerformAction(item, "AXPress")),
                             daemon=True).start()

    def toggleLogin_(self, _):
        if os.path.exists(AGENT):
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", AGENT], capture_output=True)
            os.remove(AGENT)
        elif os.environ.get("NOTCHMENU_APP"):
            with open(AGENT, "w") as f:
                f.write(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{AGENT_ID}</string>
  <key>ProgramArguments</key><array><string>/usr/bin/open</string><string>-g</string><string>{os.environ["NOTCHMENU_APP"]}</string></array>
  <key>RunAtLoad</key><true/>
</dict></plist>
""")
        self.hide()

    def quit_(self, _):
        NSApplication.sharedApplication().terminate_(None)


def main():
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    ctl = Controller.alloc().init()
    app.setDelegate_(ctl)
    app.run()


if __name__ == "__main__":
    sys.exit(main())
