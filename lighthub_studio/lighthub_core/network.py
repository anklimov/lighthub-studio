import asyncio
import re
import socket
from ipaddress import IPv4Address, IPv4Interface, IPv4Network

import psutil
from zeroconf import IPVersion, ServiceStateChange
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

from . import StudioError

LAN = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
SUPERVISOR = IPv4Network("172.30.32.0/23")
SERVICE = "_http._tcp.local."


def valid_mac(value):
    return isinstance(value, str) and re.fullmatch("[0-9A-Fa-f]{12}", value)


class Network:
    def __init__(self, selected=""):
        self.local = set()
        self.interfaces = []
        for name, entries in psutil.net_if_addrs().items():
            for entry in entries:
                if entry.family != socket.AF_INET or not entry.netmask:
                    continue
                addr = IPv4Interface(f"{entry.address}/{entry.netmask}")
                self.local.add(addr.ip)
                if selected and entry.address != selected:
                    continue
                if name.startswith(("docker", "veth", "hassio", "br-")):
                    continue
                if addr.ip not in SUPERVISOR and any(addr.network.subnet_of(n) for n in LAN):
                    self.interfaces.append(addr)
        self.interfaces.sort(key=lambda i: -i.network.prefixlen)

    def route(self, address):
        try:
            ip = IPv4Address(address)
        except ValueError:
            ip = None
        for iface in self.interfaces:
            net = iface.network
            if (
                ip
                and ip in net
                and ip not in self.local
                and ip not in SUPERVISOR
                and ip not in (net.network_address, net.broadcast_address)
            ):
                return str(iface.ip)
        raise StudioError(
            "Укажите IPv4 контроллера в подключённой локальной сети. Проверьте интерфейс и VLAN."
        )

    async def scan(self):
        if not self.interfaces:
            raise StudioError("Нет интерфейса в локальной сети. Проверьте interface_ip.")
        found = {}
        tasks = set()
        zc = AsyncZeroconf(
            interfaces=[str(i.ip) for i in self.interfaces], ip_version=IPVersion.V4Only
        )

        async def resolve(name):
            service = AsyncServiceInfo(SERVICE, name)
            if not await service.async_request(zc.zeroconf, 1600):
                return
            mac = service.properties.get(b"mac") or b""
            mac = mac.decode("ascii", "replace").upper()
            if not valid_mac(mac) or not service.port:
                return
            for ip in service.parsed_addresses(IPVersion.V4Only):
                try:
                    self.route(ip)
                except StudioError:
                    continue
                found[ip, service.port] = {
                    "ip": ip,
                    "port": service.port,
                    "mac": mac,
                    "name": (service.server or name).split(".")[0][:63],
                }

        def changed(zeroconf, service_type, name, state_change):
            if state_change == ServiceStateChange.Added and name.lower().startswith("lighthub"):
                tasks.add(asyncio.create_task(resolve(name)))

        browser = AsyncServiceBrowser(zc.zeroconf, SERVICE, handlers=[changed])
        try:
            await asyncio.sleep(2.6)
        finally:
            await browser.async_cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await zc.async_close()
        return list(found.values())
