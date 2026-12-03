# Runbook: move Java to a newer major version (example: 17 to 21)

> **Reference only. Read this before you start.**
>
> - The official CMDBuild 4.2 requirements list only **Java 17** and no later version (see
>   [component-upgrade-versions.md](component-upgrade-versions.md)). Java 21 is **outside the vendor's stated support**.
> - CMDBuild 4.2 is **no longer actively maintained**. If Java 21 breaks something, there is no vendor fix to wait for.
> - **The risk is real.** A clean startup does not prove the upgrade works. Do not call it done until every check in
>   [Test CMDBuild](#test-cmdbuild) passes on TEST.
> - Do TEST first. Do not touch PROD until TEST has run on the new Java through at least one nightly patch run.

**Scope:** Java only. CMDBuild (4.2.0), Tomcat (10.1.x), PostgreSQL and the OS stay as they are. Tomcat 10.1 needs
Java 11 or later, so it runs on Java 21 without a Tomcat change. Use the same steps for another major version by
changing `21`.

## What decides which Java Tomcat uses

| Where | Setting | Why it matters |
|---|---|---|
| `/etc/systemd/system/tomcat.service` | `Environment=JAVA_HOME=/usr/lib/jvm/java-17-amazon-corretto` | **This is the one that counts.** Installing Java 21 changes nothing until this points to it. |
| `/u01/tomcat/bin/setenv.sh` | Heap options only (prod: `-Xms2048m -Xmx4096m`) | Does not set `JAVA_HOME`. Keep as is. |
| Nightly patching | Updates whatever Corretto packages are installed | No change needed. It patches 21.0.x the same way as 17.0.x. |

The steps below use a systemd drop-in file instead of editing `tomcat.service`, so rollback is one file deletion.

## Before you start

1. Pick a time outside the nightly patch window (02:00 Vancouver time).
2. Take a manual EBS snapshot of the instance. This is the last-resort rollback point.
3. Open a Session Manager (SSM) session. Record the current state:

   ```bash
   sudo systemctl show tomcat -p Environment
   ps -ef | grep '[c]atalina' | tr ' ' '\n' | grep -E 'java$|-Xm'
   rpm -qa | grep -i corretto
   ls /usr/lib/jvm/
   ```

4. Note the CMDBuild webapp name (`cmdbuild<Env>`, for example `cmdbuildTest`). It is used in the URLs below.

## Steps

1. Install the new Java next to the old one. Do not remove 17 yet.

   ```bash
   sudo dnf install -y java-21-amazon-corretto-headless
   /usr/lib/jvm/java-21-amazon-corretto/bin/java -version
   ```

   The folder `/usr/lib/jvm/java-21-amazon-corretto` must exist and the command must print version 21.

2. Check that the Tomcat options do not use anything Java 21 rejects. Java refuses to start on an unknown option.

   ```bash
   sudo cat /u01/tomcat/bin/setenv.sh
   /usr/lib/jvm/java-21-amazon-corretto/bin/java $(sudo grep -o '\-X[^"]*' /u01/tomcat/bin/setenv.sh) -version
   ```

   If this prints an error about an option, stop and fix `setenv.sh` first. (Test may have no `setenv.sh`; skip then.)

3. Point Tomcat at Java 21 with a drop-in file:

   ```bash
   sudo mkdir -p /etc/systemd/system/tomcat.service.d
   sudo tee /etc/systemd/system/tomcat.service.d/java.conf <<'EOF'
   [Service]
   Environment=JAVA_HOME=/usr/lib/jvm/java-21-amazon-corretto
   EOF
   sudo systemctl daemon-reload
   sudo systemctl show tomcat -p Environment
   ```

   The output must show `java-21-amazon-corretto` as the **last** `JAVA_HOME`.

4. Restart Tomcat and wait for CMDBuild to finish starting:

   ```bash
   sudo systemctl restart tomcat
   until curl -s http://localhost:8080/<webapp>/services/rest/v3/boot/status | grep -q READY; do sleep 10; done; echo READY
   ```

   Use the app port from `Terraform/<env>/terragrunt.hcl` if it is not 8080. If it is not READY after about 10 minutes,
   go to [Rollback](#rollback).

5. Confirm Tomcat really runs on 21 (a missed step 3 leaves it on 17):

   ```bash
   ps -ef | grep '[c]atalina' | tr ' ' '\n' | grep 'java$'
   grep -m1 'JVM Version' /u01/tomcat/logs/catalina.out
   ```

   Both must show Java 21 (`/usr/lib/jvm/java-21-amazon-corretto/bin/java`, `JVM Version ... 21`).

## Check the logs

Check the logs at startup, and again while doing the tests below.

```bash
sudo grep -iE 'UnsupportedClassVersionError|InaccessibleObjectException|IllegalAccessError|NoSuchMethodError|NoClassDefFoundError|ClassNotFoundException|OutOfMemoryError|SEVERE' /u01/tomcat/logs/catalina.out | tail -50
sudo ls -lt /u01/tomcat/logs | head
```

Also read the CMDBuild log in the same folder. Any error that was not there on Java 17 is a finding: write it down,
and decide whether it blocks the upgrade. Compare against the startup log you saved before the change if you have one.

## Test CMDBuild

A passing startup alone is not enough. Keep the logs open while testing. Not every item below may be in use on
this system. Ask the application owner which features are used, run **every one that is**, and note the ones you skip
and why. Every test you run must pass. The first four rows (startup, login, read data, write data) apply to everyone.

| Area | Check |
|---|---|
| Startup | `boot/status` reports READY, no new errors in `catalina.out` or the CMDBuild log |
| Login | "Login with Oauth2" (Keycloak, IDIR MFA) works and lands in the app |
| Read data | Open a few classes (`Application`, `Server`, `AppInstance`); lists and card details load |
| Write data | Create, edit and delete a test card, then check it in the database |
| Search and filters | Run a search and a saved filter |
| Reports | Run each kind of report in use and open the output |
| Data-bus jobs | Run an import and an export (spreadsheet jobs) and compare with the expected result |
| Scheduled jobs | Check that scheduled jobs and email notifications still run, if configured |
| Admin UI | Open the admin module, including the OAuth settings page |
| Attachments | Upload and download a file |
| Memory | Watch heap use for a day against the `-Xmx` setting; no `OutOfMemoryError` |
| Patch night | Let one nightly patch run complete. The post-patch hook must report READY and no alarm email is sent |
| Alarms | No new CloudWatch alarms and the ALB target stays healthy |

## Rollback

Use this if startup fails, a test fails, or anything looks wrong afterwards. Java 17 is still installed, so rollback
takes a minute.

```bash
sudo rm /etc/systemd/system/tomcat.service.d/java.conf
sudo systemctl daemon-reload
sudo systemctl restart tomcat
sudo systemctl show tomcat -p Environment
ps -ef | grep '[c]atalina' | tr ' ' '\n' | grep 'java$'
```

`JAVA_HOME` must show `java-17-amazon-corretto` again, and CMDBuild must reach READY. Re-run the login and data
checks above.

If Tomcat still will not start, restore the EBS snapshot. See
[CMDB - Restoring EC2 Instance from Backup](https://hlth.atlassian.net/wiki/spaces/HA/pages/1176043613/CMDB+-+Restoring+EC2+Instance+from+Backup)
on Confluence.

Do not remove Java 17 (`dnf remove`) until the upgrade has been accepted.

## After the upgrade is accepted

- Remove Java 17: `sudo dnf remove -y java-17-amazon-corretto-headless java-17-amazon-corretto` (check
  `rpm -qa | grep -i corretto` first). Otherwise it keeps getting patched for nothing.
- Make a rebuilt instance match: in `Infrastructure/user_data.sh` change the Java install line, the header comment
  ("Java 17") and both `JAVA_HOME` paths (the `export` and the `Environment=` line in the systemd unit) to 21. Until
  this is done, a new instance comes up on Java 17 and the drop-in file is lost.
- If you want the drop-in gone, fold it into `tomcat.service` and delete `java.conf`.
- Update the Java version in these docs (search with `grep -rniE 'java.?17|corretto' docs/`):
  - `docs/component-upgrade-versions.md`: the "What runs today" table, the "Java 17 to a newer major" row (no longer
    "No" once 21 is accepted), and the Corretto 17 end-of-support note.
  - `docs/infrastructure-and-deployment.md`: the summary line and the "Installs Amazon Corretto" line in section 6.
  - `docs/tomcat-upgrade-runbook.md`: "the servers run Java 17".
- Repeat on PROD only after TEST is accepted.

## Sources

- [CMDBuild documentation (system requirements)](https://www.cmdbuild.org/en/documentation)
- [Tomcat 10.1: which version](https://tomcat.apache.org/whichversion.html)
- [Amazon Corretto 21 on Amazon Linux 2023](https://docs.aws.amazon.com/corretto/latest/corretto-21-ug/amazon-linux-install.html)
