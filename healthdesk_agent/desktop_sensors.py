"""Read local desktop metadata into coarse signals. Never capture pixels, audio or camera state."""
from __future__ import annotations

import ctypes
import hashlib
import http.client
import json
import math
import os
import re
import socket
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from .desktop_context import DesktopSignals

_SALT = os.urandom(16)  # process-local; neither app names nor stable device identifiers leave here
_BROWSERS = {"chrome", "msedge", "brave", "firefox", "vivaldi", "opera"}
_CALL_APPS = {"zoom", "wemeetapp", "voovmeeting", "webex", "ciscowebexmeetings"}
_CHAT = {"teams", "ms-teams", "feishu", "lark", "dingtalk", "wxwork", "wechat", "weixin", "slack"}
_GROUPS = {
    "coding": {"code", "code - insiders", "devenv", "pycharm64", "idea64", "cursor", "windsurf"},
    "documents": {"winword", "excel", "powerpnt", "wps", "et", "wpp", "onenote", "notepad"},
    "research": {"acrord32", "acrobat", "zotero", "sumatrapdf", "foxitpdfreader"},
    "design": {"altiumdesigner", "dxp", "acad", "kicad", "lceda-pro", "figma", "photoshop"},
    "video": {"vlc", "potplayermini64", "mpv"},
    "communication": _CHAT,
    "meeting_app": _CALL_APPS,
}
_BROWSER_CALL = re.compile(r"\bmeet\s*[-–—]\s*[a-z]{3}-[a-z]{4}-[a-z]{3}\b|"
                           r"^(?:zoom meeting|microsoft teams meeting|webex meeting)\b|"
                           r"(?:腾讯|飞书|钉钉)会议.{0,20}(?:会议中|开会中)")
_NATIVE_CALL = re.compile(r"会议中|通话中|正在开会|参会中|正在通话|视频会议中|"
                          r"(?:腾讯会议|会议号|会议\s?id)\s*[:：#\- ]*\d{3}[- ]?\d{3}[- ]?\d{3,5}\b|"
                          r"\b(?:in a call|meeting in progress|in a meeting|zoom meeting|"
                          r"webex meeting|meeting with .+|call with .+)\b")
_SHARE = re.compile(r"正在共享(?:屏幕|您的屏幕|此标签页|窗口)|停止共享|"
                    r"\b(?:you are sharing|sharing your screen|stop sharing)\b")
_HANDOFF = 12.0  # seconds of continuity while windows disappear or a provider refreshes


def _app(raw) -> str:
    if not isinstance(raw, str):
        return ""
    name = raw.replace("\\", "/").split("/")[-1].lower().removesuffix(".exe")
    return "" if name in {"unknown", "none", "null", "restricted"} else name


def _web_parts(url: str) -> tuple[str, str]:
    # Do not cache raw URLs in a memoized URL parser. Only domain/path are used locally.
    match = re.match(r"^https?://([a-z0-9.-]+)(?::\d+)?(/[^?#]*)?(?:[?#]|$)", url.lower())
    return (match[1], match[2] or "/") if match else ("", "")


def _domain(host: str, *names: str) -> bool:
    return any(host == name or host.endswith("." + name) for name in names)


def _category(app: str, title: str, host: str, path: str) -> str:
    if not app:
        return "unknown"
    if app not in _BROWSERS:
        return next((key for key, apps in _GROUPS.items() if app in apps), "other")
    if (_domain(host, "arxiv.org", "openreview.net", "scholar.google.com", "pubmed.ncbi.nlm.nih.gov",
                "semanticscholar.org", "ieeexplore.ieee.org", "aclanthology.org")
            or path.endswith(".pdf") or re.search(r"\.pdf\b|\barxiv\b|google scholar|谷歌学术|中国知网", title)):
        return "research"
    if _domain(host, "docs.google.com", "docs.qq.com", "office.com", "notion.so"):
        return "documents"
    if _domain(host, "youtube.com", "bilibili.com"):
        return "video"
    return "browser"


def _call_site(host: str, path: str) -> bool:
    return (
        host == "meet.google.com" and bool(re.match(r"^/(?:[a-z]{3}-[a-z]{4}-[a-z]{3}|lookup/)", path))
        or _domain(host, "zoom.us", "zoom.com") and path.startswith(("/wc/", "/j/"))
        or _domain(host, "teams.microsoft.com", "teams.live.com") and path.startswith(("/meet/", "/l/meetup-join/", "/v2/meeting"))
        or _domain(host, "meeting.tencent.com", "voovmeeting.com") and path.startswith(("/dm/", "/join/", "/webinar/"))
        or _domain(host, "vc.feishu.cn", "vc.larksuite.com", "meeting.dingtalk.com")
    )


