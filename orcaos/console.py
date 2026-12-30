"""Recovery choices on the serial console after a failed first boot.

The console offers fixed actions only: retry, details or power off. It never
opens a shell or a password login, so SSH keys stay the only way in.
"""
import os
import select
import stat
import subprocess as sp
import sys
import time

from .common import STATE
from .errors import explain

WAIT = 600
LOG = STATE/"setup-failures.log"
LOG_LIMIT = 64 << 10   # keep about the last 64 KiB of failures
LINE_LIMIT = 64        # longer answers are ignored
HINTS = (
    ("INTERNET UNAVAILABLE", "Check the host's Internet access, the Docker bridge network "
                             "(--network=bridge) and the host clock, then retry."),
    ("curl exit 22", "A locked file returned an HTTP error at every source listed above. "
                     "Retry later. If it persists, use a newer OrcaOS release."),
    ("ARTIFACT-DIGEST", "A download did not match its locked SHA-256. Do not bypass this check. "
                        "Retry, and report it if it repeats."),
)


def record(step, reason):
    """Keep a short private history so a later SSH session can see earlier failures.

    The log must be a private regular file with one link, owned by this user.
    It is trimmed to its last LOG_LIMIT bytes. Logging never stops recovery.
    """
    try:
        STATE.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(LOG, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     0o600)
        with os.fdopen(fd, "r+b") as log:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_uid != os.geteuid():
                return
            os.fchmod(fd, 0o600)
            line = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())+f" while {step}: {reason}"
            log.write(line.encode(errors="replace")[:1024]+b"\n")
            log.flush()
            size = os.fstat(fd).st_size
            if size > LOG_LIMIT:
                tail = os.pread(fd, LOG_LIMIT // 2, size - LOG_LIMIT // 2)
                tail = tail[tail.find(b"\n")+1:]
                os.ftruncate(fd, 0)
                os.write(fd, tail)
    except OSError:
        pass


def summary(error):
    """A one-line description of an error without command arguments or output,
    which can hold URLs, tokens or paths."""
    if isinstance(error, sp.CalledProcessError):
        program = error.cmd[0] if isinstance(error.cmd, (list, tuple)) and error.cmd else error.cmd
        return f"{os.path.basename(str(program))[:40]} exited with status {error.returncode}"
    if isinstance(error, sp.TimeoutExpired):
        return "a command timed out"
    return f"{type(error).__name__}: {str(error)[:300]}"


def details(step, reason, error):
    lines = [f"Step: {step}", f"Reason: {reason}"]
    meaning = explain(reason)
    if meaning:
        lines += [f"Meaning: {meaning[0]}", f"Next: {meaning[1]}"]
    urls = getattr(error, "urls", None) or getattr(error.__cause__, "urls", None)
    for url in urls or ():
        lines.append(f"Tried: {url}")
    if str(error) and str(error) != reason:
        lines.append("Error: "+summary(error))
    lines += [hint for key, hint in HINTS if key in reason]
    lines.append(f"Earlier failures are kept in {LOG} for a later SSH session.")
    lines.append("Starting the VM again with the same command also retries setup.")
    return lines


def recover(step, reason, error, stream=None, wait=WAIT):
    """Return True to retry setup now, False to power off."""
    stream = stream or sys.stdin
    record(step, reason)
    print(f"OrcaOS setup stopped while {step}. The disk and finished downloads are kept.", flush=True)
    meaning = explain(reason)
    if meaning:
        print(f"OrcaOS {reason}: {meaning[0]} Next: {meaning[1]}", flush=True)
    print(f"OrcaOS on this console type r and Enter to retry now, d for details or p to power off. "
          f"Without an answer the VM powers off in {wait // 60} minutes.", flush=True)
    deadline = time.monotonic()+wait
    for line in answers(stream, deadline):
        if line is None:
            print("OrcaOS no answer. Powering off.", flush=True)
            return False
        if line == "":
            return False
        choice = line.strip().lower()
        if choice == "r":
            print("OrcaOS retrying setup", flush=True)
            return True
        if choice == "p":
            return False
        if choice == "d":
            for text in details(step, reason, error):
                print("  "+text, flush=True)
        print("OrcaOS type r, d or p and press Enter.", flush=True)
    return False


def answers(stream, deadline):
    """Yield each answer line, "" at end of input and None once the deadline passes.

    Reads with os.read after select, so partial input, for example r followed by
    the terminal's end-of-file key, can never block past the deadline. A line
    longer than LINE_LIMIT is dropped up to its end.
    """
    pending, skipping = b"", False
    while True:
        left = deadline-time.monotonic()
        if left <= 0 or not select.select([stream], [], [], left)[0]:
            yield None
            return
        try:
            chunk = os.read(stream.fileno(), 256)
        except (BlockingIOError, InterruptedError):
            continue
        except OSError:
            chunk = b""
        if not chunk:
            yield ""
            return
        pending += chunk
        while b"\n" in pending:
            line, _, pending = pending.partition(b"\n")
            if skipping or len(line) > LINE_LIMIT:
                skipping = False
                yield "?"
                continue
            yield line.decode(errors="replace")
        if len(pending) > LINE_LIMIT:
            pending, skipping = b"", True


def retry_or_raise(step, reason, error):
    """Replace this process with a fresh setup run, as a reboot would, or re-raise."""
    if recover(step, reason, error):
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, "-I", os.path.abspath(sys.argv[0])])
    raise error
