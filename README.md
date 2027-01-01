# vps1-provisioning

Provisioning for `vps1.markmeijerman.nl`.

    make provision-prod

Requires the vault password for `group_vars/production/*_secure.yml`.


## Vault

The password lives in one file outside the repository:

    install -m 600 /dev/null ~/.ansible/vault-pass-vps1
    # then put the password in it, on one line

`make provision-prod` uses that file when it exists and falls back to
`--ask-vault-pass` when it does not, so a machine without it still works. The
test suite and the CI checks never need it. Nothing in this repository may ever
contain the password itself: it decrypts the DKIM key and the database
credentials.

Extra arguments go through untouched:

    make provision-prod ARGS="--limit vps1 -vv"
    make provision-prod-dry        # reports changes, changes nothing


## Speed

Every run prints its slowest tasks when it ends (`profile_tasks` in
`ansible.cfg`). Read that list before optimising anything.

A full run went from 365s to 154s. What that took, so nobody re-does it:

- **SSH multiplexing.** One connection for the whole play instead of one per
  task; there are 245 of them.
- **Fact caching.** Cached for 30 minutes in `.ansible/facts`, so a second run in
  that window skips both fact gathers.
- **No `stat` on a 2 GB file.** The module hashes the file to report a checksum
  by default, and `/swapfile` takes eight seconds to hash. `get_checksum: false`
  where nothing reads the checksum.
- **The firewall is applied only where it differs.** Every `ufw` call that
  changes the ruleset rewrites the whole iptables set, and the
  `community.general.ufw` module runs four extra subprocesses per rule, so five
  unchanged rules cost 13 seconds and reloaded the firewall for a no-op.
- **The vim alternatives are one shell run**, not eight module calls that mostly
  change nothing.
- **One deb.sury.org source.** `f500.php8` used to add an unsigned second one
  after `php_sury_repo` had cleaned up, so apt read the repository twice and
  warned on every call.
- **`f500.debian` runs once.** It was listed twice in `playbook.yml`.
- **`cache_valid_time` on every apt task**, and one apt call where a role used to
  make three.
- **One call to remove the anonymous database users**, not one per host entry.

Checks that need no vault, and no host:

    make lint            # ansible-lint, our own files only
    make syntax-check    # parse the playbook


## What this box runs

| Piece | Role | Notes |
|---|---|---|
| Static and PHP sites | `f500.nginx`, `f500.php8`, `webserver` | vhosts from `group_vars/production/main.yml` and `websites.yml` |
| MariaDB | `HanXHX.mysql` | |
| Docker | `install_docker` | Docker Engine + compose v2 from Docker's repository |
| Bakmark staging | `install_docker` + `webserver` | container on `127.0.0.1:8090`, nginx in front |
| Private checklist | `private_checklist` | `prive.markmeijerman.nl` only on WireGuard `wg0` (`10.8.0.1:443`), DNS `10.8.0.1` |

Every role is in `roles/`. Nothing is installed from Galaxy except collections,
so `ansible.cfg` has no `roles-galaxy/` on its `roles_path` and there is nothing
to shadow what this repository owns.


## Roles we own

All of them. `roles/*` used to be either ours or downloaded from Galaxy, and
almost every downloaded role needed a change the published version does not
have — so every role lives here now, and `meta/main.yml` records the version
each came from. `make update-collections` installs collections and nothing else.

Four of them need reading before they are edited:

- `HanXHX.mysql` is MariaDB on a single node. The galera and replication
  branches were removed, along with the defaults only they used; the config
  templates and the databases/users path are unchanged.
- `geerlingguy.certbot` keeps its snap, source and standalone paths, but this
  box uses the package plus the webroot method. `certbot_auto_renew` is off:
  `lets_encrypt` runs its own renewal hook.
- `f500.ufw` applies the rules with a shell script that asks `ufw --dry-run`
  first, instead of the `ufw` module per rule. It is the only role here that can
  lock you out of the box, so run it on its own if you change it.
