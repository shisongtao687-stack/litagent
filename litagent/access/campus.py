from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CampusPreset:
    code: str
    name: str
    domain: str
    vpn_server: str
    vpn_portal: str
    vpn_client: str
    ssid_tokens: tuple[str, ...]
    org_tokens: tuple[str, ...] = ()


CAMPUS_PRESETS: tuple[CampusPreset, ...] = (
    CampusPreset(
        code="mcut",
        name="明志科技大學 (MCUT)",
        domain="mcut.edu.tw",
        vpn_server="vpn.mcut.edu.tw",
        vpn_portal="https://vpn.mcut.edu.tw",
        vpn_client="Cisco AnyConnect / Cisco Secure Client",
        ssid_tokens=("mcut",),
        org_tokens=("ming chi", "mcut"),
    ),
    CampusPreset(
        code="ntu",
        name="國立臺灣大學 (NTU)",
        domain="ntu.edu.tw",
        vpn_server="vpn.ntu.edu.tw",
        vpn_portal="https://vpn.ntu.edu.tw",
        vpn_client="Cisco AnyConnect / SSL VPN",
        ssid_tokens=("ntu", "ntu_peap"),
        org_tokens=("national taiwan university", "ntu.edu.tw"),
    ),
    CampusPreset(
        code="nthu",
        name="國立清華大學 (NTHU)",
        domain="nthu.edu.tw",
        vpn_server="sslvpn.nthu.edu.tw",
        vpn_portal="https://sslvpn.nthu.edu.tw",
        vpn_client="SSL VPN",
        ssid_tokens=("nthu",),
        org_tokens=("national tsing hua", "nthu.edu.tw"),
    ),
    CampusPreset(
        code="nycu",
        name="國立陽明交通大學 (NYCU)",
        domain="nycu.edu.tw",
        vpn_server="vpn.nycu.edu.tw",
        vpn_portal="https://vpn.nycu.edu.tw",
        vpn_client="SSL VPN",
        ssid_tokens=("nycu", "nctu"),
        org_tokens=("yang ming chiao tung", "nycu.edu.tw"),
    ),
    CampusPreset(
        code="ncku",
        name="國立成功大學 (NCKU)",
        domain="ncku.edu.tw",
        vpn_server="vpn.ncku.edu.tw",
        vpn_portal="https://vpn.ncku.edu.tw",
        vpn_client="SSL VPN",
        ssid_tokens=("ncku",),
        org_tokens=("cheng kung", "ncku.edu.tw"),
    ),
    CampusPreset(
        code="ntust",
        name="國立臺灣科技大學 (NTUST)",
        domain="ntust.edu.tw",
        vpn_server="vpn.ntust.edu.tw",
        vpn_portal="https://vpn.ntust.edu.tw",
        vpn_client="SSL VPN",
        ssid_tokens=("ntust",),
        org_tokens=("taiwan university of science and technology", "ntust.edu.tw"),
    ),
    CampusPreset(
        code="ntut",
        name="國立臺北科技大學 (NTUT)",
        domain="ntut.edu.tw",
        vpn_server="vpn.ntut.edu.tw",
        vpn_portal="https://vpn.ntut.edu.tw",
        vpn_client="SSL VPN",
        ssid_tokens=("ntut",),
        org_tokens=("taipei university of technology", "ntut.edu.tw"),
    ),
)

_WINDOWS_VPN_CLIENTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Cisco Secure Client / AnyConnect",
        (
            r"C:\Program Files (x86)\Cisco\Cisco AnyConnect Secure Mobility Client\vpnui.exe",
            r"C:\Program Files\Cisco\Cisco Secure Client\UI\csc_ui.exe",
            r"C:\Program Files (x86)\Cisco\Cisco Secure Client\UI\csc_ui.exe",
        ),
    ),
    (
        "FortiClient",
        (
            r"C:\Program Files\Fortinet\FortiClient\FortiClient.exe",
        ),
    ),
    (
        "Palo Alto GlobalProtect",
        (
            r"C:\Program Files\Palo Alto Networks\GlobalProtect\PanGPA.exe",
        ),
    ),
    (
        "Ivanti / Pulse Secure",
        (
            r"C:\Program Files (x86)\Common Files\Pulse Secure\JamUI\Pulse.exe",
            r"C:\Program Files\Ivanti\Secure Access Client\Pulse.exe",
        ),
    ),
    (
        "OpenVPN",
        (
            r"C:\Program Files\OpenVPN\bin\openvpn-gui.exe",
        ),
    ),
    (
        "WireGuard",
        (
            r"C:\Program Files\WireGuard\wireguard.exe",
        ),
    ),
)

