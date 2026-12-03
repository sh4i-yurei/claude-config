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

**Confirm Mark is at the desk before anything that prompts on it.** Two things can stop a
command and wait for him to approve something on his desktop, and they behave differently.

Bitwarden's SSH agent holds the key and asks him before each use of it, unless he has set it to
remember. Every hop through the jump server uses the key: `ssh bastion`, `ssh web`, `ssh mail`
and any Ansible run that goes through the jump. Those always need the desk check first.

Tailscale SSH to `hub`, `vaultserv`, `control` or `engineserv` uses no key. Its check mode asks
him to open a link, and the approval then lasts the rule's check period. The tailnet policy sets
none, so Tailscale's default of 12 hours applies, and a reboot of the target can end it early, as
`control`'s did on 2026-11-12. So check before asking: run `timeout 20 ssh keepbreath0@<host> true`
without `BatchMode`, which hides the link. If it returns, the approval is current and no desk
check is needed. If it prints a `login.tailscale.com` link instead, the approval has run out and
the desk check comes first.

If he isn't there, a command that prompts hangs and then times out, and the failure looks like
the server or the network is down. So before such a command:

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

**Tailscale SSH is in check mode**, so once an approval has run out, the next connection to
`hub`, `vaultserv`, `control` or `engineserv` waits for a browser approval. Ansible hides SSH's
output, so an unapproved check looks like a hang. Run the 20-second check above before an Ansible
run. If it printed a link, have it approved once he has confirmed he is at the desk, then run.
