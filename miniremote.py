"""Mini Remote for Apple TV — a floating, widget-style Apple TV remote for macOS.

Controls an Apple TV over your home network (via pyatv). First launch finds your
Apple TV and walks through a one-time pairing (a 4-digit code shown on the TV).
Optionally sends volume / mute straight to an LG webOS TV.

Not affiliated with or endorsed by Apple Inc. or LG Electronics.
Apple TV is a trademark of Apple Inc.

Keyboard shortcuts while the remote is focused:
  Arrow keys = navigate   Return = select   Esc / Delete = back (Menu)
  Space = play/pause      H = home          +/- = volume    M = mute
"""

import asyncio
import json
import os
import re
import socket
import subprocess
import threading
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

import objc
import pyatv
from pyatv.const import FeatureName, FeatureState, PowerState, Protocol
from pyatv.interface import DeviceListener, PowerListener, PushListener
from AppKit import (
    NSAlert,
    NSApp,
    NSApplication,
    NSBackingStoreBuffered,
    NSButton,
    NSColor,
    NSFont,
    NSImage,
    NSImageSymbolConfiguration,
    NSMakeRect,
    NSPanel,
    NSPopUpButton,
    NSScreen,
    NSTextField,
    NSView,
    NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorFullScreenAuxiliary,
    NSFloatingWindowLevel,
    NSAppearance,
    NSApplicationActivationPolicyRegular,
    NSBezierPath,
    NSVisualEffectView,
    NSVisualEffectMaterialHUDWindow,
    NSVisualEffectBlendingModeBehindWindow,
    NSVisualEffectStateActive,
    NSWindowStyleMaskBorderless,
    NSMenu,
    NSMenuItem,
)
from Foundation import NSBundle, NSObject
from PyObjCTools import AppHelper