def _get_json(path: str):
    """GET on a fixed numeric loopback endpoint, without proxy, redirects, cookies or logs."""
    connection = http.client.HTTPConnection("127.0.0.1", 5600, timeout=0.25)
    try:
        connection.request("GET", "/api/0/buckets/" + path)
        reply = connection.getresponse()
        if reply.status == 200:
            body = reply.read(256 * 1024 + 1)
            if len(body) <= 256 * 1024:
                return json.loads(body)
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        pass
    finally:
        connection.close()
    return None


def _fresh(rows, now: float, ttl: float):
    """AW merges identical heartbeats, so recency uses the END of the event."""
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        return {}
    event = rows[0]
    try:
        start = datetime.fromisoformat(str(event["timestamp"]).replace("Z", "+00:00"))
        duration = float(event.get("duration", 0))
        if start.tzinfo is None or not math.isfinite(duration) or duration < 0:
            return {}
        age = now - (start.timestamp() + duration)
        if -3 <= age <= ttl and isinstance(event.get("data"), dict):
            return event["data"]
    except (KeyError, ValueError, OSError, OverflowError, TypeError):
        pass
    return {}


def _buckets(metadata, hostname):
    result = {}
    if not isinstance(metadata, dict):
        return result
    local = hostname.casefold()
    for key, item in metadata.items():
        if not isinstance(key, str) or not isinstance(item, dict):
            continue
        if str(item.get("hostname") or "").casefold() not in {local, "unknown", ""}:
            continue
        prefix = key.casefold().removesuffix("_" + local)
        if prefix in {"aw-watcher-window", "aw-watcher-afk", "aw-watcher-ms-presence"}:
            if prefix != key.casefold():
                result[prefix.removeprefix("aw-watcher-")] = key
        elif prefix.startswith("aw-watcher-web-"):
            browser = prefix.removeprefix("aw-watcher-web-")
            if browser in _BROWSERS and (browser not in result or prefix != key.casefold()):
                result[browser] = key
    return result


@dataclass(repr=False)
class _Local:
    app: str = ""
    title: str = ""
    idle: bool | None = None
    state: int = 0
    background_call: bool = False
    background_sharing: bool = False
    # No tab identifiers or names. Map (HWND, owning PID) to a single meeting flag.
    browsers: dict[tuple[int, int], bool] = field(default_factory=dict)


def _window_flags(app: str, title: str) -> tuple[bool, bool]:
    if app in _BROWSERS:
        return bool(_BROWSER_CALL.search(title)), bool(_SHARE.search(title))
    if app in _CALL_APPS or app in _CHAT:
        return bool(_NATIVE_CALL.search(title)), bool(_SHARE.search(title))
    if app in {"powerpnt", "wpp"}:
        return False, bool(re.search(r"powerpoint slide show|幻灯片放映|演示者视图", title))
    return False, False


def _only_guard_fullscreen(user, foreground) -> bool:
    """Ignore a generic fullscreen flag caused by our non-activating tint alone."""
    from ctypes import wintypes as wt

    if not foreground:
        return False
    user.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
    user.FindWindowW.restype = wt.HWND
    overlay = user.FindWindowW(None, "HealthDesk D3 Overlay")
    if not overlay or not user.IsWindowVisible(overlay):
        return False

    class Monitor(ctypes.Structure):
        _fields_ = [("size", wt.DWORD), ("bounds", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]

    user.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    user.MonitorFromWindow.restype = wt.HANDLE
    user.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(Monitor)]
    user.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    display = user.MonitorFromWindow(foreground, 2)
    info, rect = Monitor(ctypes.sizeof(Monitor)), wt.RECT()
    if not (display and user.GetMonitorInfoW(display, ctypes.byref(info))
            and user.GetWindowRect(foreground, ctypes.byref(rect))):
        return False
    bounds = info.bounds
    return (rect.left > bounds.left or rect.top > bounds.top or rect.right < bounds.right
            or rect.bottom < bounds.bottom)


