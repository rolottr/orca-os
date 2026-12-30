"""Say exactly why a terminal is not private enough for sign-in or pairing.

orcaos connect shows sign-in codes and a pairing QR code, so it runs only on
the operator's own SSH terminal: not in tmux, screen or zellij (their
scrollback keeps the code and other clients can attach), not in an Orca
managed terminal (which is recorded), and not through a pipe, redirect or
background job. orcaos tailscale has the same rules except the SSH one.
orcaos tailscale down and logout show no link or code, so they also run in
a multiplexer and a disconnect is never delayed. Each refusal names the
cause and the exact way out.
"""
import os

PLAIN = "a plain SSH login to the guest"
MULTIPLEXERS = (
    ("TMUX", "tmux", "Detach with Ctrl-b then d (or open a new SSH login), run {command} at the plain SSH "
                     "prompt, then return with tmux attach."),
    ("STY", "screen", "Detach with Ctrl-a then d (or open a new SSH login), run {command} at the plain SSH "
                      "prompt, then return with screen -r."),
    ("ZELLIJ", "zellij", "Detach with Ctrl-o then d (or open a new SSH login), run {command} at the plain SSH "
                         "prompt, then return with zellij attach."),
)


def refusal(command, ssh=True, multiplexer=True):
    """Return None for a private terminal, else one message with the cause and the fix.

    ssh=False drops only the rule that this must be the SSH login terminal.
    multiplexer=False drops only the tmux, screen and zellij rule, for
    commands that never show a code or link. Under sudo the multiplexer
    variables are gone, so the unprivileged command checks first."""
    if "ORCA_TERMINAL_HANDLE" in os.environ:
        return (f"{command} does not run in an Orca managed terminal, because Orca records its output. "
                f"Open {PLAIN} from your computer and run {command} there.")
    for variable, name, fix in MULTIPLEXERS if multiplexer else ():
        if os.environ.get(variable):
            return (f"{command} does not run inside {name}, because {name} keeps the sign-in code in its "
                    f"scrollback and other clients can attach. "+fix.format(command=command))
    if not all(os.isatty(fd) for fd in (0, 1, 2)):
        return (f"{command} needs an interactive terminal on input and output. Run it directly at the "
                f"SSH prompt without a pipe, < or > redirect, or 2>.")
    tty = os.ttyname(0)
    if not all(os.ttyname(fd) == tty for fd in (1, 2)):
        return f"{command} needs all its input and output on one terminal. Run it without redirects."
    if os.tcgetpgrp(0) != os.getpgrp():
        return f"{command} cannot run in the background. Run it in the foreground without &."
    if ssh and tty != os.getenv("SSH_TTY"):
        return (f"This terminal is not your SSH login terminal, so {command} cannot show sign-in codes "
                f"here. Common causes are tmux, screen, zellij, su or a terminal inside another program. "
                f"Open {PLAIN} from your computer and run {command} at its first prompt.")
    return None
