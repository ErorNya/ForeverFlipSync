"""HTTPS for Sync that works on the PCs where the browser works.

Python checks certificates with OpenSSL against the roots it copies from Windows. Windows itself
fetches a missing root the first time something asks for it, and browsers carry their own list, so
a PC can open GitHub in the browser while Sync fails with "certificate has expired" or "unable to
get local issuer certificate". One case seen: Windows still holds the old cross-signed ISRG Root X1,
which leads to a root that expired in 2024, and never fetched the current one.

Each HTTPS request is tried with up to two fully checked connections, in this order:

1. OpenSSL with the Windows roots (on Linux the distribution's) plus Mozilla's public roots (certifi),
   so the current Let's Encrypt and Sectigo roots are there even when Windows never fetched them;
2. Windows' own certificate check (truststore), which fetches missing roots as the browser's
   system does and trusts what the PC's administrator or antivirus added to Windows.

Both check the certificate and the host name; nothing here turns a check off. A certificate error
is retried with the next connection only, since it ends the handshake before any of the request is
sent. When both fail, the error says in plain words what is wrong on this PC (diagnose).
"""

from __future__ import annotations

import email.utils
import http.client
import os
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

# Issuers of the certificates on the hosts Sync talks to (GitHub, its downloads and the site).
# A certificate from anyone else on those hosts comes from something between the PC and the server.
PUBLIC_ISSUERS = ("Let's Encrypt", "Sectigo", "COMODO", "DigiCert", "GlobalSign", "USERTrust", "ISRG",
                  "Internet Security Research Group", "Google Trust Services", "Amazon", "Microsoft",
                  "Entrust", "GoDaddy", "Starfield", "Cloudflare", "Baltimore")
# A clock off by more than this makes certificates look expired or not yet valid.
CLOCK_SLACK = 24 * 3600
PROBE_TIMEOUT = 10


class CertificateProblem(ssl.SSLCertVerificationError):
    """Both checks refused the server's certificate. str() is the explanation for the player."""

    def __init__(self, message: str, cause: BaseException | None = None):
        super().__init__(message)
        self.message = message
        self.cause = cause
        self.verify_code = getattr(cause, "verify_code", 0) or 0
        self.verify_message = getattr(cause, "verify_message", "") or ""

    def __str__(self) -> str:
        return self.message


LINUX = sys.platform.startswith("linux")
# Where the Linux distributions keep their list of trusted roots: Fedora, Debian and Arch, openSUSE.
LINUX_ROOTS = ("/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/certs/ca-certificates.crt",
               "/etc/ssl/ca-bundle.pem")


def bundled_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if LINUX:
        # The packaged OpenSSL looks where the distribution it was built on keeps them, so a root that a
        # company or an antivirus added to this computer was not seen.
        for bundle in LINUX_ROOTS:
            try:
                context.load_verify_locations(cafile=bundle)
                break
            except OSError:  # not this distribution's, or not a list; ssl.SSLError is one too
                pass
    try:
        import certifi
        context.load_verify_locations(cafile=certifi.where())
    except (ImportError, OSError, ssl.SSLError):
        pass  # the Windows roots alone, as before; runtime_check fails a build without them
    return context


def native_context() -> ssl.SSLContext | None:
    """Windows' (or macOS') own check. On Linux truststore is OpenSSL again, so it adds nothing."""
    if sys.platform not in ("win32", "darwin"):
        return None
    try:
        import truststore
    except ImportError:
        return None
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


_layers: list[tuple[str, ssl.SSLContext]] | None = None


def layers() -> list[tuple[str, ssl.SSLContext]]:
    """The checked connections, in the order they are tried, by name."""
    global _layers
    if _layers is None:
        found = [("bundled", bundled_context())]
        native = native_context()
        if native is not None:
            found.append(("windows" if sys.platform == "win32" else "system", native))
        _layers = found
    return _layers


def bundled_roots() -> bool:
    try:
        import certifi
        return os.path.isfile(certifi.where())
    except ImportError:
        return False


def verified(context: ssl.SSLContext) -> bool:
    return context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def _address(req) -> tuple[str, int]:
    parts = urllib.parse.urlsplit(req.full_url)
    return parts.hostname or req.host, parts.port or 443


class HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, probe=None):
        super().__init__()
        self._probe = probe
        # The connection that worked for a host is tried first next time: no failed handshake
        # on every request of a PC that needs the second one.
        self.preferred: dict[str, str] = {}

    def https_open(self, req):
        host, port = _address(req)
        ordered = sorted(layers(), key=lambda layer: layer[0] != self.preferred.get(host))
        # A body that can be read only once cannot be sent again; Sync sends bytes or nothing.
        retry = req.data is None or isinstance(req.data, (bytes, bytearray))
        refused = None
        for name, context in ordered:
            try:
                response = self.do_open(http.client.HTTPSConnection, req, context=context)
            except urllib.error.URLError as exc:
                if not isinstance(exc.reason, ssl.SSLCertVerificationError) or not retry:
                    raise
                refused = exc.reason
                continue
            self.preferred[host] = name
            return response
        raise urllib.error.URLError(CertificateProblem(diagnose(host, port, refused, self._probe), refused))


