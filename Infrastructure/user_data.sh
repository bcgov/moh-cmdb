#!/bin/bash
# First-boot setup for the CMDB EC2 instance: Java 17, Tomcat 10 in /u01/tomcat as
# the "tomcat" systemd service, and the CMDBuild WAR. ec2.tf renders this file with
# templatefile(). It runs once, as root, when the instance is created; the output
# is in /var/log/cloud-init-output.log.
set -euxo pipefail

sudo yum install -y java-17-amazon-corretto.x86_64
sudo mkdir -p /u01

# Tomcat, unpacked from the tarball in the tomcat S3 bucket. The tomcat user has a
# login shell so admins can "sudo su - tomcat"; its home is /u01/tomcat.
id tomcat >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /u01/tomcat --shell /bin/bash tomcat
aws s3 cp --region ${region} s3://${bucket}/apache-tomcat-${tomcat_version}.tar.gz /tmp/
mkdir -p /u01/tomcat
tar -xzf /tmp/apache-tomcat-${tomcat_version}.tar.gz -C /u01/tomcat --strip-components=1
rm -f /tmp/apache-tomcat-${tomcat_version}.tar.gz

# CMDBuild, served at /${cmdbuild_webapp}. It needs its config files in
# /u01/tomcat/conf/${cmdbuild_webapp}/, added by hand, before it works. A failed
# download doesn't stop Tomcat from being set up.
if ! aws s3 cp --region ${region} s3://${bucket}/${cmdbuild_war} /u01/tomcat/webapps/${cmdbuild_webapp}.war; then
  rm -f /u01/tomcat/webapps/${cmdbuild_webapp}.war
  echo "Could not download s3://${bucket}/${cmdbuild_war}. Deploy CMDBuild by hand." >&2
fi

# Login profile for "sudo su - tomcat".
cat > /u01/tomcat/.bash_profile <<'EOF'
[ -f /etc/bashrc ] && . /etc/bashrc
export JAVA_HOME=/usr/lib/jvm/java-17-amazon-corretto
export CATALINA_HOME=/u01/tomcat
export CATALINA_BASE=/u01/tomcat
echo "Tomcat runs as a service: sudo systemctl start|stop|restart tomcat. Don't use bin/startup.sh or bin/shutdown.sh."
EOF

# Extra Java options (e.g. heap size), only when catalina_opts is set. Tomcat's
# startup.sh reads bin/setenv.sh. Written before the chown below so tomcat owns it.
%{ if catalina_opts != "" ~}
echo 'export CATALINA_OPTS="$CATALINA_OPTS ${catalina_opts}"' > /u01/tomcat/bin/setenv.sh
%{ endif ~}

chown -R tomcat:tomcat /u01/tomcat
# The tomcat group can edit the install too, and new files keep the group. Admins
# join it by hand ("sudo usermod -aG tomcat ssm-user"): the SSM agent only creates
# ssm-user at the first Session Manager login, after this script has run.
chmod -R g+rwX /u01/tomcat
find /u01/tomcat -type d -exec chmod g+s {} +

# The tomcat user may start, stop and restart its own service, and nothing else.
# The rule is checked before it goes in, because a broken sudoers file breaks sudo.
cat > /tmp/tomcat.sudoers <<'EOF'
tomcat ALL=(root) NOPASSWD: /usr/bin/systemctl start tomcat, /usr/bin/systemctl stop tomcat, /usr/bin/systemctl restart tomcat
EOF
visudo -cf /tmp/tomcat.sudoers && install -m 0440 /tmp/tomcat.sudoers /etc/sudoers.d/tomcat
rm -f /tmp/tomcat.sudoers

# Run Tomcat as a service: "systemctl restart tomcat" works, and it starts on every boot.
cat > /etc/systemd/system/tomcat.service <<'EOF'
[Unit]
Description=Apache Tomcat 10 for CMDB
After=network-online.target
Wants=network-online.target

[Service]
Type=forking
User=tomcat
Group=tomcat
Environment=JAVA_HOME=/usr/lib/jvm/java-17-amazon-corretto
Environment=CATALINA_HOME=/u01/tomcat
Environment=CATALINA_BASE=/u01/tomcat
Environment=CATALINA_PID=/u01/tomcat/temp/tomcat.pid
PIDFile=/u01/tomcat/temp/tomcat.pid
ExecStart=/u01/tomcat/bin/startup.sh
ExecStop=/u01/tomcat/bin/shutdown.sh 30 -force
SuccessExitStatus=143
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

# Log retention. catalina.out never rotates by default, and the access log has no cleanup.
# catalina.out: logrotate (it ships with Amazon Linux and runs daily from logrotate.timer).
# "su tomcat tomcat" is needed because the logs folder is group-writable (chmod g+rwX above),
# and logrotate refuses to touch such a folder as root. copytruncate means no Tomcat restart.
cat > /etc/logrotate.d/tomcat <<'EOF'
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
EOF
chmod 644 /etc/logrotate.d/tomcat

# Access logs: Tomcat already writes one dated file a day, so they only need old ones deleted.
# logrotate cannot do that safely, and cron is not installed, so a systemd timer does it.
cat > /etc/systemd/system/tomcat-access-log-cleanup.service <<'EOF'
[Unit]
Description=Delete Tomcat access logs older than 90 days

[Service]
Type=oneshot
ExecStart=/usr/bin/find /u01/tomcat/logs -maxdepth 1 -name 'localhost_access_log.*.txt' -mtime +90 -delete
EOF

cat > /etc/systemd/system/tomcat-access-log-cleanup.timer <<'EOF'
[Unit]
Description=Daily cleanup of old Tomcat access logs

[Timer]
OnCalendar=daily
Persistent=true

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now tomcat
systemctl enable --now tomcat-access-log-cleanup.timer

# CloudWatch agent: reports disk and memory use for the ec2_disk_used and ec2_memory_used
# alarms. This is last on purpose, after Tomcat is running: a failure here only logs a
# message and must never stop the app from coming up. "set -e" does not apply inside a
# function called with "||", so each step checks its own result.
setup_cloudwatch_agent() {
  dnf install -y amazon-cloudwatch-agent || return 1

  cat > /opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json <<'EOF'
{
  "agent": { "metrics_collection_interval": 60 },
  "metrics": {
    "append_dimensions": { "InstanceId": "$${aws:InstanceId}" },
    "metrics_collected": {
      "disk": {
        "measurement": ["used_percent"],
        "resources": ["/"],
        "drop_device": true
      },
      "mem": { "measurement": ["mem_used_percent"] }
    }
  }
}
EOF

  /opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl \
    -a fetch-config -m ec2 -c file:/opt/aws/amazon-cloudwatch-agent/etc/amazon-cloudwatch-agent.json -s || return 1
}
setup_cloudwatch_agent || echo "CloudWatch agent setup failed. Install it by hand (see the alert enhancements plan)." >&2
