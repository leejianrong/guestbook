"""Settings, all from environment variables. Nothing is trusted or enabled by default."""

import ipaddress
import os
import socket
from collections.abc import Mapping
from dataclasses import dataclass, field

Network = ipaddress.IPv4Network | ipaddress.IPv6Network

MIN_ADMIN_SECRET = 16


def parse_networks(text: str) -> tuple[Network, ...]:
    """Comma separated IPs or CIDRs. A network that covers every address is refused."""
    networks = []
    for entry in filter(None, (part.strip() for part in text.split(","))):
        network = ipaddress.ip_network(entry, strict=False)
        if network.prefixlen == 0:
            raise ValueError(f"TRUSTED_PROXIES entry {entry!r} would trust every address")
        networks.append(network)
    return tuple(networks)


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 8000
    internal_port: int = 8001
    db_path: str = "data/guestbook.db"
    invite_code: str = field(default="", repr=False)
    admin_secret: str = field(default="", repr=False)
    trusted_proxies: tuple[Network, ...] = ()
    client_ip_header: str = "x-forwarded-for"
    posts_per_minute: int = 5
    global_posts_per_minute: int = 30
    streams_per_client: int = 50
    drain_seconds: float = 3.0
    pod_name: str = "local"
    node_name: str = "local"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env

        def get(name: str, default: object) -> str:
            return env.get(name, "").strip() or str(default)

        admin_secret = env.get("ADMIN_SECRET", "").strip()
        if admin_secret and len(admin_secret) < MIN_ADMIN_SECRET:
            raise ValueError(f"ADMIN_SECRET must be at least {MIN_ADMIN_SECRET} characters")
        return cls(
            host=get("HOST", cls.host),
            port=int(get("PORT", cls.port)),
            internal_port=int(get("INTERNAL_PORT", cls.internal_port)),
            db_path=get("DB_PATH", cls.db_path),
            invite_code=env.get("INVITE_CODE", "").strip(),
            admin_secret=admin_secret,
            trusted_proxies=parse_networks(env.get("TRUSTED_PROXIES", "")),
            client_ip_header=get("CLIENT_IP_HEADER", cls.client_ip_header).lower(),
            posts_per_minute=int(get("POSTS_PER_MINUTE", cls.posts_per_minute)),
            global_posts_per_minute=int(
                get("GLOBAL_POSTS_PER_MINUTE", cls.global_posts_per_minute)
            ),
            streams_per_client=int(get("STREAMS_PER_CLIENT", cls.streams_per_client)),
            drain_seconds=float(get("DRAIN_SECONDS", cls.drain_seconds)),
            pod_name=get("POD_NAME", socket.gethostname()),
            node_name=get("NODE_NAME", cls.node_name),
        )