APP_NAME = "Mini Remote"
DATA_DIR = Path(os.environ.get("MINIREMOTE_DATA_DIR",
                               Path.home() / "Library" / "Application Support" / "MiniRemote"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = DATA_DIR / "config.json"
CREDS_FILE = DATA_DIR / "credentials.json"

DEFAULT_CONFIG = {"host": None, "name": None, "fallback_ip": None, "lg_asked": False}

W = 210  # window width


# --------------------------------------------------------------------------
# Small file helpers
# --------------------------------------------------------------------------

def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return dict(default)


def save_json(path, data):
    path.write_text(json.dumps(data, indent=2))
    try:
        path.chmod(0o600)
    except Exception:
        pass


class UserCancelled(Exception):
    pass


# --------------------------------------------------------------------------
# Discovery (Bonjour via macOS's built-in dns-sd tool)
# --------------------------------------------------------------------------

def _dns_sd(args, seconds):
    try:
        subprocess.run(["/usr/bin/dns-sd"] + args, capture_output=True, text=True, timeout=seconds)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        return out.decode("utf-8", "replace") if isinstance(out, bytes) else out
    return ""


def browse(service, seconds=3):
    """Instance names advertising a Bonjour service type."""
    names = []
    for line in _dns_sd(["-B", service, "local."], seconds).splitlines():
        parts = line.split(None, 6)
        if len(parts) == 7 and parts[1] == "Add" and parts[6] not in names:
            names.append(parts[6].strip())
    return names


def resolve(name, service, seconds=2):
    """(hostname, txt) for one Bonjour instance."""
    out = _dns_sd(["-L", name, service, "local."], seconds)
    m = re.search(r"can be reached at (\S+?)\.?:\d+", out)
    return (m.group(1) if m else None), out


def discover_apple_tvs():
    tvs = []
    for name in browse("_companion-link._tcp"):
        host, txt = resolve(name, "_companion-link._tcp")
        if host and "rpMd=AppleTV" in txt and all(t[1] != host for t in tvs):
            tvs.append((name, host))
    return tvs


def _ssdp_lg(seconds=3):
    """LG webOS TVs answer this SSDP search even when they don't advertise on Bonjour."""
    import time
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
           "MX: 2\r\nST: urn:lge-com:service:webos-second-screen:1\r\n\r\n").encode()
    found = []
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.settimeout(0.5)
        for _ in range(2):
            s.sendto(msg, ("239.255.255.250", 1900))
        end = time.time() + seconds
        while time.time() < end:
            try:
                data, addr = s.recvfrom(4096)
            except socket.timeout:
                continue
            if b"webos" in data.lower() and addr[0] not in found:
                found.append(addr[0])
    except OSError:
        pass
    finally:
        s.close()
    return found


def discover_lg_tvs():
    tvs = [(f"LG TV ({ip})", ip) for ip in _ssdp_lg()]
    if not tvs:  # fallback: LG TVs with AirPlay advertise on Bonjour
        for name in browse("_airplay._tcp"):
            if name.startswith("[LG]"):
                host, _ = resolve(name, "_airplay._tcp")
                if host:
                    tvs.append((name.replace("[LG]", "LG").strip(), host))
    return tvs


# --------------------------------------------------------------------------
# LG webOS TV (volume / mute) — talks to the TV directly over Wi-Fi
# --------------------------------------------------------------------------

class LGTV:
    """Minimal LG webOS client. Uses an unsigned manifest because newer webOS
    firmware rejects the shared signed one ("blacklisted certificate")."""

    def __init__(self, info):
        self.info = info
        self.ws = None
        self.session = None
        self.n = 0
        self.lock = asyncio.Lock()

    def _ip(self):
        try:
            ip = socket.gethostbyname(self.info.get("host", ""))
            self.info["ip"] = ip
            return ip
        except Exception:
            return self.info.get("ip")

    async def _connect(self, pairing=False):
        import ssl, aiohttp
        from aiowebostv.handshake import REGISTRATION_MESSAGE
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # TV uses a self-signed certificate
        if self.session is None:
            self.session = aiohttp.ClientSession()
        ip = await asyncio.get_running_loop().run_in_executor(None, self._ip)
        self.ws = await self.session.ws_connect(f"wss://{ip}:3001", ssl=ctx, timeout=5)
        perms = REGISTRATION_MESSAGE["payload"]["manifest"]["permissions"]
        payload = {"forcePairing": False, "pairingType": "PROMPT",
                   "manifest": {"manifestVersion": 1, "appVersion": "1.1", "permissions": perms}}
        if self.info.get("client_key"):
            payload["client-key"] = self.info["client_key"]
        await self.ws.send_json({"type": "register", "id": "reg", "payload": payload})
        while True:
            # When pairing, give the user time to press "Accept" on the TV.
            r = json.loads((await self.ws.receive(timeout=90 if pairing else 10)).data)
            if r.get("type") == "registered":
                self.info["client_key"] = r["payload"].get("client-key", self.info.get("client_key"))
                return
            if r.get("type") == "error":
                raise ConnectionError(r.get("error"))

    async def request(self, uri, payload=None):
        async with self.lock:
            for attempt in (1, 2):
                try:
                    if self.ws is None or self.ws.closed:
                        await self._connect()
                    self.n += 1
                    rid = f"r{self.n}"
                    await self.ws.send_json({"type": "request", "id": rid, "uri": uri,
                                             "payload": payload or {}})
                    while True:
                        r = json.loads((await self.ws.receive(timeout=5)).data)
                        if r.get("id") == rid:
                            return r.get("payload", {})
                except Exception:
                    self.ws = None
                    if attempt == 2:
                        raise

    async def pair(self):
        """Shows an 'Allow this device?' prompt on the TV; returns the saved info."""
        await self._connect(pairing=True)
        return self.info

    async def volume_up(self):
        await self.request("ssap://audio/volumeUp")

    async def volume_down(self):
        await self.request("ssap://audio/volumeDown")

    async def toggle_mute(self):
        status = await self.request("ssap://audio/getStatus")
        await self.request("ssap://audio/setMute", {"mute": not status.get("mute", False)})


# --------------------------------------------------------------------------
# Apple TV controller (runs on a background asyncio loop)
# --------------------------------------------------------------------------

class Controller(PushListener, DeviceListener, PowerListener):
    def __init__(self, ui):
        self.ui = ui
        self.loop = asyncio.new_event_loop()
        self.atv = None
        self.config = load_json(CONFIG_FILE, DEFAULT_CONFIG)
        if not CONFIG_FILE.exists():
            save_json(CONFIG_FILE, self.config)
        self.creds = load_json(CREDS_FILE, {})
        self._pin_future = None
        self.lg = LGTV(self.creds["lg"]) if self.creds.get("lg") else None
        self.name = "Apple TV"
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    # -- thread helpers -----------------------------------------------------
    def submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def status(self, text, sub=None):
        AppHelper.callAfter(self.ui.setStatus, text, sub)

    # -- discovery / connection --------------------------------------------
    def _resolve_ip(self):
        try:
            ip = socket.gethostbyname(self.config["host"])
            if ip != self.config.get("fallback_ip"):
                self.config["fallback_ip"] = ip
                save_json(CONFIG_FILE, self.config)
            return ip
        except Exception:
            return self.config.get("fallback_ip")

    async def _find(self):
        ip = await self.loop.run_in_executor(None, self._resolve_ip)
        confs = await pyatv.scan(self.loop, hosts=[ip], timeout=5)
        return confs[0] if confs else None

    async def start(self):
        while True:
            try:
                await self._connect_once()
                return
            except UserCancelled:
                self.status("Not connected", "Dock icon menu → Reconnect")
                return
            except Exception as exc:  # retry forever, quietly
                self.status("Not connected", f"Retrying… ({type(exc).__name__})")
                await asyncio.sleep(5)

    async def _connect_once(self):
        if not self.config.get("host"):
            await self._choose_apple_tv()
        self.status("Searching…", self.config.get("name") or self.config["host"])
        conf = await self._find()
        if conf is None:
            raise ConnectionError("Apple TV not found")

        if "companion" not in self.creds:
            await self._pair(conf, Protocol.Companion, "companion")
        if "airplay" not in self.creds:
            try:
                await self._pair(conf, Protocol.AirPlay, "airplay")
            except Exception:
                # AirPlay is only used for "now playing" info; remote works without it.
                self.creds["airplay"] = None
                save_json(CREDS_FILE, self.creds)

        conf.set_credentials(Protocol.Companion, self.creds["companion"])
        if self.creds.get("airplay"):
            conf.set_credentials(Protocol.AirPlay, self.creds["airplay"])

        self.status("Connecting…", conf.name)
        self.atv = await pyatv.connect(conf, self.loop)
        self.atv.listener = self
        self.atv.power.listener = self
        try:
            if self.atv.features.in_state(FeatureState.Available, FeatureName.PushUpdates):
                self.atv.push_updater.listener = self
                self.atv.push_updater.start()
        except Exception:
            pass
        self.name = conf.name
        self._show_power(self.atv.power.power_state)
        await self._load_apps()
        if not self.lg and not self.config.get("lg_asked"):
            await self.setup_lg(ask=True)

    async def _choose_apple_tv(self):
        self.status("Searching…", "Looking for Apple TVs")
        tvs = await self.loop.run_in_executor(None, discover_apple_tvs)
        if not tvs:
            raise ConnectionError("No Apple TV found on this network")
        if len(tvs) == 1:
            name, host = tvs[0]
        else:
            idx = await self._ask(self.ui.askChoice_, ("Which Apple TV should this remote control?",
                                                       [n for n, _ in tvs]))
            if idx is None:
                raise UserCancelled()
            name, host = tvs[idx]
        self.config.update({"host": host, "name": name})
        save_json(CONFIG_FILE, self.config)

    async def setup_lg(self, ask=False):
        """Offer to send volume/mute straight to an LG webOS TV."""
        tvs = await self.loop.run_in_executor(None, discover_lg_tvs)
        self.config["lg_asked"] = True
        save_json(CONFIG_FILE, self.config)
        if not tvs:
            if not ask:
                self.status(self.name, "No LG TV found on this network")
            return
        names = [n for n, _ in tvs]
        idx = await self._ask(self.ui.askChoice_, (
            "Send volume and mute straight to your LG TV?\n\n"
            "Use this if the volume buttons don't work through the Apple TV. "
            "Your TV will ask you to allow the connection.", names))
        if idx is None:
            return
        name, host = tvs[idx]
        self.status(self.name, "Press Accept on your LG TV…")
        try:
            info = await LGTV({"host": host}).pair()
        except Exception:
            self.status(self.name, "LG TV pairing didn't complete")
            return
        self.creds["lg"] = {"host": host, "ip": info.get("ip"), "client_key": info["client_key"]}
        save_json(CREDS_FILE, self.creds)
        self.lg = LGTV(self.creds["lg"])
        self.status(self.name, "LG TV volume connected")

    async def _ask(self, ui_method, arg):
        self._pin_future = self.loop.create_future()
        AppHelper.callAfter(ui_method, arg)
        return await self._pin_future

    async def _pair(self, conf, protocol, key):
        label = "remote control" if protocol == Protocol.Companion else "now-playing info"
        self.status("Pairing…", f"Check your TV ({label})")
        pairing = await pyatv.pair(conf, protocol, self.loop)
        try:
            await pairing.begin()
            if pairing.device_provides_pin:
                self._pin_future = self.loop.create_future()
                AppHelper.callAfter(self.ui.askPin_, label)
                pin = await self._pin_future
                if pin is None:
                    raise UserCancelled()
                pairing.pin(pin)
            await pairing.finish()
            if not pairing.has_paired:
                raise RuntimeError("Pairing failed (wrong code?)")
            self.creds[key] = pairing.service.credentials
            save_json(CREDS_FILE, self.creds)
        finally:
            await pairing.close()

    async def reconnect(self):
        if self.atv is not None:
            atv, self.atv = self.atv, None
            try:
                atv.listener = None
                atv.close()
            except Exception:
                pass
        await self.start()

    def provide_pin(self, pin):
        if self._pin_future and not self._pin_future.done():
            self.loop.call_soon_threadsafe(self._pin_future.set_result, pin)

    async def _load_apps(self):
        try:
            apps = await self.atv.apps.app_list()
            apps = sorted(apps, key=lambda a: (a.name or "").lower())
            AppHelper.callAfter(self.ui.setApps_, [(a.name, a.identifier) for a in apps])
        except Exception:
            pass

    # -- commands -------------------------------------------------------------
    async def command(self, name):
        if name in ("volume_up", "volume_down", "toggle_mute") and self.lg:
            try:
                await getattr(self.lg, name)()
            except Exception:
                self.status(self.name, "⚠︎ LG TV not reachable (is it on?)")
            return
        if name == "toggle_mute":
            self.status(self.name, "Mute needs LG TV volume (Dock menu)")
            return
        if self.atv is None:
            return
        try:
            if name == "power":
                if self.atv.power.power_state == PowerState.On:
                    await self.atv.power.turn_off()
                else:
                    await self.atv.power.turn_on()
            else:
                await getattr(self.atv.remote_control, name)()
        except Exception as exc:
            self.status(self.name, f"⚠︎ {name}: {type(exc).__name__}")

    async def launch(self, identifier):
        if self.atv:
            try:
                await self.atv.apps.launch_app(identifier)
            except Exception as exc:
                self.status(self.name, f"⚠︎ launch: {type(exc).__name__}")

    async def send_text(self, text):
        if self.atv:
            try:
                await self.atv.keyboard.text_set(text)
            except Exception:
                self.status(self.name, "Select a text box on the TV first")

    # -- pyatv listeners (called on the asyncio thread) -----------------------
    def _show_power(self, state):
        sub = "On" if state == PowerState.On else "Asleep" if state == PowerState.Off else ""
        self.status(self.name, sub)
        AppHelper.callAfter(self.ui.setPowerOn_, state == PowerState.On)

    def powerstate_update(self, old_state, new_state):
        self._show_power(new_state)

    def playstatus_update(self, updater, playstatus):
        parts = [p for p in (playstatus.title, playstatus.artist) if p]
        if parts:
            self.status(self.name, " — ".join(parts))

    def playstatus_error(self, updater, exception):
        pass

    def connection_lost(self, exception):
        self.atv = None
        self.status("Connection lost", "Reconnecting…")
        self.loop.create_task(self.start())

    def connection_closed(self):
        self.atv = None


# --------------------------------------------------------------------------
# UI (AppKit, main thread)
# --------------------------------------------------------------------------

KEYMAP = {123: "left", 124: "right", 125: "down", 126: "up", 36: "select",
          76: "select", 53: "menu", 51: "menu", 49: "play_pause"}
CHARMAP = {"m": "toggle_mute", "h": "home", "+": "volume_up", "=": "volume_up", "-": "volume_down"}


class FlippedView(NSView):
    def isFlipped(self):
        return True

    def mouseDownCanMoveWindow(self):
        return True


class RemotePanel(NSPanel):
    def canBecomeKeyWindow(self):
        return True

    def canBecomeMainWindow(self):
        return True

    def keyDown_(self, event):
        cmd = KEYMAP.get(event.keyCode()) or CHARMAP.get(event.charactersIgnoringModifiers())
        if cmd:
            self.delegate().run_(cmd)
        else:
            objc.super(RemotePanel, self).keyDown_(event)


def rgb(r, g, b, a=1.0):
    return NSColor.colorWithSRGBRed_green_blue_alpha_(r / 255, g / 255, b / 255, a)


BTN_BG = rgb(255, 255, 255, 0.12)
BTN_FLASH = rgb(255, 255, 255, 0.38)
PAD_BG = rgb(255, 255, 255, 0.07)

UI_FILE = DATA_DIR / "ui.json"
PAD = 170
PAD_Y = 98
ROW1_Y = PAD_Y + PAD + 14
COMPACT_H = ROW1_Y + 40 + 16          # header, d-pad, one row of buttons
FULL_H = ROW1_Y + 48 + 52 + 34 + 24 + 16  # + skip row, apps menu, text box
DESKTOP_LEVEL = -1                     # just behind normal windows, like widgets


def make_app_icon():
    """Dock icon: white remote symbol on a dark rounded tile."""
    size = 512
    img = NSImage.alloc().initWithSize_((size, size))
    img.lockFocus()
    NSColor.colorWithSRGBRed_green_blue_alpha_(0.11, 0.11, 0.13, 1).setFill()
    NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        NSMakeRect(40, 40, size - 80, size - 80), 100, 100).fill()
    sym = NSImage.imageWithSystemSymbolName_accessibilityDescription_("appletvremote.gen4.fill", None)
    cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_(260, 0.3)
    cfg = cfg.configurationByApplyingConfiguration_(
        NSImageSymbolConfiguration.configurationWithHierarchicalColor_(NSColor.whiteColor()))
    sym = sym.imageWithSymbolConfiguration_(cfg)
    s = sym.size()
    sym.drawInRect_(NSMakeRect((size - s.width) / 2, (size - s.height) / 2, s.width, s.height))
    img.unlockFocus()
    return img


