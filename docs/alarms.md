# CMDB alarms

What the CMDB alarms are, what an alert email means, what to check, and how to keep the alarms working. The full alarm write-up is
on Confluence (see the child pages listed in [infrastructure-and-deployment.md](infrastructure-and-deployment.md)). This file is the
short version for whoever looks after the system day to day.

## How alerts reach you

```
CloudWatch alarms ──────────────────────────┐
                                            ├─► SNS topic cmdb-topic ─► email (alert_emails)
EventBridge rule (patch run failed) ────────┘
```

- Both environments email `Mid-tier.vic@cgi.com` (set per environment in `Terraform/<env>/terragrunt.hcl`).
- Emails come from `no-reply@sns.amazonaws.com`. Keep that sender allowed in the mailbox, or real alerts are hidden. The orange
  "External sender" banner on these emails is normal.
- **Tell TEST from PROD:** every alarm name ends in `-test` or `-prod`, and the description starts with `[TEST]` or `[PROD]`.
- **Subject lines:** `ALARM: "<alarm name>" in Canada (Central)` when it fires, `OK: "<alarm name>" ...` when it clears.
- A new address stays "Pending confirmation" until someone clicks the AWS confirmation link, and gets nothing until then. Check
  SNS > Topics > `cmdb-topic` > Subscriptions shows **Confirmed**.

## The alarms

| Area | Alarm (`-<env>` at the end) | Fires when | Sends OK email when it clears? |
|---|---|---|---|
| Database | `rds-cpu-utilization-cmdb` | CPU above 70% for 3 minutes | No |
| | `rds-db-connections-cmdb` | 100 or more connections for 10 minutes | No |
| | `rds-disk-queue-depth-cmdb` | More than 10 waiting disk requests for 10 minutes | No |
| | `rds-free-storage-space-cmdb` | Free storage below 2 GiB | No |
| Server | `ec2-cpu-utilization-cmdb` | CPU 80% or more for 10 minutes | No |
| | `ec2-status-check-failed-cmdb` | AWS instance or hardware check fails for 2 minutes. Muted on patch nights. | No |
| | `ec2-disk-used-cmdb` | Server disk (`/`) 80% full or more for 15 minutes | **Yes** |
| | `ec2-memory-used-cmdb` | Server memory 90% or more for 15 minutes | **Yes** |
| App | `alb-unhealthy-hosts-cmdb` | Load balancer health check on `/cmdbuild<Env>/` fails for 2 minutes: Tomcat or CMDBuild is down or not answering. Muted on patch nights. | No |
| Patching | `cmdb-<env>-patching-failed` (an EventBridge rule, not an alarm) | The nightly patch run ends as Failed, TimedOut or Cancelled | Not applicable |

Notes:

- **Only the disk and memory alarms (`ec2-disk-used`, `ec2-memory-used`) send an "OK" email.** The others email when they fire and say nothing when they clear.
  Check the alarm's state in CloudWatch to see whether it has recovered.
- The server disk is 8 GB. At 80% there is still about 1.6 GB free, so treat the alarm as "look soon", not "outage".

## When an alarm fires: what to check

Open the alarm in CloudWatch (Alarms > All alarms) for its graph and state history. Then:

| Alarm | First checks |
|---|---|
| `ec2-disk-used` | Connect with Session Manager. `df -h /` shows how full. `sudo du -sh /u01/* /var/log` shows what grew. Tomcat logs are in `/u01/tomcat/logs`: `sudo du -sh /u01/tomcat/logs/* \| sort -h`. Old logs and package caches are the usual cause. Do not delete anything under `/u01/tomcat` that you cannot identify. |
| `ec2-memory-used` | `free -h`, and `ps aux --sort=-%mem \| head` to see what uses it. Tomcat is the main user. The server has no swap, so sustained high memory can end in the system killing Tomcat. Restart Tomcat (`sudo systemctl restart tomcat`) only after telling users: CMDB is unavailable for a few minutes. |
| `ec2-cpu-utilization` | Look at the CPU graph. A short spike during patching or a large import is normal. If it stays high, check `top` on the server and CMDBuild activity. |
| `ec2-status-check-failed` | AWS reports the instance or hardware as unhealthy. Check EC2 > Status checks. If it does not recover, reboot or restore from a snapshot (see "CMDB - Restoring EC2 Instance from Backup" on Confluence). |
| `alb-unhealthy-hosts` | CMDB is not answering. On the server: `systemctl status tomcat` and `journalctl -u tomcat -b`. Check the target group health in EC2 > Target groups. |
| `rds-free-storage-space` | The database disk is nearly full. Storage can be increased but never decreased (`db_allocated_storage` in `Terraform/<env>/terragrunt.hcl`, through AWS Deploy). Check what is growing first. |
| `rds-cpu-utilization`, `rds-db-connections`, `rds-disk-queue-depth` | Check the RDS metrics in CloudWatch and what changed (an import, a report, many users). A database restart or change in PROD's maintenance window (Monday 00:00 to 03:00 UTC) can trip these briefly. |
| Patching failed email | See the troubleshooting table in the patching section of the Confluence developer guide. The run output is in the CloudWatch Logs group `/cmdb/<env>/patching` (kept 30 days). |

