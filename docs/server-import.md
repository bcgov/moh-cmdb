# Server import pipeline

A server agent exports server details to CSV. A Lambda applies the file to CMDBuild through its REST API
and writes a report of exactly what changed to S3 `reports/`. Terraform is in `Infrastructure/server-import.tf`; the Lambda
code is in `lambda/cmdb_engine/`. It is **off by default** (`import_enabled = false`).

```text
agent --> S3 inbound/*.csv --event--> Lambda (App subnets) --HTTP 8080--> Tomcat on the CMDB EC2
                                          |--> Secrets Manager  CMDB_IMPORT_API (limited API user)
                                          '--> report to S3 reports/; file moved to processed/
```

## Behaviour
- Matches each row by `hostname` across PhysicalServer, VirtualServer and Cloud.
- Updates only the fields that changed; creates unknown servers (new ones need `server_type`); never deletes.
- Blank cells never erase data. A bad row is reported as an error and the rest of the file continues.
- No automatic retries: a crash writes a FAILED report to `reports/` and leaves the file in `inbound/`.
- Writable columns: `hostname, server_type, fqdn, os, cpu_count, cpu_type, ram_gb, serial_number, install_date, vlan`.
  Owner, status, support teams, backup and patching stay manual.

## Network
The Lambda calls Tomcat directly on the instance's private IP (`http://<ec2-ip>:8080/cmdbuild<Env>/...`).
It does not use CloudFront, API Gateway or the shared ALB. Terraform adds:
- a Lambda security group, and one **ingress rule on the shared `App` group** for port 8080 from it;
- a Secrets Manager **interface endpoint** (the VPC has only S3/DynamoDB gateway endpoints).
  Set `import_create_vpc_endpoints = false` if the platform team already provides them.

## Before enabling
1. Create a CMDBuild user with read/write on the three server classes only (not `admin`).
2. Set `import_enabled = true`. (Email via SES is not wired in the Terraform; the engine can still email if
   `REPORT_SENDER`/`REPORT_RECIPIENTS` are added later.)
3. Deploy with the AWS Deploy workflow (plan first), then store the real login:
   `aws secretsmanager put-secret-value --secret-id CMDB_IMPORT_API --secret-string '{"username":"...","password":"..."}'`
4. Test: `aws s3 cp servers.csv s3://<account-id>-cmdb-server-import/inbound/` and check `reports/` in the bucket and the
   `/aws/lambda/cmdb-test-server-import` log group.

## Not included yet
SES email; SFTP (AWS Transfer Family) for the agent; IP addresses (separate `IPAddress` class); an OS alias table.
