"""Minimal VNC client for VMware's built-in VNC server (test VMs on localhost).

  python vnc.py PORT shot OUT.png
  python vnc.py PORT keys "text|ENTER|F10|DOWN|WAIT2|..." [OUT.png]
  python vnc.py PORT wait            until the console's title bar is on screen (3 minutes at most)

The VM's .vmx needs RemoteDisplay.vnc.enabled = "TRUE", .ip = "127.0.0.1" and a .port.
"""
import socket
import struct
import sys
import time
import zlib

KEYSYMS = {
    "ENTER": 0xFF0D, "ESC": 0xFF1B, "TAB": 0xFF09, "BS": 0xFF08, "DEL": 0xFFFF,
    "UP": 0xFF52, "DOWN": 0xFF54, "LEFT": 0xFF51, "RIGHT": 0xFF53,
    "F10": 0xFFC7, "F2": 0xFFBF, "F1": 0xFFBE, "SPACE": 0x20, "HOME": 0xFF50, "END": 0xFF57,
}
SHIFT = 0xFFE1
SHIFTED = '~!@#$%^&*()_+{}|:"<>?ABCDEFGHIJKLMNOPQRSTUVWXYZ'


def recv_exact(sock, n):
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("VNC server closed the connection")
        data += chunk
    return data


def connect(port):
    sock = socket.create_connection(("127.0.0.1", port), timeout=20)
    recv_exact(sock, 12)
    sock.sendall(b"RFB 003.008\n")
    count = recv_exact(sock, 1)[0]
    if count == 0:
        length = struct.unpack(">I", recv_exact(sock, 4))[0]
        raise ConnectionError(recv_exact(sock, length).decode(errors="replace"))
    if 1 not in recv_exact(sock, count):
        raise ConnectionError("no 'None' security type offered")
    sock.sendall(b"\x01")
    if struct.unpack(">I", recv_exact(sock, 4))[0] != 0:
        raise ConnectionError("security handshake failed")
    sock.sendall(b"\x01")
    width, height = struct.unpack(">HH", recv_exact(sock, 4))
    recv_exact(sock, 16)
    recv_exact(sock, struct.unpack(">I", recv_exact(sock, 4))[0])
    pixel_format = struct.pack(">BBBBHHHBBBxxx", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
    sock.sendall(b"\x00\x00\x00\x00" + pixel_format)
    sock.sendall(struct.pack(">BxHi", 2, 1, 0))
    return sock, width, height


def key(sock, keysym, down):
    sock.sendall(struct.pack(">BBxxI", 4, 1 if down else 0, keysym))


def type_sequence(sock, sequence):
    for part in sequence.split("|"):
        if part in KEYSYMS:
            key(sock, KEYSYMS[part], True)
            key(sock, KEYSYMS[part], False)
        elif part.startswith("WAIT"):
            time.sleep(float(part[4:] or 1))
            continue
        else:
            for char in part:
                shifted = char in SHIFTED
                if shifted:
                    key(sock, SHIFT, True)
                key(sock, ord(char), True)
                key(sock, ord(char), False)
                if shifted:
                    key(sock, SHIFT, False)
                time.sleep(0.03)
        time.sleep(0.25)


def screenshot(sock, width, height, path):
    sock.sendall(struct.pack(">BBHHHH", 3, 0, 0, 0, width, height))
    frame = bytearray(width * height * 4)
    while True:
        kind = recv_exact(sock, 1)[0]
        if kind == 0:
            recv_exact(sock, 1)
            for _ in range(struct.unpack(">H", recv_exact(sock, 2))[0]):
                x, y, w, h, enc = struct.unpack(">HHHHi", recv_exact(sock, 12))
                if enc == -223:
                    width, height = w, h
                    frame = bytearray(width * height * 4)
                    sock.sendall(struct.pack(">BBHHHH", 3, 0, 0, 0, width, height))
                    continue
                if enc != 0:
                    raise ConnectionError(f"unexpected encoding {enc}")
                data = recv_exact(sock, w * h * 4)
                for row in range(h):
                    start = ((y + row) * width + x) * 4
                    frame[start:start + w * 4] = data[row * w * 4:(row + 1) * w * 4]
            break
        if kind == 2:
            continue
        if kind == 1:
            recv_exact(sock, 3)
            recv_exact(sock, struct.unpack(">H", recv_exact(sock, 2))[0] * 6)
            continue
        if kind == 3:
            recv_exact(sock, 3)
            recv_exact(sock, struct.unpack(">I", recv_exact(sock, 4))[0])
            continue
        raise ConnectionError(f"unexpected message {kind}")
    raw = bytearray()
    for row in range(height):
        raw.append(0)
        line = frame[row * width * 4:(row + 1) * width * 4]
        for i in range(0, len(line), 4):
            raw += bytes((line[i + 2], line[i + 1], line[i]))

    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    with open(path, "wb") as handle:
        handle.write(png)
    print(f"saved {path} ({width}x{height})")


TITLE_BAR = bytes((0x30, 0x20, 0x1A))  # the console's title colour as blue, green, red


def console_is_up(port):
    try:
        sock, width, height = connect(port)
        with sock:
            sock.sendall(struct.pack(">BBHHHH", 3, 0, width - 8, 1, 1, 1))
            if recv_exact(sock, 1)[0] != 0:
                return False
            recv_exact(sock, 15)
            return width >= 1024 and recv_exact(sock, 4)[:3] == TITLE_BAR
    except (OSError, ConnectionError):
        return False


def main():
    port, action = int(sys.argv[1]), sys.argv[2]
    if action == "wait":
        end = time.time() + 180
        while not console_is_up(port):
            if time.time() > end:
                raise SystemExit("the console did not appear")
            time.sleep(1.5)
        time.sleep(3)  # first DHCP answer and adapter poll
        return
    sock, width, height = connect(port)
    if action == "shot":
        screenshot(sock, width, height, sys.argv[3])
    elif action == "keys":
        type_sequence(sock, sys.argv[3])
        if len(sys.argv) > 4:
            time.sleep(1.0)
            screenshot(sock, width, height, sys.argv[4])
    sock.close()


if __name__ == "__main__":
    main()
