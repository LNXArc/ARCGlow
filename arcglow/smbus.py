# SPDX-License-Identifier: GPL-2.0-or-later
"""SMBus access through i2c-dev, limited to addresses that are safe to touch."""
import ctypes
import errno
import fcntl
import glob
import os
import time

I2C_SLAVE, I2C_SMBUS = 0x0703, 0x0720
READ, WRITE = 1, 0
BYTE_DATA, BLOCK_DATA, I2C_BLOCK_DATA = 2, 5, 8

# Corsair RGB controllers live here. Memory SPD (0x50-0x57) and power
# management (0x48-0x4F) chips share this bus and must never be written.
ALLOWED = frozenset([*range(0x58, 0x60), *range(0x18, 0x20)])


# A chip that is still busy refuses a message, and the next try a moment later works.
REFUSED, TRIES, PAUSE = (errno.ENXIO, errno.EREMOTEIO, errno.EAGAIN), 5, 0.002


class _Data(ctypes.Union):
    _fields_ = [("byte", ctypes.c_uint8), ("word", ctypes.c_uint16),
                ("block", ctypes.c_uint8 * 34)]


class _Args(ctypes.Structure):
    _fields_ = [("read_write", ctypes.c_uint8), ("command", ctypes.c_uint8),
                ("size", ctypes.c_uint32), ("data", ctypes.POINTER(_Data))]


def memory_buses(root="/sys/class/i2c-dev"):
    """The chipset SMBus port that the memory slots are wired to."""
    out = []
    for entry in sorted(glob.glob(root + "/i2c-*")):
        try:
            with open(entry + "/name") as f:
                name = f.read().strip()
        except OSError:
            continue
        if name.startswith("SMBus PIIX4 adapter port 0") or name.startswith("SMBus I801"):
            out.append("/dev/" + os.path.basename(entry))
    return out


class SMBus:
    allowed = ALLOWED                # the strict limit, unless a driver names its own address

    def __init__(self, path, allowed=ALLOWED):
        self.path, self.allowed = path, frozenset(allowed)
        self.fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
        self._addr = None

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def _xfer(self, addr, rw, reg, size, data):
        if addr not in self.allowed:
            raise PermissionError(f"refusing to access SMBus address 0x{addr:02x}")
        if addr != self._addr:
            fcntl.ioctl(self.fd, I2C_SLAVE, addr)   # fails if a kernel driver owns it
            self._addr = addr
        for left in reversed(range(TRIES)):
            try:
                fcntl.ioctl(self.fd, I2C_SMBUS, _Args(rw, reg, size, ctypes.pointer(data)))
                return
            except OSError as e:
                if e.errno not in REFUSED or not left:
                    raise
            time.sleep(PAUSE)

    def read_byte(self, addr, reg):
        d = _Data()
        self._xfer(addr, READ, reg, BYTE_DATA, d)
        return d.byte

    def write_byte(self, addr, reg, value):
        d = _Data()
        d.byte = value
        self._xfer(addr, WRITE, reg, BYTE_DATA, d)

    def write_i2c_block(self, addr, reg, values):
        """Plain bytes to consecutive registers, without the length byte of an SMBus block."""
        self.write_block(addr, reg, values, I2C_BLOCK_DATA)

    def write_block(self, addr, reg, values, size=BLOCK_DATA):
        if not 1 <= len(values) <= 32:
            raise ValueError("an SMBus block is 1 to 32 bytes")
        d = _Data()
        d.block[0] = len(values)
        for i, v in enumerate(values):
            d.block[i + 1] = v
        self._xfer(addr, WRITE, reg, size, d)
