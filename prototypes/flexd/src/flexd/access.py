"""Who may talk to flexd over HTTP: an optional token, and browsers kept out.

Modelled on EMHASS (upstream docs/api_authentication.md), smaller. Two different
dangers:

- Somebody on the network calls the API. Only the token helps; it is off by default.
- A web page opened inside the network makes the browser call the API. The simple API
  changes state with requests that have no body, which any page can send. Such requests
  carry an `Origin`, and it is not flexd's. A page can also point a name of its own at
  flexd's address (DNS rebinding); then `Host` is a name nobody at home uses. Both are
  refused with or without a token.

A link (flexd.links) has the rights of its view and no others, whatever is open without it.

Under /emhass flexd's token counts too, because flexd goes on from there with its own token of
EMHASS (transports/emhass_door.py). EMHASS's counts there as well.

Clients that are not browsers send no Origin and reach flexd by an address or a local
name, so they notice nothing. The MQTT broker has its own users (mosquitto/).
"""

import base64
import hmac
import ipaddress
import logging
import re
from urllib.parse import urlsplit

from starlette.responses import JSONResponse, PlainTextResponse

from flexd.links import PREFIX, Links

log = logging.getLogger(__name__)

DOOR = "/emhass"  # what goes on to EMHASS (transports/emhass_door.py)
# every answer is given once, so it is for the client that hands messages on
NEWS = "/api/v1/messages/news"
# what a browser sends with every request, and no page can keep it from that
A_BROWSER_SENDS = {"accept-language", "sec-fetch-site"}
READING = ("GET", "HEAD", "OPTIONS")
# names public DNS does not hand out, as in EMHASS's browser_guard
LOCAL_SUFFIXES = (
    "localhost",
    "local",
    "lan",
    "home",
    "home.arpa",
    "internal",
    "localdomain",
)


# What a link may do, by its view: (methods, path). Whatever is not in here, and so every new
# route, is for the house. A wall display hears what has to be done now, and nothing about
# later, about who is away, or about other machines.
_WALL = [(READING, r"/api/v1/(access|wall)"), (("POST",), r"/api/v1/check-token")]
_FAMILY = [
    *_WALL,
    (READING, r"/api/v1/(devices|exceptions)"),
    (("POST",), r"/api/v1/devices/[^/]+/announce"),
    (
        ("POST",),
        r"/api/v1/needs/[^/]+/"
        r"(set|running|first|loaded|taken-out|remind|done|cancel)",
    ),
    (("PUT", "DELETE"), r"/api/v1/exceptions/[^/]+"),
    (("PUT",), r"/api/v1/devices/[^/]+/learned/[^/]+"),  # which program it was
    (("POST",), r"/api/v1/undo/[^/]+"),
]
MAY = {"wall": _WALL, "family": _FAMILY}


def may(view: str, method: str, path: str) -> bool:
    if path == "/api/v1/links" and method not in READING:
        return False  # one that is taken back must not leave others behind
    return view not in MAY or any(
        method in methods and re.fullmatch(route, path) for methods, route in MAY[view]
    )


# a name or IPv4 address, or an IPv6 address in brackets, and a port
_HOST = re.compile(r"([A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(:\d{1,5})?")


def split_host(value: str) -> tuple[str, int | None]:
    """("flexd.lan", 8321) from "flexd.lan:8321" or "[::1]:8321". ValueError when it is
    neither."""
    parts = urlsplit(f"//{value}")
    if not _HOST.fullmatch(value) or not parts.hostname:
        raise ValueError(f"not a host: {value!r}")
    return normal(parts.hostname), parts.port


def normal(host: str) -> str:
    """One spelling per host: no final dot, lower case, the short form of an IPv6
    address."""
    host = host.lower().rstrip(".")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return host


