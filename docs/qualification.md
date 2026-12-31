# Qualifying OrcaOS in dedicated test VMs

**Qualification is incomplete.** Review the selected commit and its supplier evidence independently. Use dedicated test guests, synthetic projects and blank virtual disks only. Only the enrolled SSH identity can log in. The guest account has passwordless sudo. Keep projects, credentials, host devices, agent sockets and real accounts out of the lab. Read [security](security.md) and [source and licensing](../NOTICE.md) first.

Use a non-root account with Git, Bash 3.2 or later, Python 3.9 or later and an isolated Docker environment with working resource limits. The Linux replay also needs cgroup v2 and non-root Docker access. The native Apple silicon path needs the macOS command line developer tools and a volume that supports file cloning. Run the Bash blocks in order in the same shell unless marked as alternatives or guest commands. Keep scratch outside the checkout on a volume with enough space. Choose a short absolute path without commas so Docker mounts and VM console sockets work.

## Verify the source

Start in a clean Git checkout at the independently reviewed commit. Review `git ls-tree -r HEAD`, including new files under exported directories, executable modes and the complete license. No parent commit, remote, tag or submodule is required. A generic source ZIP lacks the revision metadata. Keep `REVISION` out of the checkout. The exporter creates it from HEAD and the runner reads it from the extracted source. The export is byte-reproducible: the same commit gives the same archive and the same SHA-256 on any host with the same zlib, whatever the file times, owner, umask or output name. A second reviewer can export the same commit and compare digests.

```bash
set -euo pipefail
umask 077
export PYTHONDONTWRITEBYTECODE=1
test "$(id -u)" -ne 0
status=$(git status --porcelain --untracked-files=all)
test -z "$status"
test ! -e REVISION
test ! -L REVISION
REV=$(git rev-parse --verify HEAD)
LAB=$(mktemp -d "$HOME/orcaos.XXXXXXXX")
SRC="$LAB/source"
export REV LAB SRC
mkdir "$LAB/receipts" "$LAB/acquired" "$LAB/images" "$LAB/results"
tools/export "$LAB/candidate.tar.gz" > "$LAB/receipts/export.sha256"
python3 - <<'PY'
import hashlib, os, re, subprocess as sp, tarfile
from pathlib import Path
lab, out, rev = Path(os.environ["LAB"]), Path(os.environ["SRC"]), os.environ["REV"]
archive = lab/"candidate.tar.gz"
digest = hashlib.sha256(archive.read_bytes()).hexdigest()
if (lab/"receipts/export.sha256").read_text().split() != [digest, archive.name]:
    raise SystemExit("Archive digest mismatch")
allowed = ("LICENSE NOTICE.md README.md SECURITY.md UPDATING.md docs/qualification.md docs/setup-by-hand.md "
           "docs/proxmox.md docs/hypervisors.md "
           "docs/security.md docs/daily-use.md docs/distribution.md docs/releasing.md docs/assets/orca-os-social.png "
           "setup bin catalog locks profiles guest orcaos vm stick e2e tests release "
           "tools/export tools/catalog-bump tools/resolve-apt tools/refresh_vendor.py tools/check-pins tools/release-sign tools/release-files tools/update-manifest tools/verify-release")
entries = sp.check_output(["git","ls-tree","-rz",rev,"--",*allowed.split()])
expected = {"REVISION": (0o644, (rev+"\n").encode())}
for row in entries.decode().split("\0"):
    if not row:
        continue
    meta, name = row.split("\t")
    mode, kind, oid = meta.split()
    if (kind != "blob" or mode not in ("100644","100755") or name in expected or
            not all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*",p) for p in name.split("/"))):
        raise SystemExit("Unexpected Git entry")
    expected[name] = (int(mode[-3:],8), sp.check_output(["git","cat-file","blob",oid]))
out.mkdir(mode=0o700)
with tarfile.open(archive, "r:gz") as src:
    for member in src:
        if not member.isfile() or member.name not in expected:
            raise SystemExit("Unexpected or duplicate archive member")
        mode, data = expected.pop(member.name)
        if member.mode != mode or member.size != len(data) or src.extractfile(member).read() != data:
            raise SystemExit("Git bytes or mode mismatch")
        path = out/member.name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            f.write(data)
        path.chmod(mode)
if expected:
    raise SystemExit("Incomplete export")
print("Revision", rev, "archive SHA-256", digest)
PY
cd "$SRC"
```

