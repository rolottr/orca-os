import argparse
import json
import os
from pathlib import Path
import pwd
import signal
import subprocess as sp
import sys

from . import release as release_pins
from .common import ARCH, ETC, OPT, PATH, ROOT, STATE, atomic, guard, read, require, run, sha, writer
from .doctor import doctor, hwcheck
from . import channel, errors
from .profile import AGENTS, CORE, MODULES, LANGUAGES, resolve, vendors
from .recovery import rollback, update
from .terminal import refusal
from .transaction import apply
from .wizard import wizard


# With --json, a copy of the original stdout that only the result is written
# to. Descriptor 1 itself then points at stderr, see result_only().
RESULT = None


def output(value, machine):
    text = json.dumps(value, indent=None if machine else 2, sort_keys=True)+"\n"
    if RESULT is None:
        print(text, end="", flush=True)
        return
    data = text.encode()
    while data:
        data = data[os.write(RESULT, data):]


def result_only():
    """Keep the original stdout for the result alone. Progress lines and the
    output of every child process (apt-get, dpkg, installers) go to stderr, so
    --json output is always one valid JSON document."""
    global RESULT
    try:
        real = sys.stdout.fileno() == 1
    except (AttributeError, OSError, ValueError):
        real = False  # stdout replaced in-process, as by a test
    if real:
        sys.stdout.flush()
        RESULT = os.dup(1)
        os.dup2(2, 1)


def private_operator(action, ssh=True, multiplexer=True):
    if ROOT != OPT/"rescue" or not (ETC/"profile.json").is_file() or (STATE/"pending").exists():
        sys.exit(f"Run orcaos {action} inside the guest after full setup (ORCAOS READY).")
    info = read(ETC/"instance.json")
    user = pwd.getpwnam(info["user"])
    if not (os.getuid() == os.geteuid() == user.pw_uid >= 1000) or "SUDO_USER" in os.environ:
        sys.exit(f"Log in as the guest operator and run orcaos {action} without sudo.")
    if not info.get("public"):
        sys.exit(f"This guest has no enrolled SSH key, so orcaos {action} is not available. "
                 "Use a guest set up with your SSH public key.")
    problem = refusal("orcaos "+action, ssh=ssh, multiplexer=multiplexer)
    if problem:
        sys.exit(problem)
    return info, user


def connect_guest():
    info, user = private_operator("connect")
    state = read(STATE/"state.json")
    pin = vendors(ARCH, state.get("overrides", {}))["orca-ide"]
    cli = (OPT/"current/bin/orca-ide").resolve(strict=True)
    data = Path(user.pw_dir)/".local/share/orcaos/orca"
    if (info["arch"] != ARCH or info["machine"] != Path("/etc/machine-id").read_text().strip() or
            state["plan"]["profile"] != read(ETC/"profile.json") or
            state["plan"]["vendor"]["orca-ide"] != pin or
            cli != OPT/state["generation"]/"orca-ide"/pin["entry"] or
            cli.stat().st_uid != 0 or sha(cli) != pin["executable"] or
            not data.is_dir() or data.resolve() != data or
            data.stat().st_uid != user.pw_uid or data.stat().st_mode & 0o077):
        sys.exit("Cannot verify the guest or its private Orca profile. Check orcaos doctor.")
    # Match the user service, ignoring shell overrides and remote Orca selections.
    runtime = f"/run/user/{user.pw_uid}"
    env = dict(PATH=PATH, HOME=user.pw_dir, USER=user.pw_name, LOGNAME=user.pw_name,
               SHELL="/bin/bash", LANG="C.UTF-8", XDG_RUNTIME_DIR=runtime,
               DBUS_SESSION_BUS_ADDRESS="unix:path="+runtime+"/bus",
               ORCA_INSTANCE_ID=info["instance"], ORCA_USER_DATA_PATH=str(data))
    return cli, env