_EDU_ORG_RE = re.compile(r"\b(university|college|institute of technology|tanet|academic|education|edu\.tw)\b", re.I)


def _run_text(cmd: list[str], timeout: float = 3.0) -> str:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return proc.stdout or ""
    except Exception:
        return ""


def _scan_wifi_windows() -> tuple[str, list[str]]:
    if os.name != "nt":
        return "", []
    active_out = _run_text(["netsh", "wlan", "show", "interfaces"])
    active_ssid = ""
    for line in active_out.splitlines():
        m = re.match(r"^\s*SSID\s*:\s*(.+)$", line)
        if m:
            active_ssid = m.group(1).strip()
            break

    profiles_out = _run_text(["netsh", "wlan", "show", "profiles"])
    saved: list[str] = []
    for line in profiles_out.splitlines():
        m = re.match(r"^\s*(?:All User Profile|所有使用者設定檔)\s*:\s*(.+)$", line)
        if m:
            name = m.group(1).strip()
            if name and name not in saved:
                saved.append(name)
    return active_ssid, saved


def _detect_installed_vpn_clients() -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    if os.name == "nt":
        for label, candidates in _WINDOWS_VPN_CLIENTS:
            for path_str in candidates:
                if Path(path_str).is_file():
                    found.append({"name": label, "executable": path_str})
                    break
    return found


def _probe_public_network(timeout: float = 4.0) -> dict[str, str]:
    req = urllib.request.Request(
        "https://ipinfo.io/json",
        headers={"User-Agent": "litagent/0.3 (+https://github.com/shisongtao687-stack/litagent)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        return {
            "org": str(data.get("org") or "").strip(),
            "hostname": str(data.get("hostname") or "").strip(),
            "city": str(data.get("city") or "").strip(),
        }
    except Exception:
        return {"org": "", "hostname": "", "city": ""}


def _match_campus_preset(
    *,
    campus_domain: str = "",
    vpn_server: str = "",
    active_ssid: str = "",
    saved_ssids: list[str] | None = None,
    public_org: str = "",
    public_hostname: str = "",
) -> CampusPreset | None:
    hint_domain = campus_domain.strip().lower()
    hint_vpn = vpn_server.strip().lower()
    for preset in CAMPUS_PRESETS:
        if hint_domain and (hint_domain == preset.domain or hint_domain.endswith("." + preset.domain)):
            return preset
        if hint_vpn and preset.domain in hint_vpn:
            return preset

    all_ssids = [s.lower() for s in ([active_ssid] + list(saved_ssids or [])) if s]
    for preset in CAMPUS_PRESETS:
        if any(tok in ssid for ssid in all_ssids for tok in preset.ssid_tokens):
            return preset

    net_text = f"{public_org} {public_hostname}".lower()
    for preset in CAMPUS_PRESETS:
        if preset.domain in net_text or any(tok in net_text for tok in preset.org_tokens):
            return preset
    return None


def _is_on_campus_network(
    *,
    active_ssid: str,
    campus_domain: str,
    preset: CampusPreset | None,
    public_org: str,
    public_hostname: str,
) -> bool:
    ssid_low = active_ssid.lower()
    if ssid_low:
        if "eduroam" in ssid_low or "tanet" in ssid_low:
            return True
        if preset and any(tok in ssid_low for tok in preset.ssid_tokens):
            return True
    host_low = public_hostname.lower()
    org_low = public_org.lower()
    if campus_domain and (campus_domain.lower() in host_low or campus_domain.lower() in org_low):
        return True
    if host_low.endswith(".edu.tw") or host_low.endswith(".edu"):
        return True
    if preset and any(tok in org_low for tok in preset.org_tokens):
        return True
    if _EDU_ORG_RE.search(org_low):
        return True
    return False


def detect_campus_network(
    *,
    campus_domain: str = "",
    vpn_server: str = "",
    probe_public_ip: bool = True,
    timeout: float = 4.0,
) -> dict[str, Any]:
    """Detect the user's university network, installed SSL VPN clients, and campus IP status."""
    env_domain = campus_domain.strip() or os.environ.get("LITAGENT_CAMPUS_DOMAIN", "").strip()
    env_vpn = vpn_server.strip() or os.environ.get("LITAGENT_VPN_SERVER", "").strip()

    active_ssid, saved_ssids = _scan_wifi_windows()
    installed_vpns = _detect_installed_vpn_clients()
    pub = _probe_public_network(timeout=timeout) if probe_public_ip else {"org": "", "hostname": "", "city": ""}

    preset = _match_campus_preset(
        campus_domain=env_domain,
        vpn_server=env_vpn,
        active_ssid=active_ssid,
        saved_ssids=saved_ssids,
        public_org=pub["org"],
        public_hostname=pub["hostname"],
    )

    resolved_domain = env_domain or (preset.domain if preset else "")
    resolved_vpn_server = env_vpn or (preset.vpn_server if preset else (f"vpn.{resolved_domain}" if resolved_domain else ""))
    resolved_portal = f"https://{resolved_vpn_server}" if resolved_vpn_server else ""
    if preset and not env_vpn:
        resolved_portal = preset.vpn_portal

    saved_campus_ssids = [
        s
        for s in saved_ssids
        if ("eduroam" in s.lower() or "tanet" in s.lower() or any(tok in s.lower() for p in CAMPUS_PRESETS for tok in p.ssid_tokens))
    ]
    on_campus = _is_on_campus_network(
        active_ssid=active_ssid,
        campus_domain=resolved_domain,
        preset=preset,
        public_org=pub["org"],
        public_hostname=pub["hostname"],
    )

    if on_campus:
        next_step = "目前已位於校園網路／校內 IP，可直接存取學校訂閱期刊並搭配 `litagent ingest` 或 Zotero 匯入。"
    elif installed_vpns and resolved_vpn_server:
        next_step = (
            f"偵測到本機已安裝 {installed_vpns[0]['name']}，但目前為校外網路。"
            f"請執行 `litagent campus connect` 或開啟 VPN 連至 `{resolved_vpn_server}` 後再下載付費期刊。"
        )
    elif resolved_portal:
        next_step = (
            f"目前為校外網路且本機尚未安裝學校 SSL VPN 用戶端。"
            f"請開啟官方入口 {resolved_portal} 登入下載安裝，或執行 `litagent campus connect` 自動開啟官方入口。"
        )
    else:
        next_step = "未偵測到特定學校設定；可透過 `--domain <school.edu.tw>` 或 `LITAGENT_VPN_SERVER` 指定學校 VPN。"

    return {
        "detected_campus": preset.name if preset else (resolved_domain or "unknown"),
        "campus_code": preset.code if preset else "",
        "campus_domain": resolved_domain,
        "active_ssid": active_ssid,
        "saved_campus_ssids": saved_campus_ssids,
        "on_campus_ip": on_campus,
        "public_ip_org": pub["org"],
        "public_ip_hostname": pub["hostname"],
        "installed_vpn_clients": [c["name"] for c in installed_vpns],
        "recommended_vpn_server": resolved_vpn_server,
        "recommended_vpn_portal": resolved_portal,
        "recommended_client": preset.vpn_client if preset else "SSL VPN Client",
        "ready_for_campus_access": on_campus,
        "next_step": next_step,
    }


def _validate_https_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"VPN portal URL must use https://: {url!r}")
    return url.strip()