## Patch nights

The nightly patch run starts at 02:00 Vancouver time on both environments. When patches are installed, Tomcat is stopped and the
server may reboot, which would trip `alb-unhealthy-hosts` and `ec2-status-check-failed`. A CloudWatch mute rule
(`cmdb-<env>-patch-night`) silences the emails of those two alarms from 02:00 for 1 hour. Everything else stays live, including the
patching-failed email.

- The alarms still evaluate during the mute. One still in ALARM when the mute ends sends its email then.
- A manual patch run outside 02:00 is **not** muted and can send alarm emails. Tell the team first.
- Successful patch runs send no email. Only failures do.

## Keeping the disk and memory alarms working

Disk and memory can only be seen from inside the server, so those two alarms depend on the **CloudWatch agent** installed on each
EC2 instance. This is the one part of the alarm setup that is **not** in Terraform for existing servers: it was installed by hand.

- **If the agent stops, the alarms go quiet instead of firing.** They are set to treat missing data as "not breaching" so the
  reboot on patch nights does not trip them. The symptom is the metrics disappearing, not an alarm.
- **Check it is alive:** in CloudWatch > Metrics (shown as "Classic metrics" in some console versions) > `CWAgent`, the metrics
  `disk_used_percent` and `mem_used_percent` should have recent data points for the instance. On the server:
  `sudo /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a status` should say `running`.
- **If it is stopped:** `sudo systemctl restart amazon-cloudwatch-agent`, then check again. Agent log:
  `/opt/aws/amazon-cloudwatch-agent/logs/amazon-cloudwatch-agent.log`.
- **After a reboot or patching** it starts again by itself (it runs as a system service).
- **Config file:** `/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json` reports disk used % for `/` and memory used %.
- **A rebuilt or replaced server:** `user_data.sh` installs the agent on first boot, but a failure there is only logged and does not
  stop Tomcat. After any rebuild, confirm the agent is running and the metrics appear. If not, install it by hand
  (`sudo dnf install -y amazon-cloudwatch-agent`, write the config above, then run `amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 -c file:<config path> -s`).
- The agent's permission comes from the policy `CloudWatchAgentServerPolicy` on the EC2 role, managed in `Infrastructure/roles.tf`.

## Changing the alarms

Alarms, recipients and the mute are all Terraform. Change the code and deploy with the **AWS Deploy** workflow (`plan_only` ticked
first, check the plan, then apply). See [infrastructure-and-deployment.md](infrastructure-and-deployment.md).

| To change | Edit |
|---|---|
| An alarm's threshold or period | `Infrastructure/cloudwatch-alarms.tf` |
| Who gets emails | `alert_emails` in `Terraform/<env>/terragrunt.hcl` (new addresses must confirm) |
| Patch window or mute time and length | `patch_window_schedule`, `patch_mute_schedule`, `patch_mute_duration` in `Infrastructure/variables.tf`. Keep the mute start equal to the window start. |
| The agent's permission | `Infrastructure/roles.tf` |

The disk and memory thresholds are 80% and 90%. If they fire in normal use, look at the normal range in CloudWatch and adjust them.

## Not covered

- Missing patches: nothing alerts when patches are waiting. Only a failed patch run is emailed.
- Application errors in the Tomcat or CMDBuild logs. The logs are files on the server only.
- Errors at the front end (CloudFront and API Gateway). Only the last hop, the load balancer to the server, has an alarm.
- Recovery emails for the alarms other than disk and memory.
