"""This computer's own name on Tailscale, so the review page answers there too (R110).

The page refuses a request addressed to any host name but localhost or an IP address: that
is what stops another web page from reaching it by pointing a name of its own at this
computer (DNS rebinding). On Tailscale the phone can reach the computer by its Tailscale IP
address (100.x.y.z), which the page accepts already, or by its MagicDNS name, such as
`desktop.tail1234.ts.net` or just `desktop`. This module says whether a host name is this
computer's own Tailscale name, read from the Tailscale app itself. Any other name is still
refused, including other names under ts.net.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

REFRESH_SECONDS = 60.0  # how soon an unknown name may make it ask the Tailscale app again
_WINDOWS_CLI = Path(r"C:\Program Files\Tailscale\tailscale.exe")


def _cli() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    return str(_WINDOWS_CLI) if _WINDOWS_CLI.is_file() else None


def read_names(run=subprocess.run) -> set[str]:
    """This computer's MagicDNS names, lower case: the full one and its first part. Empty
    when Tailscale is not installed, not running or not signed in."""
    cli = _cli()
    if cli is None:
        return set()
    try:
        out = run([cli, "status", "--json"], capture_output=True, text=True, timeout=5,
                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if out.returncode != 0:
            return set()
        dns = (json.loads(out.stdout).get("Self") or {}).get("DNSName") or ""
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        log.info("could not ask Tailscale for this computer's name: %s", e)
        return set()
    full = dns.rstrip(".").lower()
    if not full or "." not in full:
        return set()
    return {full, full.split(".", 1)[0]}


class TailnetName:
    """Answers "is this host name this computer's own Tailscale name?". The names are read
    from the Tailscale app when first needed and again, at most once a minute, when a name
    it does not know comes in: Tailscale may be installed or signed in after the page starts."""

    def __init__(self, read=read_names, clock=time.monotonic) -> None:
        self._read = read
        self._clock = clock
        self._names: set[str] = set()
        self._asked = None
        self._lock = threading.Lock()

    def matches(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        if not host or ":" in host:
            return False
        with self._lock:
            if host in self._names:
                return True
            now = self._clock()
            if self._asked is not None and now - self._asked < REFRESH_SECONDS:
                return False
            self._asked = now
            self._names = self._read()
            return host in self._names
