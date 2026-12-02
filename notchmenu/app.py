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
import Quartz
from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSBackingStoreBuffered,
    NSBox,
    NSButton,
    NSColor,
    NSEvent,
    NSFont,
    NSImage,
    NSMakePoint,
    NSMakeRect,
    NSMenu,
    NSMenuItem,
    NSPanel,
    NSScreen,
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
    AXUIElementGetPid,
    AXUIElementPerformAction,
    AXUIElementSetMessagingTimeout,
    AXValueGetValue,
    kAXTrustedCheckOptionPrompt,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)
from Foundation import NSObject, NSTimer

ICON, GAP, PAD, DIVIDER = 30, 4, 7, 13       # one row of icons
HOVER_S = 0.25                      # rest this long on the notch to open the panel
AGENT_ID = "io.github.ziyang-xu.notchmenu"
AGENT = os.path.expanduser(f"~/Library/LaunchAgents/{AGENT_ID}.plist")
# system agents whose items are never pushed out (clock, Control Center ...): not worth listing
SKIP = {"MenuBarAgent", "SystemUIServer", "Control Center", "ControlCenter", "TextInputMenuAgent", "Spotlight"}

# key codes for the ⌃⌥M hotkey (M is 46 on QWERTY and AZERTY)
HOTKEY_CODE, CTRL, ALT = 46, 1 << 18, 1 << 19


def below(view):
    """Point just under a view's bottom-left corner, in its own coordinates (buttons are flipped)."""
    h = view.bounds().size.height
    return NSMakePoint(0, h + 6) if view.isFlipped() else NSMakePoint(0, -6)


