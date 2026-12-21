# Benji SMS delivery alarms

The status callback and the alarms on Benji texts (MFB-2441; design: MFB-1916 proposal
v3, decisions 5 and 10). "Sent" means Twilio accepted a text, not that it reached the
phone. Carrier filtering and unreachable numbers show up only in Twilio's status
callback, so every Benji send asks for one, and these alarms watch what comes back. The
broker's own alarms (memory, queue depth) are in [BENJI_SMS_WORKER.md](BENJI_SMS_WORKER.md).

## What runs where

| Piece | Where |
| --- | --- |
| Status callback view | `screener/benji_sms_status.py`, `POST /api/assistant/sms/status/` |
| Writing a status on its delivery row | `BenjiSmsDelivery.objects.record_status` (`screener/models.py`) |
| What each alarm counts | `integrations/services/communications/benji_sms_alarms.py` |
| Alarm lines, thresholds, schedule | `manage.py check_benji_sms_delivery [--daily]` |
| Signature-failure alarm | `integrations/services/communications/twilio_signature.py` |
| Segment counts | `benji_sms.SentText`, from Twilio's answer to each send |

## The status callback

Every send passes `status_callback=<BACKEND_DOMAIN>/api/assistant/sms/status/`
(`benji_sms.status_callback_url`), so nothing is set on the Twilio number for it. Twilio
posts each step of the text's life there, signed like the inbound webhook. The view
checks the signature before any lookup, finds the delivery row by its outbound SID, and
writes `delivery_status`, `delivery_error_code` (Twilio's `ErrorCode`, which it sends
with `undelivered` and `failed`) and `status_at`.

- **Out of order is normal.** Twilio does not promise its callbacks arrive in order. A
  status is written only if it is further along than the stored one (`queued` < `sending`
  < `sent` < an outcome < `read`), so a late `sent` never undoes `delivered`. Of two
  outcomes, the first stands. The same status again keeps the time it was first recorded
  (`duplicate`). A status Twilio adds later is recorded over an earlier step,
  never over an outcome.
- **A SID with no row** (a deleted conversation, a purged stranger row, a send whose SID
  write failed) is answered 200 and changes nothing: there is nothing for Twilio to retry.
  A callback that beats the SID write by milliseconds (the send's answer and Twilio's
  first callback racing) lands here too, and its text then shows in the no-status alarm.
  Rare enough to accept.
- **Segments** come from Twilio's answer to the send (`num_segments`), not from the
  callback, which does not document them; a callback that does carry `NumSegments` is
  used too. A Messaging Service send reports 0 until a sender is assigned, which is stored
  as unknown.
- Each post logs one line, `Benji SMS status: outcome=<recorded|duplicate|stale|unknown>
  delivery=<id> status=<status> error_code=<code>`, at WARNING for a text that did not
  reach the phone and INFO otherwise. No SID, no number.

To see one thread's delivery on staging: Django admin → Benji SMS deliveries, filter by
kind or status. Each row shows `delivery_status`, `delivery_error_code`, `segments` and
`status_at`.

## The alarms

Each alarm is one ERROR log line, which Sentry makes an event and the Scheduler dyno's
log shows. Each kind has its own message template, so each is its own Sentry issue. Lines
carry delivery ids, conversation ids, counts and Twilio error codes; never a body, a phone
number, a phone hash or a Twilio SID. Every run also prints one summary line, alarm or
not.

Every threshold is an option, and an alarm fires when its count is **at least** the
threshold, so `0` fires it on purpose. The default figures are working ones; the
operations ticket settles them against real traffic.

### Every 10 minutes: `check_benji_sms_delivery`

Each overdue row alarms once. A run looks back 24 hours for rows past their deadline
that have not alarmed yet, and marks the ones it alarms on (`no_status_alarmed_at`,
`unsent_alarmed_at` on the delivery row). A run that starts late, or a skipped one,
leaves nothing uncovered. Below its threshold a row is not marked, so it counts again
on the next run.

| Alarm | Fires when | Default | Line starts |
| --- | --- | --- | --- |
| No delivery status | A text with an outbound SID has had no status callback for 15 min (`--status-grace-minutes`) | 1 text (`--no-status-threshold`) | `... text(s) sent with no delivery status` |
| Generated but not sent | A stored reply is still owed a send 72 minutes after it was claimed: the unsent retry's hour, plus the 12 minutes the last turn it queued may take | 1 reply (`--unsent-threshold`) | `... reply(ies) generated but not sent` |
| App cache unreachable | A value written to the app cache does not read back | always | `the app cache did not answer` |

- **No delivery status** means the callback is not reaching us: Twilio posts `sent`
  within seconds. Check the signature-failure alarm and `heroku logs` for the status
  path, then Twilio's Monitor log for webhook errors against it.
- **Generated but not sent** uses the unsent retry's own rules
  (`benji_sms_unsent.owed_replies`), so a reply the retry leaves alone on purpose (its
  binding ended, it got the apology, a STOP ended it) is not an alarm. A reply text whose
  outcome stayed unknown is owed and resent (MFB-3025), so one still unknown past the
  deadline is an alarm (the disclosure never is: it is not a reply row). A
  reply held because the channel was off (the retry queues nothing then) is one: the
  person got no answer. Such a reply still goes out, whatever its age, just before the
  answer to the person's next text (MFB-3026) if it is still the conversation's latest
  reply, so a follow-up by hand should expect it.
  The conversation ids lead to the transcript in the admin.
- **App cache unreachable**: the cache swallows its own errors, so an outage reads as a
  miss and the Save My Results throttles (MFB-2437) let every request through. Check the
  `REDIS_URL` add-on.

### Once a day: `check_benji_sms_delivery --daily`

