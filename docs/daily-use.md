# Guest workflows

Use one guest per trust domain. A managed terminal is an administrator. Keep the loopback server and its data directory private. Check `orcaos doctor` after restart and `orcaos list` for selections. Use the [Internet checks](../README.md#check-internet-access-inside-the-guest) after setup and each restart.

Run `orcaos agents list` to see the five commands included in both profiles — `agy`, `claude`, `codex`, `grok` and `opencode2`. No provider login is included. Each hosted service may require an account, subscription or API access. Use credentials only in the intended private guest.

## Connect your Orca account or phone (optional)

After `ORCAOS READY`, log in as the guest operator and run **`orcaos connect`** without sudo.
Use a private, unrecorded SSH terminal. Avoid managed terminals, screen sharing and session logs.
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

**The 0.0.1a alpha predates this step.** To add the skills to an existing VM or
retry after a setup warning, run this inside the VM as the guest operator
without `sudo`.

```sh
orca-ide skills install --all --agent claude,codex,grok,antigravity,opencode2 --json
```

The command keeps matching copies and can skip folders with custom files.
If `summary.leftAloneCount` is nonzero, review the skipped locations before
changing anything. Start a new agent session to pick up newly installed skills.

## Projects and modules

For projects, use normal package commands such as `npm install` in a trusted Developer worktree or `sudo apt-get update` followed by a reviewed `sudo apt-get install` in the guest. Preview changes with `apt-get -s install PACKAGE` and review any upgrades to catalog packages before accepting them. Replacing pinned packages can make doctor fail and complicate recovery. The [OrcaOS catalog](../UPDATING.md) uses its own checked cache. Automatic APT upgrades are disabled, so plan guest security maintenance separately.

Before changing modules, take a [checkpoint](../UPDATING.md), close managed sessions and use the private SSH shell. A viewer requires a [private tunnel](qualification.md#optional-private-management).

Add desktop with `sudo orcaos add desktop`. From a live managed shell run `orcaos desktop start`, then `orcaos desktop exec xterm`, `orcaos desktop screenshot shot.png` or `orcaos desktop attach`. Attach displays a private ticket and a separate VNC password on a TTY. With the verified local Orca client on PATH, use `--viewer PORT` on a separate private tunnel, entering the ticket only at its hidden prompt. Connect one VNC client on loopback with the password. Reattaching replaces the ticket. Stopping the lease or replacing the display revokes the forward. Keep terminal transcripts private. Same-UID sessions can deliberately bypass these boundaries. A replaced terminal needs a new lease.

A managed shell can start `orcaos desktop mcp` as a stdio subprocess. The adapter exposes `start`, `exec` with an argv array, `screenshot` and `stop`. The process must retain its controlling Orca PTY. Connect only trusted clients, as desktop commands have the guest administrator's privileges.

`sudo orcaos add browser` enables Chrome for Testing through `orcaos-browser script.cjs`. Use `const open = require(process.env.ORCAOS_BROWSER)` and pass a private profile directory to open. Use the desktop exec command for headed runs. No browser sandbox override is supported.

`sudo orcaos add docker` requests rootless Docker. The managed guest account has cgroup delegation from first boot, including after Docker removal. On an older guest, `DOCKER-DELEGATION-REBOOT` means the delegation policy is staged before package installation. Reboot the guest and check the user manager's live controllers. If the Docker change is pending, use `sudo orcaos update resume`. Start a fresh login after install or removal so new terminals and SSH connections pick up the current environment. Check `docker info` for rootless mode. Do not start a system daemon or modify host security if unavailable.

`sudo orcaos add t3` enables the local T3 service on port 3773. To remove it, close managed sessions and run `sudo orcaos remove t3`.

## Join a tailnet (optional)

Choose `tailscale` under **modules** in the wizard or run `sudo orcaos add tailscale`.
Selecting Tailscale in a preinstalled image fetches the [pinned Linux archive](../locks/tailscale.json)
during the build. Otherwise the guest fetches it on first selection, even with a
private cache ISO. Installation leaves it disconnected. Keep NAT enabled.

Log in as the guest operator on a private, unrecorded SSH terminal. Run `orcaos tailscale` commands without sudo or redirection.
Every guest agent can use the guest's tailnet access, so restrict this device to the
destinations it needs in your tailnet policy.

1. Run `orcaos tailscale up`. If prompted, open the private link in a trusted browser
   and approve this guest. Keep the link and status output out of logs and managed terminals.
2. Check `orcaos tailscale status` and `orcaos doctor`. Connect to peers by Tailscale IP.
   The guest blocks incoming connections and keeps its DNS, firewall and default route.
   Tailscale SSH and subnet routes stay off. Orca stays on loopback.
3. Use `orcaos tailscale down` to disconnect. Run `orcaos tailscale up` again
   after a reboot to reconnect.

The netfilter warning is expected. Leave OrcaOS nftables rules in place. The daemon
needs guest TUN support and refuses a conflicting Tailscale installation.

Before removing the module, run `orcaos tailscale logout` while the daemon is running,
then `sudo orcaos remove tailscale`. Removal stops the guest daemon and preserves
`/var/lib/orcaos-tailscale` and the verified download. Revoke the device in the
[Tailscale admin console](https://login.tailscale.com/admin/machines) if you lose access.
