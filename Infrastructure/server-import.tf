# server-import.tf
#
# Server import pipeline: a server agent drops a CSV in S3 inbound/, a Lambda applies it to
# CMDBuild through its REST API (update existing servers, create new ones, never delete) and
# writes a report to S3 reports/ (and the Lambda log). No email. The Lambda code is in ../lambda/cmdb_engine (standard library + boto3 only).
#
#   agent --(aws s3 cp / SFTP later)--> S3 inbound/ --event--> Lambda --HTTP:8080--> Tomcat on EC2
#                                                                 |--> Secrets Manager (API login)
#                                                                 '--> S3 reports/ (HTML report)
#
# The Lambda runs in the App subnets and calls Tomcat directly on the EC2 private IP, so it does
# not depend on CloudFront, API Gateway or the shared ALB (and does not need internet access).
# Secrets Manager is reached through a VPC interface endpoint created here (the VPC has
# only the S3/DynamoDB gateway endpoints). S3 uses the existing gateway endpoint.

variable "import_enabled" {
  description = "Create the server import pipeline in this environment"
  type        = bool
  default     = false
}

variable "import_allow_create" {
  description = "false = unknown servers are reported but not created"
  type        = bool
  default     = true
}

locals {
  import_count  = var.import_enabled ? 1 : 0
  import_name   = "${var.application}-${var.target_env}-server-import"
  import_bucket = "${data.aws_caller_identity.current.account_id}-${var.application}-server-import"
  # Direct to Tomcat (HTTP 8080); no TLS inside the VPC, same hop the ALB makes.
  import_cmdb_url = "http://${aws_instance.cmdb.private_ip}:${var.app_port}/${local.cmdbuild_webapp}/services/rest/v3"
}

# ---- S3: inbound/ for new exports, processed/ for handled files -----------------------------
resource "aws_s3_bucket" "import" {
  count  = local.import_count
  bucket = local.import_bucket
  tags   = local.common_tags
}

