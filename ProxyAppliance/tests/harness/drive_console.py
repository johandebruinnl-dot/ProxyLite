"""Drive the Proxy.meNOW! console in a pseudo terminal and print the screen.

Used by netns_run.sh inside a throwaway Linux network namespace (for example in
WSL). Step file lines:
  KEY|KEY|text   keys and text to send (ENTER DOWN UP LEFT RIGHT ESC F10 TAB DEL BS SPACE)
  WAIT n         wait n seconds while reading the screen
  SHOW title     print the current screen
  RUN command    run a shell command (inside the same namespace)
Needs the pyte terminal emulator on PYTHONPATH.
"""
import fcntl
import os
import pty
import select
import struct
import sys
import termios
import time

import pyte

CONSOLE = sys.argv[1]
COLS, ROWS = 128, 40
KEYS = {
    "ENTER": "\r", "DOWN": "\x1b[B", "UP": "\x1b[A", "RIGHT": "\x1b[C", "LEFT": "\x1b[D",
    "ESC": "\x1b", "F10": "\x1b[21~", "F2": "\x1b[[B", "TAB": "\t", "DEL": "\x1b[3~", "BS": "\x7f", "SPACE": " ",
}

screen = pyte.Screen(COLS, ROWS)
stream = pyte.ByteStream(screen)
pid, fd = pty.fork()
if pid == 0:
    os.environ.update(TERM="linux", ESCDELAY="25")
    err = os.open("/run/console-stderr.txt", os.O_WRONLY | os.O_CREAT, 0o644)
    os.dup2(err, 2)
    os.execvp("python3", ["python3", CONSOLE])
fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))


def pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        ready, _, _ = select.select([fd], [], [], 0.05)
        if ready:
            try:
                data = os.read(fd, 65536)
            except OSError:
                return False
            if not data:
                return False
            stream.feed(data)
    return True


def show(title):
    print(f"===== {title} =====")
    for line in screen.display:
        if line.strip():
            print(line.rstrip())


def send(*items, wait=0.6):
    for item in items:
        os.write(fd, KEYS.get(item, item).encode())
        time.sleep(0.08)
    return pump(wait)


steps = [line.rstrip("\n") for line in open(sys.argv[2], encoding="utf-8")]
alive = pump(3)
show("start")
for step in steps:
    if not step or step.startswith("#"):
        continue
    if step.startswith("SHOW "):
        show(step[5:])
        continue
    if step.startswith("RUN "):
        os.system(step[4:])
        continue
    if step.startswith("WAIT "):
        alive = pump(float(step[5:]))
        continue
    alive = send(*step.split("|"))
    if not alive:
        print("!!! console exited")
        show("at exit")
        break
os.kill(pid, 15)
_, status = os.waitpid(pid, 0)
print("exit status", status)
print(open("/run/console-stderr.txt").read()[-3000:])