def install() -> None:
    """Every urllib.request.urlopen of this process (Sync's GitHub, site and update calls) uses it."""
    urllib.request.install_opener(urllib.request.build_opener(HTTPSHandler()))


# Diagnosis

def probe(host: str, port: int = 443) -> tuple[float | None, dict | None]:
    """The server's time and the certificate this PC is given, read without checking it.

    Only to explain a refused certificate: a HEAD request without credentials or data, and nothing
    it returns is used for anything but the message."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    connection = http.client.HTTPSConnection(host, port, timeout=PROBE_TIMEOUT, context=context)
    try:
        connection.request("HEAD", "/", headers={"User-Agent": "ForeverFlipSync"})
        der = connection.sock.getpeercert(True) if connection.sock else None
        date = connection.getresponse().getheader("Date")
    finally:
        connection.close()
    server_time = None
    if date:
        try:
            server_time = email.utils.parsedate_to_datetime(date).timestamp()
        except (TypeError, ValueError):
            pass
    return server_time, decode(der) if der else None


def decode(der: bytes) -> dict | None:
    """The certificate as ssl.getpeercert() gives it (CPython's own decoder needs a file)."""
    decoder = getattr(getattr(ssl, "_ssl", None), "_test_decode_cert", None)
    if decoder is None:
        return None
    handle, path = tempfile.mkstemp(suffix=".pem")
    try:
        with os.fdopen(handle, "w", encoding="ascii") as stream:
            stream.write(ssl.DER_cert_to_PEM_cert(der))
        return decoder(path)
    except (OSError, ValueError, ssl.SSLError):
        return None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def issuer_name(cert: dict) -> str | None:
    fields = {}
    for rdn in cert.get("issuer", ()):
        for key, value in rdn:
            fields.setdefault(key, value)
    return fields.get("organizationName") or fields.get("commonName")


def _day(stamp: float, utc: bool = False) -> str:
    return time.strftime("%d %B %Y", (time.gmtime if utc else time.localtime)(stamp)).lstrip("0")


def diagnose(host: str, port: int, error: BaseException | None, probe_fn=None, now: float | None = None) -> str:
    now = time.time() if now is None else now
    try:
        server_time, cert = (probe_fn or probe)(host, port)
    except (OSError, http.client.HTTPException, ValueError):
        server_time, cert = None, None
    if server_time is not None and abs(now - server_time) > CLOCK_SLACK:
        return (f"this PC's clock says {_day(now)}, but the server says {_day(server_time)}, so every "
                "secure site looks expired. " + (
                    "Turn on automatic time in the date and time settings, then click Sync now" if LINUX else
                    "Turn on \"Set time automatically\" in Windows Settings > "
                    "Time & language > Date & time, then click Sync now"))
    issuer = issuer_name(cert) if cert else None
    if issuer and not any(name.lower() in issuer.lower() for name in PUBLIC_ISSUERS):
        if LINUX:
            return (f"the secure connection to {host} is replaced by \"{issuer}\", usually a proxy that checks "
                    "HTTPS, and this computer does not trust its certificate. Add it to the system's trusted "
                    "certificates, or let Sync past the proxy")
        return (f"the secure connection to {host} is replaced by \"{issuer}\", usually an antivirus or "
                "proxy that checks HTTPS, and Windows does not trust its certificate. Turn off its HTTPS "
                "or web scanning for ForeverFlipSync.exe, or add Sync to its exceptions")
    ends = None
    if cert and cert.get("notAfter"):
        try:
            ends = ssl.cert_time_to_seconds(cert["notAfter"])
        except ValueError:
            pass
    if ends is not None and ends < (server_time or now):
        return (f"the certificate of {host} expired on {_day(ends, utc=True)}. That is on the server's side, not "
                "this PC's; Sync tries again on its next round")
    detail = getattr(error, "verify_message", None) or (str(error) if error else "refused")
    if LINUX:
        return (f"the certificate of {host} could not be checked ({detail}), with the system's trusted "
                "certificates and with the bundled ones. Install the pending updates of ca-certificates")
    return (f"the certificate of {host} could not be checked ({detail}), with Windows' own check and "
            "with the bundled certificates. Install the pending Windows updates; if an antivirus "
            "checks HTTPS, add ForeverFlipSync.exe to its exceptions")