resource "aws_s3_bucket_public_access_block" "import" {
  count                   = local.import_count
  bucket                  = aws_s3_bucket.import[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "import" {
  count  = local.import_count
  bucket = aws_s3_bucket.import[0].id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "import" {
  count  = local.import_count
  bucket = aws_s3_bucket.import[0].id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "import" {
  count  = local.import_count
  bucket = aws_s3_bucket.import[0].id

  rule {
    id     = "expire-processed"
    status = "Enabled"
    filter {
      prefix = "processed/"
    }
    expiration {
      days = 90
    }
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }
  depends_on = [aws_s3_bucket_versioning.import]
}

resource "aws_s3_bucket_notification" "import" {
  count  = local.import_count
  bucket = aws_s3_bucket.import[0].id

  lambda_function {
    lambda_function_arn = aws_lambda_function.import[0].arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "inbound/"
    filter_suffix       = ".csv"
  }
  depends_on = [aws_lambda_permission.import_from_s3]
}

# ---- Secret: the CMDBuild API login (a limited user, NOT admin) -----------------------------
resource "aws_secretsmanager_secret" "import_api" {
  count       = local.import_count
  name        = "CMDB_IMPORT_API"
  description = "CMDBuild API login used by the server import Lambda. Set the real value by hand; Terraform ignores later changes."
  tags        = local.common_tags
}

resource "aws_secretsmanager_secret_version" "import_api" {
  count         = local.import_count
  secret_id     = aws_secretsmanager_secret.import_api[0].id
  secret_string = jsonencode({ username = "CHANGE_ME", password = "CHANGE_ME" })
  lifecycle {
    ignore_changes = [secret_string]
  }
}

# ---- Network ---------------------------------------------------------------------------------
# The Lambda runs in the App subnets and uses the existing App security group. That group already
# allows all traffic from itself ("Allow East/West Communication Inbound") and all outbound, so
# no new security group, ingress rule or VPC endpoint is needed (the org SCP blocks those).
# Outbound AWS API calls (Secrets Manager) go through the VPC's default route to the transit gateway.

# TEMPORARY (step 1 of 2): the old Lambda security group stays until the Lambda has moved to App,
# then it is deleted in the next change (deleting it in the same apply deadlocks on the Lambda ENIs).
resource "aws_security_group" "import" {
  count       = local.import_count
  name        = "${local.import_name}-lambda"
  description = "Server import Lambda: egress to Tomcat 8080 and VPC endpoints 443"
  vpc_id      = data.aws_vpc.main.id
  tags        = merge(local.common_tags, { Name = "${local.import_name}-lambda" })
}

# ---- Lambda ---------------------------------------------------------------------------------
data "archive_file" "import" {
  count       = local.import_count
  type        = "zip"
  source_dir  = "${path.module}/../lambda"
  output_path = "${path.module}/.build/server-import.zip"
  excludes    = ["**/__pycache__/**", "**/*.pyc"]
}

resource "aws_cloudwatch_log_group" "import" {
  count             = local.import_count
  name              = "/aws/lambda/${local.import_name}"
  retention_in_days = 90
  tags              = local.common_tags
}

resource "aws_iam_role" "import" {
  count = local.import_count
  name  = "${local.import_name}-lambda"
  tags  = local.common_tags

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "import_vpc" {
  count      = local.import_count
  role       = aws_iam_role.import[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

resource "aws_iam_role_policy" "import" {
  count = local.import_count
  name  = "server-import"
  role  = aws_iam_role.import[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
        Resource = "${aws_s3_bucket.import[0].arn}/*"
      },
      {
        Effect   = "Allow"
        Action   = "secretsmanager:GetSecretValue"
        Resource = aws_secretsmanager_secret.import_api[0].arn
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.import[0].arn}:*"
      },
    ]
  })
}

resource "aws_lambda_function" "import" {
  count            = local.import_count
  function_name    = local.import_name
  description      = "Applies an exported server CSV to CMDBuild and writes a report to S3"
  role             = aws_iam_role.import[0].arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "cmdb_engine.handler.lambda_handler"
  timeout          = 900
  memory_size      = 256
  filename         = data.archive_file.import[0].output_path
  source_code_hash = data.archive_file.import[0].output_base64sha256
  tags             = local.common_tags

  environment {
    variables = {
      CMDB_URL          = local.import_cmdb_url
      CMDB_SECRET_ARN   = aws_secretsmanager_secret.import_api[0].arn
      REPORTS_PREFIX    = "reports/"
      ALLOW_CREATE      = tostring(var.import_allow_create)
      PROCESSED_PREFIX  = "processed/"
    }
  }

  vpc_config {
    subnet_ids         = data.aws_subnets.app.ids
    security_group_ids = [data.aws_security_group.app.id]
  }

  depends_on = [aws_cloudwatch_log_group.import, aws_iam_role_policy_attachment.import_vpc]
}

# No automatic retries: a failure is logged and reported to S3 instead of silently re-running.
resource "aws_lambda_function_event_invoke_config" "import" {
  count                  = local.import_count
  function_name          = aws_lambda_function.import[0].function_name
  maximum_retry_attempts = 0
}

resource "aws_lambda_permission" "import_from_s3" {
  count          = local.import_count
  statement_id   = "AllowS3Invoke"
  action         = "lambda:InvokeFunction"
  function_name  = aws_lambda_function.import[0].function_name
  principal      = "s3.amazonaws.com"
  source_arn     = aws_s3_bucket.import[0].arn
  source_account = data.aws_caller_identity.current.account_id
}

output "import_bucket" {
  value       = var.import_enabled ? aws_s3_bucket.import[0].bucket : null
  description = "Upload exports to inbound/ in this bucket"
}

output "import_credentials_secret_arn" {
  value       = var.import_enabled ? aws_secretsmanager_secret.import_api[0].arn : null
  description = "Put the CMDBuild API username/password here"
}