def is_local(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    return "." not in host or host.endswith(tuple(f".{s}" for s in LOCAL_SUFFIXES))


ASKS = "flexd asks for its API token (FLEXD_API_TOKEN)"


class AccessGuard:
    def __init__(
        self,
        app,
        *,
        token: str | None = None,
        emhass_token: str | None = None,
        token_for_reads: bool = False,
        allowed_hosts: tuple[str, ...] = (),
        links: Links | None = None,
    ):
        self._app = app
        self._token = None if token is None else token.encode()
        self._emhass_token = None if emhass_token is None else emhass_token.encode()
        self._reads = token_for_reads
        self._links = links or Links(None)
        self._any_host = "*" in allowed_hosts
        self._hosts = {normal(h) for h in allowed_hosts}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # the start and stop of the app
            await self._app(scope, receive, send)
            return
        # /healthz says nothing about the house and is what container checks call
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        refusal = None if path == "/healthz" else self._refuse(scope, path)
        if refusal is None:
            await self._app(scope, receive, send)
            return
        status, detail = refusal
        log.warning("refused %s %.200r: %s", scope["method"], scope["path"], detail)
        # Basic, because a client that can only call a plain URL puts the token there
        headers = {"WWW-Authenticate": 'Basic realm="flexd"'} if status == 401 else {}
        response = (
            PlainTextResponse(detail, status, headers)
            if path.startswith("/simple")
            else JSONResponse({"detail": detail}, status, headers)
        )
        await response(scope, receive, send)

    def _refuse(self, scope, path: str) -> tuple[int, str] | None:
        headers: dict[str, list[str]] = {}
        for name, value in scope["headers"]:
            headers.setdefault(name.decode("latin-1").lower(), []).append(
                value.decode("latin-1")
            )
        changes = scope["method"] not in READING
        hosts = headers.get("host", [])
        if not self._any_host:
            if hosts and not self._known(hosts):
                return 403, (
                    f"unknown host name {hosts[0]!r:.100}; use the address, a local "
                    "name, or list it in allowed_hosts (FLEXD_ALLOWED_HOSTS)"
                )
            if changes and not self._own_origin(headers.get("origin", []), hosts):
                return 403, "a web page of another origin must not change anything here"
        if path == NEWS and A_BROWSER_SENDS & headers.keys():
            return 403, "this is for programs that hand messages on, not for a browser"
        # the page itself says nothing about the house, and it is where the token is typed
        page = not changes and (path == "/" or path.startswith("/page/"))
        if page:
            return None
        said = headers.get("authorization", [])
        if len(said) > 1 and any(
            (self._given([v]) or "").startswith(PREFIX) for v in said
        ):
            return 401, "one Authorization header, please"
        given = self._given(said) or ""
        if path.startswith(f"{DOOR}/"):
            return self._at_the_door(scope, path, given)
        if self._is(given, self._token):
            scope["flexd.token"] = given
            return None
        if given.startswith(PREFIX):
            view = self._links.view_of(given, self._token and self._token.decode())
            if view is None:
                return 401, "this link does not count any more"
            if not may(view, scope["method"], path):
                return 403, f"a link to the view {view!r} may not do that"
            scope["flexd.view"] = view
            return None
        if self._token is not None and (changes or self._reads):
            return 401, ASKS
        return None

    def _at_the_door(self, scope, path: str, given: str) -> tuple[int, str] | None:
        if given.startswith(PREFIX):
            return 403, "a link does not lead to EMHASS"
        if self._token is None or path == f"{DOOR}/healthz":
            return None  # as if flexd were not there: EMHASS checks its own token
        if self._is(given, self._token) or self._is(given, self._emhass_token):
            scope["flexd.known"] = True
            return None
        return 401, ASKS

    @staticmethod
    def _is(given: str, token: bytes | None) -> bool:
        return token is not None and hmac.compare_digest(given.encode(), token)

    def _known(self, hosts: list[str]) -> bool:
        try:
            (value,) = hosts
            host, _ = split_host(value)
        except ValueError:
            return False
        return is_local(host) or host in self._hosts

    def _own_origin(self, origins: list[str], hosts: list[str]) -> bool:
        if not origins:
            return True  # not a browser, or a page of flexd itself in an old one
        try:
            (origin,) = origins
            parts = urlsplit(origin)
            if parts.path or parts.query or parts.fragment:
                return False
            default = {"http": 80, "https": 443}[parts.scheme]
            host, port = split_host(parts.netloc)
            if host in self._hosts and port is None:
                return True  # a proxy may put another name into Host
            own, own_port = split_host(hosts[0])
        except (ValueError, KeyError, IndexError):
            return False  # "null", two of them, or nothing a browser sends
        # behind a proxy with TLS the scheme of the connection is not the browser's
        port = default if port is None else port
        own_port = default if own_port is None else own_port
        return (host, port) == (own, own_port)

    @staticmethod
    def _given(values: list[str]) -> str | None:
        """The token or the key of a link; None when there is none to be read."""
        if len(values) != 1:
            return None
        kind, _, given = values[0].partition(" ")
        if kind.lower() == "basic":
            try:
                _, _, given = (
                    base64.b64decode(given, validate=True).decode().partition(":")
                )
            except ValueError:
                return None
        elif kind.lower() != "bearer":
            return None
        return given.strip()