- `f500.php8` deliberately does **not** add the deb.sury.org repository:
  `php_sury_repo` owns that, with a signed-by keyring.


## A new machine

Role order is load-bearing. The first play sets up apt sources (the sury
repository before anything reads the apt cache), then base packages, MariaDB,
nginx, PHP, the deploy account, Docker, mail and logging. The second play adds
the web users, Certbot and the certificates. Changing the order means checking
these dependencies:

- `php_sury_repo` refreshes the apt cache immediately after writing its source.
  As a handler it ran at the end of the play, after `f500.php8` had asked for
  packages that only exist in that repository.
- `deploy_account` runs before `install_docker`: that role adds the account to
  the docker group, creates directories owned by it, and clones the application
  repositories over SSH as it. It is also what puts github.com in
  `known_hosts` and installs the deploy key the clone authenticates with.
- `install_apt_packages` runs before `webserver`, because the web tasks set ACLs.
- `geerlingguy.certbot` installs the package before `lets_encrypt` calls it.

Two things the playbook cannot do for you:

- **DNS has to point at the box already.** `lets_encrypt` stops nginx, requests
  the certificates and starts it again. Without a resolving name the request
  fails and nginx stays down.
- **The control machine needs `~/.ssh/id_ed25519.pub`**, which `webserver`
  installs for the deploy account.

After a rebuild, flush the fact cache: facts are cached for 30 minutes per
inventory name, so a reinstalled box can be provisioned with the old one's:

    make provision-prod ARGS=--flush-cache


## Docker applications

`install_docker` owns the runtime and the directories a container writes to.
The containers themselves are **not** Ansible's job: a deploy replaces them, and
a playbook that also manages them would fight the deploy for the same state.

What the role creates, and why:

- `/var/lib/bakmark-staging`, owned by uid 1000 with mode 0700. The container
  runs as `node` (uid 1000); if Docker created this directory it would be
  root-owned and the first signup would fail on a permission error.
- `/srv/bakmark`, a checkout owned by `deploy`, so the deploy script can
  `git reset --hard` in it without root.
- `deploy` in the `docker` group, so deploys need no password.

One more, for the visit counter in `bakmark/analytics/`: `/var/lib/bakmark-analytics`
owned by uid 1000, and `/var/lib/bakmark-analytics/data` owned by **uid 70** —
Postgres inside that image runs as 70. The stack's env file is *not* here: a
deploy cannot write into a directory owned by the container's uid, so `deploy.sh`
keeps it in the checkout next to the app's own. Its vhost,
`analytics.bakmark.nl`, is an entry in `nginx_server_templates_proxies` like the
other two, so certbot issues the certificate on the same run.

What that means in practice: provisioning creates the directories and the door;
the app's `deploy.sh` writes the env file (once) and runs the stack.

Deploying is the application's own script, run by CI or by hand:

    # from a checkout of the app
    ./deploy.sh

See the `bakmark` repository's README.

## Vakproef

Two instances of one image from `mjmeijerman/project-x`, on the same host,
with their own database, their own subdomain and their own env file. The role
`vakproef` owns the world around them; the image is built and deployed by that
repository's CI, and nothing here clones it, builds it or restarts it.

| | instance 1 | instance 2 |
|---|---|---|
| vhost (customers) | `vakproef.nl`, `www.vakproef.nl` → 301 | `staging.vakproef.nl` |
| vhost (still answering) | `vakproef1.markmeijerman.nl` | `vakproef2.markmeijerman.nl` |
| app port, on loopback | 8095 | 8096 |
| directory | `/opt/vakproef1` | `/opt/vakproef2` |
| env file | `/opt/vakproef1/.env` | `/opt/vakproef2/.env` |
| database | `vakproef1` | `vakproef2` |
| database account | `vakproef1`@`172.%` | `vakproef2`@`172.%` |

