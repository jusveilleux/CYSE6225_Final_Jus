# ---------- packages: each folder is zipped on its own ----------

locals {
  zip_excludes = ["**/__pycache__/**", "test_local.py", "*.xlsx"]

  db_env = {
    DB_HOST     = var.db_host
    DB_PORT     = "5432"
    DB_USER     = var.db_user
    DB_PASSWORD = var.db_password
    DB_NAME     = var.db_name
  }

  lambda_assume_role = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

data "archive_file" "employees" {
  type        = "zip"
  source_dir  = "${path.module}/../employees"
  output_path = "${path.module}/build/employees.zip"
  excludes    = local.zip_excludes
}

data "archive_file" "schedule" {
  type        = "zip"
  source_dir  = "${path.module}/../schedule"
  output_path = "${path.module}/build/schedule.zip"
  excludes    = local.zip_excludes
}

data "archive_file" "login" {
  type        = "zip"
  source_dir  = "${path.module}/../login"
  output_path = "${path.module}/build/login.zip"
  excludes    = local.zip_excludes
}

data "archive_file" "portal" {
  type        = "zip"
  source_dir  = "${path.module}/../portal"
  output_path = "${path.module}/build/portal.zip"
  excludes    = local.zip_excludes
}

# ---------- roles: least privilege per job ----------
# LocalStack Hobby doesn't enforce IAM, but these are what AWS would need.

resource "aws_iam_role" "lambda_role" { # upload Lambdas (employees + schedule)
  name               = "upload-lambda-role"
  assume_role_policy = local.lambda_assume_role
}

resource "aws_iam_role_policy" "upload" {
  role = aws_iam_role.lambda_role.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["kms:Verify"], Resource = aws_kms_key.tokens.arn },
      { Effect = "Allow", Action = ["ses:SendEmail"], Resource = "*" },
    ]
  })
}

resource "aws_iam_role" "login_role" {
  name               = "login-lambda-role"
  assume_role_policy = local.lambda_assume_role
}

resource "aws_iam_role_policy" "login" {
  role = aws_iam_role.login_role.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["secretsmanager:GetSecretValue"], Resource = aws_secretsmanager_secret.users.arn },
      { Effect = "Allow", Action = ["kms:Sign"], Resource = aws_kms_key.tokens.arn },
    ]
  })
}

resource "aws_iam_role" "portal_role" {
  name               = "portal-lambda-role"
  assume_role_policy = local.lambda_assume_role
}

resource "aws_iam_role_policy" "portal" {
  role = aws_iam_role.portal_role.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["kms:Verify"], Resource = aws_kms_key.tokens.arn },
    ]
  })
}

# ---------- functions ----------

resource "aws_lambda_function" "employees" {
  function_name    = "employees-ingest"
  role             = aws_iam_role.lambda_role.arn
  runtime          = "python3.12"
  handler          = "employee_handler.lambda_handler" # file name . function name
  filename         = data.archive_file.employees.output_path
  source_code_hash = data.archive_file.employees.output_base64sha256 # redeploy when code changes
  timeout          = 30
  memory_size      = 256

  environment {
    variables = merge(local.db_env, {
      TOKEN_KEY_ID = aws_kms_key.tokens.arn
    })
  }
}

resource "aws_lambda_function" "schedule" {
  function_name    = "schedules-ingest"
  role             = aws_iam_role.lambda_role.arn
  runtime          = "python3.12"
  handler          = "schedule_handler.lambda_handler"
  filename         = data.archive_file.schedule.output_path
  source_code_hash = data.archive_file.schedule.output_base64sha256
  timeout          = 60
  memory_size      = 256

  environment {
    variables = merge(local.db_env, {
      TOKEN_KEY_ID = aws_kms_key.tokens.arn
      SENDER_EMAIL = aws_ses_email_identity.sender.email
    })
  }
}

resource "aws_lambda_function" "login" {
  function_name    = "login"
  role             = aws_iam_role.login_role.arn
  runtime          = "python3.12"
  handler          = "login_handler.lambda_handler"
  filename         = data.archive_file.login.output_path
  source_code_hash = data.archive_file.login.output_base64sha256
  timeout          = 30
  memory_size      = 128

  environment {
    variables = {
      TOKEN_KEY_ID  = aws_kms_key.tokens.arn
      USERS_SECRET  = aws_secretsmanager_secret.users.arn
      TOKEN_MINUTES = tostring(var.token_minutes)
    }
  }

  depends_on = [aws_secretsmanager_secret_version.users] # users exist before anyone can sign in
}

resource "aws_lambda_function" "portal" {
  function_name    = "employee-portal"
  role             = aws_iam_role.portal_role.arn
  runtime          = "python3.12"
  handler          = "portal_handler.lambda_handler"
  filename         = data.archive_file.portal.output_path
  source_code_hash = data.archive_file.portal.output_base64sha256
  timeout          = 30
  memory_size      = 128

  environment {
    variables = merge(local.db_env, {
      TOKEN_KEY_ID = aws_kms_key.tokens.arn
    })
  }
}
