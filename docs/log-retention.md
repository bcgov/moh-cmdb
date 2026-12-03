# Tomcat and CMDBuild log retention

How old Tomcat and CMDBuild logs are cleaned up on the TEST and PROD EC2 instances, and how to check, change or undo it.

Logs live in `/u01/tomcat/logs/` (CMDBuild's archived copies in `archive/`). Cleanup never needs a Tomcat restart.

> **Keep Terraform in sync.** The two rules in this document were applied **by hand** on the existing TEST and PROD servers.
> Any change you make to them on a server must also be made in [`Infrastructure/user_data.sh`](../Infrastructure/user_data.sh),
> or a rebuilt or new instance will come up with different log handling. The reverse also applies: editing `user_data.sh`
> does **not** change an existing server (`ec2.tf` ignores `user_data` changes), so a change needs both. See
> [Keeping new instances consistent](#keeping-new-instances-consistent).

## What cleans up what

| Log | Cleaned by | What is kept |
|---|---|---|
| `cmdbuild<Env>.log`, `_job`, `_req`, `_sys` | CMDBuild (`conf/cmdbuild<Env>/logback.xml`) | New file daily or at 100 MB, gzipped into `archive/`, kept 90 days, each log type's archive capped at 500 MB |
| `cmdbuild<Env>_sql.log` | CMDBuild | Live file up to 100 MB plus one archived copy (it overwrites itself) |
| `cmdbuild<Env>_ddl.log` | CMDBuild | 10 numbered files |
| `catalina.*.log`, `localhost.*.log`, manager logs | Tomcat (`conf/logging.properties`, `maxDays = 90`) | 90 days |
| `catalina.out` | **Rule 1**: `logrotate` | Rotated daily, last 14 kept, compressed, named `catalina.out-YYYY-MM-DD.gz` (the date it was rotated), next to the live file, not in `archive/` |
| `localhost_access_log.*.txt` | **Rule 2**: systemd timer | 90 days (a file is deleted once it is 91 or more days old) |

The CMDBuild rows come from the `logback.xml` that CMDBuild keeps on the server (`conf/cmdbuild<Env>/logback.xml`, settings
`CM_LOG_FILE_SIZE_MAX`, `CM_LOG_ARCHIVE_SIZE_MAX`, `CM_LOG_RETENTION_PERIOD`). The cap is per log type because each log type has its own
logback rolling policy, and logback's `totalSizeCap` applies to one policy's archive files.

`<Env>` is `Test` or `Prod`. Only `catalina.out` and the access logs had no cleanup before; Rules 1 and 2 cover them. Do not point
`logrotate` at the other logs, or two tools will fight over the same files.

## The two rules

### Rule 1: `catalina.out` (`logrotate`)

`/etc/logrotate.d/tomcat`:

```
/u01/tomcat/logs/catalina.out {
    daily
    rotate 14
    compress
    copytruncate
    dateext
    dateformat -%Y-%m-%d
    missingok
    notifempty
    su tomcat tomcat
}
```

- `copytruncate` copies the file and then empties it, so Tomcat keeps writing to the same file and does not restart. A few lines
  written during the copy can be lost.
- `su tomcat tomcat` is required. `/u01/tomcat/logs` is group-writable on PROD, and without this line `logrotate` skips the
  file with an "insecure permissions" error.
- `logrotate` runs daily at 00:00 UTC from the system's `logrotate.timer`.

### Rule 2: access logs (systemd timer)

Tomcat already writes one dated file per day, so they only need old ones deleted. `logrotate` cannot do that safely: a rule with
`rotate 0` would delete every matching file each day. A plain `find` on a timer does exactly one job.

`/etc/systemd/system/tomcat-access-log-cleanup.service`:

```
[Unit]
Description=Delete Tomcat access logs older than 90 days

[Service]
Type=oneshot
ExecStart=/usr/bin/find /u01/tomcat/logs -maxdepth 1 -name 'localhost_access_log.*.txt' -mtime +90 -delete
```

`/etc/systemd/system/tomcat-access-log-cleanup.timer`:

```
[Unit]
Description=Daily cleanup of old Tomcat access logs

[Timer]
OnCalendar=daily
Persistent=true

[Install]
WantedBy=timers.target
```

A systemd timer is used because `cron` is not installed on these servers.

## Routine checks (read-only)

```bash
# Did the jobs run? (both timers run at 00:00 UTC)
systemctl list-timers | grep -E "logrotate|tomcat-access"
sudo journalctl -u logrotate.service -u tomcat-access-log-cleanup.service --since "yesterday" --no-pager   # "Finished", no errors
sudo grep catalina /var/lib/logrotate/logrotate.status         # date of the last catalina.out rotation
sudo logrotate -d /etc/logrotate.d/tomcat                      # config check, no errors (-d changes nothing)

# catalina.out copies
sudo sh -c 'ls -lh /u01/tomcat/logs/catalina.out*'             # live file plus dated .gz copies
sudo sh -c 'ls /u01/tomcat/logs/catalina.out-*.gz | wc -l'     # never more than 14

# Access logs
sudo find /u01/tomcat/logs -maxdepth 1 -name 'localhost_access_log.*.txt' | wc -l      # file count
sudo find /u01/tomcat/logs -maxdepth 1 -name 'localhost_access_log.*.txt' -mtime +90   # prints nothing when cleanup works

# Disk and size
df -h /u01                                                     # free space
sudo du -sh /u01/tomcat/logs                                   # total log size
sudo sh -c 'ls -lhS /u01/tomcat/logs | head -10'               # largest files first

systemctl is-active tomcat                                     # active (rotation never restarts it)
```

Use `sudo sh -c '...'` or `sudo find` for anything with a `*`: your normal login cannot read `/u01/tomcat/logs`, so it cannot expand
the wildcard before `sudo` runs.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `catalina.out` keeps growing, no dated `.gz` copies | `logrotate` skipped it, or it has not had a second night yet | Run `sudo logrotate -d /etc/logrotate.d/tomcat`. "Insecure permissions" means the `su tomcat tomcat` line is missing. A first-time log is only recorded on its first run |
| Access logs older than 90 days are still there | Timer not enabled, or files are not yet 91 days old | `systemctl is-enabled tomcat-access-log-cleanup.timer`, then check the service status |
| Disk filling up | One log growing | `sudo du -sh /u01/tomcat/logs/* \| sort -h`. `_sql.log` can reach 100 MB and `catalina.out` grows between rotations; both are expected |
| Rotated log is missing a few lines | `copytruncate` | Expected, not a fault |
| `systemctl status` of a cleanup job shows `inactive (dead)` with no run details | systemd forgets finished one-shot jobs | Use the `journalctl` command above; `logrotate.status` and the dated `.gz` also prove it ran |
| Live `catalina.out` is not empty right after rotation | Tomcat keeps writing to it | Normal. Only a quiet server ends up with a small or empty file |

Do not run `sudo logrotate -f` without `-d` unless you mean it: it really rotates the file, and a second forced run on the same day
would try to reuse the same dated name.

## Changing or removing the rules

| To change | Edit | Then |
|---|---|---|
| Number of `catalina.out` copies kept | `rotate 14` in `/etc/logrotate.d/tomcat` | `sudo logrotate -d /etc/logrotate.d/tomcat` to check |
| How long access logs are kept | `-mtime +90` in the service file | `sudo systemctl daemon-reload` |

To remove both rules:

```bash
sudo rm /etc/logrotate.d/tomcat
sudo systemctl disable --now tomcat-access-log-cleanup.timer
sudo rm /etc/systemd/system/tomcat-access-log-cleanup.{service,timer}
sudo systemctl daemon-reload
```

Do the same change on **both** TEST and PROD, then in Terraform (next section).

## Keeping new instances consistent

`Infrastructure/user_data.sh` runs once, as root, when an instance is first created. It contains the same three files
(`/etc/logrotate.d/tomcat` and the two systemd unit files), followed by `systemctl daemon-reload` and
`systemctl enable --now tomcat-access-log-cleanup.timer`.

- **Existing servers do not pick up `user_data.sh` changes.** `ec2.tf` has `ignore_changes = [ami, user_data]`, so editing the
  script never shows in a plan and never touches TEST or PROD. A change is always a **manual step on each server plus a code
  change**.
- Whenever you change a rule on a server, update `user_data.sh` in the same pull request, and tell the team which
  environments you changed by hand.
- The script is rendered by `templatefile()`. Avoid `${...}` and `%{...}` inside the rule text; the existing rules need no escaping.