def _windows() -> _Local:
    """Read top-level captions only for the supported apps. No UI actions or device access."""
    result = _Local()
    if os.name != "nt":
        return result
    from ctypes import wintypes as wt

    user, kernel, shell = (ctypes.WinDLL(name) for name in ("user32", "kernel32", "shell32"))
    enum_callback = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    class LastInput(ctypes.Structure):
        _fields_ = [("size", wt.UINT), ("tick", wt.DWORD)]

    user.GetForegroundWindow.restype = wt.HWND
    user.EnumWindows.argtypes = [enum_callback, wt.LPARAM]
    user.IsWindowVisible.argtypes = [wt.HWND]
    user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    last = LastInput(ctypes.sizeof(LastInput), 0)
    if user.GetLastInputInfo(ctypes.byref(last)):
        result.idle = (kernel.GetTickCount() - last.tick) % (2**32) >= 180_000
    # QUERY_USER_NOTIFICATION_STATE: 1 away/locked, 2 busy, 3 full screen, 4 presenting, 6 quiet.
    status = ctypes.c_int()
    if shell.SHQueryUserNotificationState(ctypes.byref(status)) == 0:
        result.state = status.value
    foreground = user.GetForegroundWindow()
    if result.state == 2 and _only_guard_fullscreen(user, foreground):
        result.state = 5
    names: dict[int, str] = {}

    def process_name(pid):
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            length = wt.DWORD(2048)
            path = ctypes.create_unicode_buffer(length.value)
            if kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
                return _app(path.value)
            return ""
        finally:
            kernel.CloseHandle(handle)

    @enum_callback
    def visit(hwnd, _):
        if hwnd != foreground and not user.IsWindowVisible(hwnd):
            return True
        pid = wt.DWORD()
        if not user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
            return True
        if pid.value == os.getpid():
            # The pet or guard can own the sampler. Recognize its foreground
            # window without sending synchronous title queries to our UI thread.
            if hwnd == foreground:
                result.app = "healthdesk"
            return True
        if pid.value not in names:
            names[pid.value] = process_name(pid.value)
        app = names[pid.value]
        title = ""
        if app in _BROWSERS or app in _CALL_APPS or app in _CHAT or app in {"powerpnt", "wpp"}:
            buf = ctypes.create_unicode_buffer(512)
            user.GetWindowTextW(hwnd, buf, len(buf))
            title = buf.value.lower()
        call, share = _window_flags(app, title)
        if app in _BROWSERS:
            result.browsers[(hwnd, pid.value)] = call
        if hwnd == foreground:
            result.app, result.title = app, title
        else:
            result.background_call |= call
            result.background_sharing |= share
        return True

    user.EnumWindows(visit, 0)
    return result


# Only after a known meeting caption disappears: look at the browser tab strip
# in that same process/window. Static program, no page text, no tab names returned.
# Keeping UI Automation out of the polling process also bounds a hung provider.
_TAB_CHECK = r"""
$ErrorActionPreference = 'Stop'
try {
    $pair = [Console]::ReadLine().Split(',')
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes
    $element = [System.Windows.Automation.AutomationElement]
    $types = [System.Windows.Automation.ControlType]
    $scope = [System.Windows.Automation.TreeScope]::Descendants
    $window = $element::FromHandle([IntPtr]([long]$pair[0]))
    if (!$window -or $window.Current.ProcessId -ne [int]$pair[1]) { exit 2 }
    $stripType = [System.Windows.Automation.PropertyCondition]::new($element::ControlTypeProperty, $types::Tab)
    $strip = $window.FindFirst($scope, $stripType)
    if (!$strip) { exit 2 }
    $tabType = [System.Windows.Automation.PropertyCondition]::new($element::ControlTypeProperty, $types::TabItem)
    $items = $strip.FindAll($scope, $tabType)
    if (!$items.Count) { exit 2 }
    foreach ($item in $items) {
        if ($item.Current.Name -match '\bMeet\s*[-–—]\s*[a-z]{3}-[a-z]{4}-[a-z]{3}\b|^(Zoom Meeting|Microsoft Teams Meeting|Webex Meeting)\b|(腾讯|飞书|钉钉)会议.{0,20}会议中') { exit 10 }
    }
    exit 0
} catch { exit 2 }
"""


