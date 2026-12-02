"""Bounded, no-follow reads from the worker tmpfs for the supervisor."""

import os
import stat
import sys

FILES = {".status": 4, "model.FCStd": 32 * 1024 * 1024,
         "report.json": 1024 * 1024, "model.stl": 32 * 1024 * 1024,
         "error.json": 1024}


def ordinary(name, limit):
    fd = os.open("/job/" + name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
            raise ValueError("Unqualified worker output")
        output = bytearray()
        while len(output) <= limit:
            chunk = os.read(fd, min(65536, limit + 1 - len(output)))
            if not chunk:
                break
            output.extend(chunk)
        if len(output) > limit:
            raise ValueError("Worker output exceeds bound")
        return bytes(output)
    finally:
        os.close(fd)


def main():
    if sys.argv[1:] == ["inventory"]:
        with os.scandir("/job") as entries:
            names = []
            for item in entries:
                if len(names) >= 128 or item.name not in FILES or not item.is_file(follow_symlinks=False):
                    raise ValueError("Unexpected worker output")
                names.append(item.name)
        sys.stdout.buffer.write(b"\0".join(name.encode() for name in sorted(names)) + b"\0")
    elif len(sys.argv) == 2 and sys.argv[1] in FILES:
        sys.stdout.buffer.write(ordinary(sys.argv[1], FILES[sys.argv[1]]))
    else:
        raise ValueError("Unsupported collection operation")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError):
        raise SystemExit(1)