The two `.markmeijerman.nl` names are not renamed on the way to the new ones:
both keep their vhost and their upstream for a week after the switch, so nothing
stops answering while DNS and mail settle. `vakproef.nl` is canonical — the
`www.` name 301s to it, and it is the host in `APP_URL`, in the DKIM signature
and in every link the app generates. `SESSION_DOMAIN` is `null` (host-only
cookie) while two names answer for one instance: a cookie scoped to
`.vakproef.nl` is refused by the browser on `vakproef1.markmeijerman.nl`. The
app's `PinInstanceHost` middleware refuses a `Host` it does not own with 400 and
only trusts `APP_URL`'s host by default, so each instance's `.env` carries
`APP_TRUSTED_HOSTS` with its old name until that host is retired; without it the
old hostname answers 400 the moment `APP_URL` moves.

The deploy user is `vakproef`: in the `docker` group, its own SSH key, a docker
login for `ghcr.io` if `vakproef_ghcr_cred` is set in the vault. It owns nothing
but the two directories above.

**Reaching the host.** Both instances and the shared Redis sit on the docker
network `vakproef`, `172.20.0.0/16`. A container on it sees the host as
`host.docker.internal` — measured on this box that is `172.17.0.1`, the docker0
address, not the gateway of the network the container is attached to. Use
`host.docker.internal` and let Docker answer; `172.17.0.1` is the fallback when
a container has no `extra_hosts` entry.

MariaDB listens on every interface because a fresh box has no docker bridge yet
when it starts, so binding to one of them fails the first provision. What keeps
3306 off the internet is the ufw deny rule this role adds — and, second, that
both accounts exist only for hosts in `172.%`, so a login from anywhere else is
refused before a password is checked.

**Memory, agreed and measured.** The box has 1966 MB and, with the other
applications, roughly 700 MB free and 1 GB of its 2 GB swap already in use. So
the budget is a contract, not a hope: **256 MB app + 32 MB nginx per instance,
128 MB shared Redis**, which sums to 704 MB — the caps, not the idle footprint,
which is about 120 MB per instance. The container caps themselves belong to the
compose file in the app repo, because that is what creates those containers;
the Redis cap is set here (`--maxmemory 96mb` inside a 128 MB container, so the
container is the ceiling and Redis starts evicting before it is reached).

**Redis** runs as `vakproef-redis` on that network with no published port at
all — ADR-0010 in the app repo leaves it unauthenticated, so the network is the
only way in. The two instances share it, and each `.env` carries its own
`REDIS_PREFIX` and `HORIZON_PREFIX` (`vakproef1_`, `vakproef2_`), so a cache key
from one customer cannot be read by the other.

The env files are rendered from `group_vars/production/vakproef.yml` and the
two keys and two database credentials in `vakproef_secure.yml`; an edit to
`.env` on the server is overwritten by the next provision.

### Backups

`/usr/local/bin/vakproef-backup` runs nightly from `/etc/cron.d/vakproef-backup`
(02:15 and 02:45). It dumps each database as root over the unix socket, where no
password sits on disk — the app accounts only exist for hosts in `172.%`, so
they cannot be used from the host anyway. It tars the upload volumes out of
`/var/lib/docker/volumes/<volume>/_data`, and prunes anything older than 14
days. Files land in `/var/backups/vakproef/<instance>/`, the log is
`/var/log/vakproef/backup.log`, readable by the `vakproef` user. A volume that
the compose file has not created yet is logged and skipped, not an error.

A backup nobody restored is a hypothesis. The rehearsal restores the newest
dump into `<instance>_rehearsal`, compares the table count with the dump, and
drops it again:

    sudo vakproef-backup --rehearsal vakproef1

It needs root, because the instance's own account may not create a database.


## Adding a site

`group_vars/production/main.yml` holds the redirects,
`group_vars/production/websites.yml` the vhosts. There are three lists:

| List | Template | For |
|---|---|---|
| `nginx_server_templates_redirects` | `redirect.conf.j2` | a domain that just 301s or 302s |
| `nginx_server_templates_proxies` | `proxy-https.conf.j2` | an app on loopback, e.g. a container |
| `nginx_server_templates_static` | `https.conf.j2` | a directory of files another repo pushes into |

