# Benji SMS worker and broker

The background worker that answers Benji texts (MFB-2436; design: MFB-1916 proposal v3,
decision 5). The inbound webhook acknowledges Twilio straight away and queues the turn,
and the worker generates and sends the reply. This document covers the infrastructure:
the broker, the worker process, the dead-letter path and the alarms, and then the turn
itself (MFB-2440).

## What runs where

| Piece | Where |
| --- | --- |
| Celery app | `benefits/celery.py`, settings in the `CELERY_*` block of `benefits/settings.py` |
| Broker wiring (TLS, timeouts, queue keys) | `benefits/celery_config.py` |
| Jobs, retry policy, dead-letter hook, `enqueue_turn` | `screener/tasks.py` |
| Dead-letter rows | `BenjiSmsDeadLetter` (`screener/models.py`), read-only in the admin for superusers |
| Worker process type | `worker` in the `Procfile` |
| Broker alarms | `manage.py check_benji_sms_broker`, run by Heroku Scheduler |
| Delivery alarms (MFB-2441) | `manage.py check_benji_sms_delivery [--daily]`, run by Heroku Scheduler; [BENJI_SMS_ALARMS.md](BENJI_SMS_ALARMS.md) |
| End-to-end check | `manage.py benji_sms_worker_check [--fail]` |