def signed_in(cli, env):
    home = env["HOME"]
    run("/usr/bin/systemctl", "--user", "is-active", "--quiet", "orcaos-server.service",
        cwd=home, env=env, timeout=15)
    listeners = run("/usr/bin/ss", "-Hlnt", "sport = :6768", cwd=home, env=env, timeout=15)
    if [line.split()[3] for line in listeners.splitlines()] != ["127.0.0.1:6768"]:
        sys.exit("Expected Orca Server on guest loopback only. Check orcaos doctor.")

    # A successful status RPC also exits 1 when signed out. Never guess on failure.
    emulated = run("/usr/bin/systemd-detect-virt", "--vm", cwd=home, env=env, timeout=15) == "qemu"
    status = sp.run([cli, "auth", "status", "--json"], cwd=home, env=env, timeout=60 if emulated else 30,
                    stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL)
    reply = json.loads(status.stdout)
    if reply["ok"] is True:
        account = reply["result"]
        if status.returncode == 0 and account["state"] == "signed-in":
            return True
        if status.returncode == 1 and account["state"] in ("signed-out", "reconnect-required"):
            if account["storage"]["kind"] == "refused":
                sys.exit("Orca cannot save a sign-in here. Check orca-ide auth status.")
            return False
    sys.exit("Orca sign-in unavailable. Check orca-ide auth status and retry orcaos connect.")


def cancel_login(login):
    # The foreground CLI got the same Ctrl+C. Give it time to cancel the
    # pending approval. Further interrupts must not skip reaping this child.
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        for action, seconds in ((None, 15), (login.terminate, 3), (login.kill, 3)):
            if action:
                action()
            try:
                login.wait(timeout=seconds)
                return
            except sp.TimeoutExpired:
                continue
        sys.exit("Could not confirm sign-in stopped. Check orca-ide auth status.")
    finally:
        signal.signal(signal.SIGINT, previous)


def connect():
    cli, env = connect_guest()
    home = env["HOME"]
    print("Use a private, unrecorded terminal. Keep all codes and links secret.")
    print("1  Sign in to your Orca account on this guest")
    print("2  Pair Orca Mobile via Relay (signs in first, grants guest admin access)")
    print("3  Skip for now (default)")
    while True:
        choice = input("Choose 1, 2 or 3 [3] > ").strip()
        if choice in ("", "3"):
            return
        if choice in ("1", "2"):
            break

    if signed_in(cli, env):
        print("Already signed in. Keeping this guest's Orca account.")
    else:
        print("Open the link in a trusted browser. Approve only if the codes match.")
        print("Paste nothing here. Press Ctrl+C to cancel.")
        login = sp.Popen([cli, "auth", "login"], cwd=home, env=env)
        try:
            code = login.wait()
        except KeyboardInterrupt:
            cancel_login(login)
            raise
        if code or not signed_in(cli, env):
            sys.exit("Sign-in not confirmed. Check orca-ide auth status and retry orcaos connect.")
    if choice == "2":
        print("Tap Pair in Orca Mobile. Zoom out in this terminal to scan the entire QR code.")
        if sp.run([cli, "pair", "--mobile", "--relay"], cwd=home, env=env).returncode:
            sys.exit("Could not confirm a QR code. Check Internet and Relay access, then retry orcaos connect.")
        print("Confirm on the phone. Review access with orca-ide pair devices.")


def version():
    """The OrcaOS source commit and, in a set-up guest, its lock, profile and tool generation."""
    if (ETC/"build.json").is_file():
        build = read(ETC/"build.json")
        result = dict(commit=build["commit"], lock=build["lock"], profile=build["profile"].get("preset"))
        if "version" in build:
            result["version"] = build["version"]
        try:
            result["generation"] = read(STATE/"state.json")["generation"]
        except OSError:
            pass  # Not set up yet, or not readable without sudo.
        return result
    revision = ROOT/"REVISION"
    if revision.is_file():
        return dict(commit=revision.read_text().strip())
    try:
        return dict(commit=run("git", "-C", str(ROOT), "rev-parse", "HEAD", timeout=10))
    except (OSError, sp.SubprocessError):
        return dict(commit="unknown")


