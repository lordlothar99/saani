# Sentinel: setup guide and security checklist

For the owner of a project that wants `saani sentinel <name>` to run a named, read-only diagnostic on its server (docs/SAANI.md,
"Sentinel"; settings: docs/CONFIG.md, `[sentinel]`). The example project is the invented acme/webshop, its server `shop.example.com`
(documentation addresses: `203.0.113.10`, `2001:db8::10`). Everything on the server and every key is yours to do and to approve: Saani
does none of it, and an auto run never does.

**The server side is what counts.** Saani limits what a model can ask (one listed name, no ssh command line of its own, redacted
output), but a leaked key is a key: whatever it can do on the server is what a thief can do. So the key is locked on the server to one
dispatcher that runs a fixed list of read-only scripts, and nothing else.

Labels: **[PowerShell 5.1]** is your own PC (Windows), **[Unix]** is the server (a POSIX shell, a Linux server is assumed), and
**[either]** is a file's content or a Saani command.

Option names and behaviours of OpenSSH below come from the author's knowledge and were not run against your server. Where a statement
says "check", read it in `man sshd`, `man sshd_config`, `man authorized_keys` (the `sshd(8)` page, section AUTHORIZED_KEYS FILE FORMAT) or
`man ssh-keygen` on **your** server before you rely on it: versions differ.

## 1. The key pair (one per project)

One dedicated key pair for the Sentinel of this project: never your own key, never one shared with another project (the owner's answer
of 2026-11-29 on #4: one key per project; the dispatcher decides which names are allowed). It has **no passphrase**, because a headless
(away) run cannot type one and `saani sentinel` runs ssh with `BatchMode` (it never asks). That is a plain trade: the file alone is
enough to use the key. What protects you is the restriction on the server (sections 2 to 4), the permissions of the file here, and that
it lives outside every repo. The passphrase-less key is why the checklist at the end insists on the restrictions.

Where it lives is your choice, written in `saani.toml` as `[sentinel] key`; there is no default. Outside every repo: not in the main
checkout, not in the worktrees folder, not in a worktree (`saani sentinel` refuses a path inside any of them). A folder such as
`~/.ssh/` with the name `webshop-sentinel` is a good fit. Never paste the private key, or a passphrase, into a chat, an issue, a
comment or a commit. Only the public key (the `.pub` file) is ever pasted anywhere.

**[PowerShell 5.1]** (the OpenSSH client; `Get-Command ssh-keygen` shows that it is installed):
```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.ssh" | Out-Null
ssh-keygen -t ed25519 -C "sentinel@acme-webshop" -f "$env:USERPROFILE\.ssh\webshop-sentinel"
```
When it asks for a passphrase, press Enter twice. (Passing an empty passphrase with `-N` in PowerShell 5.1 needs odd quoting, `-N '""'`,
so the prompt is the simpler way.) It writes `webshop-sentinel` (private) and `webshop-sentinel.pub` (public) in that folder.

**[Unix]** the same, for an owner on Linux or macOS:
```sh
ssh-keygen -t ed25519 -C "sentinel@acme-webshop" -N "" -f ~/.ssh/webshop-sentinel
```

### File permissions: what to check
The private key must be readable by you, and by nobody else. On Unix, `ssh` itself refuses a private key that others can read.
Whether the Windows OpenSSH client checks the file's access list too was not verified here: check the file yourself, as below.

**[PowerShell 5.1]** look, then remove inherited access and grant only yourself:
```powershell
icacls "$env:USERPROFILE\.ssh\webshop-sentinel"
icacls "$env:USERPROFILE\.ssh\webshop-sentinel" /inheritance:r /grant:r "${env:USERNAME}:(R,W)"
icacls "$env:USERPROFILE\.ssh\webshop-sentinel"
```
The last listing should name your own account (and nothing broader such as Users or Everyone; some setups also list SYSTEM and
Administrators, which is how Windows works: decide if you accept that). Saani must be able to reach the file too: `saani sentinel`
checks before connecting that the key exists and that **its own process can open it**, an away run's too (exit 2 and a message naming
`[sentinel] key` otherwise). So the account that runs the away run must be the one that can read the file.

