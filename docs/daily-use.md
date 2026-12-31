# Guest workflows

Use one guest per trust domain. A managed terminal is an administrator. Keep the loopback server and its data directory private. Check `orcaos doctor` after restart and `orcaos list` for selections. Use the [Internet checks](../README.md#check-internet-access-inside-the-guest) after setup and each restart.

When an `orcaos` command fails, it prints a short code such as `STALE-PLAN`, a sentence about what went wrong and the next step. With `--json`, the same text is in the `message` and `next_step` fields. The first-boot console and `bin/orcaos-vm` print the same explanation. Keep the code when you report a problem. The README has a [symptom-to-fix table](../README.md#fix-common-problems).

If Orca Server stops or `orcaos doctor` reports `unit` or `rpc_loopback`, read `~/.local/state/orcaos/server.log` as the guest operator. It holds the server's recent output with secrets and network addresses removed ([details](security.md)).

`orcaos doctor --json` shows `kernel_stalls` for the latest 100 blocked-task warnings in the last 30 days, including I/O waits. The count is for warnings, so one task can appear several times. `longest_threshold_seconds` is the largest wait threshold the kernel reported. If delays recur, check storage activity and the guest kernel journal. These warnings do not change the health result.

Run `orcaos agents list` to see the five commands included in both profiles — `agy`, `claude`, `codex`, `grok` and `opencode2`. No provider login is included. Each hosted service may require an account, subscription or API access. Use credentials only in the intended private guest.

## Connect your Orca account or phone (optional)

After `ORCAOS READY`, log in as the guest operator and run **`orcaos connect`** without sudo.
Use a private, unrecorded SSH terminal. Avoid managed terminals, screen sharing and session logs.
Run it at the plain SSH prompt, not inside tmux, screen or zellij: their scrollback keeps the sign-in code and other clients can attach. If you work in tmux, detach with Ctrl-b then d, run `orcaos connect`, then `tmux attach`. In screen, use Ctrl-a then d and `screen -r`. If `orcaos connect` refuses a terminal, its message names the cause and the fix.
You need Internet access and the running guest server. Press Enter to skip.

1. **Sign in** connects this guest to your Orca account. Open the link in a trusted browser,
   check the codes match and approve. Paste nothing back. An existing sign-in is reused.
   Adding a Remote Orca Server in the desktop app and signing in to coding providers are separate steps.
2. **Pair Orca Mobile** signs in if needed, then shows a QR code and link for
   [Orca Relay](https://github.com/stablyai/orca/blob/v1.4.314/docs/site/content/docs/mobile.mdx#firewalls-and-orca-relay).
   Relay uses outbound connections. Leave the guest server on loopback with no port forwarding.
   Enlarge the terminal or zoom out to see the entire QR. Tap **Pair** in Orca Mobile, scan it
   and confirm the connection on the phone. Treat both the QR and link like passwords.
   A paired phone can control guest terminals and become guest root.

Press Ctrl+C to stop. Check `orca-ide auth status` in the guest and rerun `orcaos connect` to retry.
An unused offer can be shown again. Review devices and links with `orca-ide pair devices`.
If a code was exposed or a phone is lost, run `orca-ide pair revoke ID` with its listed ID
and check the list again. Closing the terminal does not revoke access.

## Bundled Orca skills

On first setup, Minimal and Developer install the skills bundled with the guest’s
Orca Server for Claude Code, Codex, Grok, Antigravity and OpenCode. This happens
after operator enrollment, even when the tools were preinstalled. The installer
uses the guest operator’s home and needs no network or provider login.
A failed attempt is retried once, with a longer timeout under software
emulation. If it still fails, setup continues, and every login shows a
notice with the command below until the skills are in place.
`orcaos doctor` checks the skills with a dry run that changes nothing. When
any are missing, its `skills` check is unhealthy, `skills_missing` names
them and `skills_fix` gives the command. Doctor clears the login notice once
all skills are in place. A folder you created yourself under a skill’s name
is left alone and not counted as missing.

**The 0.0.1a alpha predates this step.** To add the skills to an existing VM or
retry after a setup warning or login notice, run this inside the VM as the
guest operator without `sudo`.

```sh
orca-ide skills install --all --agent claude,codex,grok,antigravity,opencode2
```

The command keeps matching copies and can skip folders with custom files.
If `summary.leftAloneCount` is nonzero, review the skipped locations before
changing anything. Start a new agent session to pick up newly installed skills.

## Security updates

Both profiles install Ubuntu security updates automatically, for the
`resolute-security` pocket only. Ubuntu's `apt-daily-upgrade.timer` runs
`unattended-upgrades` once a day at 06:00 guest time plus a random delay of
up to an hour. `apt-daily.timer` fires twice a day with up to 12 hours of
random delay, and refreshes the package lists at most once a day. A run
missed while the VM was off starts soon after the next boot. Updates from other Ubuntu pockets, and from
any source you add, are left for you to install. The configuration is in
`/etc/apt/apt.conf.d/99orcaos`.

- **Timing.** No automatic run starts before first setup has finished or
  while an OrcaOS change such as `sudo orcaos add` is running or unfinished.
  A skipped run is not a failure. The timer tries again later. Each run holds
  the same lock as OrcaOS changes from start to end. If an update is running,
  `orcaos add`, `remove`, `update`, `rollback`, `snapshot` and `tailscale`
  wait for it, up to 30 minutes.
- **Restarts.** The VM never restarts on its own, so running agents are not
  interrupted. When an installed update needs a restart, such as a new kernel,
  C library, OpenSSL, systemd or D-Bus, login shows a notice and
  `orcaos doctor` lists the packages (`security_updates.restart_required` with `--json`)
  and adds a `notice`. This doesn't make doctor unhealthy. Restart when
  convenient with `sudo reboot`. The notice clears after the restart.
- **What was installed.** Read
  `sudo less /var/log/unattended-upgrades/unattended-upgrades.log` or
  `grep ' upgrade ' /var/log/dpkg.log`. Doctor's `security_updates` also
  shows `last_run` (Unix time) and `next_run`. Catalog packages that moved
  past their pins appear under `updated_packages`.
- **Run now.** `sudo orcaos security-update` refreshes the package lists,
  then installs any security updates under the same policy and the same
  lock. Like the timers it refuses before first setup has finished or while
  an OrcaOS change is unfinished, and waits for a running automatic update.
  It fails with `SECURITY-UPDATE-FAILED` and installs nothing when any
  package list cannot be refreshed, and with `SECURITY-POLICY` when the
  OrcaOS policy file is missing or changed. Progress and APT output go to
  stderr, so with `--json` stdout holds only the result.
  Starting `apt-daily.service` or `apt-daily-upgrade.service` by hand is not
  the same: Ubuntu's daily script skips work it already did that day.
- **Turn off.** `sudo systemctl disable --now apt-daily-upgrade.timer`.
  Doctor then reports `"automatic": false` and names the reason under
  `security_updates.problems`. Turn it back on with
  `sudo systemctl enable --now apt-daily-upgrade.timer`.

Security updates and OrcaOS changes work together as follows. Doctor
accepts packages newer than their pins. `orcaos add`, `orcaos remove` and
`orcaos rollback` leave them in place, because rollback switches OrcaOS tool
generations and never changes APT packages. Some packages need another
package at exactly their own version: `libc6-dev`, which Blood and the
Developer tools use, needs the same `libc6`. When a security update has
moved such a package past its pin and the locked versions no longer fit
together, `orcaos add` downloads Ubuntu's signed security index and
installs the security build of the other packages from the same source and
the same source version as the installed one, instead of their pins. It
takes only packages the release locks, never older than their pins, checks
each file against that signed index, and decides once, so the download and
the final check use the same builds. A held package (`apt-mark hold`) counts
as installed and is never changed: a change that would install, upgrade or
remove it stops with `APT-HELD`.

The command stops with `APT-PATCHED-DEPENDENCY` and changes nothing when
Ubuntu's security index has no matching build: Ubuntu replaced the
installed build with a newer security update this VM does not have yet
(often because the package is held), or has not published all of the
update yet. Check `apt-mark showhold`, run `sudo orcaos security-update`,
then retry. A catalog package that is missing or older than its pin still
needs a [stopped checkpoint](../UPDATING.md#existing-guests).
Updates use outbound HTTPS to archive.ubuntu.com, or ports.ubuntu.com on
arm64. The guest firewall still blocks all inbound connections, and nothing
new listens.

## Projects and modules

For projects, use normal package commands such as `npm install` in a trusted Developer worktree or `sudo apt-get update` followed by a reviewed `sudo apt-get install` in the guest. If another install holds the dpkg lock, `apt-get install` waits up to ten minutes. Preview changes with `apt-get -s install PACKAGE` and review any upgrades to catalog packages before accepting them. Doctor accepts catalog packages upgraded past their pins, for example by a security update, and lists them under `updated_packages`. Downgrading or removing a catalog package still makes doctor fail. `orcaos add` and `orcaos remove` keep such upgraded packages and do not downgrade them. `orcaos rollback` keeps them too. The [OrcaOS catalog](../UPDATING.md) uses its own checked cache. Ubuntu [security updates](#security-updates) install automatically.

Before changing modules, take a [checkpoint](../UPDATING.md), close managed sessions and use the private SSH shell. Minimal needs 12 GiB with the desktop or Docker: shut the VM down after adding either one, raise Docker's memory to 15 GiB for the Docker format, and start it once with `kit/bin/orcaos-start --profile minimal --memory 12` (or `--name NAME --memory 12`). The starter saves the size for later starts once it fits; `--memory 8` goes back. To view a desktop, run `orcaos desktop attach` in an Orca terminal in the guest, then on the host run `kit/bin/orcaos-start --viewer PORT` (add `--name NAME` or `--profile minimal` as for a start) with the VNC port it printed, type the ticket at the hidden prompt and connect a VNC client to `127.0.0.1:PORT` with the viewer password. A [private tunnel](qualification.md#optional-private-management) also works.

Add desktop with `sudo orcaos add desktop`. From a live managed shell run `orcaos desktop start`, then `orcaos desktop exec xterm`, `orcaos desktop screenshot shot.png` or `orcaos desktop attach`. Attach displays a private ticket and a separate VNC password on a TTY. With the verified local Orca client on PATH, use `--viewer PORT` on a separate private tunnel, entering the ticket only at its hidden prompt. Connect one VNC client on loopback with the password. Reattaching replaces the ticket. Stopping the lease or replacing the display revokes the forward. Keep terminal transcripts private. Same-UID sessions can deliberately bypass these boundaries. A replaced terminal needs a new lease.

The desktop broker restarts after an unexpected stop. If it has to replace a lost display, the next desktop command or MCP result warns you. Restart any apps you need and run `orcaos desktop attach` again for a new viewer ticket and password.

A managed shell can start `orcaos desktop mcp` as a stdio subprocess. It supports `start`, `exec` with an argv array, `screenshot`, `stop` and the tools below. The process must retain its controlling Orca PTY. Connect only trusted clients, as desktop commands have the guest administrator's privileges.

Run `orcaos desktop windows` first. Use the ID from the first line as `TARGET` in the same terminal or as the MCP `target` argument. Check the focused window before typing. Coordinates are pixels from the top left.

| CLI after `orcaos desktop` | MCP tool and arguments | Action |
|---|---|---|
| `windows` | `windows()` | Show the target and one row per window with its ID, position, size and title. |
| `type_text TARGET 'café'` | `type_text(target, text)` | Type Unicode text. Each line break presses Return and may submit a form. |
| `key TARGET 'ctrl+a BackSpace'` | `key(target, keys)` | Press a key or shortcut. Separate successive chords with spaces. |
| `move TARGET 120 80` | `move(target, x, y)` | Hover without clicking. |
| `click TARGET 120 80 left 2` | `click(target, x, y, button, count)` | Click once by default. Choose left, middle or right and one to three clicks. |
| `drag TARGET 120 80 300 90` | `drag(target, x1, y1, x2, y2)` | Drag with the left button. |
| `cancel` | `cancel()` | Stop typing and invalidate queued input. |

Press Escape in the viewer or use `key TARGET Escape` to interrupt typing. `key TARGET Escape` always resets the input target, even when nothing is being typed, and says so; run `windows` again before the next action. MCP clients can also send `notifications/cancelled` with the request ID. A short batch of keystrokes may already be in flight. After a stop or display replacement, inspect the screen and run `windows` again for a fresh target. Avoid typing secrets into command arguments or recorded sessions.

`sudo orcaos add browser` enables Chrome for Testing through `orcaos-browser script.cjs`. Use `const open = require(process.env.ORCAOS_BROWSER)` and pass a private profile directory to open. Use the desktop exec command for headed runs. No browser sandbox override is supported.

`sudo orcaos add docker` requests rootless Docker. The managed guest account has cgroup delegation from first boot, including after Docker removal. On an older guest, `DOCKER-DELEGATION-REBOOT` means the delegation policy is staged before package installation. Reboot the guest and check the user manager's live controllers. If the Docker change is pending, use `sudo orcaos update resume`. Start a fresh login after install or removal so new terminals and SSH connections pick up the current environment. Check `docker info` for rootless mode. Do not start a system daemon or modify host security if unavailable.

`sudo orcaos add t3` enables the local T3 service on port 3773. To remove it, close managed sessions and run `sudo orcaos remove t3`.

## Join a tailnet (optional)

Choose `tailscale` under **modules** in the wizard or run `sudo orcaos add tailscale`.
Selecting Tailscale in a preinstalled image fetches the [pinned Linux archive](../locks/tailscale.json)
during the build. Otherwise the guest fetches it on first selection, even with a
private cache ISO. Installation leaves it disconnected. Keep NAT enabled.

Log in as the guest operator on a private, unrecorded SSH terminal. Run `orcaos tailscale` commands without sudo or redirection.
`up` and `status` refuse tmux, screen and zellij, because they can show a login
link (`status` prints it while a login is pending). `down` and `logout` show no
link, so they also run inside a multiplexer and a disconnect is never delayed.
Every guest agent can use the guest's tailnet access, so restrict this device to the
destinations it needs in your tailnet policy.

1. Run `orcaos tailscale up`. If prompted, open the private link in a trusted browser
   and approve this guest. Keep the link and status output out of logs and managed terminals.
2. Check `orcaos tailscale status` and `orcaos doctor`. Connect to peers by Tailscale IP.
   The guest blocks incoming connections and keeps its DNS, firewall and default route.
   Tailscale SSH and subnet routes stay off. Orca stays on loopback.
3. After `up`, the guest reconnects by itself after each reboot. `up` installs
   `orcaos-tailscaled.service` and starts it. On the first start the daemon still
   has Tailscale's own defaults, so `up` applies the lock-down above and reads it
   back from the daemon before it logs in or connects. It enables the service only
   once Tailscale is up and its settings still show the lock-down. If `up` fails,
   times out or you press Ctrl-C, Tailscale is taken down, stopped and left
   disabled. Each later start repeats the payload, digest, conflict, TUN and
   firewall checks, then requires the lock-down in Tailscale's saved settings. If
   they changed, it takes Tailscale down, disables the service and stops it.
   `up` then reports `TAILSCALE-START`, and the next `up` applies the lock-down
   again. While the service is enabled, `orcaos doctor` reports `module.tailscale`
   if it failed to start or the running daemon's settings drifted. If a preference
   check disables the service, doctor keeps reporting `TAILSCALE-PREFS` under
   `tailscale_failure` until a successful `up`. It lists only the affected
   preference names or says the preferences were unreadable.
4. Use `orcaos tailscale down` to disconnect. `down` and `logout` stop the daemon
   and disable the service, so Tailscale stays off after a reboot until you run
   `orcaos tailscale up` again. Both work while the service is still starting, has
   failed or does not answer; `logout` signs out only when the daemon is running,
   so to sign out of the account later run `up` and then `logout`.
   Login times out after ten minutes. To cancel sooner, press Ctrl-C or run
   `orcaos tailscale down` or `orcaos tailscale logout` in another terminal.
   The pending login ends and Tailscale stays off.

The netfilter warning is expected. Leave OrcaOS nftables rules in place. The daemon
needs guest TUN support and refuses a conflicting Tailscale installation.

Before removing the module, run `orcaos tailscale logout` while Tailscale is up,
then `sudo orcaos remove tailscale`. Removal stops the guest daemon, deletes its service and preserves
`/var/lib/orcaos-tailscale` and the verified download. Revoke the device in the
[Tailscale admin console](https://login.tailscale.com/admin/machines) if you lose access.