def _meeting_tab(identity: tuple[int, int]) -> bool | None:
    hwnd, pid = identity
    powershell = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                              "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    try:
        check = subprocess.run(
            [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
             "-Command", _TAB_CHECK],
            input=f"{hwnd},{pid}\n".encode("ascii"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=2.0,
        )
        return {10: True, 0: False}.get(check.returncode)
    except (OSError, subprocess.TimeoutExpired):
        return None


class DesktopSensors:
    """Single local poller. Retains no titles, URLs or document contents between polls."""

    def __init__(self):
        self._bids: dict[str, str] = {}
        self._discover_at = 0.0
        self._last_call = float("-inf")
        self._last_share = float("-inf")
        self._teams_protected = False
        self._tab_checks: dict[tuple[int, int], float] = {}
        self._next_check = 0.0

    def _hidden_meeting(self, native: _Local, clock: float) -> bool:
        """An inactive call tab is only a hint. Never inspect a newly opened normal browser."""
        seen = native.browsers
        self._tab_checks = {key: at for key, at in self._tab_checks.items() if key in seen}
        for key, call in seen.items():
            if call:
                self._tab_checks[key] = clock
        hidden = [key for key in self._tab_checks if not seen[key]]
        if not hidden:
            return False
        if clock >= self._next_check and native.state != 1:
            key = min(hidden, key=self._tab_checks.get)
            result = _meeting_tab(key)
            self._next_check = clock + 30  # at most two checks per minute across all browsers
            if result is True:
                self._tab_checks[key] = clock
            elif result is False or clock - self._tab_checks[key] >= 60:
                # Provider missing or unresponsive: short grace, then manual DND is needed.
                del self._tab_checks[key]
        return any(not seen[key] for key in self._tab_checks)

    def _activitywatch(self, now: float):
        clock = time.monotonic()
        if clock >= self._discover_at:
            self._bids = _buckets(_get_json(""), socket.gethostname())
            self._discover_at = clock + (30 if self._bids else 5)
        events = {}
        # Always try the safety-relevant channels before optional web extensions.
        for kind in sorted(self._bids, key=lambda key: key in _BROWSERS):
            bid = self._bids[kind]
            if time.monotonic() - clock > 0.8:
                break
            rows = _get_json(quote(bid, safe="") + "/events?limit=1")
            data = _fresh(rows, now, 50 if kind == "ms-presence" else 20)
            if data:
                events[kind] = data
        return events

    def sample(self) -> DesktopSignals:
        from .desktop_context import DesktopSignals

        aw = self._activitywatch(time.time())
        try:
            native = _windows()
        except (OSError, AttributeError):
            native = _Local()
        clock = time.monotonic()
        window = aw.get("window", {})
        app = native.app or _app(window.get("app"))
        title = native.title
        if not title and app == _app(window.get("app")):
            title = str(window.get("title") or "")[:512].lower()
        idle_label = aw.get("afk", {}).get("status")
        idle = native.idle
        if idle is None and idle_label in ("afk", "not-afk"):
            idle = idle_label == "afk"

        call, share = _window_flags(app, title)
        call |= native.background_call
        share |= native.background_sharing or native.state == 4
        hint = self._hidden_meeting(native, clock)
        host = path = ""
        for browser in _BROWSERS:
            data = aw.get(browser) or {}
            if not data or data.get("incognito"):
                continue
            site, route = _web_parts(str(data.get("url") or "")[:4096])
            hint |= _call_site(site, route)
            if app == browser:
                host, path = site, route
        if app in _BROWSERS:
            host_from_aw, route = _web_parts(str(window.get("url") or "")[:4096])
            if host_from_aw and _app(window.get("app")) == app:
                hint |= _call_site(host_from_aw, route)
                if not host:
                    host, path = host_from_aw, route
            hint |= bool(re.search(r"\bgoogle meet\b|腾讯会议\s*[-|]\s*加入会议", title))

        presence = aw.get("ms-presence", {})
        activity = presence.get("activity")
        in_call = activity in ("InACall", "InAMeeting", "Presenting", "InAConferenceCall")
        if in_call:
            self._teams_protected = True
        elif activity in ("Available", "Away", "AvailableIdle", "Offline", "BeRightBack"):
            self._teams_protected = False
        call |= in_call
        share |= activity == "Presenting"
        dnd = native.state in (2, 3, 6) or activity in ("DoNotDisturb", "Focusing", "Busy")
        if call:
            self._last_call = clock
        if share:
            self._last_share = clock
        call |= clock - self._last_call < _HANDOFF
        share |= clock - self._last_share < _HANDOFF
        has_native = bool(native.app or native.state or native.idle is not None
                          or native.background_call or native.background_sharing)
        source = ("combined" if has_native else "activitywatch") if aw else (
            "windows" if has_native else "unavailable")
        # Do not turn a lost Teams heartbeat or blind poll into a statement of availability.
        unknown = not app or (self._teams_protected and not in_call)
        return DesktopSignals(
            category=_category(app, title, host, path),
            app_key=hashlib.blake2s(app.encode("utf-8", "replace"), key=_SALT,
                                    digest_size=12).hexdigest() if app else "",
            idle=idle, meeting=True if call else None if unknown else False,
            sharing=True if share else None if not app else False,
            locked=native.state == 1, dnd=dnd, source=source, meeting_hint=hint,
        )
