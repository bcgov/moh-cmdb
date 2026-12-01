data "aws_iam_policy_document" "ec2_assume_role_policy" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

# EC2 instance role: Session Manager access and read access to the tomcat bucket
resource "aws_iam_role" "cmdb_ec2" {
  name               = "${var.application}-${var.target_env}-ec2-role"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume_role_policy.json
}

resource "aws_iam_role_policy_attachment" "cmdb_ec2_ssm" {
  role       = aws_iam_role.cmdb_ec2.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# Lets the CloudWatch agent on the server send disk and memory metrics (see the
# ec2_disk_used and ec2_memory_used alarms in cloudwatch-alarms.tf).
resource "aws_iam_role_policy_attachment" "cmdb_ec2_cloudwatch_agent" {
  role       = aws_iam_role.cmdb_ec2.name
  policy_arn = "arn:aws:iam::aws:policy/CloudWatchAgentServerPolicy"
}

resource "aws_iam_role_policy" "cmdb_ec2_tomcat_bucket" {
  name = "tomcat-bucket-read"
  role = aws_iam_role.cmdb_ec2.id

  policy = jsonencode(
    {
      "Version" : "2012-10-17",
      "Statement" : [
        {
          "Effect" : "Allow",
          "Action" : "s3:ListBucket",
          "Resource" : aws_s3_bucket.tomcat.arn
        },
        {
          "Effect" : "Allow",
          "Action" : "s3:GetObject",
          "Resource" : "${aws_s3_bucket.tomcat.arn}/*"
        }
      ]
    }
  )
}

resource "aws_iam_instance_profile" "cmdb_ec2" {
  name = "${var.application}-${var.target_env}-ec2-profile"
  role = aws_iam_role.cmdb_ec2.name
}

data "aws_iam_policy_document" "dlm_assume_role_policy" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["dlm.amazonaws.com"]
    }
  }
}

# Data Lifecycle Manager role: create and expire the EC2 instance's daily EBS snapshots
resource "aws_iam_role" "cmdb_dlm" {
  name               = "${var.application}-${var.target_env}-dlm-role"
  assume_role_policy = data.aws_iam_policy_document.dlm_assume_role_policy.json
}

resource "aws_iam_role_policy_attachment" "cmdb_dlm" {
  role       = aws_iam_role.cmdb_dlm.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSDataLifecycleManagerServiceRole"
}

# The root volume is encrypted, so DLM needs the volume's KMS key. Scoped to calls
# made through EC2/EBS so it works with either aws/ebs or a landing zone key.
resource "aws_iam_role_policy" "cmdb_dlm_kms" {
  name = "ebs-snapshot-kms"
  role = aws_iam_role.cmdb_dlm.id

  policy = jsonencode(
    {
      "Version" : "2012-10-17",
      "Statement" : [
        {
          "Effect" : "Allow",
          "Action" : [
            "kms:CreateGrant",
            "kms:Encrypt",
            "kms:Decrypt",
            "kms:ReEncrypt*",
            "kms:GenerateDataKey*",
            "kms:DescribeKey"
          ],
          "Resource" : "*",
          "Condition" : {
            "StringEquals" : {
              "kms:ViaService" : "ec2.${var.aws_region}.amazonaws.com"
            }
          }
        }
      ]
    }
  )
}

data "aws_iam_policy_document" "ssm_maintenance_window_assume_role_policy" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ssm.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

# Maintenance window role: lets the nightly patching window (patching.tf) send the
# patch command to the instance. The accounts don't have the Systems Manager
# service-linked role that a window falls back on without one.
resource "aws_iam_role" "cmdb_patching_window" {
  name               = "${var.application}-${var.target_env}-patching-window-role"
  assume_role_policy = data.aws_iam_policy_document.ssm_maintenance_window_assume_role_policy.json
}

resource "aws_iam_role_policy_attachment" "cmdb_patching_window" {
  role       = aws_iam_role.cmdb_patching_window.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonSSMMaintenanceWindowRole"
}

# Nightly patching (patching.tf): the pre-patch hook checks tonight's EBS snapshot,
# and Run Command writes the patch output to CloudWatch Logs.
resource "aws_iam_role_policy" "cmdb_ec2_patching" {
  name = "patching"
  role = aws_iam_role.cmdb_ec2.id

  policy = jsonencode(
    {
      "Version" : "2012-10-17",
      "Statement" : [
        {
          "Effect" : "Allow",
          "Action" : "ec2:DescribeSnapshots",
          "Resource" : "*"
        },
        {
          "Effect" : "Allow",
          "Action" : "logs:DescribeLogGroups",
          "Resource" : "*"
        },
        {
          "Effect" : "Allow",
          "Action" : [
            "logs:CreateLogStream",
            "logs:DescribeLogStreams",
            "logs:PutLogEvents"
          ],
          "Resource" : "${aws_cloudwatch_log_group.patching.arn}:*"
        }
      ]
    }
  )
}
