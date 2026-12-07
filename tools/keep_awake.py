"""Keep Windows from sleeping while long tests run (like a video player does).
Uses SetThreadExecutionState; nothing is changed permanently: the request ends when this
process exits. Usage: python tools/keep_awake.py [hours]   (default 14)"""
import ctypes, sys, time
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
hours = float(sys.argv[1]) if len(sys.argv) > 1 else 14.0
end = time.time() + hours * 3600
while time.time() < end:
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    time.sleep(60)
ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
