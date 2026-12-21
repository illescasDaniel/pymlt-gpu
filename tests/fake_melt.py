"""Stand-in for melt in the video-pass watchdog tests: prints melt's progress line, then does what MODE says.

usage: fake_melt.py MODE OUT FRAMES
  ok            print FRAMES frames, write OUT (its text is the frame count), exit 0
  crash         print 2 frames, exit 1
  short         print and write one frame fewer, exit 0
  encode_error  print 3 frames and the NVENC error of 2026-12-21, then keep printing frames and never exit
                (what melt did: the counter moves, nothing is encoded)
  hang          print 3 frames, write a partial OUT, then sleep without printing
  deaf          like hang, but ignore SIGTERM (needs SIGKILL)
"""
import itertools
import signal
import sys
import time

mode, out, n = sys.argv[1], sys.argv[2], int(sys.argv[3])


def frames(k, first=1, delay=0.0):
    for f in range(first, first + k):
        sys.stderr.write(f"Current Frame: {f:10d}, percentage: {min(99, f * 100 // n):10d}\r")
        sys.stderr.flush()
        if delay:
            time.sleep(delay)


def write(k):
    with open(out, "w") as fh:
        fh.write(str(k))


if mode == "deaf":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode == "ok":
    frames(n)
    write(n)
elif mode == "short":
    frames(n - 1)
    write(n - 1)
elif mode == "crash":
    frames(2)
    sys.exit(1)
elif mode == "encode_error":
    frames(3)
    sys.stderr.write("\n[av1_nvenc @ 0x55d0c1a2b340] EncodePicture failed!: unsupported device (2): \n"
                     "[consumer avformat] error with video encode: -40 (frame 3)\n")
    sys.stderr.flush()
    for f in itertools.count(4):
        frames(1, f, delay=0.02)
elif mode in ("hang", "deaf"):
    frames(3)
    write(-1)
    time.sleep(3600)
else:
    sys.exit(f"fake_melt: unknown mode {mode}")
