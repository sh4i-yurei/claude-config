# Reaching Mark's machines

This loads every session because any session can reach a server, and the mistakes here cost a
ban or a timed-out run that looks like an outage. "I" here means Claude.

The estate is five servers. `hub` and `vaultserv` are VMs at the house; `web`, `mail` and
`control` are DigitalOcean droplets. `control` is the jump server, also called the bastion.

**`web` and `mail` are reached only through the jump server. Connecting to them directly
is forbidden.** The path is `ProxyJump` through `control` at its public address as
`keepbreath0`, which is what his `~/.ssh/config` already defines. A route to
`10.128.0.0/20` exists on the laptop because `control` advertises it as a Tailscale subnet
router; that route working does not make it permitted, and it is not the path.

**Confirm Mark is at the desk before anything that prompts on it.** Some commands stop and
wait for him to approve something on his desktop. Bitwarden's SSH agent asks before each use
of the key, Tailscale check mode prints a link to approve, and so every hop through the jump
server and a session's first SSH to `hub`, `vaultserv`, `control` or `engineserv` waits on him.
If he isn't there, the command hangs and then times out, and each unanswered attempt counts
toward `control`'s fail2ban limit. So before such a command:

- a seat in OpenRig sends Operator (`main-lead@hq`) a queue row naming what will prompt and
  roughly when, and runs the command only after Operator confirms he is at the desk;
- a session outside OpenRig asks him directly and waits for his answer.

On 2026-12-03 at 15:51 UTC a dry run against `hub` went through the jump server while he was
away. Bitwarden asked to approve the key, nobody answered, and the hop failed with
`Connection timed out during banner exchange`, while `control` logged
`Connection closed by authenticating user keepbreath0 ... [preauth]` twice.

**Never probe SSH authentication by attempting logins.** Every failed attempt feeds the
bastion's fail2ban jail — three failures in ten minutes, banned for an hour, doubling on
repeat — and an SSH agent holding more than one key makes several failed attempts per
connection. To find out whether an account accepts a key, read its `authorized_keys` from
a host already reachable. Do not test by connecting.

I did exactly this on 2026-09-19, repeatedly, while already holding root on the jump host
and able to read the file in one command. The connections timed out on a hotspot and I
concluded I had been banned and said so as a fact; checking afterwards showed zero
authentication failures and zero bans on any machine, and the key had been authorised all
along. So the rule is right and the story I attached to it was invented. Read the file.

**If locked out:** Tailscale SSH to `control` bypasses `sshd` entirely and cannot be
blocked by fail2ban, then `fail2ban-client set sshd unbanip <address>`. On a droplet,
DigitalOcean's web console is the path that depends on nothing else.

**Tailscale SSH is in check mode**, so the first connection of a session to `hub`,
`vaultserv` or `control` waits for a browser approval. Ansible hides SSH's output, so an
unapproved check looks like a hang. Once he has confirmed he is at the desk, run
`ssh keepbreath0@<host> true` first and approve the link it prints.
