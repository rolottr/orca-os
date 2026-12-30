import json
import sys
from .common import require
from .profile import LANGUAGES, MODULES, resolve


def wizard(arch, previous):
    require(sys.stdin.isatty(), "INTERACTIVE-INPUT-REQUIRED")
    print("OrcaOS • guest setup with Internet access through NAT")
    print("Guest terminals and agents can become root without a password.")
    print("Developer adds Bun and bunx. Claude Code needs SSE4.2 on x64 in both presets.")
    print("Blood needs x86-64-v3 or ARM dot product and LSE.")
    print("Enter back or cancel at any step.")
    prompts = [("preset", ("developer","minimal")),("languages",LANGUAGES),("modules",MODULES)]
    p = dict(schema=1, network="nat")
    step = 0
    while True:
        if step == len(prompts):
            plan = resolve(p,arch)
            print("Previous", json.dumps(previous))
            print("Selected", json.dumps(p))
            print("Required packages", " ".join(plan["packages"]))
            print("Pinned artifacts", " ".join(plan["vendor"]))
            print("Guest downloads at most", plan["bytes"]>>20, "MiB without a supplied cache")
            print("Allow at least", (plan["staging_bytes"]*3>>30)+5, "GiB of free space")
            action = input("save / back / cancel > ").strip()
            if action == "save":
                return p
        else:
            field, choices = prompts[step]
            print(field, " ".join(choices))
            action = input("[developer] > " if not step else "space separated [none] > ").strip()
            if action not in ("back", "cancel"):
                items = action.split() if step else [action or "developer"]
                if len(set(items)) != len(items) or any(v not in choices for v in items):
                    print("Unknown or duplicate choice")
                    continue
                p[field] = items if step else items[0]
                step += 1
        if action == "back":
            step = max(0, step-1)
        elif action == "cancel":
            return None
