# Sign-in without Cognito (Cognito isn't on LocalStack's Hobby plan):
#   Secrets Manager holds the users (salted password hashes + groups)
#   KMS holds the key that signs and verifies login tokens

locals {
  usernames = toset(concat(["admin"], var.employee_ids)) # no secrets here, so for_each accepts it
}

resource "random_id" "salt" {
  for_each    = local.usernames
  byte_length = 16
}

resource "aws_secretsmanager_secret" "users" {
  name                    = "shift-notifier/users"
  recovery_window_in_days = 0 # lets a destroyed secret be recreated right away
}

resource "aws_secretsmanager_secret_version" "users" {
  secret_id = aws_secretsmanager_secret.users.id
  secret_string = jsonencode({
    for name in local.usernames : name => {
      salt   = random_id.salt[name].hex
      hash   = sha256("${random_id.salt[name].hex}${name == "admin" ? var.admin_password : var.employee_password}")
      groups = name == "admin" ? ["admins"] : ["employees"]
    }
  })
}

resource "aws_kms_key" "tokens" {
  description              = "Signs and verifies login tokens"
  key_usage                = "SIGN_VERIFY"
  customer_master_key_spec = "RSA_2048"
  deletion_window_in_days  = 7
}
