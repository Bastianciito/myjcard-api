from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address, ip_address

type Address = IPv4Address | IPv6Address

IPV6_NETWORK_BITS = 64


@dataclass(frozen=True, slots=True)
class Client:
    address: Address | None = None
    user_agent: str | None = None


def parse_address(text: str | None) -> Address | None:
    try:
        address = ip_address(text or "")
    except ValueError:
        return None
    if isinstance(address, IPv4Address):
        return address
    return address.ipv4_mapped or IPv6Address(int(address))


def network_of(address: Address | None) -> str:
    if address is None:
        return "unknown"
    if isinstance(address, IPv4Address):
        return str(address)
    host_bits = 128 - IPV6_NETWORK_BITS
    return f"{IPv6Address(int(address) >> host_bits << host_bits)}/{IPV6_NETWORK_BITS}"