def ax_pid(el):
    err, pid = AXUIElementGetPid(el, None)
    return None if err else pid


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
        self.screen = None
        self.targets = []         # AX menu items behind the copied menu's entries
        self.hint_panel = None
        return self

    # ------------------------------------------------------------ setup
    def applicationDidFinishLaunching_(self, _):
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0.08, self, "tick:", None, True)
        NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(1 << 10, self.keyDown_)      # key down (other apps)
        NSEvent.addLocalMonitorForEventsMatchingMask_handler_(1 << 10, self.localKey_)      # ... and ours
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
    def localKey_(self, event):
        self.keyDown_(event)
        return event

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

    # ------------------------------------------------------------ panel: one row of icons
    @objc.python_method
    def show(self, screen=None, by_key=False):
        screen = screen or NSScreen.mainScreen()
        items = self.scanner.get()
        # hidden: no position, or "placed" left of the notch (only app menus live there)
        nx0, nx1, h = notch_zone(screen)
        has_notch = screen.auxiliaryTopRightArea().size.width > 0
        cut = nx1 if has_notch else 0
        hidden = [t for t in items if t[3] < cut]
        shown = sorted([t for t in items if t[3] >= cut], key=lambda t: -t[3])
        self.items = hidden + shown
        self.screen = screen

        n = len(self.items)
        width = PAD * 2 + n * (ICON + GAP) + (DIVIDER if hidden and shown else 0) + ICON
        height = ICON + PAD * 2
        fr = screen.frame()
        left = min(max((nx0 + nx1) / 2 - width / 2, fr.origin.x + 8), fr.origin.x + fr.size.width - width - 8)
        rect = NSMakeRect(left, fr.origin.y + fr.size.height - h - height - 6, width, height)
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
        bg = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, width, height))
        bg.setMaterial_(5)                                 # menu
        bg.setState_(1)                                    # always active
        bg.setWantsLayer_(True)
        bg.layer().setCornerRadius_(height / 2)
        bg.layer().setMasksToBounds_(True)

        x = PAD
        for i, (_who, icon, _item, _x, _w, label) in enumerate(self.items):
            if i == len(hidden) and hidden:
                line = NSBox.alloc().initWithFrame_(NSMakeRect(x + DIVIDER / 2 - 0.5, PAD + 3, 1, ICON - 6))
                line.setBoxType_(2)                        # separator
                bg.addSubview_(line)
                x += DIVIDER
            b = self.icon_button(icon, label + ("（被刘海挡住）" if i < len(hidden) else ""), "pick:", i, x)
            if i < len(hidden):
                b.setAlphaValue_(1.0)
            bg.addSubview_(b)
            x += ICON + GAP
        more = self.icon_button(NSImage.imageWithSystemSymbolName_accessibilityDescription_("ellipsis.circle", None),
                                "刘海菜单设置", "more:", -1, x)
        bg.addSubview_(more)
        self.panel.setContentView_(bg)
        self.panel.orderFrontRegardless()
        self.away_ticks = 0
        self.entered = False
        self.by_key = by_key

    @objc.python_method
    def icon_button(self, icon, tip, action, tag, x):
        b = NSButton.alloc().initWithFrame_(NSMakeRect(x, PAD, ICON, ICON))
        b.setBordered_(False)
        b.setTarget_(self)
        b.setAction_(action)
        b.setTag_(tag)
        icon = (icon or NSImage.imageNamed_("NSApplicationIcon")).copy()
        icon.setSize_((ICON - 4, ICON - 4))
        b.setImage_(icon)
        b.setImagePosition_(1)                             # image only
        b.setToolTip_(tip)
        return b

    @objc.python_method
    def hide(self):
        self.armed = False
        if self.panel is not None:
            self.panel.orderOut_(None)

    # ------------------------------------------------------------ opening an item
    def pick_(self, sender):
        i = sender.tag()
        if not 0 <= i < len(self.items):
            return
        who, _icon, item, _x, _w, _label = self.items[i]
        real = ax(item, "AXChildren")
        if real:                                           # a normal menu: show a copy right here
            self.pop_copy(real[0], sender)
            return
        self.hide()                                        # custom click handling: press it and see
        pid = ax_pid(item)
        threading.Thread(target=self.press_and_check, args=(item, who, pid), daemon=True).start()

    @objc.python_method
    def pop_copy(self, ax_menu, button):
        """Rebuild the item's menu (titles, check marks, submenus, disabled lines) as our own NSMenu
        under the clicked icon; choosing an entry presses the real one (works with the menu closed)."""
        self.targets = []

        def build(ax_m):
            m = NSMenu.alloc().init()
            m.setAutoenablesItems_(False)
            for el in ax(ax_m, "AXChildren") or []:
                title = ax(el, "AXTitle") or ""
                sub = ax(el, "AXChildren") or []
                if not title and not sub:
                    m.addItem_(NSMenuItem.separatorItem())
                    continue
                mi = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "choose:" if not sub else None, "")
                mi.setTarget_(self)
                mi.setEnabled_(bool(ax(el, "AXEnabled")))
                if ax(el, "AXMenuItemMarkChar"):
                    mi.setState_(1)
                if sub:
                    mi.setSubmenu_(build(sub[0]))
                else:
                    mi.setTag_(len(self.targets))
                    self.targets.append(el)
                m.addItem_(mi)
            return m

        menu = build(ax_menu)
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        menu.popUpMenuPositioningItem_atLocation_inView_(None, below(button), button)   # blocks while open
        self.hide()
        NSApplication.sharedApplication().hide_(None)      # give the keyboard back to the app you were in

    def choose_(self, sender):
        i = sender.tag()
        if 0 <= i < len(self.targets):
            el = self.targets[i]
            threading.Thread(target=lambda: (time.sleep(0.05), AXUIElementPerformAction(el, "AXPress")),
                             daemon=True).start()

    @objc.python_method
    def press_and_check(self, item, who, pid):
        """Apps that draw their own menu: press the item; if nothing shows up, explain why."""
        def windows():
            return {w["kCGWindowNumber"] for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, 0)
                    if w["kCGWindowOwnerPID"] == pid}
        before = windows()
        time.sleep(0.05)
        AXUIElementPerformAction(item, "AXPress")
        time.sleep(0.8)
        if not windows() - before:
            self.performSelectorOnMainThread_withObject_waitUntilDone_(
                "hint:", f"「{who}」的图标被刘海挡住时打不开（它自己处理点击）。请在 系统设置 → 菜单栏 里关掉一些图标，给它腾出位置。", False)

    def hint_(self, text):
        screen = self.screen or NSScreen.mainScreen()
        nx0, nx1, h = notch_zone(screen)
        fr = screen.frame()
        label = NSTextField.wrappingLabelWithString_(text)
        label.setFont_(NSFont.systemFontOfSize_(12))
        label.setPreferredMaxLayoutWidth_(320)
        size = label.fittingSize()
        w, hh = size.width + 28, size.height + 20
        rect = NSMakeRect((nx0 + nx1) / 2 - w / 2, fr.origin.y + fr.size.height - h - hh - 6, w, hh)
        if getattr(self, "hint_panel", None) is None:
            p = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                rect, NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel, NSBackingStoreBuffered, False)
            p.setLevel_(NSStatusWindowLevel + 1)
            p.setOpaque_(False)
            p.setBackgroundColor_(NSColor.clearColor())
            p.setHasShadow_(True)
            p.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary)
            self.hint_panel = p
        self.hint_panel.setFrame_display_(rect, False)
        bg = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, w, hh))
        bg.setMaterial_(5)
        bg.setState_(1)
        bg.setWantsLayer_(True)
        bg.layer().setCornerRadius_(12)
        label.setFrame_(NSMakeRect(14, 10, size.width, size.height))
        bg.addSubview_(label)
        self.hint_panel.setContentView_(bg)
        self.hint_panel.orderFrontRegardless()
        self.performSelector_withObject_afterDelay_("hideHint:", None, 5.0)

    def hideHint_(self, _):
        if getattr(self, "hint_panel", None) is not None:
            self.hint_panel.orderOut_(None)

    def more_(self, sender):
        m = NSMenu.alloc().init()
        m.setAutoenablesItems_(False)
        for title, sel, on in (("开机启动", "toggleLogin:", os.path.exists(AGENT)),
                               ("快捷键 ⌃⌥M · 或鼠标停在刘海上", None, False),
                               ("退出刘海菜单", "quit:", False)):
            mi = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, sel, "")
            if sel:
                mi.setTarget_(self)
            else:
                mi.setEnabled_(False)
            mi.setState_(1 if on else 0)
            m.addItem_(mi)
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        m.popUpMenuPositioningItem_atLocation_inView_(None, below(sender), sender)
        self.hide()
        NSApplication.sharedApplication().hide_(None)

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