`server_templates` is the aggregate, and it is what the nginx and letsencrypt
tasks loop over. A list that is not added to it is silently ignored by both, so
a vhost can exist in config and nowhere else. `group_vars/production/bouwplaatsai.yml`
is a fourth list of that shape (`nginx_server_templates_bouwplaatsai`), added to
the aggregate behind `bouwplaatsai_enabled`.

Two optional keys decide which certificate an entry serves and requests, and
both default to "the first domain of this entry", which is what every entry
below relies on:

| Key | Meaning |
|---|---|
| `cert_name` | the `live/` lineage this vhost's certificate comes from, and the directory the `creates:` guard watches |
| `cert_domains` | the names certbot requests for that entry, `-d a,b,c`; defaults to the entry's own `domains` |

A redirect entry that answers for a name whose certificate another entry owns
sets `cert_name` and nothing else. A pair of entries that must share one
lineage should both carry the same `cert_domains` and the same `cert_name`: the
certificate task skips an entry whose lineage already exists, so whichever entry
runs first issues, and the order in the aggregate does not matter. `redirect_code`
selects 301 (permanent, for a canonical name) or 302 (the default) and
`redirect_to` is the target — nginx expands `$request_uri` itself, so
`https://bouwplaatsai.nl$request_uri` keeps the path.

### No WordPress

There is no WordPress on this box and no code for it: the `webserver` role no
longer installs wp-cli, downloads core, installs plugins or sets upload ACLs,
and `composer.json.j2` / `wordpress-https.conf.j2` are deleted. Removed with it:
`/home/websites/instachicks`, `/home/websites/knorrespondent`, their databases
and accounts, their four vault values, and the `instachick.nl` / `instachicks.nl`
redirect entries. A site that needs PHP goes back to a plain `https.conf.j2`
vhost with a `web_root`; anything that runs its own process goes in the proxies
list.

### Static sites

| Entry | Domains | Directory |
|---|---|---|
| `escape` | `escape.markmeijerman.nl` | `/home/websites/escape` |
| `survivors` | `survivors.markmeijerman.eu` | `/home/websites/survivors` |
| `markmeijerman.nl` | `markmeijerman.nl`, `www.markmeijerman.nl` | `/home/websites/markmeijerman` |
| `markmeijerman.eu` | `markmeijerman.eu`, `www.markmeijerman.eu` | `/home/websites/markmeijerman` |
| `mark.meatproxies.net` | `mark.meatproxies.net` | `/home/websites/markmeijerman` |
| `bouwplaatsai` | `bouwplaatsai.nl`, `www.bouwplaatsai.nl` (+ `aibouwplaatsachterhoek.nl` 301) | `/home/websites/bouwplaatsai` |

The personal site is the two `markmeijerman.*` rows plus the
`mark.meatproxies.net` row: one directory served under five names.
The apex is canonical — `markmeijerman.nl` and `markmeijerman.eu` — and the `www.`
names serve the same files rather than redirecting to it. Do not "fix" that into
a `www.` redirect entry: both `https.conf.j2` and `redirect.conf.j2` take their
certificate from `/etc/letsencrypt/live/<first domain>/`, and there is no
`live/www.markmeijerman.nl` or `live/www.markmeijerman.eu` directory, so a
`www.` entry of its own would fail the certificate lookup. Two entries and not
one with four names for the same kind of reason: `lets_encrypt` skips issuance
when the first domain's `live/` directory already exists, so a combined entry
would reuse `live/markmeijerman.nl` and serve `.eu` with a certificate that does
not carry it. This way nothing is reissued and no name falls out.

Its files come from the `mjmeijerman/markmeijerman` repository, directory `site/`:
plain `index.html` plus `style.css`, no build step, and nothing loaded from any
other origin. They are published into `/home/websites/markmeijerman` the same way
`escaperoom` publishes into `/home/websites/escape` — a `deploy.sh` that rsyncs
`site/` into that directory as `deploy` with `--delete`. **That deploy script does
not exist in `markmeijerman` yet**, so the directory is empty until it is written
and the four names answer 404 meanwhile.

