"""Thin, standalone proxy liveness check. Fail-closed policy lives in browser.ensure()."""
import socket, struct, logging
import config

log = logging.getLogger("ba.proxy")


def _port_open(timeout):
    try:
        with socket.create_connection((config.PROXY_HOST, config.PROXY_PORT), timeout):
            return True
    except OSError as e:
        log.warning("proxy %s:%s port not open: %s", config.PROXY_HOST, config.PROXY_PORT, e)
        return False


def is_alive(timeout=5, real=True):
    """Is the residential proxy actually USABLE?

    For authenticated proxies (IProyal UK): TCP port-open is sufficient — the
    server is a real remote host, not an SSH tunnel that stays open when dead.

    For the SSH tunnel (pc, port 20000): plain port-open is a FALSE POSITIVE —
    sshd holds the port even when upstream is dead.  So we do a real SOCKS5
    CONNECT to 1.1.1.1:443.  Pass real=False for a cheap port-only probe.
    """
    if getattr(config, "PROXY_USER", ""):
        # Authenticated remote proxy — TCP reachability is meaningful
        return _port_open(timeout)
    if not real:
        return _port_open(timeout)
    s = None
    try:
        s = socket.create_connection((config.PROXY_HOST, config.PROXY_PORT), timeout)
        s.settimeout(timeout)
        # SOCKS5 greeting: ver5, 1 method, no-auth(0x00)
        s.sendall(b"\x05\x01\x00")
        resp = s.recv(2)                       # times out if the upstream is dead
        if len(resp) < 2 or resp[0] != 0x05 or resp[1] != 0x00:
            log.warning("proxy SOCKS5 greeting failed (resp=%r) — upstream likely down", resp)
            return False
        # CONNECT to 1.1.1.1:443 (always-up, IP avoids a DNS round-trip)
        s.sendall(b"\x05\x01\x00\x01" + socket.inet_aton("1.1.1.1") + struct.pack(">H", 443))
        rep = s.recv(10)
        ok = len(rep) >= 2 and rep[0] == 0x05 and rep[1] == 0x00
        if not ok:
            log.warning("proxy SOCKS5 CONNECT failed (rep=%r) — upstream not passing traffic", rep)
        return ok
    except OSError as e:
        log.warning("proxy %s:%s NOT passing traffic: %s", config.PROXY_HOST, config.PROXY_PORT, e)
        return False
    finally:
        if s:
            try:
                s.close()
            except OSError:
                pass
