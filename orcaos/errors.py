"""Plain sentences and next steps for OrcaOS error codes.

Checks raise short codes such as STALE-PLAN so scripts and reports can match
them. People also need to know what went wrong and what to do. explain()
gives both, and text() joins them with the code for a one-line message.
"""
import re

CODE = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*")
DOCTOR = "Run orcaos doctor in the guest and keep its output."
REPORT = "If it repeats, report the code and the orcaos doctor output."
BACKUP = ("Stop the VM and restore a backup or host checkpoint taken before the change "
          "(docs/distribution.md, Back up and restore a VM).")
CPU = ("Start the VM with hardware acceleration (KVM on Linux, Apple Virtualization on a Mac) so the guest "
       "sees the host CPU. Under emulation, create the VM with bin/orcaos-vm create --cpu max, the default. "
       "The other models it accepts lack these features.")

MESSAGES = {
    # Guest commands: orcaos install, add, remove, update, rollback, profile.
    "STALE-PLAN": ("The OrcaOS state changed after this plan was made.",
                   "Run the same command again so it plans from the current state."),
    "UNSTABLE-STATE": ("An earlier OrcaOS change has not finished.",
                       "Run sudo orcaos update resume, then retry."),
    "PROTECTED-OR-UNKNOWN": ("That name is not an optional module or language, or it is part of the base system.",
                             "Run orcaos list to see the names you can add or remove."),
    "NOT-SELECTED": ("That module or language is not installed, so there is nothing to remove.",
                     "Run orcaos list to see what is installed."),
    "PROFILE-REQUIRED": ("This command needs a profile file.",
                         "Pass --profile FILE, for example profiles/minimal.json."),
    "AGENTS-LIST": ("The agents command only supports list.", "Run orcaos agents list."),
    "EXPORT-OUTPUT-REQUIRED": ("Profile export needs a new output folder on a configured guest.",
                               "Run orcaos profile export --output NEW-FOLDER inside a finished guest."),
    "ARCH": ("The architecture is not amd64 or arm64.", "Pass --arch amd64 or --arch arm64."),
    "WRONG-ARCH": ("The profile was made for a different CPU architecture than this guest.",
                   "Use a profile made for this architecture, or plan with the matching --arch."),
    "SPACE": ("There is not enough free disk space for this change. OrcaOS needs about 4 GiB plus "
              "three times the download size.",
              "Free space in the guest, for example remove unused projects or Docker images, then retry."),
    "CHECKPOINT-REQUIRED": ("Package state or Orca Server data compatibility prevents safe recovery in place.", BACKUP),
    "RESUME-OR-ROLLBACK": ("An earlier change was interrupted.",
                           "Run sudo orcaos update resume to finish it, or undo it with sudo orcaos rollback ID, "
                           "where ID is the one sudo cat /var/lib/orcaos/previous prints."),
    "RESUME-LOCK": ("The interrupted change was planned from other OrcaOS catalog or lock files than "
                    "the ones in /opt/orcaos now, so resuming it would install a different plan.",
                    "Do not edit /opt/orcaos. Put back the OrcaOS files of the release that started the change, "
                    "then run sudo orcaos update resume. If you cannot, s"+BACKUP[1:]),
    "NO-PENDING-TRANSACTION": ("There is no interrupted change to resume.", "Nothing to do. Run orcaos doctor to check."),
    "CURRENT-DRIFT": ("The installed OrcaOS files no longer match the recorded state.",
                      DOCTOR+" Do not edit /opt/orcaos by hand. "+BACKUP),
    "GENERATION-DRIFT": ("The saved OrcaOS version you want to return to was changed after it was installed.",
                         "Do not roll back to it. "+BACKUP),
    "GENERATION-ID": ("That is not a saved OrcaOS version ID.",
                      "Pass a 32-character ID. Saved versions are the *.json files named by ID in /var/lib/orcaos."),
    "SECURITY-UPDATE-RUNNING": ("Ubuntu security updates ran for over 30 minutes and still hold the OrcaOS lock.",
                                "Retry later. sudo systemctl status apt-daily.service apt-daily-upgrade.service shows progress."),
    "WRITER-BUSY": ("Another OrcaOS change is running.", "Wait for it to finish, then retry."),
    "SETUP-INCOMPLETE": ("First setup has not finished on this VM.",
                         "Wait for setup to finish. orcaos doctor shows its state."),
    "SECURITY-POLICY": ("The OrcaOS security update policy /etc/apt/apt.conf.d/99orcaos is missing or changed, "
                        "or unattended-upgrades is not installed. Without it a run could install from other "
                        "sources or reboot, so nothing was run.",
                        "Run orcaos doctor: it names the problem under security_updates.problems. Put the OrcaOS files back "
                        "with sudo python3 -I /opt/orcaos/rescue/orcaos/updates.py restore, install "
                        "unattended-upgrades with sudo apt-get install unattended-upgrades if it is missing, "
                        "then retry sudo orcaos security-update."),
    "SECURITY-UPDATE-FAILED": ("APT could not refresh every package list or install the security updates. "
                               "Nothing is installed from old lists.",
                               "Read sudo less /var/log/unattended-upgrades/unattended-upgrades.log, "
                               "check the network, then retry sudo orcaos security-update."),
    "UPDATE-VERSION": ("An installed tool reported a different version than the one just installed.",
                       "Run sudo orcaos update resume. "+REPORT),
    "UPDATE-ACTION": ("That update subcommand is not known.",
                      "Use check, tools, channel, resume, plan or apply."),
    "UNSUPPORTED-UPDATE": ("That tool or update entry cannot be updated in place with this manifest.",
                           "Use sudo orcaos update tools or build a fresh guest from the new release."),
    "CHANNEL-URL": ("The update channel URL is not valid. Only HTTPS URLs without credentials are accepted.",
                    "Set a valid HTTPS URL with sudo orcaos update channel --url URL, or reset with --reset."),
    "CHANNEL-FETCH": ("OrcaOS could not fetch the update channel metadata or manifest.",
                      "Check guest Internet access with orcaos doctor and check the channel URL, then retry. "
                      "GitHub allows 60 API requests an hour per address, so VMs sharing one address may "
                      "need to retry later."),
    "CHANNEL-NO-MANIFEST": ("No release on the update channel that is published and not withdrawn includes a "
                            "tools update manifest.",
                            "Wait for a release that publishes orcaos-tools.json, or set a mirror with sudo orcaos update channel --url URL."),
    "CHANNEL-DIGEST": ("The update manifest did not match SHA256SUMS or the expected digest.",
                       "Do not bypass this check. Retry later or check the release page."),
    "CHANNEL-SIGNATURE": ("The update channel signature is missing or did not verify against release/allowed_signers.",
                          "Do not use an unverified release. Check the channel URL and release page."),
    "CHANNEL-MANIFEST": ("The update channel manifest is malformed or failed validation.",
                         "Check the channel URL and release page, then retry."),
    "INDEPENDENT-DIGEST-REQUIRED": ("An update needs a manifest file and its SHA-256 from a separate trusted source.",
                                    "Pass --manifest FILE and --sha256 DIGEST taken from the release notes, not from the file itself."),
    "CONFIRM-MANIFEST": ("The update was not confirmed.",
                         "Repeat the command with --confirm set to the same SHA-256 after reviewing the plan."),
    "REBUILD-REQUIRED": ("This update changes the base packages or profile, which an in-place update cannot do.",
                         "Build or download the new release and start a fresh VM, then move your projects."),
    "NO-CHANGES": ("The update manifest changes nothing on this guest.", "Nothing to do."),
    "INVALID-MANIFEST": ("The update manifest is not valid.", "Download it again from the release and check its SHA-256."),
    "MANIFEST-FILE": ("The update manifest must be a regular file.", "Pass the downloaded file itself, not a link or folder."),
    "MANIFEST-TOO-LARGE": ("The update manifest is too large to be genuine.", "Download it again from the release."),
    "INTERACTIVE-INPUT-REQUIRED": ("The setup wizard needs a person at a terminal.",
                                   "Run it in an SSH terminal, or pass --profile FILE instead."),
    "DUPLICATE-KEY": ("A JSON file has the same key twice.", "Fix or replace the file. Do not edit OrcaOS state by hand."),
    "RESERVED-USER": ("That user name is not allowed. It must be 2 to 31 lowercase letters, digits, _ or -, "
                      "start with a letter and not be a system name such as root or ubuntu.",
                      "Choose another user name and start again."),
    "SYSTEM-USER": ("This account is a system account, not the guest operator.", "Log in as the operator account made at first boot."),
    "GUEST-ONLY": ("This command only runs inside an OrcaOS virtual machine.",
                   "Run it inside the guest over SSH, not on the host or in a container."),
    "PAYLOAD-DIGEST": ("An OrcaOS file in the guest does not match the build.",
                       "Start a fresh guest from a verified download. "+REPORT),
    "RTC-INVALID": ("The guest clock is set far in the past, so HTTPS checks would fail.",
                    "Fix the host clock, then start the VM again."),
    "GLIBC": ("This system's C library is too old for OrcaOS.", "Use the Ubuntu base image from the release."),
    # Downloads and packages.
    "ARTIFACT-DIGEST": ("A download did not match its locked SHA-256.",
                        "Do not bypass this check. Retry later. "+REPORT),
    "EXECUTABLE-DIGEST": ("An installed program does not match its locked SHA-256.",
                          "Run sudo orcaos update resume to reinstall it. "+REPORT),
    "APT-UNLOCKED": ("A package is not in the locked package list for this release.",
                     "Use a profile from this release, or update OrcaOS to a release that includes it."),
    "APT-INDEX": ("The locked package index is missing or does not match.", "Use a complete, verified OrcaOS release."),
    "APT-SIMULATION": ("APT refused the planned package change in a dry run.",
                       "Run sudo apt-get check and sudo dpkg --audit, fix what they report, then retry."),
    "APT-PATCHED-DEPENDENCY": ("Ubuntu security updates moved an installed package past the version this release "
                               "locks, and Ubuntu's security archive has no build of the packages that must match "
                               "it. The installed build may be held, or replaced by a newer security update this "
                               "VM does not have yet, or not all of the update is published yet. Nothing was changed.",
                               "Run apt-mark showhold. A held package does not get security updates. Release the "
                               "hold with sudo apt-mark unhold NAME if you want it updated. Then run sudo orcaos "
                               "security-update and retry. If it still fails, Ubuntu has not published the whole "
                               "update yet: retry later, or start a VM from a newer OrcaOS release."),
    "APT-HELD": ("This change would install, upgrade or remove a package that is held with apt-mark hold. "
                 "OrcaOS never changes a held package. Nothing was changed.",
                 "Run apt-mark showhold. Release the hold with sudo apt-mark unhold NAME if OrcaOS may change "
                 "the package, then retry. Otherwise keep the hold and leave this change out."),
    "APT-SECURITY-INDEX": ("Ubuntu's security package index could not be downloaded or checked. It is needed "
                           "because security updates changed packages this change depends on.",
                           "Check the guest's Internet access with orcaos doctor, then retry."),
    "APT-DOWNGRADE": ("The change would downgrade an installed package.",
                      "Nothing was changed. "+REPORT),
    "APT-REMOVAL": ("The change would remove packages OrcaOS did not plan to remove.",
                    "Check recent manual apt-get changes, undo them, then retry."),
    "APT-PATH": ("A package file path is unsafe.", REPORT),
    "APT-METADATA": ("A package file does not contain the locked package name and version.",
                     "Retry so the file downloads again. "+REPORT),
    "DPKG-AUDIT": ("Some packages are half-installed or half-configured.",
                   "Run sudo dpkg --configure -a, then sudo orcaos update resume."),
    "PACKAGE-ARCH": ("A package was built for a different CPU architecture.", "Use the release for this guest's architecture."),
    "SYSTEM-MANAGER-UNAVAILABLE": ("The system manager (systemd) did not answer while packages were installed.",
                                   "Reboot the guest, then run sudo orcaos update resume."),
    "PRIVATE-STAGING-REQUIRED": ("The download staging folder is not private.", "Remove it and retry. OrcaOS makes a new one."),
    "UNEXPECTED-CACHE-CONTENT": ("The private cache has files that are not in this release.",
                                 "Build the cache again from this release."),
    "SNAPSHOT-ID": ("The package snapshot date in the release is not valid.", "Use a complete, verified OrcaOS release."),
    # Hardware.
    "HW-SSE42-REQUIRED": ("The virtual CPU lacks SSE4.2, which the tools need.", CPU),
    "HW-X86-V3-REQUIRED": ("The virtual CPU lacks x86-64-v3 features (AVX2) that some tools need.", CPU),
    "HW-ARM64-DOTPROD-LSE-REQUIRED": ("The virtual CPU lacks the Arm features the tools need.", CPU),
    "HW-FLAGS": ("OrcaOS could not read the CPU features.", CPU),
    # First boot.
    "ROOT-DISK": ("The guest did not boot from the expected first disk.",
                  "Attach one OrcaOS disk with its original cloudimg-rootfs partition and start again."),
    "EXISTING-HOME": ("The disk already has a home folder for the operator, which OrcaOS did not create. "
                      "Setup stops so it never deletes data it did not make.",
                      "Use a fresh disk, or move that folder off this disk, then retry."),
    "EXISTING-USER": ("An account with the operator's name or user ID 1000 already exists, and OrcaOS did not create it.",
                      "Start a fresh guest from the release image. Do not reuse a changed disk."),
    "USERDEL": ("OrcaOS could not remove a half-created operator account.", "Start the VM again. "+REPORT),
    "DETACH-CACHE": ("A cache disk is attached to a preinstalled image that does not need it.",
                     "Start the VM again without the cache disk."),
    "READONLY-CACHE": ("The private cache disk is attached read-write.", "Attach the cache disk read-only and start again."),
    "UNEXPECTED-PREINSTALL": ("This disk has preinstall data but was not started as a preinstalled image.",
                              "Start it with the preinstalled image command from docs/distribution.md."),
    "PREINSTALLED-DISK-SIZE": ("The preinstalled disk is smaller than OrcaOS needs.",
                               "Use the disk size from docs/distribution.md, Choose the guest size."),
    "MISSING-PREINSTALL": ("The preinstalled image is incomplete.", "Download the image again and check its SHA-256."),
    "PREINSTALLED-PACKAGES": ("The preinstalled packages do not match the image record.",
                              "Download the image again and check its SHA-256."),
    "MANAGEMENT-NIC": ("The guest has an unexpected network card.", "Start the VM with the command in the docs."),
    "MANAGEMENT-CONSOLE": ("The guest console is not the expected serial port.", "Start the VM with the command in the docs."),
    "MANAGEMENT-ADDRESS": ("The guest management address is not the expected one.", "Start the VM with the command in the docs."),
    "PASSWORD-NOT-LOCKED": ("An account has a usable password. OrcaOS only allows SSH keys.",
                            "Start a fresh guest. Do not set passwords in the guest."),
    "SSH-SOCKET": ("The SSH service is not listening as expected.", "Run sudo systemctl status orcaos-ssh.socket. "+DOCTOR),
    "SSH-GENERATOR": ("The SSH socket setup is not the one OrcaOS installs.", DOCTOR),
    # Optional modules.
    "DOCKER-DELEGATION-REBOOT": ("Docker needs a reboot so the user manager gets cgroup delegation.",
                                 "Reboot the guest, then run sudo orcaos update resume."),
    "DOCKER-CGROUP": ("Rootless Docker cannot use cgroup v2 in this guest.", "Reboot the guest and retry. "+DOCTOR),
    "DOCKER-ROOTLESS": ("Rootless Docker did not start.", "Run systemctl --user status orcaos-docker.service as the operator. "+DOCTOR),
    "DOCKER-SUBIDS": ("The operator account lacks subordinate user IDs for rootless Docker.", REPORT),
    "BROWSER-USERNS": ("The browser sandbox cannot use user namespaces.", DOCTOR),
    "BROWSER-APPARMOR": ("The browser AppArmor profile is missing.", "Run sudo orcaos update resume. "+DOCTOR),
    "CLOSE-MANAGED-TERMINALS": ("Orca managed terminals are still open, so this command cannot run.",
                                "Close them (orca-ide terminal list shows them), then retry from the private SSH shell."),
    "STOP-DESKTOPS": ("A desktop is still running, so this command cannot run.",
                      "Run orcaos desktop stop in the Orca terminal that started it, then retry. If that "
                      "terminal is already closed, wait up to 30 minutes for the desktop to stop by itself, "
                      "or run sudo reboot."),
    "RPC-UNREACHABLE": ("Orca Server did not answer on guest loopback.", "Wait a minute and retry. "+DOCTOR),
    "ENABLE-DESKTOP": ("The desktop module is not installed.", "Run sudo orcaos add desktop first."),
    "MANAGED-PTY-ONLY": ("Desktop commands run only in an Orca managed terminal.",
                         "Run the command from an Orca terminal in this guest, not from a plain SSH shell."),
    "TICKET": ("The private forward ticket was not accepted.",
               "Copy the ticket orcaos desktop attach printed exactly, then retry."),
    "VIEWER-REFUSED": ("The guest refused the desktop forward.",
                       "Keep orcaos desktop attach open in its Orca terminal, check the port and ticket, then retry."),
    "NO-LEASE": ("This terminal has no desktop yet.", "Run orcaos desktop start in this terminal first."),
    "T3-PORT-IN-USE": ("Port 3773, which T3 Code needs, is already in use.",
                       "Stop the program using it (ss -lntp sport = :3773), then retry."),
    # Tailscale.
    "TAILSCALE-LOGIN-TIMEOUT": ("Tailscale login timed out after 10 minutes. Tailscale was turned off.",
                                "Run orcaos tailscale up again when ready to approve the login."),
    "TAILSCALE-PREFS": ("Tailscale's settings are not the OrcaOS lock-down (shields up, no Tailscale SSH, no "
                        "accepted routes or DNS, no netfilter changes, no advertised routes or exit node). "
                        "OrcaOS took Tailscale down and turned it off.",
                        "Run orcaos tailscale up to apply the lock-down again. "+REPORT),
    "TAILSCALE-STOPPED": ("Tailscale is not running.", "Run orcaos tailscale up from a private SSH terminal."),
    "TAILSCALE-NOT-ACTIVE": ("Tailscale is installed but not active.", "Run orcaos tailscale up from a private SSH terminal."),
    "TAILSCALE-START": ("The Tailscale service refused to start. Its start check found another Tailscale, "
                        "a missing firewall rule, or saved settings that are not the OrcaOS lock-down. "
                        "In the last case OrcaOS took Tailscale down, so the next up applies the lock-down.",
                        "Run orcaos tailscale up again. If it repeats, "+DOCTOR[0].lower()+DOCTOR[1:]),
    "TAILSCALE-STARTUP": ("The Tailscale daemon did not start in time.", "Retry orcaos tailscale up. "+DOCTOR),
    "TAILSCALE-UNIT-ONLY": ("The Tailscale daemon only starts from its own system service.",
                            "Use orcaos tailscale up instead."),
    "TAILSCALE-TUN": ("The guest has no /dev/net/tun device for Tailscale.", "Reboot the guest and retry."),
    "TAILSCALE-CONFLICT": ("Another Tailscale install is present.", "Remove it so only the OrcaOS module manages Tailscale."),
    "TAILSCALE-UNIT-CONFLICT": ("A Tailscale service unit OrcaOS did not install is present.",
                                "Remove it so only the OrcaOS module manages Tailscale."),
    "TAILSCALE-FIREWALL": ("The OrcaOS firewall rules for Tailscale are missing.", "Run sudo orcaos update resume. "+DOCTOR),
    # Snapshots inside the guest.
    "MEDIA-ONLY": ("Snapshots are only available on guests installed from the OrcaOS installer media.",
                   "For downloads, use the host backup instead (docs/distribution.md, Back up and restore a VM)."),
    "PENDING": ("An OrcaOS change is still pending.", "Run sudo orcaos update resume or sudo orcaos rollback first."),
    "DISK-COUNT": ("Snapshots need exactly one guest disk.", "Detach other disks and retry."),
    "ROOT-IDENTITY": ("The installed root volume does not match the mounted filesystem.",
                      "Check the VM disk and restore its original storage layout before taking a snapshot."),
    "VOLUME-LAYOUT": ("The disk layout is not the one the installer makes.", "Snapshots are not available on this guest."),
    "SNAPSHOT-RESERVE": ("The volume group lacks free space for a snapshot.", "Free space or use a larger disk."),
    "SNAPSHOT-UNSAFE": ("The snapshot is invalid or almost full.", "Discard it and take a new one."),
    "MERGE-PENDING": ("A snapshot restore is waiting for a reboot.", "Reboot the guest, then check orcaos snapshot status."),
    "CONFIRM-SNAPSHOT-UUID": ("The snapshot action was not confirmed.",
                              "Repeat the command with --confirm set to the snapshot value shown by sudo orcaos snapshot status."),
    "SNAPSHOT-ACTION": ("That snapshot action is not known.", "Use create, status, merge or discard."),
    "DISCARD-FAILED": ("OrcaOS could not discard the snapshot.", DOCTOR),
    # Host tool: bin/orcaos-vm.
    "PRIVATE-SCRATCH-REQUIRED": ("The VM folder must be a private folder owned by you (mode 700).",
                                 "Run chmod 700 on the folder named in ORCAOS_HOME or ~/.local/state/orcaos, then retry."),
    "REGULAR-FILE-REQUIRED": ("A VM file is a link or has extra hard links.", "Use the original files from the VM folder."),
    "DESTINATION-EXISTS": ("The destination already exists.", "Choose a new VM name or folder."),
    "DETACH-SEED-AND-VERIFY-CHECKPOINT": ("Snapshots and restores need a VM whose setup disk is detached and in the right checkpoint state.",
                                          "Run bin/orcaos-vm detach-seed ID first, and restore only to a fresh ID."),
    "DETACH-SEED-AND-SPECIFY-TO": ("The detach-seed action needs a finished VM and a destination.", "Pass --to NEW-ID."),
    "VM-ID-REQUIRED": ("This action needs a VM name.", "Pass the name that bin/orcaos-vm create printed."),
    "INVALID-VM-ID": ("That VM name is not valid.", "Use the name that bin/orcaos-vm create printed."),
    "NEW-CONNECTED-VM-REQUIRED": ("Snapshots need a VM created with network access.", "Create a new VM and retry."),
    "RESTORE-TO-FRESH-ID": ("This VM is a checkpoint, not a running guest.", "Restore it to a new VM name first."),
    "PUBLIC-KEY-CREATE-ONLY": ("The --public-key option only works with create.", "Remove --public-key or use it with create."),
    "QUALIFICATION-CREATE-ONLY": ("The --test option only works with create.", "Remove --test or use it with create."),
    "VZ-ARM64-ONLY": ("Apple Virtualization only runs arm64 guests.", "Use --arch arm64, or --backend qemu for amd64."),
    "SSH-PORT": ("The SSH port is not free or not valid.", "Choose another port with --ssh PORT."),
    "BASE-DIGEST": ("The base image does not match its SHA-256.", "Download it again."),
    "INPUT-DIGEST": ("An input file does not match its SHA-256.", "Download it again."),
    "UPLINK-MAC": ("The VM network address is not the expected one.", "Create a new VM."),
    "UNEXPECTED-DISK": ("The VM folder lists a disk OrcaOS does not use.",
                        "Remove the extra disk from the VM config or create a new VM."),
    "CPU": ("That CPU model is not valid for this architecture.",
            "Use --cpu max, the default. amd64 also accepts Nehalem and qemu64, arm64 also accepts cortex-a72."),
}