It has its own list because of one trap: the list that `webserver` emptied and
refilled is gone (see below), but a static site must still never share a list
with a site whose directory the box itself owns. The static list gets the
directory and nothing else:

- `webserver` creates `web_root` owned by `deploy`, group `www-data`, mode 0755,
- `lets_encrypt` writes the vhost and issues the certificate like any other,
- the owning repository's `./deploy.sh` rsyncs into it as `deploy` (`--delete`,
  so the box mirrors the build, not a pile of old pages).

Order of operations for a new one: DNS first (certbot stops nginx when it cannot
resolve the name), then `make provision-prod`, then the project's deploy script —
the directory exists but is empty until that first push.

### The AI-course site

`bouwplaatsai.nl` serves the course site from `mjmeijerman/ai-course`, directory
`site/` (plain HTML/CSS, no build), pushed into `/home/websites/bouwplaatsai` by
that repository's own deploy as `deploy`. It is behind one switch —
`bouwplaatsai_enabled` in `group_vars/production/bouwplaatsai.yml` — because a
provision run must not die on certbot for a name whose DNS went away; flip it to
`false` and both vhosts and their certificate request leave the aggregate.

The directory is empty until that first push, and an empty static root with the
shared SPA fallback is a 500 (nginx redirecting to an index.html that is not
there), so this entry carries `try_files_fallback: "$uri/index.html =404"`: 404
before the files arrive, the page after. Publishing, before `ai-course` has a
deploy script of its own (there is no `rsync` on every machine that does this):

    git -C ai-course archive --format=tar 8f60c42 site | tar -x -C /tmp/site --strip-components=1
    rsync -a --delete /tmp/site/ deploy@vps1.markmeijerman.nl:/home/websites/bouwplaatsai/
    # no rsync on this machine: tar over ssh, then fix the group once
    tar -C /tmp/site -cf - . | ssh deploy@vps1.markmeijerman.nl \
        'tar -xf - -C /home/websites/bouwplaatsai --no-same-permissions'
    ssh deploy@vps1.markmeijerman.nl chgrp -R www-data /home/websites/bouwplaatsai

Everything in `site/` is public, including the project README that ships in it,
so nothing else may be added to that directory. `favicon.svg` has to sit at the
root of the webroot: both pages link it by absolute path, and `en/` is a
subdirectory, not a second site.

**`aibouwplaatsachterhoek.nl` 301s to `https://bouwplaatsai.nl` with the same
path and never serves the site itself** — the pages carry
`<link rel="canonical" href="https://bouwplaatsai.nl/">`, and the same content on
two hosts is duplicate content with a canonical that disagrees with the host it
is served from. Do not "fix" that into a second static vhost.

One certificate carries all four names: `bouwplaatsai.nl` requests
`cert_domains: [bouwplaatsai.nl, www.bouwplaatsai.nl, aibouwplaatsachterhoek.nl,
www.aibouwplaatsachterhoek.nl]` into `live/bouwplaatsai.nl`, and the alias entry
points at that lineage with `cert_name: bouwplaatsai.nl`.


### Private checklist (`prive.markmeijerman.nl`)

`private_checklist` prepares the server side of plan B, phase 1. There is no
checklist content in the repository and none on the box: the document root
`/home/websites/prive-checklist` exists but is empty until Mark uploads the
files over ssh/sudo, and until then a request after login answers 403/404.

Access path:

- **WireGuard** — only `wg0`, address `10.8.0.1/24`, UDP 51820. No PostUp or
  PostDown, so the existing ufw/iptables set is untouched; split tunnel means
  clients route only `10.8.0.0/24`. Server key generated on the box at
  `/etc/wireguard/server.key` (0600 root), public key at
  `/etc/wireguard/server.pub`; neither is in the repository. Peer public keys
  are added to `private_checklist_peers` in
  `group_vars/production/private_checklist.yml`; peers without a key are left
  out. Address plan: `mark-debian` 10.8.0.2, `mark-android` 10.8.0.3,
  `mark-windows-pc` 10.8.0.4, `mark-windows-laptop` 10.8.0.5 (each peer's
  AllowedIPs is its own /32).
