"""Edge Native Messaging relay. No TCP listener or stored account credentials."""

import sys, os, struct, msvcrt, subprocess, time
from pathlib import Path
from edge_id import ORIGIN, PIPE


def exact(stream, n):
    out = bytearray()
    while len(out) < n:
        chunk = stream.read(n - len(out))
        if not chunk:
            raise EOFError
        out.extend(chunk)
    return out


def relay(src, dest):
    header = exact(src, 4)
    length = struct.unpack("<I", header)[0]
    if not 0 < length <= 1048576:
        raise EOFError
    data = memoryview(header + exact(src, length))
    while data:
        sent = dest.write(data)
        if not sent:
            raise EOFError
        data = data[sent:]
    dest.flush()


def connect():
    pipe_name = "\\\\.\\pipe\\" + PIPE
    try:
        return open(pipe_name, "r+b", buffering=0)
    except FileNotFoundError:
        if not getattr(sys, "frozen", False):
            raise
    root = Path(sys.executable).resolve().parents[2]
    program = root / "dist-0.2.0" / "FangguoBatch" / "FangguoBatch.exe"
    process = subprocess.Popen(
        [str(program)],
        cwd=str(program.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    for i in range(125):
        time.sleep(0.12)
        try:
            return open(pipe_name, "r+b", buffering=0)
        except FileNotFoundError:
            if process.poll() is not None:
                break
    raise TimeoutError("Desktop not ready")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] != ORIGIN:
        sys.exit(2)
    for f in (sys.stdin, sys.stdout):
        msvcrt.setmode(f.fileno(), os.O_BINARY)
    with connect() as pipe:
        try:
            while True:
                relay(pipe, sys.stdout.buffer)
                relay(sys.stdin.buffer, pipe)
        except (OSError, EOFError):
            pass
