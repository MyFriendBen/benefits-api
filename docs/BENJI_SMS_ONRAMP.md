# Benji SMS on-ramp

The endpoint behind the results page's "Text with Benji" form (MFB-3059; design: MFB-1916
proposal v3, decisions 1, 3, 4 and 10). A person ticks the Benji consent sentence and
gives a +1 number. benefits-api hashes the number, binds it to the screen's SMS
conversation, and texts the results link with an invitation to reply. Their reply goes
to the inbound webhook ([BENJI_SMS_INBOUND.md](BENJI_SMS_INBOUND.md)).

Without the sentence ticked, the form posts to Save My Results (`/api/messages/`) as it
always has. This endpoint never handles that case.

## What runs where

| Piece | Where |
| --- | --- |
| The view (body, gates, status codes) | `screener/benji_sms_onramp.py` |
| The decision (state of the hash, binding, send) | `integrations/services/communications/benji_sms_onramp.py` |
| Throttles | `BenjiOnrampRateThrottle` in `screener/throttles.py` |
| Invitation line | `ONRAMP_INVITATION` in `integrations/services/communications/benji_sms_replies.py` |
| Results text (shared with Save My Results) | `MessageUser.text_body` in `integrations/services/communications/message.py` |

## The request

`POST /api/assistant/sms/onramp/`, with the frontend's API token:

```json
{"screen": "<screen uuid>", "phone": "+13035550100", "consent": true, "language": "es", "visible_programs": ["snap"]}
```

`consent` must be the JSON value `true`. `language` and `visible_programs` are optional,
as on Benji's web start. `language` picks the conversation's locale and the texts'
language, and `visible_programs` narrows the context the conversation opens with.

## What it answers

| Status | Body | When |
| --- | --- | --- |
| 201 | `{"outcome": "invited", "invited": true}` | New binding, results link and invitation sent |
| 201 | `{"outcome": "resent", "invited": true}` | Same screen again: the invitation re-sent on its binding |
| 201 | `{"outcome": "results_only", "invited": false}` | Shared phone: the results link only, no binding |
| 400 | `{"code": "consent_required"}` | `consent` is not `true` |
| 400 | `{"code": "invalid_phone"}` | Not a phone number, or not +1 |
| 400 | `["Expected a JSON object."]` | The body is not a JSON object |
| 400 / 415 | DRF's `{"detail": ...}` | The body is not valid JSON, or is not sent as JSON |
| 403 | `{"code": "onramp_disabled"}` | Kill switch off, `benji_sms` flag off, DEBUG, Twilio not configured, or `BENJI_SMS_HASH_KEY` missing (logged at ERROR) |
| 403 | `{"code": "test_screen"}` | `is_test_data` screen, and test screens not allowed here |
| 404 | `{"detail": "Not found."}` | Unknown or malformed screen |
| 409 | `{"code": "onramp_conflict"}` | A concurrent on-ramp took the phone or conversation; retry |
| 422 | `{"code": "untextable_number"}` | Twilio refused the number itself (landline, invalid, carrier opt-out), or the number texted STOP to Benji and has not texted START. The two answer alike on purpose, and a revoked number's answer waits a random 0.8–2 s to take about as long: a distinct answer would tell anyone with a results link which numbers opted out |
| 429 | `{"code": "onramp_throttled"}` + `Retry-After` | A per-IP or per-number throttle |
| 429 | `{"code": "onramp_daily_cap"}` | The daily cap: "try again tomorrow" |
| 502 | `{"code": "ai_upstream_error"}` | ai-service did not open the conversation; nothing sent |
| 502 | `{"code": "send_failed"}` | Twilio refused or was unreachable; nothing sent |
| 502 | `{"code": "send_unknown"}` | The text may have gone out; the binding is kept |

## What the number gets

Decided under a lock on the phone row, in this order:

1. **Revoked** (STOP): refused, answered as an untextable number (422). START clears it. Revocation is read again right before
   the send, so a STOP that lands while the request runs, up to that moment, gets no
   text, and a binding made meanwhile is taken back.

   Before the rest, an active binding with no inbound text for 90 days is ended as
   expired, as its next inbound text would end it; the request then goes on as if it
   had none.
2. **Shared**: the results link without the invitation. No binding is opened, and any
   active binding is closed.
3. **Third distinct screen within 30 days** (bindings in any status count, this screen
   included): `mark_shared` for 30 days, then as shared. These are the design's working
   figures; MFB-2442 settles them.
