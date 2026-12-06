# SPDX-License-Identifier: GPL-2.0-or-later
"""Internal Windows supervisor. Its exit closes the job containing the worker."""
import ctypes
from ctypes import wintypes
import subprocess
import sys


class BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", BasicLimits),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def enter_job():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())
    current_process = wintypes.HANDLE(-1)  # GetCurrentProcess() pseudo-handle
    if not kernel.AssignProcessToJobObject(job, current_process):
        raise ctypes.WinError(ctypes.get_last_error())
    # This supervisor owns the only job handle. Windows closes it on exit, even
    # if the caller kills us while the worker or one of its children is running.


def main():
    try:
        enter_job()
    except OSError:
        print("Worker process containment unavailable.", file=sys.stderr)
        return 125
    try:
        return subprocess.call(sys.argv[1:], stdin=sys.stdin.buffer,
                               stdout=sys.stdout.buffer, stderr=sys.stderr.buffer)
    except OSError:
        print("Worker executable could not be started.", file=sys.stderr)
        return 126


if __name__ == "__main__":
    sys.exit(main())