def main():
    if sys.argv[1:2] == ["--version"]:
        info = version()
        if sys.argv[2:] == ["--json"]:
            return output(info, True)
        extra = ", ".join(f"{key} {info[key]}" for key in ("version", "profile", "lock", "generation") if info.get(key))
        print(f"OrcaOS {info['commit'][:12]}" + (f" ({extra})" if extra else ""))
        return
    if sys.argv[1:2] == ["desktop"]:
        from .desktop import main as desktop
        return desktop(sys.argv[2:])
    if sys.argv[1:2] == ["connect"]:
        parser = argparse.ArgumentParser(prog="orcaos connect",
            description="Sign in or pair Orca Mobile from a private SSH terminal without sudo.")
        parser.parse_args(sys.argv[2:])
        try:
            return connect()
        except (KeyboardInterrupt, EOFError):
            sys.exit("\nStopped. Check orca-ide auth status before retrying orcaos connect.")
        except (ValueError, KeyError, TypeError, IndexError, OSError, sp.SubprocessError):
            sys.exit("Cannot verify Orca Server. Check orcaos doctor and retry orcaos connect.")
    parser = argparse.ArgumentParser(prog="orcaos",
        epilog="After setup, use orcaos connect to sign in or pair Orca Mobile. "
               "orcaos --version shows the OrcaOS commit.")
    parser.add_argument("action", choices="export import install plan apply list add remove update rollback profile doctor hwcheck agents snapshot tailscale security-update".split())
    parser.add_argument("target", nargs="?")
    parser.add_argument("--arch", default=ARCH, choices=("amd64","arm64"))
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--confirm")
    parser.add_argument("--channel")
    parser.add_argument("--url")
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.dry_run and not (args.action == "update" and args.target == "tools"):
        # Other actions have no preview. Refuse before anything runs or asks for privileges.
        parser.error("--dry-run applies only to orcaos update tools")
    guest = ROOT == OPT/"rescue"
    action = args.action
    if guest and action in ("doctor", "export", "import") and os.getuid():
        os.execv("/usr/bin/sudo", ["sudo", "-n", "/usr/local/bin/orcaos", *sys.argv[1:]])
    try:
        if action == "tailscale":
            from .modules.tailscale import ACTIONS, STOP_ACTIONS
            require(args.target in ACTIONS, "Use orcaos tailscale "+"|".join(ACTIONS))
            # The same terminal rules as the helper: any private terminal, and no
            # multiplexer for up and status, which can show a login link.
            private_operator("tailscale "+args.target, ssh=False, multiplexer=args.target not in STOP_ACTIONS)
            os.execv("/usr/bin/sudo", ["sudo", "-n", "/usr/bin/python3", "-I",
                                      str(ROOT/"orcaos/modules/tailscale.py"), args.target])
        if args.json:
            result_only()
        readonly_update = action == "update" and (
            args.target == "check" or (args.target == "channel" and not args.url and not args.reset)
        )
        if readonly_update:
            require(guest, "GUEST-ONLY")
        elif action in ("apply", "update", "rollback", "add", "remove", "doctor", "security-update"):
            guard()
        current = read(ETC/"profile.json") if guest and (ETC/"profile.json").exists() else None
        if action in ("export", "import"):
            from .migration import command
            guard()
            command(action, args.target)
            return output(dict(action=action, success=True), args.json)
        if action == "install":
            p = wizard(args.arch, current)
            if p is None:
                return
            path = args.output or Path("orcaos-profile.json")
            with path.open("x") as f:
                json.dump(p,f)
            print("Saved", path)
            if guest and input("Type apply to change this guest > ") == "apply":
                if os.getuid():
                    os.execv("/usr/bin/sudo",["sudo","-n","/usr/local/bin/orcaos","apply",
                                             "--profile",str(path.absolute())])
                apply(p)
            return
        if action in ("plan","apply","hwcheck"):
            p = read(args.profile) if args.profile else current
            require(p is not None, "PROFILE-REQUIRED")
            plan = resolve(p,args.arch)
            if action == "apply":
                require(args.arch==ARCH, "ARCH")
                result = apply(p)
            elif action == "hwcheck":
                result = hwcheck(plan)
            else:
                result = plan
        elif action == "list":
            result = dict(core=CORE, languages=LANGUAGES, modules=MODULES, profile=current)
        elif action == "agents":
            require(args.target=="list","AGENTS-LIST")
            result = dict(required=AGENTS)
        elif action == "profile":
            require(args.target=="export" and current and args.output, "EXPORT-OUTPUT-REQUIRED")
            args.output.mkdir(mode=0o700)
            state = read(STATE/"state.json")
            require(current==state["plan"]["profile"] and not (STATE/"pending").exists(), "UNSTABLE-STATE")
            atomic(args.output/"profile.json", current)
            atomic(args.output/"resolved.json", state["plan"])
            atomic(args.output/"build.json", read(ETC/"build.json"))
            atomic(args.output/"vendor.json",vendors(ARCH,state.get("overrides",{})))
            atomic(args.output/"apt.json",read(release_pins.locks(ROOT, ARCH)/"apt.json"))
            return
        elif action in ("add","remove"):
            name = args.target
            require(name in LANGUAGES+MODULES and current, "PROTECTED-OR-UNKNOWN")
            state=read(STATE/"state.json")
            require(current==state["plan"]["profile"], "STALE-PLAN")
            values = current["languages" if name in LANGUAGES else "modules"]
            if action=="add" and name not in values:
                values.append(name)
            if action=="remove":
                require(name in values,"NOT-SELECTED")
                values.remove(name)
            result = apply(current,expected=state["generation"])
            from .guest import MEMORY_HINT, memory_low
            if action=="add" and name in ("desktop","docker") and memory_low(current["modules"]):
                print("OrcaOS: "+MEMORY_HINT, file=sys.stderr, flush=True)
        elif action == "update" and args.target == "release":
            result = release_pins.update(args.sha256)
        elif action == "update":
            result = update(args)
            if not args.json and args.target in ("check", "tools", "channel"):
                if args.target == "check":
                    print(channel.format_check(result), end="", flush=True)
                elif args.target == "channel":
                    print(f"Channel: {result['url']} ({result['source']})", flush=True)
                elif result.get("applied"):
                    noun = "tool" if len(result["updates"]) == 1 else "tools"
                    print(f"Updated {len(result['updates'])} {noun} (generation {result['generation']}).", flush=True)
                    if result.get("note"):
                        print(result["note"], flush=True)
                    if not result.get("checkpoint_required"):
                        print(f"Previous generation kept for rollback: sudo orcaos rollback {result['previous_generation']}",
                              flush=True)
                elif result.get("dry_run"):
                    print("Dry run only; no changes made.", flush=True)
                elif result.get("resumed"):
                    print(f"Resumed interrupted tool update (generation {result['generation']}). "
                          "All installed tools are up to date.", flush=True)
                else:
                    print("All installed tools are up to date.", flush=True)
                return
        elif action == "snapshot":
            from .checkpoint import checkpoint
            result = checkpoint(args.target,args.confirm)
        elif action == "rollback":
            result = rollback(args.target)
        elif action == "security-update":
            from . import updates
            with writer(STATE):
                result = updates.now()
        else:
            from .doctor import readable
            result = doctor()
            if args.json:
                output(result,True)
            else:
                print(readable(result), end="", flush=True)
            sys.exit(0 if result["healthy"] else 1)
        output(result,args.json)
    except (ValueError, KeyError, TypeError, RuntimeError, OSError, sp.SubprocessError) as error:
        reason = str(error) if type(error) is ValueError else type(error).__name__
        output(dict(healthy=False, error=reason, **errors.fields(reason)),args.json)
        if not args.json and errors.explain(reason):
            print(errors.text(reason), file=sys.stderr)
        sys.exit(1)