Stop on any error and use fresh scratch for a retry. Keep the revision and archive digest in an independent record. Never label an older build or result with a different revision. Recreate the export, seeds, observer bundles and media for every new candidate. Generated archives and images may differ between builds.

## Acquire and verify inputs

During image preparation, only the tool build and acquisition use the Internet. Runtime guests require outbound access. The Linux reproducibility cases deliberately isolate the outer container and report that constraint separately. The Docker build receives only the Dockerfile. Review the Ubuntu base digest, signed package sources, exact QEMU and firmware versions and the resulting package inventory. Some tool dependencies follow the signed indexes. Record the image ID and reuse it for the entire run. Stop if pinned bytes or versions are unavailable. Never substitute a newer release silently.

```bash
docker build --iidfile "$LAB/receipts/tool.id" - < vm/runner.Dockerfile
TOOL=$(cat "$LAB/receipts/tool.id")
[[ "$TOOL" =~ ^sha256:[0-9a-f]{64}$ ]]
export TOOL
runner=(docker run --rm -i --pull=never --read-only --cap-drop=ALL
        --security-opt=no-new-privileges --pids-limit=512 --cpus=3
        --memory=5g --memory-swap=5g --user "$(id -u):$(id -g)"
        --tmpfs /tmp:rw,noexec,nosuid,nodev,size=256m
        --mount "type=bind,src=$SRC,dst=/src,readonly")
offline_tool() {
  "${runner[@]}" --network=none \
    --mount "type=bind,src=$LAB/acquired,dst=/inputs,readonly" \
    --mount "type=bind,src=$LAB/acquired/cache,dst=/runbox/cache,readonly" \
    --mount "type=bind,src=$LAB/images,dst=/runbox/images" "$TOOL" "$@"
}
mkdir "$LAB/acquired/cache"
offline_tool cat /usr/share/orcaos-tools.tsv > "$LAB/receipts/tool-packages.tsv"
offline_tool shellcheck --severity=warning --exclude=SC2010 stick/build.sh stick/flash.sh
```

The next block downloads both architectures sequentially. For a native ARM64 pilot alone, use `arches=(arm64)` and skip the full Linux matrix. The expected artifact versions and digests come from `locks/` and `e2e/pnpm-forward.json`. The signed Ubuntu checksums are verified in the offline steps below. Keep all receipts outside container mounts. Never mount a live checkout, home directory or Docker socket.

```bash
arches=(amd64 arm64)
"${runner[@]}" --network=bridge \
  --mount "type=bind,src=$LAB/acquired,dst=/runbox" \
  "$TOOL" python3 - "${arches[@]}" <<'PY'
import json, os, subprocess as sp, sys
from pathlib import Path
from vm.acquire import ROOT, acquire, fetch
os.umask(0o077)
dest = Path("/runbox")
cloud = dest/"cloud"
cloud.mkdir()
def sums(base, folder):
    for name in ("SHA256SUMS","SHA256SUMS.gpg"):
        sp.run(["curl","-qfsSL","--proto","=https","--retry","3","--max-time","300",
                "--max-filesize","16777216","-o",folder/name,base+name],check=True)
images = json.loads((ROOT/"locks/images.json").read_text())
media = json.loads((ROOT/"locks/media.json").read_text())
pin = json.loads((ROOT/"e2e/pnpm-forward.json").read_text())
sums(images["base"], cloud)
fetch(cloud/"qualification-pnpm.tgz",pin["url"],pin["sha256"],pin["size"])
for arch in sys.argv[1:]:
    name = f"ubuntu-26.04-minimal-cloudimg-{arch}.img"
    fetch(cloud/name,images["base"]+name,images[arch],1<<30)
    acquire(ROOT/"locks"/arch,dest/"cache"/arch)
    live = dest/arch
    live.mkdir()
    base, digest = media[arch]
    sums(base, live)
    name = f"ubuntu-26.04.1-live-server-{arch}.iso"
    fetch(live/name,base+name,digest,8<<30)
PY
```