**[Unix]**
```sh
chmod 600 ~/.ssh/webshop-sentinel
ls -l ~/.ssh/webshop-sentinel
```
It should read `-rw-------` and be owned by you.

## 2. The Sentinel's user on the server

All of this is on the server, as an administrator, and yours to approve. A user for this one purpose:

- **no sudo**, in no group that grants it (`id webshop-sentinel` shows its groups);
- **no password login** (no usable password, key only);
- **no use of its own**: nobody works in its home, it owns nothing that matters;
- it reads only what the scripts need: put it in a group that can read, say, the application's log folder (group membership), never
  give it the whole home of the app's user or the file that holds the app's secrets.

The user needs a working login shell: sshd runs a forced command through the user's shell (check with `man sshd`), so `nologin` or
`/bin/false` would stop the dispatcher too. That is not a way in on its own: with the key restricted as below the shell only ever runs
the dispatcher.

**[Unix]** (names are an example; the options of `useradd` differ a little between systems, check `man useradd`):
```sh
useradd --create-home --shell /bin/sh webshop-sentinel
usermod -p '*' webshop-sentinel
usermod --append --groups <log-group> webshop-sentinel      # only what the scripts read; see the note below
```
`usermod -p '*'` sets a password that matches nothing, so a password cannot log in. `passwd --lock` is the usual way, but on some
systems with `UsePAM no` a locked account refuses key logins too: check `man sshd_config` (UsePAM) and `man passwd`, and
`sshd -T | grep usepam`. Do not put the user in `adm` just to read one log: that group also reads `/var/log/auth.log` and more. Better,
give a group read access to the one folder with an ACL (**[Unix]** `setfacl -R -m g:<group>:rX <folder>` for what is there and `setfacl -d -m g:<group>:rX <folder>` for files created later; check `man setfacl`, and note that some log rotation setups recreate files with their own mode).

Do not leave the `authorized_keys` file where the Sentinel's user can write or replace it: if it can, a hijacked command could add a key
without the restriction. A root-owned `~/.ssh` is **not** enough while the home folder itself is writable by the user (it could move
`.ssh` away and make its own). So keep only a root-owned file **outside the home**, named by `AuthorizedKeysFile` in the `Match` block
below (check `man sshd_config`), in a folder that exists before section 3:

**[Unix]**
```sh
install -d -m 755 -o root -g root /etc/ssh/authorized_keys.d
```

### What to check with `sshd -T`
`sshd -T` prints the settings sshd really applies; with `-C` it does so for one connection. `host` and `addr` are your PC's name and
address as the server sees them (here an invented name and the documentation address):

**[Unix]**
```sh
sshd -T -C user=webshop-sentinel,host=owner-pc.example.net,addr=203.0.113.10
```
Read the output for this user, and expect, for example (names and values to be checked against `man sshd_config` of your version):
`passwordauthentication no`, `kbdinteractiveauthentication no`, `pubkeyauthentication yes`, `permitrootlogin no` (or `prohibit-password`),
`allowtcpforwarding no`, `allowagentforwarding no`, `x11forwarding no`, `permittty no`, `permituserrc no`, `disableforwarding yes`,
`forcecommand /usr/local/bin/sentinel-dispatch`, `authorizedkeysfile /etc/ssh/authorized_keys.d/webshop-sentinel` (the `%u` expanded).
They can come from a block that only touches this user, and they back up the restrictions in `authorized_keys` (two locks instead of one):

**[Unix]** a block at the end of `/etc/ssh/sshd_config` (a `Match` block runs to the end of the file or to the next `Match`):
```
Match User webshop-sentinel
    AuthorizedKeysFile /etc/ssh/authorized_keys.d/%u
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    AllowTcpForwarding no
    AllowAgentForwarding no
    X11Forwarding no
    PermitTTY no
    PermitUserRC no
    DisableForwarding yes
    ForceCommand /usr/local/bin/sentinel-dispatch
```
Not every keyword is allowed in a `Match` block, and the names changed over versions (`ChallengeResponseAuthentication` is the old name
of `KbdInteractiveAuthentication`): check `man sshd_config` and test with `sshd -t` before reloading sshd. Keep a second session open
while you reload: a mistake in this file can lock you out.

