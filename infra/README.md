# AWS deployment path — NOT YET DEPLOYED

Status, stated plainly: this infrastructure is written and reviewable, but
**nothing here has been deployed to AWS**. Do not claim AWS deployment on a
resume until `sam deploy` (or the ECS path) has actually run and the live
URL is verified. Local/Docker Compose is the verified runtime today.

## Option A — SAM (serverless, cheapest demo)
`template.yaml` provisions:
- API Gateway (HTTP API) -> Lambda running the FastAPI AI service via
  Mangum-style ASGI adapter (add `mangum` to the Lambda layer build)
- S3 bucket for invoice document storage (private, versioned)
- DynamoDB table for idempotency keys / webhook inbox
- CloudWatch log groups with 14-day retention

```bash
cd infra
sam build
sam deploy --guided   # first time; creates the stack in your AWS account
```

## Option B — ECS Fargate (full product)
The Django web + Celery worker + AI service containers from
`docker-compose.yml` map 1:1 to ECS services behind an ALB, with:
- RDS PostgreSQL (DATABASE_URL), ElastiCache Redis (REDIS_URL)
- Secrets in AWS Secrets Manager (DJANGO_SECRET_KEY, WEBHOOK_SECRET)
- ECR images built from Dockerfile.web / Dockerfile.ai
- CloudWatch logs + alarms on 5xx and Celery queue depth

Render/Railway single-service deploy is the pragmatic first live URL
(web service + Postgres + Redis add-ons, AI service as a second service);
AWS is the interview-depth path. Either way: set `DJANGO_DEBUG=0`, a real
`DJANGO_SECRET_KEY`, `ALLOWED_HOSTS`, and run `collectstatic` + `migrate`
in the release step.
