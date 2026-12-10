"""One-client UDP over a reverse SSH TCP forward (stdlib, no listening LAN ports).

Mac accepts framed datagrams on loopback TCP; each connection owns a UDP socket to
imac.local:34475. pogwin's bridge.ps1 supplies the other end. The iMac has two LAN
addresses and mDNS returns them in either order, while its replies always leave from
the one its route back uses (mt309 cp28b, note-mt309-z38): so the socket is unconnected,
sends to the first IPv4 address and takes replies from any of them. TCP_NODELAY avoids
coalescing game packets. This is for one spectator, never the agents' RCON path.
"""
import os
import select
import socket
import socketserver
import struct
import threading


def frames(buffer):
    out = []
    while len(buffer) >= 2:
        size = struct.unpack('!H', buffer[:2])[0]
        if len(buffer) < size + 2:
            break
        out.append(buffer[2:size + 2])
        buffer = buffer[size + 2:]
    return out, buffer


def addresses(target):
    """The target's IPv4 addresses, resolved once, in resolver order without repeats."""
    seen = []
    for *_, (ip, _port) in socket.getaddrinfo(target[0], target[1], socket.AF_INET, socket.SOCK_DGRAM):
        if ip not in seen:
            seen.append(ip)
    return seen


def pump(tcp, target):
    tcp.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    tcp.settimeout(10)
    ips = addresses(target)
    send_to = (ips[0], target[1])
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262144)
        udp.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
        buf = b''
        while True:
            ready, _, _ = select.select([tcp, udp], [], [], 1)
            if tcp in ready:
                chunk = tcp.recv(65536)
                if not chunk:
                    return
                packets, buf = frames(buf + chunk)
                for packet in packets:
                    udp.sendto(packet, send_to)
            if udp in ready:
                try:
                    packet, (ip, port) = udp.recvfrom(65535)
                except ConnectionRefusedError:  # server not up yet
                    continue
                if ip in ips and port == target[1]:  # any of the target's addresses, never a stranger
                    tcp.sendall(struct.pack('!H', len(packet)) + packet)


class Bridge(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, port=34478, target=None):
        # (cp28d, note-mt309-z47) the server's host and game port from IMAC_HOST and MT_GAME_PORT
        target = target or (os.environ.get('IMAC_HOST') or 'imac.local', int(os.environ.get('MT_GAME_PORT') or 34475))
        self.target = target
        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                try:
                    pump(self.request, target)
                except (OSError, ValueError):
                    pass
        super().__init__(('127.0.0.1', port), Handler)

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()