## 3. The `authorized_keys` line

One line, in the file named above (`/etc/ssh/authorized_keys.d/webshop-sentinel`, owned by root, mode 644 or stricter, not writable by
the user), made of options, the key type, the public key and a comment:

**[either]**
```
command="/usr/local/bin/sentinel-dispatch",restrict,no-pty,no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-user-rc ssh-ed25519 AAAA...the-public-key... sentinel@acme-webshop
```
Replace `AAAA...` by the content of `webshop-sentinel.pub` (one line: the type, the key, the comment).

What each option does (the full list and the exact meaning: `man authorized_keys`, in `sshd(8)`):
- `command="..."`: whatever the client asks for, sshd runs this command instead, and puts the client's own command in the
  environment variable `SSH_ORIGINAL_COMMAND`. That is how the name given to `saani sentinel` reaches the dispatcher, and the only way.
- `restrict`: switches off everything below at once, and whatever OpenSSH adds later that is risky. The next five are listed anyway,
  so a reader sees each one (check that your OpenSSH is new enough for `restrict`: `man authorized_keys`).
- `no-pty`: no terminal.
- `no-port-forwarding`: no tunnels.
- `no-agent-forwarding`: no agent.
- `no-X11-forwarding`: no X11.
- `no-user-rc`: the user's `~/.ssh/rc` is not run.

A forced `command=` alone is **not** enough (docs/SAANI.md, Deploy: "never a bare forced `command=`"): it is only safe when the command
it runs refuses everything but a fixed list, which is the next section.

Optionally, `from="203.0.113.10"` in front of the options (patterns and several addresses are allowed: `man authorized_keys`) limits the
key to your address: a stolen key then fails from anywhere else. The cost: every time your address changes (a new line, a new
provider, a VPN, an away run on another machine) the key stops working with ssh's exit 255 (`saani sentinel` exit 3) until you edit the
line. Use it when your address is fixed; leave it out when it is not, and rely on the other restrictions.

## 4. The dispatcher on the server

`/usr/local/bin/sentinel-dispatch`, owned by root, mode 755, not writable by the Sentinel's user. POSIX `sh`. It reads **only**
`SSH_ORIGINAL_COMMAND`, takes it as one word, compares it with literal names, and runs the matching script by its absolute path. No
`eval`, no command substitution of the input, no pattern built from the input, no argument handed on: `disk foo` is not `disk`.

**[Unix]**
```sh
#!/bin/sh
# /usr/local/bin/sentinel-dispatch: the forced command of the Sentinel's key (acme/webshop).
# Reads only SSH_ORIGINAL_COMMAND. Accepts it only when it is exactly one of the literal names below.
PATH=/usr/bin:/bin
export PATH

asked=${SSH_ORIGINAL_COMMAND-}

log() {
    # to the system log (auth facility): only literal words written in this file, never the input
    logger -t sentinel-dispatch -p auth.notice -- "$1"
}

case "$asked" in
    disk)       log "run disk"; exec /usr/local/lib/sentinel/disk </dev/null ;;
    app-errors) log "run app-errors"; exec /usr/local/lib/sentinel/app-errors </dev/null ;;
    *)          log "refused"; echo "refused" >&2; exit 126 ;;
esac
```
Why it is built so:
- `asked=${SSH_ORIGINAL_COMMAND-}` copies the one variable (a parameter expansion, not a command substitution); an empty or missing
  command goes to `*` (refused). The log lines are literal words written in the script: the input is never logged, so a hostile
  string cannot reach the log. The name that ran is known from the line (`run disk`).
- `case "$asked" in disk)` compares the whole string with a literal. A name with a space, a newline, `;`, `$(...)`, a path or an
  argument matches nothing, so it falls to `*`. Add a name by adding a line, never a pattern (`disk*)` would let `disk; id` through).