- **Internal DNS** — `dnsmasq` on `10.8.0.1:53` only (`bind-interfaces`,
  `interface=wg0`, `no-resolv`, `no-hosts`), answering only
  `host-record=prive.markmeijerman.nl,10.8.0.1`. A systemd drop-in makes
  dnsmasq start after `wg-quick@wg0` at boot. Public port 53 stays closed: the
  incoming default is deny, there is no allow rule for 53, and ufw has an
  explicit interface-scoped deny on the public interface. `DNSMASQ_EXCEPT=lo`
  in `/etc/default/dnsmasq` keeps dnsmasq out of the system resolver: the
  package otherwise registers `127.0.0.1` with resolvconf, and this instance
  has no upstream (`no-resolv`) and does not listen on loopback, so that
  record breaks the box's own DNS. The role also removes an existing
  `lo.dnsmasq` resolvconf record.
- **ufw** — adds `51820/udp` (ufw applies rules to IPv4 and IPv6) and
  `allow in on wg0` (all ports on wg0; wg0 only carries peers whose key is in
  `wg0.conf`). No other port is opened.
- **HTTPS** — the vhost listens on `10.8.0.1:443` only, with basic auth
  (`/etc/nginx/.htpasswd-private`, 0640 root:www-data). Four separate logins:
  `mark-debian`, `mark-android`, `mark-windows-pc`, `mark-windows-laptop`, so
  one device can be revoked without touching the others. Their bcrypt hashes
  live vault-encrypted in `group_vars/production/private_checklist_vault.yml`
  (`private_checklist_users`); the plaintext was written once, root-only, to
  `/root/private-checklist-passwords.txt` on the box and is not in the
  repository, logs or reports. Mark can read it with `sudo cat
  /root/private-checklist-passwords.txt`, hand out each device's line and then
  keep or delete the file.
- **Public ports** — port 80 (IPv4 and IPv6) matches this name and serves only
  `/.well-known/acme-challenge/` from `/var/www`, 404 for everything else, no
  redirect and no content. Public 443 has no server block for this name. A
  `default_server` on :443 (snakeoil certificate) returns 404 for unknown
  Server Names, including this one; before that block existed nginx fell back
  to the first :443 vhost (`analytics.bakmark.nl`) and answered 200 with
  another site's page. It has no auth and no private content.

**Setting `mark-debian`'s local login.** From the repository root:

    make set-private-checklist-password
    # or: scripts/private-checklist-set-password

The helper runs locally and interactively (no network, no box access). It
asks twice for the new passphrase with no echo, refuses an empty, shorter
than 16 characters or mismatched entry with a non-zero exit, hashes with
bcrypt cost 12 in memory, decrypts
`group_vars/production/private_checklist_vault.yml` in memory (vault password
from `~/.ansible/vault-pass-vps1`, or `--vault-password-file <path>`), keeps
only `mark-debian` active with the new hash and deactivates the other three
logins by removing them from `private_checklist_users`. The vault file is
written back encrypted and atomically with its mode preserved; no plaintext
temporary file is made and nothing prints the passphrase or a hash. It only
prints which login is active and which ones were deactivated. The role renders
`htpasswd.j2` from the active entries only and asserts that at least one
active login remains, so a deactivated device produces no line at all. No task
writes a plaintext passphrase file to the box (the one-time
`/root/private-checklist-passwords.txt` on the box is from the earlier setup
and is removed later with separate permission).

Run the helper on a branch: the change belongs in the vault file and lands the
normal way (commit without showing secrets, pull request, then a separate
`make provision-prod-dry` and `make provision-prod`), so it survives a
re-provision. The old web passphrases for the four logins stay valid until
that provision runs.