Looks at the last 24 hours.

| Alarm | Fires when | Default |
| --- | --- | --- |
| Not delivered | `undelivered` + `failed` share of the outcomes Twilio reported, with the split by error code | 10%, once 20 outcomes are in (`--not-delivered-rate`, `--min-sample`) |
| Carrier filtered | Share blocked by a carrier or for registration: 30007 (carrier filtering), 30032 (toll-free not verified), 30034 (10DLC not registered) | 2%, same sample (`--filtered-rate`) |
| Segment spend | Billed segments of every Benji text | 3000, about $25 (`--segment-threshold`) |
| On-ramp sends | On-ramp texts sent (MFB-2438) | 300 (`--onramp-threshold`) |
| Shared-phone marks | Phones newly marked shared (`BenjiSmsPhone.mark_shared`) | 10 (`--shared-threshold`) |
| Twilio webhook errors | Twilio's error alerts for posts to `/api/assistant/sms/inbound/`, `.../inbound/fallback/` or `.../status/`, by error code (11200 HTTP error, 11205 connection failure, ...) | 1 (`--webhook-error-threshold`) |
| Alert read limit | The read of Twilio's alerts (any kind) stopped at 1000, so the webhook-error count is a floor | always |

- Rates count outcomes by when Twilio reported them (`status_at`), not when the text
  went out, so a slow `undelivered` for a text sent just before one run counts in the
  next. Texts still `sent` do not move them.
- **No per-carrier split.** Twilio's callback carries no carrier, and getting one means a
  paid Lookup per number. For the carrier view, use Twilio's console: Monitor → Insights →
  Messaging, filtered to the Benji number.
- The webhook-error count reads Twilio's Monitor alerts with the app's own credentials.
  Only the alert's URL path and error code are read; the alert also holds the request
  Twilio sent (numbers and text) and that is never logged. A failure to read Twilio is
  an alarm of its own (`could not read Twilio's error alerts`). Locally (DEBUG) it is
  skipped.
- **Run it before the nightly purge** (MFB-2442): rows with no binding are deleted after a
  day, and the daily counts read the last 24 hours of them.

### As they happen: signature failures

Every request to a Benji SMS webhook that Twilio did not sign logs `Benji SMS webhook
alarm (twilio_signature): signature check failed: webhook=<url name> reason=<reason>`,
with reason `no_signature`, `mismatch`, `not_a_form` or `no_token`. A burst is someone
probing the URLs. A steady stream of `mismatch` is a misconfiguration that is dropping
every text: a rotated `TWILIO_TOKEN`, or a `BACKEND_DOMAIN` that does not match the URL on
the number. `no_token` means `TWILIO_TOKEN` is unset.

### As they happen: on-ramp daily cap

Each request the on-ramp refuses for its daily cap (MFB-3059) logs `Benji SMS on-ramp
alarm (daily cap): N on-ramp texts sent today (UTC), cap M; refusing.` Real demand that
outgrows the cap means raising `BENJI_SMS_ONRAMP_DAILY_CAP`. A sudden spike is someone
using the form to text numbers. See [BENJI_SMS_ONRAMP.md](BENJI_SMS_ONRAMP.md#limits).

## Setup

1. **Scheduler jobs**, in the Scheduler add-on's dashboard, beside the broker check:
   - every 10 minutes: `python manage.py check_benji_sms_delivery`
   - daily, at a fixed hour: `python manage.py check_benji_sms_delivery --daily`
2. **Sentry alert rules**, as for the broker alarms (alert when an issue is seen more
   than 0 times in 15 minutes, and when it changes from resolved to unresolved; 10-minute
   action interval):
   - logger `screener.management.commands.check_benji_sms_delivery`
   - logger `integrations.services.communications.twilio_signature`, level error
   - logger `screener.benji_sms_onramp`, level error: the on-ramp's daily cap, which
     refuses every white label until midnight UTC, or a missing `BENJI_SMS_HASH_KEY`,
     which refuses every on-ramp (MFB-3059). The message says which.
   - logger `integrations.services.communications.benji_sms_onramp`, level error: an
     on-ramp text whose outcome is unknown, or that Twilio accepted but was not recorded
   - optionally logger `screener.benji_sms_status`, level error: a signed callback with no
     SID or status.

   Staging has no `SENTRY_DSN`, so on staging every alarm is only in `heroku logs`.

## Firing each alarm on staging

Run from `heroku run -a <staging-app>`. Each prints its ERROR line to the dyno's output.

```bash
heroku run python manage.py check_benji_sms_delivery --no-status-threshold 0 --unsent-threshold 0 -a <staging-app>
```

```bash
heroku run python manage.py check_benji_sms_delivery --daily --min-sample 0 --not-delivered-rate 0 --filtered-rate 0 --segment-threshold 0 --onramp-threshold 0 --shared-threshold 0 --webhook-error-threshold 0 -a <staging-app>
```

The first fires the no-status and unsent alarms; the second fires all six daily alarms,
which also proves the app can read Twilio's alerts (a failure to read shows as its own
alarm instead).

The cache alarm, by pointing this one run at a Redis that is not there:

```bash
heroku run "REDIS_URL=redis://127.0.0.1:1 python manage.py check_benji_sms_delivery" -a <staging-app>
```

A signature failure, by posting without a signature:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST -d "MessageSid=SM00000000000000000000000000000000&MessageStatus=delivered" https://<staging-api-host>/api/assistant/sms/status/
```

It answers 403 and the app's log shows the alarm line with `webhook=benji-sms-status
reason=no_signature`.

Once a staging number points at the inbound webhook (MFB-2430), text it from a staff
phone, then check the delivery rows in the admin: each reply's row should reach
`delivered` within a minute, with `segments` set.