class AppDelegate(NSObject):
    def applicationDidFinishLaunching_(self, _):
        self.commands = {}
        self.apps = []
        self.prefs = load_json(UI_FILE, {"compact": False, "on_top": True})
        NSApp.setApplicationIconImage_(make_app_icon())
        self.buildMainMenu()
        self.buildWindow()
        self.ctl = Controller(self)
        self.ctl.submit(self.ctl.start())

    def applicationShouldHandleReopen_hasVisibleWindows_(self, app, visible):
        # Clicking the Dock icon brings the remote back.
        self.showRemote_(None)
        return True

    def applicationDockMenu_(self, app):
        return self.buildMenu()

    @objc.python_method
    def savePrefs(self):
        save_json(UI_FILE, self.prefs)

    # -- menus ------------------------------------------------------------------
    @objc.python_method
    def buildMenu(self, menu=None):
        if menu is None:
            menu = NSMenu.alloc().init()
        menu.setAutoenablesItems_(False)
        for title, action, key, state in [
                ("Show Remote", "showRemote:", "r", None),
                ("Hide Remote", "hideRemote:", "", None),
                (None, None, None, None),
                ("Compact Size", "toggleCompact:", "", self.prefs["compact"]),
                ("Keep on Top of Other Windows", "toggleOnTop:", "", self.prefs["on_top"]),
                ("Move to Bottom-Right Corner", "resetPosition:", "", None),
                (None, None, None, None),
                ("Reconnect to Apple TV", "reconnect:", "", None),
                ("Choose a Different Apple TV…", "chooseAppleTV:", "", None),
                ("Set Up LG TV Volume…", "setupLG:", "", None),
                (None, None, None, None),
                ("Quit Mini Remote", "quitApp:", "q", None)]:
            if title is None:
                menu.addItem_(NSMenuItem.separatorItem())
                continue
            item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
            item.setTarget_(self)
            if state is not None:
                item.setState_(1 if state else 0)
            menu.addItem_(item)
        return menu

    def menuNeedsUpdate_(self, menu):
        # Rebuild so checkmarks are current.
        menu.removeAllItems()
        self.buildMenu(menu)

    @objc.python_method
    def buildMainMenu(self):
        main = NSMenu.alloc().init()
        appItem = NSMenuItem.alloc().init()
        main.addItem_(appItem)
        appMenu = NSMenu.alloc().initWithTitle_(APP_NAME)
        appMenu.setDelegate_(self)
        appItem.setSubmenu_(appMenu)
        NSApp.setMainMenu_(main)

    def showRemote_(self, _):
        NSApp.activateIgnoringOtherApps_(True)
        self.panel.makeKeyAndOrderFront_(None)

    def hideRemote_(self, _):
        self.panel.orderOut_(None)

    def resetPosition_(self, _):
        vf = NSScreen.mainScreen().visibleFrame()
        h = self.panel.frame().size.height
        self.panel.setFrameOrigin_((vf.origin.x + vf.size.width - W - 20, vf.origin.y + 20))
        self.showRemote_(None)

    def toggleCompact_(self, _):
        self.prefs["compact"] = not self.prefs["compact"]
        self.savePrefs()
        self.applySize(animate=True)

    def toggleOnTop_(self, _):
        self.prefs["on_top"] = not self.prefs["on_top"]
        self.savePrefs()
        self.panel.setLevel_(NSFloatingWindowLevel if self.prefs["on_top"] else DESKTOP_LEVEL)

    def reconnect_(self, _):
        self.ctl.submit(self.ctl.reconnect())

    def quitApp_(self, _):
        NSApp.terminate_(None)

    def windowShouldClose_(self, sender):
        if sender is self.panel:
            self.panel.orderOut_(None)
            return False
        return True

    # -- window ------------------------------------------------------------
    @objc.python_method
    def applySize(self, animate=False):
        compact = self.prefs["compact"]
        new_h = COMPACT_H if compact else FULL_H
        f = self.panel.frame()
        top = f.origin.y + f.size.height       # keep the top edge where it is
        self.panel.setFrame_display_animate_(NSMakeRect(f.origin.x, top - new_h, W, new_h), True, animate)
        img = "chevron.down" if compact else "chevron.up"
        self.sizeBtn.setImage_(NSImage.imageWithSystemSymbolName_accessibilityDescription_(img, "size"))
        self.sizeBtn.setToolTip_("Expand" if compact else "Collapse")
        for v in self.fullOnly:
            v.setHidden_(compact)

    def buildWindow(self):
        panel = RemotePanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W, FULL_H), NSWindowStyleMaskBorderless, NSBackingStoreBuffered, False)
        panel.setLevel_(NSFloatingWindowLevel if self.prefs["on_top"] else DESKTOP_LEVEL)
        panel.setHidesOnDeactivate_(False)
        panel.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces
                                     | NSWindowCollectionBehaviorFullScreenAuxiliary)
        panel.setAppearance_(NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua"))
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setHasShadow_(True)
        panel.setMovableByWindowBackground_(True)
        panel.setDelegate_(self)

        # Frosted-glass rounded background, like macOS widgets.
        glass = NSVisualEffectView.alloc().initWithFrame_(NSMakeRect(0, 0, W, FULL_H))
        glass.setMaterial_(NSVisualEffectMaterialHUDWindow)
        glass.setBlendingMode_(NSVisualEffectBlendingModeBehindWindow)
        glass.setState_(NSVisualEffectStateActive)
        glass.setWantsLayer_(True)
        glass.layer().setCornerRadius_(22)
        glass.layer().setMasksToBounds_(True)
        glass.setAutoresizingMask_(18)  # width + height sizable
        panel.setContentView_(glass)

        root = FlippedView.alloc().initWithFrame_(NSMakeRect(0, 0, W, FULL_H))
        root.setAutoresizingMask_(18)
        glass.addSubview_(root)
        self.panel = panel

        # Header: status + collapse button
        self.title = self.label(root, NSMakeRect(16, 12, W - 52, 18), 13, True)
        self.subtitle = self.label(root, NSMakeRect(16, 30, W - 52, 16), 11, False)
        self.title.setStringValue_("Apple TV")
        self.sizeBtn = NSButton.alloc().initWithFrame_(NSMakeRect(W - 36, 14, 22, 22))
        self.sizeBtn.setBordered_(False)
        self.sizeBtn.setImagePosition_(1)
        self.sizeBtn.setContentTintColor_(NSColor.secondaryLabelColor())
        self.sizeBtn.setTarget_(self)
        self.sizeBtn.setAction_("toggleCompact:")
        root.addSubview_(self.sizeBtn)

        # Power / Home
        self.powerBtn = self.button(root, NSMakeRect(16, 54, 38, 38), "power", "power", 16, round_=True)
        self.button(root, NSMakeRect(W - 54, 54, 38, 38), "tv", "home", 16, round_=True)
        self.button(root, NSMakeRect((W - 38) / 2, 54, 38, 38), "speaker.slash.fill", "toggle_mute", 14, round_=True)

        # D-pad
        px, py = (W - PAD) // 2, PAD_Y
        pad = NSView.alloc().initWithFrame_(NSMakeRect(px, py, PAD, PAD))
        pad.setWantsLayer_(True)
        pad.layer().setBackgroundColor_(PAD_BG.CGColor())
        pad.layer().setCornerRadius_(PAD / 2)
        root.addSubview_(pad)
        a, mid = 44, PAD // 2
        self.button(root, NSMakeRect(px + mid - a / 2, py + 6, a, a), "chevron.up", "up", 16, clear=True)
        self.button(root, NSMakeRect(px + mid - a / 2, py + PAD - a - 6, a, a), "chevron.down", "down", 16, clear=True)
        self.button(root, NSMakeRect(px + 6, py + mid - a / 2, a, a), "chevron.left", "left", 16, clear=True)
        self.button(root, NSMakeRect(px + PAD - a - 6, py + mid - a / 2, a, a), "chevron.right", "right", 16, clear=True)
        c = 64
        self.button(root, NSMakeRect(px + mid - c / 2, py + mid - c / 2, c, c), None, "select", 13, round_=True, text="OK")

        # Row 1 (always shown): Back, Play/Pause, Volume -, Volume +
        bw, gap = 40, 9
        x0 = (W - (4 * bw + 3 * gap)) / 2
        for i, (sym, cmd, sz) in enumerate([("chevron.backward", "menu", 15),
                                            ("playpause.fill", "play_pause", 15),
                                            ("speaker.wave.1.fill", "volume_down", 13),
                                            ("speaker.wave.3.fill", "volume_up", 13)]):
            self.button(root, NSMakeRect(x0 + i * (bw + gap), ROW1_Y, bw, 40), sym, cmd, sz)

        # Expanded-only: skip row, apps menu, text box
        self.fullOnly = []
        y = ROW1_Y + 48
        sw = 2 * bw + gap
        sx = (W - (2 * sw + gap)) / 2
        self.fullOnly.append(self.button(root, NSMakeRect(sx, y, sw, 40), "gobackward.10", "skip_backward", 15))
        self.fullOnly.append(self.button(root, NSMakeRect(sx + sw + gap, y, sw, 40), "goforward.10", "skip_forward", 15))

        y += 52
        self.appsMenu = NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(14, y, W - 28, 26), True)
        self.appsMenu.addItemWithTitle_("Open an app…")
        self.appsMenu.setTarget_(self)
        self.appsMenu.setAction_("launchApp:")
        self.appsMenu.setEnabled_(False)
        root.addSubview_(self.appsMenu)
        self.fullOnly.append(self.appsMenu)

        y += 34
        self.textField = NSTextField.alloc().initWithFrame_(NSMakeRect(14, y, W - 28, 24))
        self.textField.setPlaceholderString_("Type to TV search box ⏎")
        self.textField.setTarget_(self)
        self.textField.setAction_("sendText:")
        root.addSubview_(self.textField)
        self.fullOnly.append(self.textField)

        # Default spot: bottom-right of the main display; then remembered.
        vf = NSScreen.mainScreen().visibleFrame()
        panel.setFrameOrigin_((vf.origin.x + vf.size.width - W - 20, vf.origin.y + 20))
        panel.setFrameAutosaveName_("AppleTVWidgetRemote")
        self.applySize()

        panel.makeKeyAndOrderFront_(None)
        panel.makeFirstResponder_(None)

    @objc.python_method
    def label(self, parent, frame, size, bold):
        f = NSTextField.labelWithString_("")
        f.setFrame_(frame)
        f.setFont_(NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size))
        f.setTextColor_(NSColor.whiteColor() if bold else NSColor.secondaryLabelColor())
        f.setLineBreakMode_(4)  # truncate tail
        parent.addSubview_(f)
        return f

    @objc.python_method
    def button(self, parent, frame, symbol, cmd, size, round_=False, clear=False, text=None):
        b = NSButton.alloc().initWithFrame_(frame)
        b.setBordered_(False)
        b.setTitle_(text or "")
        if symbol:
            img = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, cmd)
            cfg = NSImageSymbolConfiguration.configurationWithPointSize_weight_(size, 0.3)
            b.setImage_(img.imageWithSymbolConfiguration_(cfg))
            b.setImagePosition_(1)  # image only
        else:
            b.setFont_(NSFont.boldSystemFontOfSize_(size))
        b.setContentTintColor_(NSColor.whiteColor())
        b.setWantsLayer_(True)
        if not clear:
            b.layer().setBackgroundColor_(BTN_BG.CGColor())
        b.layer().setCornerRadius_(frame.size.width / 2 if round_ else 10)
        b.setToolTip_(cmd.replace("_", " ").title())
        b.setTarget_(self)
        b.setAction_("pressed:")
        tag = len(self.commands) + 1
        b.setTag_(tag)
        self.commands[tag] = (cmd, b, clear)
        parent.addSubview_(b)
        return b

    # -- actions -------------------------------------------------------------
    def pressed_(self, sender):
        cmd, btn, clear = self.commands[sender.tag()]
        self.flash(btn, clear)
        self.run_(cmd)

    @objc.python_method
    def run_(self, cmd):
        self.ctl.submit(self.ctl.command(cmd))

    @objc.python_method
    def flash(self, btn, clear):
        btn.layer().setBackgroundColor_(BTN_FLASH.CGColor())
        restore = NSColor.clearColor() if clear else BTN_BG  # keep the NSColor alive
        AppHelper.callLater(0.12, lambda: btn.layer().setBackgroundColor_(restore.CGColor()))

    def launchApp_(self, sender):
        idx = sender.indexOfSelectedItem() - 1
        if 0 <= idx < len(self.apps):
            self.ctl.submit(self.ctl.launch(self.apps[idx][1]))

    def sendText_(self, sender):
        text = sender.stringValue()
        if text:
            self.ctl.submit(self.ctl.send_text(text))
            sender.setStringValue_("")
        self.panel.makeFirstResponder_(None)  # give arrow keys back to the remote

    # -- updates from controller ----------------------------------------------
    @objc.python_method
    def setStatus(self, text, sub):
        self.title.setStringValue_(text or "")
        self.subtitle.setStringValue_(sub or "")

    @objc.python_method
    def setPowerOn_(self, on):
        self.powerBtn.setContentTintColor_(rgb(52, 199, 89) if on else NSColor.whiteColor())

    @objc.python_method
    def setApps_(self, apps):
        self.apps = apps
        self.appsMenu.removeAllItems()
        self.appsMenu.addItemWithTitle_("Open an app…")
        for name, _ in apps:
            self.appsMenu.addItemWithTitle_(name)
        self.appsMenu.setEnabled_(bool(apps))

    @objc.python_method
    def askChoice_(self, arg):
        message, options = arg
        NSApp.activateIgnoringOtherApps_(True)
        alert = NSAlert.alloc().init()
        alert.setMessageText_(APP_NAME)
        alert.setInformativeText_(message)
        popup = NSPopUpButton.alloc().initWithFrame_pullsDown_(NSMakeRect(0, 0, 240, 26), False)
        for o in options:
            popup.addItemWithTitle_(o)
        alert.setAccessoryView_(popup)
        alert.addButtonWithTitle_("OK")
        alert.addButtonWithTitle_("Not Now")
        resp = alert.runModal()
        self.ctl.provide_pin(popup.indexOfSelectedItem() if resp == 1000 else None)

    def setupLG_(self, _):
        self.ctl.submit(self.ctl.setup_lg())

    def chooseAppleTV_(self, _):
        self.ctl.config["host"] = None
        self.ctl.submit(self.ctl.reconnect())

    @objc.python_method
    def askPin_(self, label):
        NSApp.activateIgnoringOtherApps_(True)
        alert = NSAlert.alloc().init()
        alert.setMessageText_("Pair with your Apple TV")
        alert.setInformativeText_(
            f"Enter the 4-digit code now showing on your TV.\n(This pairing is for {label}.)")
        field = NSTextField.alloc().initWithFrame_(NSMakeRect(0, 0, 120, 24))
        field.setPlaceholderString_("1234")
        alert.setAccessoryView_(field)
        alert.addButtonWithTitle_("Pair")
        alert.addButtonWithTitle_("Cancel")
        alert.window().setInitialFirstResponder_(field)
        resp = alert.runModal()
        pin = None
        if resp == 1000:  # first button
            digits = "".join(ch for ch in field.stringValue() if ch.isdigit())
            pin = int(digits) if digits else None
        self.ctl.provide_pin(pin)


def main():
    # Show "Mini Remote" (not "Python") as the app name in the menu bar.
    info = NSBundle.mainBundle().infoDictionary()
    if info is not None:
        info["CFBundleName"] = APP_NAME
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyRegular)  # Dock icon
    delegate = AppDelegate.alloc().init()
    app.setDelegate_(delegate)
    app.activateIgnoringOtherApps_(True)
    AppHelper.runEventLoop()


if __name__ == "__main__":
    main()
