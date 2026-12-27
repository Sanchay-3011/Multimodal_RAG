# Telemetry API

The telemetry API returns live and historical readings from connected pumps.

## Authentication

Send your token in the `X-Halden-Token` header. Tokens expire after 90 days. A request with an expired token returns status 401.

## Rate limits

Each token may send 120 requests per minute. Beyond that the API returns status 429 and a `Retry-After` header.

## Endpoints

### Read the latest values

`GET /v2/pumps/{serial}/latest` returns the newest reading. Readings are updated every 15 seconds.

### Read history

`GET /v2/pumps/{serial}/history` returns past readings. The parameters `from` and `to` are required, and one request may cover at most 31 days. History is kept for 24 months.

### Register a webhook

`POST /v2/webhooks` registers a URL that is called when a pump raises an alarm. Failed deliveries are retried 5 times over 6 hours.

## Status codes

| Status | Meaning |
|---|---|
| 401 | The token is missing or expired |
| 404 | The serial number is unknown |
| 409 | The webhook URL is already registered |
| 422 | The time range is invalid or longer than 31 days |
| 429 | Too many requests |

## Migrating from version 1

Version 1 is switched off on 30 June. The field `press` was renamed to `pressure_bar`, and timestamps are now in UTC instead of local time.