- `exec` runs the script by its absolute path, with no input (`</dev/null`) and no arguments.
- Refusal prints `refused` and exits non-zero (126 here; `saani sentinel` shows it as exit 1, its script-failed code: a remote exit 255 would
  read as a connection failure, so never use 255).
- Add a timeout where one is easy: `exec timeout 30 /usr/local/lib/sentinel/disk </dev/null` with GNU coreutils' `timeout` (check that it exists on
  your server); the Sentinel's own `timeout_seconds` also stops the client, but not necessarily the script on the server.

The names in the `case` and the names in `saani.toml` `[sentinel] scripts` are two lists you keep equal by hand: the server's list is the
one that counts; a name in `saani.toml` the server does not know is just refused.

## 5. The scripts

Folder `/usr/local/lib/sentinel/`, owned by root (or the deploy user), mode 755 for the folder and the scripts, **not writable by the
Sentinel's user** (nor its group): a user who can write the script can run anything.

Rules for a diagnostic script:
- **Read-only**: it changes nothing: no write outside a temporary file it removes, no restart, no `rm`, no `kill`, no database write.
- **Bounded**: it ends in seconds (use `timeout` around any command that may hang) and prints a bounded amount (`tail -n 200`, `head`),
  well under `max_output_kb`.
- **No secrets on purpose**: it never prints an environment, a config file with passwords, a connection string, a key; it selects
  the lines it needs. Redaction in Saani is a second net, not the plan (it cannot know every secret's shape).
- **No arguments, no input**: a script never reads `$1`, `$@`, standard input or `SSH_ORIGINAL_COMMAND`, and never builds a path or a
  command from any of them. A script that accepts an argument is a new door.
- **No `sudo`**, unless one exact command is truly needed: then one `sudoers` line for that exact command with no wildcard, and the
  script says why. A diagnostic that needs more than that is not one for the Sentinel.
- Names are plain, as `saani.toml` requires (docs/CONFIG.md): lower-case letters, digits, `-` and `_`, starting with a letter or a
  digit, at most 40 characters; not containing `secret`, `token` or `credential`, nor looking like a secret file name. (The key's
  and known_hosts paths in `saani.toml` may not contain `%` or `$` either.)

One example, `disk`:

**[Unix]** `/usr/local/lib/sentinel/disk`
```sh
#!/bin/sh
# disk: disk space and inventory. Read-only, no arguments, a few dozen lines.
PATH=/usr/bin:/bin
export PATH
echo "== time (UTC)"; date -u
echo "== disk space"; df -hP -x tmpfs -x devtmpfs
echo "== inodes"; df -iP -x tmpfs -x devtmpfs
echo "== biggest folders under /var/log"; du -xk /var/log 2>/dev/null | sort -rn | head -n 10
```
Run each script once **on the server, as the Sentinel's user**, and read the raw output (section 8, checklist): that is what the
redaction will work on.

## 6. The host key

`saani sentinel` never accepts an unknown host: ssh runs with `StrictHostKeyChecking=yes` and `UpdateHostKeys=no`, so a host that is not
in the known-hosts file is refused (exit 3), and a server cannot add or swap its own keys there. The reason: whoever answers on the
address at the first connection would otherwise be trusted for ever, and a spoofed server could collect nothing useful from the key
(ssh does not send the private key), but it could **hand back made-up diagnostics** to the model. So you put the right host key in
yourself, once, after checking it by a second way.

1. On the server, the fingerprint of its host key **[Unix]**:
   ```sh
   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   ```
2. Copy the same `.pub` file to your PC by a channel you trust (the provider's console, a copy you make in a session whose host key you already checked, a file you
   carry), and make the known-hosts line from it: the host name, a space, the type and the key (the first two fields of the `.pub`
   file, without the comment). For a port other than 22, the name is `[shop.example.com]:2222`. File: `~/.ssh/webshop_known_hosts`,
   outside every repo, named in `[sentinel] known_hosts` (same rules as the key's path):

   **[either]**
   ```
   shop.example.com ssh-ed25519 AAAA...the-host-public-key...
   ```
3. **[PowerShell 5.1]** compare, from the file you made, with the fingerprint of step 1; they must be identical:
   ```powershell
   ssh-keygen -lf "$env:USERPROFILE\.ssh\webshop_known_hosts"
   ```
   (`ssh-keygen -lf` on a `known_hosts` file prints each line's fingerprint: check `man ssh-keygen`.)

Do not take the line from `ssh-keyscan` or from a first "yes" at a prompt without the comparison with step 1: that is trusting whoever
answers. When the server's host key changes legitimately (a rebuilt server), the check fails (exit 3) until you replace the line, after
the same comparison.

## 7. Connecting it

**[either]** `saani.toml`, the `[sentinel]` section (docs/CONFIG.md, "Sentinel, an example"), in the **main checkout**: Saani reads it from
there whichever folder it runs in, and a run cannot change that file:
```toml
[sentinel]
host = "shop.example.com"
user = "webshop-sentinel"
key = "~/.ssh/webshop-sentinel"
known_hosts = "~/.ssh/webshop_known_hosts"
timeout_seconds = 60
max_output_kb = 256
scripts = { disk = "disk space and inventory", app-errors = "the last application errors" }
redact_extra = ["ORD-[0-9]{6}"]
```
In order, each step only when the one before worked:

**[PowerShell 5.1]**
```powershell
saani sentinel --list
saani sentinel disk --dry-run
saani sentinel disk
```
1. `--list` prints the names and starts no ssh: it shows the settings are read.
2. `--dry-run` prints the ssh command with the key shown as `<key>`: read it once, it is the only form Saani ever runs; nothing starts.
3. `saani sentinel disk` by hand once, in an attended session, and read the output and the exit code: 0 the script ran and exited 0,
   1 it exited non-zero, 2 refused before ssh (a setting, the key file), 3 could not connect, authenticate or verify the host (check
   `host`, `user`, `port`, `key`, `known_hosts`, the `authorized_keys` line, your address if you set `from=`), 4 timeout, 5 the
   redaction refused (nothing printed).
4. Only then let the agent use it (`/saani:sentinel`, or an away run: its guard allows exactly `saani sentinel <name>`,
   `<name> --dry-run` and `--list`, with a name of `[sentinel] scripts`).

### Seeing what the key did
- The server's authentication log shows each login with the key's user and fingerprint (where it is depends on the system: `/var/log/auth.log`,
  `journalctl -u ssh` or `-u sshd`; sshd's `LogLevel VERBOSE` adds the key's fingerprint: check `man sshd_config`).
- The dispatcher's own log line (`sentinel-dispatch`, in the system log) says which name ran, or `refused` (never the refused input).
  **[Unix]** `journalctl -t sentinel-dispatch --since today`, or `grep sentinel-dispatch /var/log/auth.log`.

### Rotating and revoking
- **Rotate** (on a schedule, and whenever the PC or backup that held the key is lost or exposed): make a new key pair (section 1, another
  file name or the same after removal), add its line **next to** the old one on the server, point `[sentinel] key` at the new file, run
  `saani sentinel disk` by hand, then remove the old line and delete the old file.
- **Revoke at once**: remove the key's line from the `authorized_keys` file on the server. The next connection with that key is refused
  by sshd (`saani sentinel` exit 3); a session already open is not cut by this, so end it too if you suspect one is running. The key
  then opens nothing, anywhere, whoever holds it. Deleting the user's key file here does not revoke it: the server's line does.

## 8. Security review checklist

A reviewer ticks every box before the Sentinel is connected, and again after a rotation or a change of scripts. Not ticked: not
connected.

**The key**
- [ ] The key pair is dedicated to this project's Sentinel (no other use, no other project).
- [ ] The private key lives outside every repo, worktree and cloud-synced folder, readable only by the owner's account
      (`icacls` / `ls -l` checked), and was never pasted into a chat, an issue, a comment or a commit.
- [ ] It has no passphrase, and the next four boxes are therefore all ticked.

**The restrictions on the server**
- [ ] The `authorized_keys` line has `command=`, `restrict`, `no-pty`, `no-port-forwarding`, `no-agent-forwarding` (and
      `no-X11-forwarding`, `no-user-rc`), and the file is not writable by the Sentinel's user.
- [ ] The dispatcher accepts only literal names in a `case` (no pattern from the input, no `eval`, no `$()` or backtick of the input, no
      argument passed on) and refuses everything else with a non-zero exit.
- [ ] The dispatcher and the scripts, and their folder, are owned by root (or the deploy user) and **not writable by the Sentinel's
      user** nor its group.
- [ ] The Sentinel's user has no sudo (or one exact command, written down), no password login, and no shell use of its own; it reads
      only what the scripts need, by group membership; `sshd -T -C user=...` shows no password, no forwarding, no tty for it.

**The connection**
- [ ] The server's host key is pinned in `known_hosts` (`[sentinel] known_hosts`, outside every repo) after the fingerprint was compared
      with the server's own by another channel.
- [ ] `timeout_seconds` and `max_output_kb` are set in `[sentinel]` to what the scripts need and no more.
- [ ] `[sentinel] scripts` and the dispatcher's `case` list the same names.

**What the output holds**
- [ ] Each script was run once on the server, as the Sentinel's user, and its **raw** output (not through the Sentinel) was read for
      secrets, personal data (names, phones, emails, customer and order ids) and anything a model must never see.
- [ ] The redaction switches were reviewed against that output: `redact_emails` and `redact_ips` (the only two that can be switched off),
      and `redact_extra` for the project's own ids (customer, order, personal names). A script whose output holds personal data of
      a kind that must never reach a model is not run through the Sentinel at all.

**Refusal tests** (**[PowerShell 5.1]**, from your own terminal; the key file named as in `saani.toml`)
  Both commands pin the host key like `saani sentinel` does (`-F none` reads no config, so without `UserKnownHostsFile` they would stop
  at "Host key verification failed" and prove nothing).
- [ ] An arbitrary command is refused or ignored:
      ```powershell
      ssh -F none -i "$env:USERPROFILE\.ssh\webshop-sentinel" -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o UserKnownHostsFile="$env:USERPROFILE\.ssh\webshop_known_hosts" -o StrictHostKeyChecking=yes webshop-sentinel@shop.example.com id
      ```
      prints `refused` (and the dispatcher's log line says `refused`), never the output of `id`. Repeat it with each of these in place of
      `id`, each hostile input in **single quotes** so that PowerShell passes it on as it is: `'disk; id'`, `'disk foo'`, `'$(id)'` and
      `ls`: each refused.
- [ ] A port forward fails (a remote forward: the server would listen on its port 8080):
      ```powershell
      ssh -F none -i "$env:USERPROFILE\.ssh\webshop-sentinel" -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o UserKnownHostsFile="$env:USERPROFILE\.ssh\webshop_known_hosts" -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -N -R 8080:127.0.0.1:80 webshop-sentinel@shop.example.com
      ```
      ends at once with "remote port forwarding failed" (check `man ssh` for the wording of your version); it does not stay connected.
- [ ] No terminal: `ssh -t ...` gets none.

**Approval**
- [ ] The project's owner approved the key and the server change (an issue's At a glance says "Needs the owner"; the Sentinel is never
      connected by an auto run).
- [ ] The reviewer's name and the date are written down where the project keeps such records (not in this file).

## 9. What Saani does, so the guide and the command agree

(docs/SAANI.md, "Sentinel"; `saani/sentinel.py`.) The ssh command is a list with no shell, `-F none` (no ssh config file is read),
`IdentitiesOnly` and no agent (the one key), `BatchMode` (no prompt), no terminal, no agent, X11 or port forwarding,
`StrictHostKeyChecking=yes`, `UpdateHostKeys=no`, a 10 second connect timeout and `UserKnownHostsFile` when `known_hosts` is set. The
ssh that runs is the first `ssh` (on Windows `ssh.exe` only) in an absolute folder of the PATH, never one inside the main checkout or a
worktree. Output is capped, then redacted, and kept nowhere. The key's content is never read by Saani or a model: only its path is
passed to ssh.