Before proceeding, match the package records to authenticated Ubuntu indexes for each architecture and review vendor provenance and licensing. A digest check alone cannot authenticate a supplier. Compare the closure against real guest simulation, including packages already installed on the selected base. Use the [maintainer refresh workflow](../UPDATING.md#refresh-the-next-build) in a separate clean checkout before selecting a candidate. Do not refresh locks during qualification.

## Build the VM inputs offline

`vm.prepare` can download missing inputs when online. Run it here only with `--network=none`, the verified downloads mounted read-only and a fresh writable images directory. It verifies the signed cloud image checksum, converts the disk and assembles the locked package and vendor cache into an ISO. A missing input must fail the build.

```bash
offline_tool cp -R /inputs/cloud/. /runbox/images/
for arch in "${arches[@]}"; do
  offline_tool python3 -m vm.prepare "$arch" /runbox
done
export ORCAOS_IMAGES="$LAB/images"
```

Q4 needs `images/qualification-pnpm.tgz`. Check the [pnpm 10.29.3 release](https://github.com/pnpm/pnpm/releases/tag/v10.29.3) and `e2e/pnpm-forward.json`. Only the Q4 qualification seed includes this fixture. Confirm the fixture is strictly newer than the approved pnpm pin on both architectures. If a refresh has overtaken it, review a new forward fixture separately before running Q4. This tests SHA-256, npm SHA-512 integrity, activation and persistence. Publisher signatures and provenance require separate evidence.

## Native ARM64

This section is optional on Linux. On Apple silicon, keep the VM directory separate from the input images. Build the Virtualization helper locally. Only the ad-hoc signed helper receives the virtualization entitlement. [Apple’s NAT attachment](https://developer.apple.com/documentation/virtualization/vznatnetworkdeviceattachment) does not require the restricted `com.apple.vm.networking` entitlement. Rebuild the helper with this source revision and use a fresh VM configuration. Use a new VM ID for every pilot.

```bash
export ORCAOS_HOME="$LAB/vz"
mkdir "$ORCAOS_HOME"
swiftc vm/boot.swift -o "$ORCAOS_HOME/boot"
codesign -f -s - --entitlements vm/virtualization.plist "$ORCAOS_HOME/boot"
codesign --verify --strict "$ORCAOS_HOME/boot"
codesign -d --entitlements - "$ORCAOS_HOME/boot"
bin/orcaos-vm create pilot --profile developer --arch arm64
bin/orcaos-vm start pilot
```

Start runs in the foreground. In a second terminal change to the same extracted directory and set the same `ORCAOS_HOME` and `ORCAOS_IMAGES`. Wait for `ORCAOS READY` and the private shell command. Run `bin/orcaos-vm ssh pilot`. Require `dhcp`, `dns`, `https`, `clock` and `firewall` to read `ok` in doctor. Run the [Internet checks](../README.md#check-internet-access-inside-the-guest) inside the VM and repeat after a seedless restart. Investigate any network wait timeout, `ORCAOS INTERNET UNAVAILABLE` or failed unit.

Inside the guest require a healthy `orcaos doctor --json` and check `sudo -k` then `sudo -n id -u` returns 0. SSH sudo alone does not demonstrate managed-terminal sudo. Leave with `exit`. Use `bin/orcaos-vm stop pilot`, wait for the foreground process to exit and run `bin/orcaos-vm detach-seed pilot`. Repeat start and SSH. See [checkpoints and recovery](../UPDATING.md). Rehearse a separate Minimal pilot.

For a fresh VM, `bin/orcaos-vm create` selects 4 vCPUs and 16 GiB for Developer or 2 vCPUs and 8 GiB for Minimal. A Minimal profile with the desktop or in-guest Docker needs at least 12 GiB.

Run `python3 e2e/run.py Q2 --arch arm64` on the host for an instrumented fresh guest. Capture the individual status and `run-*.result.json` in `ORCAOS_HOME` as described in [reading the results](#reading-the-results). Use the Linux runner for QEMU, virtual installation media and restricted CPUs.

### Optional private management

Use a fresh test desktop profile with `--qualification`. The launcher
uses VZ vsock or the restricted QEMU management link. The NAT uplink supplies
the only default route and DNS. Keep SSH and the client inside the same
private runner for QEMU. Never publish ports or pair accounts in tests.

For the optional loopback tunnel, install the matching client independently
and check its version against the architecture’s `orca-ide` pin. Obtain
the public host key and fingerprint from the pinned record.

```bash
PUBLIC=$(cut -d' ' -f2,3 "$ORCAOS_HOME/pilot/known")
FINGERPRINT=$(printf '%s\n' "$PUBLIC" | ssh-keygen -lf - | cut -d' ' -f2)
bin/orcaos-vm attach pilot --tunnel --host-key "$PUBLIC" --fingerprint "$FINGERPRINT"
```

The command checks both client and server versions. Use
`bin/orcaos-vm ssh pilot` in another terminal for a shell. Create a synthetic
worktree with `(cd /opt/scenarios && python3 -c 'from core import worktree; worktree()')`.
Run `python3 /opt/scenarios/management.py doctor` in two independent SSH
sessions. Require identical digests of the stable fields.

Run `python3 /opt/scenarios/management.py viewer` only through private SSH. It uses a real managed terminal, rejects a wrong ticket, sends the ticket and [RFB 3.8](https://www.rfc-editor.org/rfc/rfc6143.html) greeting in one write and authenticates to TigerVNC using the synthetic session's in-memory password and the [OpenSSL EVP API](https://docs.openssl.org/3.5/man3/EVP_EncryptInit/). Require both `viewer-pixel` for the expected random X11 color and `viewer-gateway` after stop and replay denial. Keep the host-side tunnel and local client compatibility exercise separate. Never include these probes in a personal guest.

### Additional guest gates

On a clean Developer guest created with `--qualification` and no Docker selection, wait for READY and run the following in its private SSH terminal. It verifies live cpu, memory and pids delegation before install, the rootless API and Compose in a new managed terminal, and removal with the same user manager, a clean socket and healthy diagnostics. Q4 also runs this on the newer disk after recovery.

```bash
cd /opt/scenarios
python3 -u - <<'PY'
from core import worktree
from workloads import dynamic_docker
dynamic_docker(worktree())
PY
```

Q4 interrupts staging on the original disk, resumes, then interrupts activation on a separate restored clone. Require an unhealthy pending diagnosis both before and after the latter reboot, a successful managed rollback, and preservation of both the newer worktree marker and the newer original disk. Q5 includes three displays across two worktrees, a bounded 48 MiB child cgroup with swap disabled inside one display slice, scoped OOM and peer checks, loss of a verified X server, eviction of the oldest detached display, expiry and ten clean start/stop cycles. Run these probes only in dedicated test guests.

For Q5 inspect the `pressure` observation. The child must confirm the assigned cgroup and limits before allocating, including group kill and the four-task cap. Require a nonzero service failure, positive `oom` and `oom_kill` deltas in that slice, exactly one `oom_group_kill`, and collection of the child. One group event can account for multiple kills. Require all three displays reachable with unchanged lease fingerprints before deliberate display loss.

For Q2 and Q8 the invalid Codex argument probe holds the first diagnostic write while the guest checks the native child PID, start tick, executable, argument, directory and scope. Require exit 2, the expected diagnostic and three clean process checks. On failure, `pty-failed` reports the outer job status and a fixed classification. The job status is distinct from the native client's exit.

For Q6 and Q8 require `desktop-after-browser` during reverse removal. The browser command and policy must be gone while the remaining desktop still supports X11 and xterm. Check `retained_shared` in the relevant generation receipt for installed dependencies kept during removal. A `remove-failed` event includes the module, outer exit code, pending state and an allowlisted error classification. Leave unclassified failures open for investigation.

On **each architecture**, require Q5, Q6 and Q8 managed starts, a piped desktop command, two real MCP screenshots and denial of a forged handle. The amd64 Orca server must independently satisfy `attest_host` for the pinned terminal host and bundled Node executables, daemon and host sibling scopes, and PTY scope linked to both UUIDs. Inspect classified failures such as `SERVER-SCOPE`, `SERVER-EXECUTABLE` or `PTY-SCOPE` privately. Block any mismatched layout pending review. Do not bypass identity checks. An ARM64 result cannot qualify amd64.

## Optical and virtual USB

In the same host Bash session, run the following from the verified export after offline input preparation. The builder checks signed Ubuntu release sums and the locked ISO digest. The thin variant needs the separate `ARCH.iso` cache as a read-only virtio disk. The layered variant embeds a copy. Both use the same locked profile and cache for that architecture. Keep a virtio NAT adapter attached. The live installer suppresses its driver and refuses a default route to prevent downloads. Require DHCP in the installed guest. Check space before each build. Use only new regular files in private scratch. Never select a physical device.

```bash
build_media() (
  set -euo pipefail
  arch="$1"
  suffix="$2"
  layer="$3"
  name="$arch-orcaos$suffix$layer.iso"
  usb="$arch$suffix$layer-usb.img"
  iso="/runbox/images/$name"
  set -- stick/build.sh "$arch" "/inputs/$arch" "$iso" --profile "/src/profiles/developer$suffix.json"
  if [ "$layer" = "-layered" ]; then set -- "$@" --cache "/runbox/cache/$arch"; fi
  offline_tool "$@"
  sum=$(offline_tool sha256sum "$iso" | cut -d' ' -f1)
  [[ "$sum" =~ ^[0-9a-f]{64}$ ]]
  for mode in --inspect --dry-run; do
    offline_tool stick/flash.sh "$iso" --scratch /runbox/images --sha256 "$sum" "$mode"
  done
  offline_tool stick/flash.sh "$iso" --scratch /runbox/images --sha256 "$sum" --image-file "$usb"
  cmp "$LAB/images/$name" "$LAB/images/$usb"
  printf '%s  %s\n' "$sum" "$name" "$sum" "$usb" >> "$LAB/receipts/media.sha256"
)
for arch in "${arches[@]}"; do
  build_media "$arch" "" ""
  build_media "$arch" -blood ""
  build_media "$arch" "" -layered
  build_media "$arch" -blood -layered
done
```

Compare every image and cache digest independently with the reviewed inputs and retain the ledger outside writable mounts. Check the original cloud and live media signature results, raw disk and cache ISO sidecars, and the complete modified media hashes before boot. A distribution signature does not cover the added files. Change only the virtual RTC for clock tests.

Q7 uses the Developer image for the `qemu64` SSE4.2 refusal and the separate Blood image only for the Nehalem and Cortex-A72 Blood refusals. The controller checks the embedded intent against the selected profile, lock, architecture, build revision and layer before boot. It requires the same intent digest from the live guest, the exact CPU refusal before consent and unchanged target hashes. Firmware or kernel failure is inconclusive. No real USB or block device is ever a valid output. [Media notes](../stick/README.md) describe recovery. Secure Boot, installed system enrollment, snapshot merge, firmware identity and live installer Python capabilities require actual VM evidence.

## Linux replay after review

Run from `$SRC` on Linux with the same reviewed tool ID, private `$LAB/images` and separate `$LAB/results`. Before each run, `vm/linux-run` checks ownership, private modes, free space, load, CPU count and available host memory (`MemAvailable`).

| Case | Guest | Container limit | Minimum Linux host capacity |
| --- | --- | --- | --- |
| Q1 (Minimal) | 2 vCPUs, 8 GiB | 2 CPUs, 10 GiB | 2 CPUs, 13 GiB available |
| Q2–Q8 and `amd64 internet` (Developer) | 4 vCPUs, 16 GiB | 4 CPUs, 18 GiB | 4 CPUs, 21 GiB available |

Q7’s low-memory case deliberately gives the guest 2 GiB and keeps the same host and container limits. The runner uses TCG without KVM or host devices. It bounds process count and time and uses private firmware state. The guest must demonstrate the required CPU features itself. No host configuration or permission changes are needed.

Keep the amd64 `qemu64` case in Q1 because the pinned Claude Code client requires SSE4.2 even on Minimal. Expect `HW-SSE42-REQUIRED` before activation.

### Focused Internet check

For a single amd64 connectivity check, use the verified tools, matching raw disk, cache ISO and both checksum sidecars. No live installer image, account or provider token is needed. From the extracted source run only this command.

```bash
vm/linux-run "$TOOL" "$LAB/images" "$LAB/results" amd64 internet
```

This one rehearsal uses Docker bridge egress, the normal QEMU user network and a Developer guest. It keeps the same read-only mounts, non-root UID, resource caps and cleanup checks. It publishes no ports. Require `verdict: pass`, `isolated: false`, distinct `internet` observations for cycles 0 and 1 with both `shell` and `managed` true, one consistent instance, two successful exits and confirmed cleanup. The guest checks DNS and verified HTTPS from its SSH shell and a managed terminal, runs `npm ping`, and requires healthy diagnostics. Cycle 1 boots from the disk alone. This is separate from application qualification and provider authentication.

This check uses a preverified cache. To evaluate [automatic first boot](distribution.md#first-boot-and-reuse) separately, start a fresh Developer disk without `--cache`. Verify acquisition, `ORCAOS READY`, doctor and server status in the guest. Create a Git project, run a Python script and check `codex --version` without signing in. Restart with the same state and require the project, working network and healthy server to persist. Require a successful SSH login with the same key and pinned guest identity.

### Isolated reproducibility runs

Nobody answers the guest's first-boot recovery menu during a run. When the console prints `ORCAOS SETUP FAILED`, the runner records the step and an error family under `setup_failures` in the result. The family is the error code, `INTERNET-UNAVAILABLE` with the failed network checks or curl exit status, or `DOWNLOAD-FAILED`. Other console text is never copied. The runner answers the menu with `p` to power off at once and fails the case as `SETUP-FAILED`. People who start a guest themselves still get the menu.

The Linux Q1–Q8 cases below keep `--network=none` on the **outer test container only**. Guest NAT still supplies DHCP. Cases that reach provisioning expect `ORCAOS INTERNET UNAVAILABLE` and an unhealthy doctor specifically for external HTTPS and possibly DNS. Other failures remain errors. Such a result provides no evidence of working Internet access. Never use those container settings to launch a product VM.

Run this Bash block from the verified export. Each invocation acquires the same exclusive scratch lock and releases it on exit. Use one operator and one campaign at a time. Each block creates a new private ledger of campaign directory, individual runner exit and scenario arguments. The outer status stays nonzero if any scenario is incomplete. Inspect any missing result or unconfirmed cleanup before continuing.

```bash
(
  set -euo pipefail
  umask 077
  export PYTHONDONTWRITEBYTECODE=1
  ledger=$(mktemp "$LAB/results/exits.XXXXXXXX")
  printf 'Private ledger %s\n' "$ledger"
  status=0
  run_case() {
    local rc=0 output campaign
    output=$(vm/linux-run "$TOOL" "$LAB/images" "$LAB/results" "$@") || rc=$?
    printf '%s\n' "$output"
    campaign=$(printf '%s\n' "$output" | awk '/^Private run campaign-[a-zA-Z0-9_-]+$/ {print $3}')
    printf '%s\t%d\t%s\n' "${campaign:-missing}" "$rc" "$*" >>"$ledger"
    [[ "$campaign" =~ ^campaign-[a-zA-Z0-9_-]+$ ]] || exit 1
    case "$rc" in
      0) ;;
      2) status=2 ;;
      *) exit "$rc" ;;
    esac
    python3 - "$LAB/results/$campaign" <<'PY'
import json, sys
from pathlib import Path
result, = Path(sys.argv[1]).glob("run-*.result.json")
data = json.loads(result.read_text())
if not (data.get("stopped") is True and data.get("cleaned") is True):
    sys.exit("Inspect cleanup before continuing")
PY
  }
  for arch in amd64 arm64; do
    for row in Q1 Q2 Q1 Q2 Q2 Q3 Q4 Q5 Q6 Q8; do
      run_case "$arch" "$row"
    done
    if [[ "$arch" = amd64 ]]; then
      run_case amd64 Q1 --cpu Nehalem
      run_case amd64 Q1 --cpu qemu64
      run_case amd64 Q3 --cpu Nehalem
    else
      run_case arm64 Q3 --cpu cortex-a72
    fi
    for layer in thin layered; do
      for transport in optical usb; do
        options=("$arch" Q7)
        if [[ "$layer" = layered ]]; then options+=(--layered); fi
        if [[ "$transport" = usb ]]; then options+=(--usb); fi
        for scenario in idle cancel no-target two small partition signature data ambiguous changed ram corrupt rtc install enroll-restart; do
          if [[ "$layer" = layered && "$scenario" = corrupt ]]; then continue; fi
          run_case "${options[@]}" --case "$scenario"
        done
        if [[ "$arch" = amd64 ]]; then
          run_case "${options[@]}" --case cpu --cpu Nehalem
          run_case "${options[@]}" --case cpu --cpu qemu64
          run_case "${options[@]}" --secure --case install
        else
          run_case "${options[@]}" --case cpu --cpu cortex-a72
        fi
      done
    done
  done
  exit "$status"
)
```

The pinned AAVMF stopped at its banner with an unmodified ARM64 TCG `max` CPU, before a single disk read. See [Ubuntu bug 2173906](https://go.mail-archive.com/ubuntu-bugs%40lists.ubuntu.com/msg6331816.html). Disabling LPA2 alone produced a synchronous firmware exception. The ARM64 runner maps its capable `max` preset to `neoverse-n1` and records the effective CPU separately. Both optical and virtual USB images reached their GRUB menus under that model. The Cortex-A72 negative case and all in-guest Blood ISA, ABI and compile checks remain in effect.

The loop covers both layers and omits the thin-only corrupt cache case for layered media. The runner checks for 112 GiB free for Q4, 80 GiB for Q7 and 48 GiB for other rows. These thresholds do not guarantee capacity. Allow up to three 64 GiB virtual disks for Q4 plus input copies, EFI, workspace and shared headroom. Check actual free space before each run. The runner installs from a dated Ubuntu snapshot, so archive updates do not retire the pinned QEMU or EFI builds. Change the snapshot ID and the pins together and re-review the runner. Never float the pins. The install scenario enrolls only a test local account using a fresh value held in memory. It boots without media, attempts a root-only snapshot and checks separate home data after reboot. Use the default orca username for this scenario.

### Reading the results

Keep the private ledger and allowlisted JSON files from every attempt, including failures. Match the campaign directory to its result and verify the revision, inputs, architecture, CPU, expected behavior, guest evidence, VMM exits and cleanup. The ledger records the outer runner exit separately. Neither a zero VMM exit nor exit 2 alone proves what happened.

`probes: pass` means the invoked scenario completed its checks. The controller copies the row's static `unverified` checklist into `remaining`. It cannot evaluate independent review, provenance, fresh repetitions or other runs, and it does not subtract checks exercised in this invocation. With outstanding entries it keeps `verdict: blocked` and exits 2 even when probes pass. A failure can also exit 2. Inspect `reason`, missing evidence and cleanup before classifying each check in a separate report. Preserve the controller verdict, link each check to its attempt and leave missing evidence blocked. Never replace an earlier failure with a passing retry. Repeat fixed flaky cases on three fresh guests.

For Q7 compare `transport` (optical or usb), `usb`, `layered`, `case`, `profile`, `cpu`, `effective_cpu`, `secure`, `commit`, `media` and `intent` to the planned invocation and verified inputs. Optical and USB bytes may have the same digest. Require the ordered `media_attempts` for boots with media. A verified attempt covers console proof, media identity, requested firmware checks and exit. Check disk invariants and any installed-system cycles separately. RTC requires `RTC-INVALID` with the wrong clock followed by `CANCELLED` with the corrected clock, both verified with unchanged targets. The legacy `expected` describes the first attempt and `refusal` retains the last matching refusal. A CPU refusal requires the exact guest error before activation. Positive Blood compilation and execution on a capable guest remain independent.

## Repeating a run elsewhere

Use a new private workspace for each candidate. Verify the source revision independently. If using a reviewed export, confirm its SHA-256 through a separate trusted channel before extraction and check its contents, modes and generated revision against the reviewed Git tree as above. Acquire supplier inputs independently at the destination. Keep the tool inventory, digest ledger and sanitized results separate from the source and VM inputs. Exclude credentials, terminal contents, Git metadata, vendor archives and VM state from any source handoff. Preserve earlier failures and rerun changed scenarios after independent review.
