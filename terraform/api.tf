resource "aws_api_gateway_rest_api" "api" {
  name               = "schedule-api"
  binary_media_types = ["*/*"] # treat every body as binary (base64 to the Lambda)
}

# ---------- paths ----------

resource "aws_api_gateway_resource" "employees" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_rest_api.api.root_resource_id
  path_part   = "employees"
}

resource "aws_api_gateway_resource" "schedules" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_rest_api.api.root_resource_id
  path_part   = "schedules"
}

resource "aws_api_gateway_resource" "login" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_rest_api.api.root_resource_id
  path_part   = "login"
}

resource "aws_api_gateway_resource" "me" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_rest_api.api.root_resource_id
  path_part   = "me"
}

resource "aws_api_gateway_resource" "me_schedule" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_resource.me.id
  path_part   = "schedule"
}

resource "aws_api_gateway_resource" "me_notifications" {
  rest_api_id = aws_api_gateway_rest_api.api.id
  parent_id   = aws_api_gateway_resource.me.id
  path_part   = "notifications"
}

# ---------- routes ----------
# API Gateway lets every request through ("NONE"); each Lambda checks the
# KMS-signed token itself, since Hobby has no Cognito authorizer.

locals {
  routes = {
    employees = {
      resource_id = aws_api_gateway_resource.employees.id
      method      = "POST"
      invoke_arn  = aws_lambda_function.employees.invoke_arn
    }
    schedules = {
      resource_id = aws_api_gateway_resource.schedules.id
      method      = "POST"
      invoke_arn  = aws_lambda_function.schedule.invoke_arn
    }
    login = {
      resource_id = aws_api_gateway_resource.login.id
      method      = "POST"
      invoke_arn  = aws_lambda_function.login.invoke_arn
    }
    me_schedule = {
      resource_id = aws_api_gateway_resource.me_schedule.id
      method      = "GET"
      invoke_arn  = aws_lambda_function.portal.invoke_arn
    }
    me_notifications = {
      resource_id = aws_api_gateway_resource.me_notifications.id
      method      = "PUT"
      invoke_arn  = aws_lambda_function.portal.invoke_arn
    }
  }

  cors_headers = {
    "Access-Control-Allow-Origin"  = "'*'"
    "Access-Control-Allow-Headers" = "'Content-Type,Authorization'"
    "Access-Control-Allow-Methods" = "'GET,POST,PUT,OPTIONS'"
  }

  api_base_url = "http://localhost:4566/restapis/${aws_api_gateway_rest_api.api.id}/${var.stage_name}/_user_request_"
}

resource "aws_api_gateway_method" "route" {
  for_each      = local.routes
  rest_api_id   = aws_api_gateway_rest_api.api.id
  resource_id   = each.value.resource_id
  http_method   = each.value.method
  authorization = "NONE"
}

# Hand the whole request to the Lambda
resource "aws_api_gateway_integration" "route" {
  for_each                = local.routes
  rest_api_id             = aws_api_gateway_rest_api.api.id
  resource_id             = each.value.resource_id
  http_method             = aws_api_gateway_method.route[each.key].http_method
  type                    = "AWS_PROXY"
  integration_http_method = "POST" # always POST for Lambda, whatever the client used
  uri                     = each.value.invoke_arn
}

# ---------- CORS preflight (OPTIONS) for every route ----------
# The browser asks first; this answers without calling any Lambda.

resource "aws_api_gateway_method" "options" {
  for_each      = local.routes
  rest_api_id   = aws_api_gateway_rest_api.api.id
  resource_id   = each.value.resource_id
  http_method   = "OPTIONS"
  authorization = "NONE"
}

resource "aws_api_gateway_integration" "options" {
  for_each          = local.routes
  rest_api_id       = aws_api_gateway_rest_api.api.id
  resource_id       = each.value.resource_id
  http_method       = aws_api_gateway_method.options[each.key].http_method
  type              = "MOCK"
  content_handling  = "CONVERT_TO_TEXT" # needed because binary_media_types is */*
  request_templates = { "application/json" = "{\"statusCode\": 200}" }
}

resource "aws_api_gateway_method_response" "options" {
  for_each    = local.routes
  rest_api_id = aws_api_gateway_rest_api.api.id
  resource_id = each.value.resource_id
  http_method = aws_api_gateway_method.options[each.key].http_method
  status_code = "200"

  response_models     = { "application/json" = "Empty" }
  response_parameters = { for h in keys(local.cors_headers) : "method.response.header.${h}" => true }
}

resource "aws_api_gateway_integration_response" "options" {
  for_each    = local.routes
  rest_api_id = aws_api_gateway_rest_api.api.id
  resource_id = each.value.resource_id
  http_method = aws_api_gateway_method.options[each.key].http_method
  status_code = aws_api_gateway_method_response.options[each.key].status_code

  response_parameters = { for h, v in local.cors_headers : "method.response.header.${h}" => v }

  depends_on = [aws_api_gateway_integration.options]
}

# Errors API Gateway produces itself (no route, Lambda crash) also need CORS,
# or the browser reports a vague "CORS error" instead of the real status.
resource "aws_api_gateway_gateway_response" "cors_4xx" {
  rest_api_id         = aws_api_gateway_rest_api.api.id
  response_type       = "DEFAULT_4XX"
  response_parameters = { for h, v in local.cors_headers : "gatewayresponse.header.${h}" => v }
}

resource "aws_api_gateway_gateway_response" "cors_5xx" {
  rest_api_id         = aws_api_gateway_rest_api.api.id
  response_type       = "DEFAULT_5XX"
  response_parameters = { for h, v in local.cors_headers : "gatewayresponse.header.${h}" => v }
}

# ---------- let API Gateway call each Lambda ----------

resource "aws_lambda_permission" "apigw" {
  for_each = {
    employees = aws_lambda_function.employees.function_name
    schedule  = aws_lambda_function.schedule.function_name
    login     = aws_lambda_function.login.function_name
    portal    = aws_lambda_function.portal.function_name
  }
  statement_id  = "AllowAPIGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = each.value
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_api_gateway_rest_api.api.execution_arn}/*/*"
}

# ---------- publish ----------
# The trigger makes it redeploy whenever a route changes.

resource "aws_api_gateway_deployment" "api" {
  rest_api_id = aws_api_gateway_rest_api.api.id

  triggers = {
    redeployment = sha1(jsonencode([
      [for r in [
        aws_api_gateway_resource.employees, aws_api_gateway_resource.schedules,
        aws_api_gateway_resource.login, aws_api_gateway_resource.me,
        aws_api_gateway_resource.me_schedule, aws_api_gateway_resource.me_notifications,
      ] : r.id],
      [for m in aws_api_gateway_method.route : m.id],
      [for i in aws_api_gateway_integration.route : i.id],
      [for m in aws_api_gateway_method.options : m.id],
      [for i in aws_api_gateway_integration_response.options : i.id],
      aws_api_gateway_gateway_response.cors_4xx.id,
      aws_api_gateway_gateway_response.cors_5xx.id,
    ]))
  }

  depends_on = [
    aws_api_gateway_integration.route,
    aws_api_gateway_integration_response.options,
  ]

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_api_gateway_stage" "dev" {
  rest_api_id   = aws_api_gateway_rest_api.api.id
  deployment_id = aws_api_gateway_deployment.api.id
  stage_name    = var.stage_name
}
