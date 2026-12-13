# Runbook: Upstream External API 429 Rate Limit Exhaustion

## Symptoms and Error Signatures
- Exception: `google.genai.errors.APIError: 429 RESOURCE_EXHAUSTED` or upstream HTTP `429 Too Many Requests`.
- Service logs show `retry attempt 1/3 failed` followed by `all retry attempts exhausted`.
- Typically triggered by login or traffic bursts exceeding fixed RPM/TPM quotas (for example `auth-service` `v3.4.0` quota tightening).

## Immediate Triage Steps
1. Check `get_service_error_stats` for `auth-service` to verify whether the 429 spike correlates with an upstream traffic burst or a recent quota configuration change.
2. Inspect `get_recent_deployments` for `auth-service` (e.g., `v3.4.0` fallback quota changes).
3. Verify whether the client enforces a sliding-window rate limiter before sending requests to the upstream API.

## Root Cause and Remediation
- Acquire a token from a shared sliding-window rate limiter (`AsyncRateLimiter` or Redis token bucket) inside the retry loop before every outbound request so retries themselves respect RPM limits.
- Apply exponential backoff with randomized jitter (`(2 ** attempt) + random.uniform(0, 1)`) for transient `429`, `502`, `503`, and `504` responses while failing fast on `400`, `401`, and `403`.
- Enable graceful fallback or cached risk scores for non-critical scoring paths when upstream quotas saturate.
