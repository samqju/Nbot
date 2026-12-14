# Controlled VPS upgrade and rollback

This procedure promotes a previously tested source archive without deleting the current
installation, configuration, or SQLite database.

## Preconditions

- The repaired commit has passed CI and the VPS validation suite.
- The existing production service is the systemd unit `nbot.service`.
- The configured file is `/etc/nbot/config.toml`.
- The evidence database is outside `/opt/nbot` (the standard path is
  `/var/lib/nbot/nbot.sqlite3`).
- Run the upgrade as root or through sudo.

## Stage the tested commit

Download and extract the exact approved commit archive, then run the script from
that extracted source tree:

```bash
COMMIT=<approved-immutable-commit-sha>
mkdir -p /tmp/nbot-release
curl -fL "https://codeload.github.com/samqju/Nbot/tar.gz/$COMMIT" -o /tmp/nbot-release.tar.gz
tar -xzf /tmp/nbot-release.tar.gz --strip-components=1 -C /tmp/nbot-release
sudo bash /tmp/nbot-release/deploy/upgrade.sh /tmp/nbot-release
```

The script tests the candidate in a separate directory, verifies public-data connectivity,
stops the service, creates and verifies an online SQLite backup including the evidence
hash chain, runs offline preflight, preserves the old installation and systemd unit files,
and promotes the candidate. Because Python virtual environments are not generally
relocatable, it refreshes the venv at the final `/opt/nbot` path and reinstalls the package
before the final post-promotion preflight.

**It deliberately leaves `nbot.service` stopped and disabled.** It does not place orders.

## Explicit start after reviewing staged preflight

```bash
sudo systemctl enable --now nbot.service nbot-healthcheck.timer nbot-backup.timer
sudo systemctl status nbot.service --no-pager
sudo journalctl -u nbot.service -n 100 --no-pager
```

## Rollback

Use the exact rollback and unit-backup paths printed by the upgrade script:

```bash
sudo bash /opt/nbot/deploy/rollback.sh /opt/nbot-rollback-TIMESTAMP /var/backups/nbot/units-TIMESTAMP
```

Rollback restores the previous code and systemd unit files and leaves the service stopped.
It does not overwrite or automatically restore the database. A verified pre-upgrade
SQLite backup is retained under `/var/backups/nbot/`; database restoration, if ever
needed, must use Nbot's restore-to-a-new-path workflow.

Do not delete rollback directories or verified backups until the new installation has
passed its observation period.