**Certificate: HTTP-01, not DNS-01.** The zone is at mijn.host, certbot on the
box has only the standalone and webroot plugins, and there is no mijn.host API
token, so DNS-01 cannot be automated here. The certificate for
`prive.markmeijerman.nl` is requested once with `certbot certonly --webroot
--webroot-path /var/www` (guarded by `creates:` on
`/etc/letsencrypt/live/prive.markmeijerman.nl/cert.pem`). Automatic renewal
uses the existing `certbot.timer` and deploy hook
`/etc/letsencrypt/renewal-hooks/deploy/01-reload-nginx`; the port-80 block above
is what answers the HTTP-01 challenge. This is a documented deviation from
DNS-01.

**Rollback** (all of it is safe to reverse; the live preparation stays in
place for Mark):

    # vhost + certificate
    sudo rm /etc/nginx/sites-enabled/prive.markmeijerman.nl.conf \
            /etc/nginx/sites-available/prive.markmeijerman.nl.conf
    sudo nginx -t && sudo systemctl reload nginx
    sudo certbot delete --cert-name prive.markmeijerman.nl
    # dnsmasq
    sudo systemctl disable --now dnsmasq
    sudo rm /etc/dnsmasq.d/private-checklist.conf \
            /etc/systemd/system/dnsmasq.service.d/10-private-checklist-wg0.conf
    sudo systemctl daemon-reload
    sudo sed -i '/^DNSMASQ_EXCEPT=lo$/d' /etc/default/dnsmasq
    # WireGuard
    sudo systemctl disable --now wg-quick@wg0
    sudo rm -f /etc/wireguard/wg0.conf /etc/wireguard/server.key /etc/wireguard/server.pub
    # ufw rules the role added
    sudo ufw delete allow 51820/udp
    sudo ufw delete allow in on wg0
    sudo ufw delete deny in on eth0 to any port 53
    # password file and empty docroot
    sudo rm -f /root/private-checklist-passwords.txt /etc/nginx/.htpasswd-private
    sudo rmdir /home/websites/prive-checklist

Then revert the `private_checklist` role, its two group_vars files, the
`playbook.yml` entry and this section in the PR. Note that removing the :443
`default_server` restores the old fallback to `analytics.bakmark.nl` for
unknown names; leave that block in place or replace it deliberately.


## Mail

`mail_server` installs Postfix and OpenDKIM so the application can send through
`127.0.0.1:25`. Per D6 there is no ESP and no relay: the SPF and DKIM signals
are ours.

Postfix listens on every interface because the containers reach it over a
bridge, not loopback: `inet_interfaces = all`, and `mynetworks` is what keeps it
from being an open relay — `127.0.0.0/8`, `[::1]/128` and `172.16.0.0/12`. That
last range covers every docker bridge this box creates (`172.17.0.0/16` for the
default bridge, `172.20.0.0/16` for `vakproef`), so a container relays without
authenticating, and anything outside those ranges is refused. There is no
submission or smtps service: no user authenticates to this box at all.

Every domain in `mail_server_dkim_domains` gets its own key, its own KeyTable
row and its own SigningTable row, because `d=` has to equal the domain in the
`From` header or the signature is unaligned — and a receiver scores an
unaligned signature worse than no signature. Keys are generated once and
**never regenerated**: rotating one means a DNS change plus a window where
signatures fail, so it must not happen because a playbook ran again. Adding a
domain adds a key and leaves the others alone.

### DNS the mail needs

The role prints these at the end of a run. All four are required:

