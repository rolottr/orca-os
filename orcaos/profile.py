import hashlib
import json
import os
from pathlib import Path
import re
import time

from .common import ARCH, ROOT, OPT, STATE, read, require, run

AGENTS = ("agy", "claude", "codex", "grok", "opencode2")
CORE = ("orca-ide", *AGENTS)
LANGUAGES = ("go", "rust", "java", "blood")
MODULES = ("desktop", "browser", "docker", "t3", "tailscale", "agent:gemini", "agent:copilot")
VENDOR = {"developer": ["bun", "node", "pnpm", "uv"], "blood": ["blood", "installer", "sums"],
          "browser": ["node", "playwright", "chrome"], "agent:gemini": ["node", "gemini"],
          "agent:copilot": ["copilot"], "t3": ["t3"], "tailscale": ["tailscale"]}
# Keep shared runtimes such as private Node available for offline module changes.
DEVELOPER_ONLY = set(VENDOR["developer"]).difference(*(VENDOR.get(g, ()) for g in LANGUAGES+MODULES))
ON_DEMAND = DEVELOPER_ONLY | {"tailscale"}


def validate(p):
    require(isinstance(p, dict) and set(p) == {"schema", "preset", "languages", "modules", "network"}
            and type(p["schema"]) is int and p["schema"] == 1 and p["network"] == "nat"
            and p["preset"] in ("minimal", "developer"), "INVALID-PROFILE")
    for key, choices in (("languages", LANGUAGES), ("modules", MODULES)):
        items = p[key]
        require(type(items) is list and all(x in choices for x in items)
                and len(set(items)) == len(items), "INVALID-"+key)
    return p


def vendors(arch=ARCH, overrides=None):
    catalog = read(ROOT/"locks"/arch/"vendor.json")
    if overrides is None and arch == ARCH and ROOT == OPT/"rescue" and (STATE/"state.json").exists():
        overrides = read(STATE/"state.json").get("overrides")
    catalog.update(overrides or {})
    # This separate pin is acquired in the guest only on selection.
    catalog["tailscale"] = read(ROOT/"locks/tailscale.json")[arch]
    return catalog


def resolve(p, arch=ARCH, overrides=None):
    validate(p)
    require(arch in ("amd64", "arm64"), "ARCH")
    locks = ROOT/"locks"/arch
    groups = ["core"] + (["developer"] if p["preset"] == "developer" else [])
    groups += sorted(p["languages"] + p["modules"])
    packages = read(ROOT/"catalog/packages.json")
    apt = read(locks/"apt.json")
    vendor = vendors(arch, overrides)
    agents = read(ROOT/"catalog/agents/candidates.json")
    modules = read(ROOT/"catalog/modules/workloads.json")
    require(set(modules)=={"browser","chrome","docker","t3","tailscale"} and
            modules["tailscale"]=={"unit":"orcaos-tailscaled.service","mode":"outbound"} and
            {i["module"] for i in agents.values()}=={m for m in MODULES if m.startswith("agent:")} and
            set(packages)=={"core","developer",*LANGUAGES,*MODULES} and
            modules["t3"]["port"]==3773 and
            all(modules[m]["unit"]=="orcaos-"+m+".service" for m in ("docker","t3")) and
            modules["chrome"]["status"]=="unavailable" and
            modules["browser"]["sandbox"] and
            modules["browser"]["playwright"]==vendor["playwright"]["version"] and
            modules["docker"]["mode"]=="rootless", "MODULE-CATALOG")
    for name,item in agents.items():
        require(item["command"]==name==item["id"] and item["module"] in MODULES and
                item["entry"]==vendor[name]["entry"] and item["license"] and
                item["runtime"]==("private Node "+vendor["node"]["version"] if name=="gemini" else "native"),
                "AGENT-CATALOG")
    names = sorted(set(CORE).union(*(VENDOR.get(g, []) for g in groups)))
    lock = hashlib.sha256(json.dumps([apt,vendor,packages,agents,modules],sort_keys=True).encode()).hexdigest()
    debs = sorted(set(" ".join(packages[g] for g in groups).split()))
    return dict(arch=arch, profile=p, lock=lock, vendor={n: vendor[n] for n in names},
                packages={n: apt[n][0] for n in debs}, groups=groups,
                bytes=sum(int(i[3]) for i in apt.values())+sum(item["size"] for n,item in vendor.items()
                                                               if n not in ON_DEMAND or n in names),
                staging_bytes=sum(vendor[n]["size"] for n in names))


def hardware(plan):
    require(plan["arch"] == ARCH, "WRONG-ARCH")
    require(time.time() >= 1797638400, "RTC-INVALID")
    fields = [set(line.split(":", 1)[1].split()) for line in Path("/proc/cpuinfo").read_text().splitlines()
              if line.split(":")[0].strip() in ("flags", "Features")]
    require(fields, "HW-FLAGS")
    flags = set.intersection(*fields)
    # The pinned Claude Code executable checks SSE4.2 even without standalone Bun.
    if ARCH == "amd64" and ("claude" in plan["vendor"] or "bun" in plan["vendor"]):
        require("sse4_2" in flags, "HW-SSE42-REQUIRED")
    if "blood" in plan["groups"]:
        require(tuple(map(int, os.confstr("CS_GNU_LIBC_VERSION").split()[1].split("."))) >= (2, 27), "GLIBC")
        if ARCH == "amd64":
            caps = run("/lib64/ld-linux-x86-64.so.2", "--help")
            needed = "cx16 lahf_lm popcnt pni ssse3 sse4_1 sse4_2 avx avx2 bmi1 bmi2 f16c fma movbe xsave"
            require(set(needed.split()) <= flags and flags.intersection({"abm", "lzcnt"})
                    and re.search(r"x86-64-v3 \(supported", caps), "HW-X86-V3-REQUIRED")
        else:
            require({"asimddp", "atomics", "asimd"} <= flags, "HW-ARM64-DOTPROD-LSE-REQUIRED")
    return sorted(flags)