4. **Bound to this screen**: the invitation again, on the same binding. Consent is not
   re-recorded. Once it is out, the binding's 90-day quiet clock restarts and its
   conversation takes the language of this request. The screen's context goes to
   ai-service again first, so Benji answers
   from the results as they are now (best effort: if ai-service is down, the text still
   goes and the conversation keeps its context).
5. **Anything else**: the phone's active binding on another screen closes, unseeded,
   and so does another phone's active binding on this screen (the newer phone wins). The
   screen's SMS conversation opens in ai-service (`channel=sms`), the binding is created
   with `consented_at` and `consent_version`, and the invitation goes out.

If nothing went out, what the request did is taken back: the conversation it opened
(unless a concurrent on-ramp bound it first), its binding and delivery row, a phone row
that it created, and the bindings it closed along the way, which reopen unless something
has replaced them since. A mistyped number therefore never ends someone else's
conversation. A send whose outcome is unknown keeps everything, because the person may
have the text and their reply has to route. Between the close and the reopen (the
ai-service and Twilio calls, up to about 25 seconds) a text from the closed binding's
phone gets the re-entry reply, and a question of theirs already queued for Benji is
dropped (the worker sees the binding ended); nothing retries it after the reopen. A
binding whose phone sent STOP meanwhile stays closed.
On the shared path the mark and the close are taken back the same way.

`consent_version` is `CONSENT_VERSION` in the service module, the frontend's label for
the consent sentence plus a revision. Bump it whenever the wording changes (MFB-2431).

## Limits

| Limit | Default | Override |
| --- | --- | --- |
| Per IP | 10/hour, 30/day (attempts) | `BENJI_ONRAMP_IP_RATE`, `BENJI_ONRAMP_IP_DAY_RATE` |
| Per number | 3/hour, 5/day (texts sent) | `BENJI_ONRAMP_PHONE_RATE`, `BENJI_ONRAMP_PHONE_DAY_RATE` |
| Daily cap | 500 on-ramp texts per UTC day, all white labels | `BENJI_SMS_ONRAMP_DAILY_CAP` |

- The throttles follow Save My Results' rules (`SaveResultsRateThrottle`): a rejected
  request costs nothing, and a number's budget counts texts sent, not refusals. Like
  every cache-backed throttle here, they fail open when Redis is down.
- The daily cap counts today's on-ramp delivery rows (sent, unknown outcome, or in
  flight; a row whose send failed is deleted), in Postgres,
  so it holds when the cache is down. Requests that pass the check at the same moment
  can go a few past it.
- Each request refused by the cap logs `Benji SMS on-ramp alarm (daily cap): N on-ramp
  texts sent today (UTC), cap M; refusing.` at ERROR (one Sentry issue). The daily
  `On-ramp sends` alarm at 300 ([BENJI_SMS_ALARMS.md](BENJI_SMS_ALARMS.md)) looks back
  over the previous 24 hours once a day, so it warns of a rising trend, not of today's
  cap; the cap's own alarm is the one that fires on the day.

## Configuration

| Variable | Where | Meaning |
| --- | --- | --- |
| `BENJI_SMS_OUTBOUND_ENABLED`, `benji_sms` flag | as for every Benji text | Off refuses with `onramp_disabled` |
| `BENJI_SMS_HASH_KEY` | every environment | The phone hash key (required) |
| `BENJI_SMS_ONRAMP_ALLOW_TEST_SCREENS` | **staging only** | `true` (or `1`, `yes`, `on`) lets test screens on-ramp, for QA with staff numbers. Unset, or any other value, refuses them. Never set it in production. |
| `BENJI_SMS_ONRAMP_DAILY_CAP` | optional | See Limits |

## Privacy

- The number is in the request and the Twilio call only. Nothing here logs the number or
  its hash.
- Sentry drops the request body and stack locals for this URL, because it falls under
  `/api/assistant/sms/` (`SMS_WEBHOOK_ENDPOINT_RE`, `benefits/sentry_scrub.py`).
- The phone row holds a keyed hash. A deletion request goes through
  `manage.py find_benji_sms_phone --delete` like any other Benji SMS number.

## Trying it on staging

1. Set `BENJI_SMS_ONRAMP_ALLOW_TEST_SCREENS=true` on staging if the screen is a test
   screen, and make sure the white label has `benji_sms` on and the kill switch is set.
2. POST as above with a staff number. Expect 201 and an `onramp` delivery row with an
   `outbound_sid`.
3. While the staging toll-free number is unverified, Twilio reports `undelivered 30032`
   and the phone receives nothing. The row and its SID are the evidence until
   verification lands.