**One queue, five jobs.** Everything runs on the `benji_sms` queue.
`screener.benji_sms_turn` answers one inbound text and sends the reply's first text.
`screener.benji_sms_reply_part` sends each later text of a long reply, one job per text
(see **Long replies** under [The turn](#the-turn)). `screener.benji_sms_apology` and
`screener.benji_sms_redact_inbound` finish a turn that failed for good, and the second also
follows every finished turn (MFB-2648; see [Failure, the apology and
redaction](#failure-the-apology-and-redaction)). `screener.benji_sms_delete_media`
deletes the pictures of one inbound MMS at Twilio (MFB-2439): images are never kept, so
the inbound webhook queues it for every text that carries media, whoever sent it. It is
not behind the kill switch or the flag, and it is safe to run twice. A Twilio answer of
429 or 5xx, an unreadable answer and a network failure are retried; a message already gone
(404) counts as done; any other refusal is not retried. A dead letter from it
means that job could not confirm the deletion: check the message's media at Twilio and
delete any that remains. A replayed webhook queues a second deletion, which may already
have done it.

For a stranger's picture (a number with no conversation) the dead letter keeps no SID,
by design: nothing ties it to a phone. To find the message, filter Twilio's Messaging
logs for inbound messages with media to our number around the dead letter's
`created_at`, delete any media that remains, and record what was done on the incident
ticket rather than in the dead letter. `screener.benji_sms_ping` is a probe that runs under
the same policy so the check proves the path a job takes. The webhook that queues both
jobs is described in [BENJI_SMS_INBOUND.md](BENJI_SMS_INBOUND.md).

**Payloads carry ids only:** the conversation id and the inbound Twilio `MessageSid`.
Never message text, the phone number or its hash. `enqueue_turn` and
`enqueue_media_deletion` refuse anything else.

**At least once.** Jobs are acknowledged after they run, so a turn can run twice and has
to absorb that (MFB-2440: the SID goes to ai-service as `client_message_id`). A job comes
back to the queue when its worker stops mid-job:
- On a Heroku restart (deploys, the daily cycle, config changes), Heroku sends SIGTERM to
  every process in the dyno. The Procfile sets `REMAP_SIGTERM=SIGQUIT`, so the pool
  children ignore it and the worker runs a cold shutdown. It gives running jobs 25 s to
  finish (`CELERY_WORKER_SOFT_SHUTDOWN_TIMEOUT`, inside Heroku's 30 s), then hands the
  rest back to the broker for the next worker.
- If a pool child dies mid-job, the job is requeued at once.
- If the whole worker vanishes without handing jobs back (SIGKILL, a crash), they return
  after the 300 s visibility timeout.

Each job is delivered at most 3 times: its two attempts, plus one redelivery after a lost
worker. The count is kept on the broker. A job past the cap is dead-lettered without
running (`TooManyDeliveries`), so one that kills its worker every time cannot loop.

**Retries.** Connection errors, timeouts and `TransientTurnError` get one retry, 5 s
later. Any other error fails at once. Each attempt has a 115 s soft limit and a 125 s hard
limit. That allows one ai-service call of at most 35 s (`AI_SERVICE_WORKER_TIMEOUT`), up
to three Twilio calls of 10 s each (the read, the disclosure, and the reply's first
text) and a 12 s wait for another text in the conversation; a turn that first sends an
earlier reply's owed texts (step 5) adds up to about 32 s more, about 109 s in all
(`screener/tasks.py`). Each later text of a reply
is a job of its own, with the same limits for one read and one send, so no reply is long
enough to run a job out of time. The worst case for a turn
that fails both attempts is therefore about four minutes. The proposal's 60 s was a working figure for a successful
turn.

**Sentry and logs.** Installing Celery switches on Sentry's Celery integration. It
attaches each job's arguments and stack locals to its events, which for a turn means the
SID and, inside the turn, the number, the message text and the reply. `benefits/sentry_scrub.py`
strips both from every Celery event. It also replaces anything shaped like a MessageSid in
any event, because SIDs surface elsewhere too: Celery's "Task ... received" breadcrumbs, a
Twilio request URL, a Twilio error's text. The turn task masks the SID in Celery's own
log lines (`argsrepr`), retries included, so the worker's Heroku logs show
`<MessageSid>` instead.

## The turn

`screener.benji_sms_turn` calls `run_turn` in
`integrations/services/communications/benji_sms_turn.py`. In order:

1. **Load the binding** for the conversation. The turn stops, sending nothing, if the
   binding has ended, the phone has been revoked, or `benji_sms` is off for the white
   label: a STOP or an expiry can land while a text waits in the queue. A conversation
   deleted while queued (a deletion request) also ends the turn quietly.
   **One run per text at a time.** Twilio can post a text twice, and the webhook queues a
   turn for each post. Each run takes a Postgres advisory lock on its inbound SID; a run
   that finds it taken stops (`outcome=in_progress`) before calling ai-service, so two
   runs never pay for two replies. A newer text's turn sending this inbound's owed texts
   (step 5) holds the lock too, and a run that finds it so also stops `in_progress`;
   that turn sends what is owed. The lock is per session, not per transaction, so
   nothing stays open across the ai-service and Twilio calls.
2. **Finish a reply already out.** A replayed or redelivered job finds the reply row for
   its inbound SID with an outbound SID. If a later part of a long reply is still owed
   (below), it queues the part job (`outcome=resumed`), and stops. One that finds a
   `sent_at` with no SID (an unknown outcome, below) reads the text at Twilio and resends
   the stored reply, without asking ai-service again (steps 5 to 7).
3. **Read the text and its `From` at Twilio** (`read_inbound`). The job carries only the
   SID, so neither passes through the queue or our database. A 429, a 5xx or a network
   failure is retried; any other answer, missing credentials and `DEBUG` (no real
   message exists locally) fail the job.
4. **Post the message**, `POST /v1/conversations/{id}/messages`, with `channel: sms`,
   `screen_uuid` and the inbound SID as `client_message_id`. A second post with the same
   SID returns the stored exchange; no second completion is paid for. A 409
   `conversation_closed` ends the turn quietly; any other refusal fails the job, and so
   does a 502 `context_unreadable`, which a retry cannot change. A 429, another 5xx, a
   timeout or no connection is retried once, `AI_SERVICE_BUSY_SECONDS` (45 s) after the
   call started, and never sooner than 5 s after the failure: ai-service keeps
   generating after its router has answered or the connection dropped (up to about
   41 s), and a retry that arrives first would miss the stored exchange and pay for a
   second reply.
5. **An earlier reply's owed texts** (MFB-3026). Before its own reply, the turn sends
   what the conversation's latest earlier reply still owes, to this inbound's `From`,
   whatever its age: its first text if that is not out (never sent, or its outcome
   unknown), then each later part not out, in order, each with the marks and checks of
   its own send. Otherwise those texts would wait for the unsent retry (12 to 60 min)
   and could land after the newer answer. Not a reply a STOP ended (`stopped_at`), nor
   one whose inbound got the apology, and nothing at all when the new text revokes
   consent in words (this step comes after the model call). It takes that reply's
   inbound lock, waiting up to 5 s (`EARLIER_REPLY_WAIT_SECONDS`) for the reply's own
   run (a part job sends a text in about a second); a run that holds it longer is
   sending it, and the turn answers without it. Sends start only in the first 5 s
   (`EARLIER_REPLY_SEND_SECONDS`); past that the turn queues the earlier reply's part job
   for the rest (a first text still owed waits for its own retries or the next text).
   A failure a retry can fix is the turn's, as for the reply's own sends: the turn's dead
   letter (`SendOutcomeUnknown`, `TransientTurnError`) can then be for the earlier
   reply's text, and the owed text is on the earlier reply's rows (same conversation, the
   earlier inbound SID). With its own reply not yet marked (a first answer, or a rerun of
   one claimed but unsent), the new inbound gets
   the apology. The soft time limit and a lost database connection fail the turn too. Any
   other failure is logged (`an earlier reply's owed text failed`, ERROR) and the turn
   answers, so one broken earlier text never fails every later one. Once it has held the
   earlier inbound's lock, the turn queues that inbound's redaction too, however its sends
   ended (that inbound's own retry may have found the lock held and stopped). A part job of
   the earlier reply still queued then finds its part out and sends nothing. Logs
   `Benji SMS turn: sent <n> owed text(s) of an earlier reply first` at INFO. Only the
   latest earlier reply is looked at; an older one still owed is the unsent retry's.
6. **The disclosure**, before the first reply in a conversation: the `benji.sms.disclosure`
   text, as its own message. Once per conversation, enforced by the database
   (`benji_sms_delivery_one_disclosure_per_binding`; a conversation has one binding for
   good). Its row is created already marked (below). One whose outcome is unknown is
   owed and sent again before the next reply text in the conversation (at least once, as
   the reply). It goes out only when the reply is about to, and if its send fails the
   reply waits for the retry. Two first texts
   answered at once can race: one sends the disclosure, and the other's reply may reach
   the phone first.
7. **Send** the reply to the inbound's `From` through `send_screen_sms`, with a status
   callback once MFB-2441's route exists. Each inbound has one reply row
   (`benji_sms_delivery_one_reply_per_inbound`); the text sent is that row's own message,
   so the record always names what the person received. **At least once** (MFB-3025):
   before the request goes to Twilio, the row gets `sent_at` with no outbound SID,
   committed. A mark with no SID is an unknown outcome, and the text is owed: a send
   that timed out, or met the soft time limit, raises `SendOutcomeUnknown` and the job's
   retry sends it again; a SID that could not be written, or a worker killed mid-send,
   leaves it to the next run (a replayed job, the unsent retry). Each resend logs
   `Benji SMS turn: delivery <id> may have gone out; resending.` at WARNING, and the
   person may get that text twice: better than half an answer. The mark is cleared only
   where nothing can have left on a first attempt: Twilio refused or was never reached,
   a gate refused, or something failed before the request; a resend that fails so keeps
   it, as an earlier attempt may have gone out (no apology follows it). Twilio returning
   a SID stores it on the row. Twilio refusing with a 429 or 5xx, or never being
   reached, is retried; any other refusal fails the job. A job whose reply text stays
   unknown on both attempts dead-letters with `SendOutcomeUnknown` as the alarm, gets no
   apology, and the unsent retry resends it. A disclosure unknown on both attempts is
   different: none of the reply went out, so the apology follows and ends the inbound; the
   disclosure is resent before the next reply in the conversation. A reply a STOP ended (`stopped_at`) is never resent. Fixed replies
   (the STOP confirmation, the apology) stay at most once.

**Long replies.** A reply over 450 characters (`REPLY_CAP`) goes out whole, in several
texts sent one after another: nobody has to ask for the rest. Each later text is a job at
the back of the queue, so under a burst of texts it can wait behind other jobs. Each text is cut
at the last sentence end that fits and keeps at least half of it, else at a space, and
never inside a link, an email address, a phone number or a navigator block that fits in
a text (`benji_sms_split.py` says how a block is recognized; MFB-2443's SMS prompt fixes
no layout). A block too long for any text is cut at a line or sentence end inside it,
never inside a number or address; only a single link too long for a text is sent whole
past the cap (up to 600 characters). There is no cap on how many texts a reply takes
(MFB-2747): a reply always reaches the person in full.

Every Benji text is sent with Twilio's `SmartEncoded`, which swaps em dashes, curly quotes
and other Unicode punctuation for plain characters, so a text the model wrote with them is
billed as plain GSM-7 rather than about twice the segments (MFB-3028). Accented letters
outside GSM-7 (á, í, ó, ú) and emoji stay as written, so a Spanish reply, or one with an
emoji, can still cost more segments per text.

The turn sends the first text only. Once the locks are let go, it queues
`screener.benji_sms_reply_part`, which sends the next text still owed and queues itself
again for the one after, until the reply is out. Each part job runs the turn's checks
first: one run per inbound at a time (a job that finds the inbound held retries), the
binding, and the conversation's answer lock. It logs `Benji SMS reply part:
outcome=<outcome> conversation=<id>`. If the next part cannot be queued, the job that
sent the text before it retries, if it has an attempt left: a turn's retry queues the
part again, and a part job's retry sends it itself. On staging, which has no Heroku
Scheduler, nothing runs the unsent retry, so a part job that fails for good leaves its
reply unfinished: look for `screener.benji_sms_reply_part` dead letters, and
`screener.benji_sms_turn` ones with `TransientTurnError` or `SendOutcomeUnknown`. Such a
dead letter can be for an earlier reply's owed text (step 5), with or without a reply
row for this inbound, so check the conversation's latest earlier reply row too. With no
reply row, it was that, or a read of the inbound Twilio could not answer. Read the reply
row: an outbound SID means a later part could not be queued (a part job that
failed its sends dead-letters as `screener.benji_sms_reply_part`, not here); `sent_at`
with no SID means text 1's outcome is unknown, with no apology, and it is still owed
unless `stopped_at` is set (a STOP ended it); neither means text 1 never went (refused,
the disclosure failed before it, or the answer lock stayed busy), and the inbound's
`fixed` row says whether the apology went out.

The reply's row is part 1. Each later part has a `remainder` row of its own, with the
same message and inbound and a `part` number (`benji_sms_delivery_one_row_per_part`), so
each text has its own SID and delivery status. Each follows the at-least-once rule above:
created marked, deleted only if nothing left. A part refused with a 429 or 5xx, or
whose outcome is unknown, is sent again by its own job's retry (a part with an unknown
outcome is marked again, not re-created); the parts before it are out and are not sent
again. A STOP
between two parts stops the rest, for good: a START after it resumes the conversation,
not that reply. The STOP sets `stopped_at` on the reply's row under the binding's lock,
which marking and claiming each text also take, so the order is the lock's, not two
clocks'. Each part is sent once Twilio has accepted the one before; Twilio does not promise separate texts arrive in the order sent, but that is the
most its API offers. Texts in one conversation are sent one at a time (a
per-conversation advisory lock; a job waits up to 12 s, then retries). The lock is let go
between two parts of a reply, each in its own job. A part job that fails for good (a
database error, or both attempts refused) is dead-lettered with no apology, since the
reply is partly out, and leaves its part and the ones after it owed: the unsent retry
(below) queues the turn again, which queues the part job. If the person texts again
first, the new text's turn sends the owed parts before its own reply (step 5).
The stored `AssistantMessage` is always the whole reply; no part's text is stored on its
row. `remainder_text` is unused and always empty, kept for one release because the code
live before this one reads it; drop it in the next.

**Context.** The turn does not refresh the conversation's context. ai-service answers
from the snapshot stored when the conversation was opened, which the on-ramp builds from
what the results page showed. A refresh from the worker could only use
`_build_context`'s server-side fallback, which drops the page's own filters (legal
status, mutual exclusions, per-member insurance), and ai-service's start call creates a
conversation when the binding has just ended, which then blocks START from resuming the
real one. How the SMS context follows later edits to the household's answers is for the
on-ramp (MFB-2438). ai-service adds the screen's web turns to the prompt on every turn
itself (MFB-2432).

**Revocation in words.** When ai-service's response carries `intents.revocation: true`
(the SMS prompt variant's structured flag; MFB-1916 proposal v3, decision 4), the turn
honors it before anything is sent. Only a literal `true` counts: an absent `intents`
block, or any other value, is an ordinary reply. The turn:

1. drops the generated reply: it stays stored as the conversation's last assistant
   message, but gets no delivery row and is never sent, and the disclosure is not sent
   either;
2. revokes the number and closes its binding and conversation, as a STOP keyword does
   (`BenjiSmsPhone.revoke`, which also rewrites the text's `queued` receipt as `stopped`,
   so an older START still unfinished cannot be replayed over it), so the person's next text is handled as from a revoked
   number (`outcome=ended` for a queued turn, the webhook's `revoked` for a new one) and
   a START can resume the conversation;
3. sends the fixed `benji.sms.stop` confirmation and nothing else, the one send to a
   revoked number.

The revocation is never held up by the flag: if `benji_sms` was switched off during the
model call, or the binding ended in it (an expiry, a newer on-ramp), the number is still
revoked (the confirmation is then refused by the gate and
logged). The revocation commits before the conversation's answer lock is taken: that wait
can run out and raise for a retry, and a retry must not be the thing that decides whether
the person is revoked. Only the confirmation takes the lock, so it does not land between
the texts of another reply, whose next part sees the revocation; if the wait runs out the
confirmation is sent anyway. As in the
webhook, the confirmation is best effort: it is claimed once per inbound
(`benji_sms_delivery_one_fixed_per_inbound`), a refusal by Twilio or an unknown outcome is
logged at ERROR, a refusal by a gate (kill switch, flag) at WARNING by the gate, and none is
retried, and a rerun of the job finds the number revoked and stops. The
revocation itself is the part that must not be lost.

One thing to know. A
retry of the job after the model call but before the revocation committed posts the same
`client_message_id` again, and ai-service returns the stored exchange: the revocation is
only honored on that retry if ai-service returns `intents` for a replayed exchange too.
That belongs to the SMS prompt variant (item 13 of `docs/sms/benji-sms-plan.md` in
ai-service), and is a requirement of this turn. A failure before the revocation commits
(the database, say) is the remaining way to reach it.

Each turn logs one `Benji SMS turn: outcome=... conversation=...` line at INFO. Keep
`benji_sms` off for every white label, staging included, until ai-service returns
`intents.revocation` (the prompt variant): until then the flag never arrives, and a
revocation in words other than a keyword ("please stop texting me") would get an ordinary
reply.

### Failure, the apology and redaction

MFB-2648; MFB-1916 proposal v3, decision 5. The budget is the job's two attempts
(Retries, above); nothing is sent while a turn waits, and nothing but the reply when it
works.

**The apology.** When a turn fails for good (it is dead-lettered: both attempts failed, a
failure no retry can fix, or too many deliveries), its dead letter queues
`screener.benji_sms_apology`. That job sends the fixed `benji.sms.apology` text, which
carries the conversation's results link, unless:
- some of the reply went out, or may have (a long reply partly sent is the unsent retry's
  to finish; a reply text that may be out is never followed by "sorry");
- the binding may no longer be answered (ended, revoked, the flag off);
- the inbound already has its one fixed reply.

The apology is that fixed reply (`benji_sms_delivery_one_fixed_per_inbound`), so it goes
out at most once, and **it ends the inbound**: a later run of the turn (a replayed webhook,
the unsent retry) finds it and stops (`outcome=fixed_reply`), without asking ai-service
again. The reply ai-service stored stays stored, unsent. The person never gets "sorry"
followed by the answer. Like the STOP confirmation it takes the answer lock but goes
anyway if the wait runs out. A refusal is logged (`Benji SMS turn: apology not sent:
...`, at ERROR, or WARNING for an opted-out number). A Twilio refusal for good still
ends the inbound: whatever stopped the apology would stop the reply, and retrying the
reply would only fail again. A Twilio 429, 5xx or no connection lets the claim go and is
retried by the job, as is finding another run of the turn holding the inbound; if the
retry fails too, the job is dead-lettered and the stored reply stays open to the unsent
retry. A gate refusal (the kill switch or the flag off) lets the claim go and is not
retried: the unsent retry sends the stored reply once the channel is back. An unknown
outcome keeps the claim and is never resent. Reading the inbound's `From` at Twilio is
retried the same way. The binding is checked again as the apology is claimed, under the
binding's lock, so a STOP that lands while the apology waits is never answered with it. Each apology job logs one `Benji SMS apology:
outcome=... conversation=...` line at INFO.

**The unsent retry.** A reply stored with no outbound SID is retryable, never lost.
`manage.py retry_benji_sms_unsent` (`benji_sms_unsent.py`), run every 10 minutes by Heroku
Scheduler, queues the turn again for each reply that is:
- claimed with nothing out (a gate refused the send, a job was lost or killed before
  sending, a dead letter could not be written), or with its first text's outcome unknown
  (marked, no SID) and no STOP since, or
- out, with later parts of a long reply still owed (none sent, or one whose outcome is
  unknown), and no STOP since its first text (`stopped_at`);

and whose binding is active and has the channel on (the kill switch and the white
label's flag), whose inbound got no apology, and which was claimed between
12 minutes (`RETRY_AFTER`: past the longest its turn job is likely still at work; a long
reply's part jobs, slowed by retries, can run longer: the locks keep a rerun from sending
twice, though a part job that finds the inbound held on both attempts is dead-lettered,
which alarms) and one hour
(`RETRY_WINDOW`: later than that it no longer reads as an answer) ago. The rerun replays
the stored exchange from ai-service by `client_message_id`, so no second completion is
paid for (or, for a first text whose outcome is unknown, resends the stored message),
and sends what is owed under the turn's at-least-once rules. A newer text in the
conversation sends the latest earlier reply's owed texts first, whatever their age (the
turn's step 5), unless that reply's own run held it then or it is not the latest; the
window still bounds those, and replies with no newer text. Inside the window an
inbound is queued again on every run until it is out, ends or gets its apology. While the
channel is off nothing is queued (a rerun would stop at the gate), and the summary line
says `(outbound SMS is off)` when the kill switch is; a reply held that way is picked up
by the first run after the channel is back, if it is still inside the window, and
otherwise reaches the "generated but not sent" alarm. A run that queues anything logs
`Benji SMS unsent retry: queued <n> stored replies again (<m> failed to queue).` at
WARNING.

**Redaction.** Once a turn is done with its text, the inbound body is blanked at Twilio
(privacy companion v3, item 6) by `screener.benji_sms_redact_inbound`. The turn queues it
whatever it ended in, except `in_progress` (another run holds the text), and so does a
turn's dead letter. Redaction keeps the envelope: a later run still reads `From`, and the
blank body is never answered. With a reply stored, the rerun replays the exchange and does
not use the body; with none (the first run ended before ai-service), it stops
(`outcome=no_text`). The job is not behind the kill switch or the flag. It runs 30 seconds
after it is queued (`REDACTION_DELAY_SECONDS`): on staging Twilio answered 404 to a
redaction two seconds after the text came in, and blanked the same message minutes later.
A Twilio 429, 5xx, unreadable answer or network failure is retried; so is a 404, once, 45
seconds later (`REDACTION_NOT_FOUND_RETRY_SECONDS`), logged as `Benji SMS redaction: Twilio
answered 404 on attempt <n>` at WARNING. The job has one retry in all, so a 404 that
follows a retried 5xx, or a second 404, is dead-lettered (`InboundNotFoundAtTwilio`) rather
than taken as done. A dead letter from it means the body may still be at Twilio: blank it
from the console or the API. A redaction that cannot be queued is logged at ERROR and does
not fail the turn. Keyword texts the webhook answers itself (STOP, HELP, START) are not
redacted by this.

The disclosure is a fixed string with an in-code English default
(`benji_sms_replies.py`), provisional until MFB-2444 adds the reviewed copy in every
language. Until its row exists, each use logs `Benji SMS fixed reply <label> has no
translation; using the in-code default.` at WARNING.

## The broker is not the cache

The broker is its own Heroku Redis add-on, attached as `CELERY_BROKER`, so its URL
arrives as `CELERY_BROKER_URL`. It runs `maxmemory-policy noeviction`. Nothing falls
back to `REDIS_URL`. The cache Redis is 25 MB, shared with every cache in the app, and
wrapped in `IGNORE_EXCEPTIONS`, so an outage looks like a cache miss. A queue on it
would lose jobs silently.

With no `CELERY_BROKER_URL` and eager mode off, `enqueue_turn` and the worker check
raise `BrokerNotConfigured`. Without that check, Celery would try an AMQP broker on
localhost and fail with a connection-refused error that does not name the missing
setting.

## Local development

Nothing to set up. `CELERY_TASK_ALWAYS_EAGER` defaults to `DEBUG`, so a job runs in the
process that queues it, and tests run eager too (`pytest.ini`). Eager jobs behave as
they would on a worker: retried, then dead-lettered, with the failure on the result
rather than raised (`CELERY_TASK_EAGER_PROPAGATES` is off).

To run a real worker against a local Redis, give the broker its own `redis-server`. A
different database number on the cache's server is not enough: `maxmemory` and the
eviction policy apply to the whole server, and the Redis that `runserver` auto-starts
(see the README) is 25 MB with `allkeys-lru`, so queued jobs would be evicted once the
cache fills. Start one on a port your `REDIS_URL` does not use, with `noeviction` like
the broker add-on:

```bash
redis-server --port 6380 --bind 127.0.0.1 -::1 --maxmemory-policy noeviction --save '' --appendonly no --daemonize yes
```

```bash
export CELERY_BROKER_URL=redis://127.0.0.1:6380/0 CELERY_TASK_ALWAYS_EAGER=False
```

Stop it with `redis-cli -p 6380 shutdown`.

```bash
FORKED_BY_MULTIPROCESSING=1 celery --app benefits worker --queues benji_sms --concurrency 2 --loglevel INFO
```

`FORKED_BY_MULTIPROCESSING=1` is for macOS only. billiard starts pool children by spawn
there, and without it every job fails with `not enough values to unpack (expected 3,
got 0)`. Heroku runs Linux, where the children fork, so production does not need it.
`--pool solo` also works.

`REMAP_SIGTERM` is not needed locally; Ctrl+C is a warm shutdown. Then, in another shell
with the same two variables:

```bash
python manage.py benji_sms_worker_check
```

```bash
python manage.py benji_sms_worker_check --fail
```

## Provisioning (staging first, then production)

Steps 1 to 4 are one-time and per app. Replace `<app>` with the Heroku app name.

1. **Broker add-on.** Two things decide the plan: durability and connections.
   - **Durability.** Heroku Redis Mini keeps no data across a reboot or failure and has
     no standby. If the instance restarts, every queued job and every job handed out but
     not yet acknowledged is lost, with no dead-letter row and no alarm (the depth check
     reads 0 afterwards). Premium plans keep an append-only file and have an HA standby.
     Mini is fine for staging. Production needs a decision before MFB-2447 scales the
     worker up: premium-0, or Mini with that loss accepted and written down.
   - **Connections.** The queue needs almost nothing: a job is a few hundred bytes. Each
     web process holds up to 4 broker connections once it has published
     (`BROKER_POOL_LIMIT`). The worker holds a few for its main process and each of its
     2 children, one of them per child for the delivery count. Each Scheduler run and
     one-off dyno opens 1. Mini allows 20 in total, so if
     (web dynos × `WEB_CONCURRENCY` × 4) + 8 is over 20, take a larger plan. Raising the
     worker's concurrency adds about 2 per child. If the broker runs out of connections,
     the delivery count fails open: jobs still run, but uncounted.

   ```bash
   heroku addons:create heroku-redis:mini --as CELERY_BROKER -a <staging-app>
   ```

   ```bash
   heroku addons:create heroku-redis:premium-0 --as CELERY_BROKER -a cobenefits-api
   ```

   ```bash
   heroku redis:maxmemory CELERY_BROKER --policy noeviction -a <app>
   ```

2. **Preboot on the web dynos**, so a deploy never leaves the webhook unreachable.

   ```bash
   heroku features:enable preboot -a <app>
   ```

3. **Scheduler jobs.** Add the Scheduler add-on if the app has none:

   ```bash
   heroku addons:create scheduler:standard -a <app>
   ```

   Jobs can only be added in its dashboard (`heroku addons:open scheduler -a <app>`).
   Add four:

   | Job | Every | What |
   | --- | --- | --- |
   | `python manage.py check_benji_sms_broker` | 10 minutes | Broker alarms (above) |
   | `python manage.py retry_benji_sms_unsent` | 10 minutes | Retry of stored-but-unsent replies (MFB-2648) |
   | `python manage.py check_benji_sms_delivery` | 10 minutes | Delivery alarms (MFB-2441, [BENJI_SMS_ALARMS.md](BENJI_SMS_ALARMS.md#setup)) |
   | `python manage.py check_benji_sms_delivery --daily` | day, at a fixed hour | Daily delivery and spend alarms |

   Each run prints one summary line, alarm or not, so a working job is visible in the
   logs (what each prints is under [Production](#production)). The one exception: the
   broker check prints only its alarm when no broker is configured or it does not
   answer.

   ```bash
   heroku logs --process-type scheduler --num 200 -a <app>
   ```

4. **Sentry alert rules.** Alarms are ERROR logs, so they arrive as Sentry issues. Sentry
   groups events by message template. Each broker alarm kind (memory, depth, policy,
   unreachable, unconfigured) is its own issue, and every dead letter joins one issue.
   An alert on "a new issue is created" would therefore fire once and then go quiet.
   Instead, alert when an issue is seen more than 0 times in 15 minutes (with a
   threshold of 0, any interval Sentry offers works), and also when an issue changes
   from resolved to unresolved. Use a 10-minute action interval. Set up three rules:
   - logger `screener.management.commands.check_benji_sms_broker` (broker alarms)
   - logger `screener.tasks`, level error. This catches both `Benji SMS job
     dead-lettered` and `... could not be dead-lettered`, the case where the dead-letter
     row itself failed to write. Those are the only ERROR lines that logger writes.
   - logger `celery.worker.request` with the message containing `Hard time limit`: a
     job killed at 125 s, which writes no row.

   Staging and production both report to Sentry as `production` unless told otherwise.
   Set `SENTRY_ENVIRONMENT=staging` on the staging app and filter each rule by
   environment, so the staging test does not page for production. Staging has no
   `SENTRY_DSN` today, so there its alarms are only in `heroku logs`; this step matters
   once it has one.

   ```bash
   heroku config:set SENTRY_ENVIRONMENT=staging -a <staging-app>
   ```

5. **Deploy.** Migrations 0173 and 0174 apply in the usual migration step.

## Verifying on staging

```bash
heroku ps:scale worker=1 -a <staging-app>
```

```bash
heroku run python manage.py benji_sms_worker_check -a <staging-app>
```

```bash
heroku run python manage.py benji_sms_worker_check --fail -a <staging-app>
```

The first prints `Round trip OK`. The second prints `Forced failure dead-lettered after
2 attempt(s)`, and the row appears under Benji SMS dead letters in the admin. It fails if
the row records any other number of attempts, since that would mean the retry never ran.
Fire both alarms on purpose and confirm each is logged as its own alarm line (and, where
the app has a `SENTRY_DSN`, reaches Sentry as its own issue):

```bash
heroku run python manage.py check_benji_sms_broker --memory-threshold 0 --depth-threshold 0 -a <staging-app>
```

Delete the ping's dead-letter row from a shell afterwards. The admin is read-only.

## Production

Everything is provisioned before launch with SMS off; MFB-2447 turns it on. In order:

1. `BENJI_SMS_OUTBOUND_ENABLED` unset or off, and the `benji_sms` flag off for every
   white label. Everything below assumes it.

   ```bash
   heroku config:get BENJI_SMS_OUTBOUND_ENABLED -a cobenefits-api
   ```

   ```bash
   heroku run python manage.py shell -c "from screener.models import WhiteLabel; print([w.code for w in WhiteLabel.objects.all() if w.has_feature('benji_sms')])" -a cobenefits-api
   ```

   The second prints the white labels with the flag on: expect `[]`.

2. The broker: Provisioning step 1, with the plan decided there, and `noeviction`.
3. Preboot: step 2.
4. `BACKEND_DOMAIN` set to the public https origin that the Twilio webhook URLs will use
   ([BENJI_SMS_INBOUND.md](BENJI_SMS_INBOUND.md#urls-to-set-on-the-twilio-number)),
   with no path (a trailing slash is ignored). The inbound webhooks' signatures are
   checked against it, so with another value every text is refused with a 403. The
   status callback URL is built from it, so Twilio would post delivery statuses to the
   wrong host: they show up as "no status" alarms and Twilio webhook errors.

   ```bash
   heroku config:get BACKEND_DOMAIN -a cobenefits-api
   ```

5. The worker process type, from the `Procfile`. A new process type starts at zero
   dynos. After the production deploy, confirm that `heroku ps` shows the worker at zero
   (or not at all), and leave it there until MFB-2447 scales it up at launch.

   ```bash
   heroku ps -a cobenefits-api
   ```

6. The four Scheduler jobs: step 3.
7. The Sentry alert rules: step 4, and the delivery alarms' rules
   ([BENJI_SMS_ALARMS.md](BENJI_SMS_ALARMS.md#setup), step 2). Staging has no Sentry, so
   production is where they matter; without them an alarm is a Sentry issue that pages
   nobody.

**Each job does nothing while SMS is off.** With the switch off and no texts stored, each
job prints only its summary line, and no alarm. On production the web's log lines push
the Scheduler's out of `heroku logs` within minutes, so run each one once by hand:

```bash
heroku run python manage.py check_benji_sms_delivery --daily -a cobenefits-api
```

and likewise for the other three. Each should print:

| Job | Prints |
| --- | --- |
| `check_benji_sms_broker` | `Benji SMS broker: memory <n> bytes (<p>%), policy noeviction, 0 waiting.` |
| `retry_benji_sms_unsent` | `Benji SMS unsent retry: 0 queued (outbound SMS is off).` |
| `check_benji_sms_delivery` | `Benji SMS delivery: 0 with no status, 0 unsent past the retry, cache ok (...)` |
| `check_benji_sms_delivery --daily` | `Benji SMS delivery, last 24 h: 0 of 0 not delivered (0 filtered), 0 segments ...` |

The daily job reads the Twilio account's error alerts with the app's `TWILIO_SID` and
`TWILIO_TOKEN`, counting only alerts for Benji's webhook paths. It can still alarm with
SMS off in two ways. `could not read Twilio's error alerts` means the credentials are
missing or cannot read the account's Monitor log. `read the limit of 1000 Twilio error
alerts` counts alerts of every kind, so an account whose other webhooks fail that often
in a day trips it too. The broker check alarms on anything other than `noeviction`, or a
broker that does not answer: fix those before launch.

While the worker is at zero, a job queued in production waits on the broker, and the
depth alarm fires once 25 are waiting. Nothing queues a turn while the switch or the
`benji_sms` flag is off: neither the inbound webhook nor the unsent retry. The inbound
webhook does queue a media deletion for any picture, whatever the switch, so check in the
Twilio console that no number's messaging webhook points at the production host before
launch.

## Dead letters

A row means a job failed for good. That is one of three things:
- it failed every attempt;
- its retry could not be queued (a full or unreachable broker). Celery would otherwise
  delete it silently;
- it was delivered more than 3 times (`TooManyDeliveries`).

A row holds the task name and id, the conversation, the inbound SID, the attempt count and
the class of the last error, never its message.
Writing the row logs `Benji SMS job dead-lettered` at ERROR, which is the alarm. Rows
cascade with their conversation, in the ORM and in the database (migration 0174), so a
deletion request removes them too. If the conversation was already gone, the row keeps
neither the conversation nor the SID.

Three failures leave no row:
- **A job killed by the 125 s hard time limit.** Celery skips the failure hook then and logs
  `Hard time limit (125s) exceeded for screener.benji_sms_turn[<task id>]` (or
  `screener.benji_sms_reply_part`) at ERROR, which
  reaches Sentry. The 115 s soft limit normally ends the job first, through the hook, so it
  is dead-lettered.
- **The row itself failed to write** (for example, the database was unavailable). This is
  logged as `Benji SMS job <task id> (<task>) failed every attempt and could not be
  dead-lettered` at ERROR.
- **A job lost with a non-persistent broker** (see Provisioning, step 1).
