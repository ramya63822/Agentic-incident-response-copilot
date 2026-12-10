---
categories: dependency_timeout, network_failure
services: payment-api
---
# Upstream Dependency Timeout Runbook (Sample)

This is fictional sample content for development and testing.

## Symptoms
- Requests fail with HTTP 504 or HTTP 503 after waiting on an upstream call.
- Log lines mention an upstream or dependency service timing out or being unavailable.
- Request latency rises close to the configured client timeout before failures.

## Initial checks
1. Identify which dependency is named in the failing log lines.
2. Check the dependency's own health endpoint and recent latency.
3. Compare client timeout settings with the dependency's typical response time.
4. Check for network, DNS or TLS errors between the services.
5. Confirm whether retries are amplifying load on the dependency.

## Safety
Do not disable timeouts, increase retry counts or bypass the dependency automatically.
Fallback behaviour and configuration changes require engineer review and approval.