| Record | Value |
|---|---|
| `TXT default._domainkey.news.bakmark.nl` | the content of `/etc/opendkim/keys/news.bakmark.nl/default.txt` |
| `TXT news.bakmark.nl` | `v=spf1 ip4:5.79.100.71 -all` |
| `TXT _dmarc.bakmark.nl` | `v=DMARC1; p=none; rua=mailto:hello@bakmark.nl` |
| `TXT default._domainkey.vakproef1.markmeijerman.nl` | the content of `/etc/opendkim/keys/vakproef1.markmeijerman.nl/default.txt` |
| `TXT default._domainkey.vakproef2.markmeijerman.nl` | the content of `/etc/opendkim/keys/vakproef2.markmeijerman.nl/default.txt` |
| `TXT default._domainkey.vakproef.nl` | the content of `/etc/opendkim/keys/vakproef.nl/default.txt` |
| `TXT vakproef.nl` | `v=spf1 ip4:5.79.100.71 -all` |
| `TXT _dmarc.vakproef.nl` | `v=DMARC1; p=none; rua=mailto:hello@bakmark.nl` |
| `TXT vakproef1.markmeijerman.nl` | `v=spf1 ip4:5.79.100.71 -all` (published as `~all`) |
| `TXT vakproef2.markmeijerman.nl` | `v=spf1 ip4:5.79.100.71 -all` (published as `~all`) |
| `PTR 5.79.100.71` | `mail.bakmark.nl` (LeaseWeb portal) |

DMARC for the two subdomains is not published: `_dmarc.markmeijerman.nl` covers
them, and it carries `sp=quarantine`, so an unaligned message from either name
is quarantined. That is the reason the keys above must exist before the first
real send.

### Who owns CSP

The application sends its own `Content-Security-Policy` and `X-Frame-Options`,
and for `vakproef` the app's header is the only one allowed to arrive: nginx
passes it through and adds its own on top, a browser enforces the **intersection**
of two CSP headers, and the intersection of the app's policy with the default one
loses `unsafe-eval` (Filament and Livewire compile Alpine expressions with
`AsyncFunction`) and `img-src data: blob:` (the SVG icons) — the admin panel
stops loading. Those two vhosts therefore set `headers_drop`
(`Content-Security-Policy`, `X-Frame-Options`) and the proxy adds neither. Other
vhosts keep the defaults; `headers_drop` is per-vhost, not a global switch.

### Where bounces go

`sender_canonical_maps` rewrites the envelope sender, never the `From` header:
`noreply@vakproef.nl` leaves as `bounce@vakproef.nl`, so the DSN lands in a
mailbox a human reads while users still see the sending address and DKIM still
signs the `From` domain. The table is
`/etc/postfix/sender_canonical` (compiled by `postmap` before the reload), built
from `vakproef_instances` plus `vakproef_bounce_address` — a third instance adds
no map line, and two instances sending from one address collapse into one row.
The two `noreply@vakproef<N>.markmeijerman.nl` rows went with the hostnames they
belonged to. `From`-domain rewrites are what would break alignment: never map the
`From` address itself.

Until SPF and DKIM exist, mail leaves correctly signed but unauthenticated:
receiving servers have nothing to check the signature against and treat it as a
cold IP, which is the worst case D6 describes.

### Before the form goes live

Send to a mail-tester.com address and require **≥9/10**, then send to a real
Gmail and Outlook address and check the folder. Both, every time the MTA config
changes.

## Logs

Everything is bounded. That is the whole point: the box had 5 GB of `/var/log`
on a 59 GB disk before any container existed.

| What | Where | Kept |
|---|---|---|
| systemd journal | `journalctl` | 500 MB / 7 days |
| nginx | `/var/log/nginx/*.log` | 14 rotations, compressed, 30 days |
| containers | `docker compose logs` | 10 MB x 3 per container (`daemon.json`) |
| failed logins | `/var/log/btmp` | 4 monthly rotations |
| daily summary | `/var/log/logwatch/yesterday.html` | 14 days |

### Knowing something broke

`/etc/cron.hourly/health-check` writes only when something is wrong:

- disk above 85%
- any of nginx, mariadb, docker, postfix, opendkim not running

It mails `logging_alert_email`. Silence means healthy, so an empty inbox is the
good outcome, not a sign the check stopped running. Verify with:

    sudo run-parts --test /etc/cron.hourly   # is it registered
    sudo /etc/cron.hourly/health-check       # prints only on a problem

Application errors are in the container's own log, which is also what
`deploy.sh` prints when a rollout fails its health check:

    docker compose -f /srv/bakmark-production/docker-compose.yml logs --tail 100 bakmark