FAMILIES = (
    ("APT-", ("APT could not finish a package step.", "Run sudo dpkg --audit, then sudo orcaos update resume. "+REPORT)),
    ("HW-", ("The virtual CPU lacks a feature the tools need.", CPU)),
    ("TAILSCALE-", ("Tailscale could not be set up.", DOCTOR+" "+REPORT)),
    ("DOCKER-", ("Rootless Docker could not be set up.", DOCTOR+" "+REPORT)),
    ("BROWSER-", ("The browser sandbox could not be set up.", DOCTOR+" "+REPORT)),
    ("SNAPSHOT-", ("The snapshot action failed a safety check.", "Run orcaos snapshot status. "+REPORT)),
    ("PRIVATE-", ("A file or folder is not private to you.", "Use a folder only you can read (chmod 700) and retry.")),
    ("DISPLAY-", ("The remote desktop could not start.", "Run orcaos doctor and retry. "+REPORT)),
    ("X11-", ("The remote desktop display is in use or not owned by you.", "Close other desktop sessions and retry.")),
    ("SERVER-", ("Orca Server is not the expected version or scope.", DOCTOR)),
    ("CLIENT-", ("The Orca client and server versions differ.", "Update the Orca app or the guest, then retry.")),
    ("GENERATION-", ("A saved OrcaOS version failed a check.", BACKUP)),
    ("PREINSTALL", ("The preinstalled image failed a check.", "Download the image again and check its SHA-256.")),
    ("MISSING-", ("A required part of the image is missing.", "Use a complete, verified OrcaOS release.")),
    ("ARCHIVE-", ("A downloaded archive is damaged or unexpected.", "Retry. "+REPORT)),
    ("GROK-", ("The Grok CLI download is damaged or unexpected.", "Retry. "+REPORT)),
    ("BLOOD-", ("The Blood tool failed a check.", REPORT)),
    ("ELF-", ("A downloaded program is not built for this system.", REPORT)),
    ("IMAGE-", ("The image failed a check.", "Download it again and check its SHA-256.")),
    ("BOOT-", ("The boot files are not the expected ones.", "Use a complete, verified OrcaOS release.")),
    ("TARGET-", ("The install target disk failed a safety check.", "Check that you chose the right, empty disk.")),
    ("MANIFEST-", ("The update manifest failed a check.", "Download it again from the release.")),
    ("SSH-", ("SSH is not set up as OrcaOS expects.", DOCTOR)),
    ("WRONG-", ("A session or terminal does not match.", "Start again from a fresh SSH login.")),
)
DEFAULT = ("OrcaOS stopped at an internal safety check.", DOCTOR+" "+REPORT)


def code(value):
    """Return the code if value is a bare error code, else None."""
    value = str(value).strip()
    return value if CODE.fullmatch(value) and len(value) > 2 else None


def explain(value):
    """Return (sentence, next step) for a code, or None for text that is not a code."""
    name = code(value)
    if not name:
        return None
    if name in MESSAGES:
        return MESSAGES[name]
    for prefix, entry in FAMILIES:
        if name.startswith(prefix):
            return entry
    return DEFAULT


def text(value):
    """One message for people: the code, what it means and what to do next."""
    entry = explain(value)
    if not entry:
        return str(value)
    return f"{value}: {entry[0]} Next: {entry[1]}"


def fields(value):
    """Extra JSON fields for a machine-readable error."""
    entry = explain(value)
    return dict(message=entry[0], next_step=entry[1]) if entry else {}