def launch_vpn(
    *,
    vpn_server: str = "",
    portal_url: str = "",
    campus_domain: str = "",
    probe_public_ip: bool = False,
) -> dict[str, Any]:
    """Safely launch an installed SSL VPN GUI client or open the official school VPN portal.

    Never stores, prompts for, or passes plaintext credentials.
    """
    status = detect_campus_network(
        campus_domain=campus_domain,
        vpn_server=vpn_server,
        probe_public_ip=probe_public_ip,
    )
    installed = _detect_installed_vpn_clients()
    server = vpn_server.strip() or status["recommended_vpn_server"]
    portal = portal_url.strip() or status["recommended_vpn_portal"] or (f"https://{server}" if server else "")

    if installed:
        exe = installed[0]["executable"]
        subprocess.Popen([exe], close_fds=True)
        return {
            "action": "launched_vpn_client",
            "client": installed[0]["name"],
            "vpn_server": server,
            "message": f"已啟動 {installed[0]['name']}，請在視窗內輸入 `{server}` 並以校園帳號登入。",
        }

    if not portal:
        raise ValueError("No campus VPN portal detected. Pass --vpn-server or --portal-url.")

    safe_url = _validate_https_url(portal)
    webbrowser.open(safe_url)
    return {
        "action": "opened_vpn_portal",
        "portal_url": safe_url,
        "vpn_server": server,
        "message": f"本機尚未安裝 VPN 用戶端，已於瀏覽器開啟官方入口 {safe_url} 供下載安裝與登入。",
    }
