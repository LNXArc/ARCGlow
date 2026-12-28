# SPDX-License-Identifier: GPL-2.0-or-later
import ctypes
import glob
import os

import psutil


class _Nvml:
    """NVIDIA readings straight from the driver library, without nvidia-smi."""

    def __init__(self):
        self.lib = ctypes.CDLL("libnvidia-ml.so.1")
        if self.lib.nvmlInit_v2():
            raise OSError("NVML did not start")
        self.dev = ctypes.c_void_p()
        if self.lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(self.dev)):
            raise OSError("no NVIDIA GPU")

    def read(self):
        out = {}
        temp, clock, power = ctypes.c_uint(), ctypes.c_uint(), ctypes.c_uint()
        util, mem = (ctypes.c_uint * 2)(), (ctypes.c_ulonglong * 3)()
        if not self.lib.nvmlDeviceGetTemperature(self.dev, 0, ctypes.byref(temp)):
            out["gpu_temp"] = float(temp.value)
        if not self.lib.nvmlDeviceGetUtilizationRates(self.dev, util):
            out["gpu_load"] = float(util[0])
        if not self.lib.nvmlDeviceGetClockInfo(self.dev, 0, ctypes.byref(clock)):
            out["gpu_clock"] = float(clock.value)
        if not self.lib.nvmlDeviceGetPowerUsage(self.dev, ctypes.byref(power)):
            out["gpu_power"] = power.value / 1000
        if not self.lib.nvmlDeviceGetMemoryInfo(self.dev, mem) and mem[0]:
            out["gpu_mem"] = 100 * mem[2] / mem[0]
        return out


class Sensors:
    LABELS = {"cpu_temp": ("CPU", "°C"), "cpu_load": ("CPU load", "%"),
              "cpu_clock": ("CPU clock", "MHz"), "gpu_temp": ("GPU", "°C"),
              "gpu_load": ("GPU load", "%"), "gpu_clock": ("GPU clock", "MHz"),
              "gpu_power": ("GPU power", "W"), "gpu_mem": ("GPU memory", "%"),
              "ram_load": ("Memory", "%"), "coolant": ("Coolant", "°C"),
              "pump_rpm": ("Pump", "RPM"), "fan_rpm": ("Radiator fans", "RPM")}

    def __init__(self):
        self.cpu_path = self._find_cpu()
        try:
            self.gpu = _Nvml()
        except (OSError, AttributeError):
            self.gpu = None
        psutil.cpu_percent()

    @staticmethod
    def _find_cpu():
        for hw in glob.glob("/sys/class/hwmon/hwmon*"):
            try:
                with open(hw + "/name") as f:
                    if f.read().strip() in ("k10temp", "zenpower", "coretemp"):
                        path = hw + "/temp1_input"
                        return path if os.path.exists(path) else None
            except OSError:
                continue
        return None

    def read(self):
        out = {"cpu_load": psutil.cpu_percent(), "ram_load": psutil.virtual_memory().percent}
        try:
            freq = psutil.cpu_freq()
            if freq:
                out["cpu_clock"] = freq.current
        except (OSError, NotImplementedError):
            pass
        try:
            if self.cpu_path:
                with open(self.cpu_path) as f:
                    out["cpu_temp"] = int(f.read()) / 1000
        except (OSError, ValueError):
            pass
        if self.gpu:
            out.update(self.gpu.read())
        return out
