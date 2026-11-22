# Smile Dental Clinic WhatsApp assistant

A WhatsApp receptionist for the fictional Smile Dental Clinic in Pune. It answers questions about the clinic, shows available times, and books or cancels appointments. Edit [clinic.json](clinic.json) to change the address, hours, services, prices, FAQs, or booking schedule.

## Set up and run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Run the following from the repository root. `uv` uses the Python version in `.python-version`.

```sh
uv sync --locked
cp .env.example .env
```

Open `.env` and fill in these values.

| Variable | Where to get it |
| --- | --- |
| `WHATSAPP_APP_SECRET` | Meta App Dashboard under **App settings → Basic**. Used to authenticate every POST. |
| `WHATSAPP_VERIFY_TOKEN` | A random string you choose, for example with `openssl rand -hex 32`. Enter the same value in Meta's webhook configuration. |
| `WHATSAPP_ACCESS_TOKEN` | The access token from WhatsApp **API Setup** for the phone number. Use a fresh one for the phone test. |
| `WHATSAPP_PHONE_NUMBER_ID` | The **Phone number ID** shown in **API Setup**. |
| `OPENAI_API_KEY` | An API key for an OpenAI project with access to `OPENAI_MODEL`. |

The examples default to `gpt-5-mini`, Graph API `v26.0`, and the local `clinic.sqlite3` file. If you change `CLINIC_DB_PATH`, create its parent directory before running the migration.

```sh
# Create the SQLite file and apply the initial schema.
uv run --locked --env-file .env alembic upgrade head
uv run --locked --env-file .env alembic current

# Start one worker for the local database and message queue.
uv run --locked --env-file .env uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1
```

The app checks the SQLite file and migration revision at startup. SQLite stores appointments and the latest 20 successfully exchanged messages per WhatsApp phone-number ID (`wa_id`), including both sides of the conversation. Those messages are passed to the OpenAI agent on the next turn. Inbound text is queued before acknowledgment. A retry reuses a prepared reply or committed appointment outcome.

## Connect a real phone

1. In Meta's **WhatsApp → API Setup**, choose the test sender, add your phone as a test recipient, and send the test message to open the chat. [Meta Cloud API setup](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started)
2. With the server running, expose port 8000 over HTTPS. For example, if ngrok is configured locally, run `ngrok http 8000` in another terminal.
3. In the WhatsApp use case's **Configuration** panel, set the callback to your HTTPS URL followed by `/webhook`, enter the verify token from `.env`, and subscribe to the `messages` field for the WhatsApp Business Account. [Meta webhook setup](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/create-webhook-endpoint)
4. From the test recipient phone, open the WhatsApp chat with the test sender and run the walkthrough below.

### Sample messages

| Send from the same WhatsApp chat | Expected result |
| --- | --- |
| “What are your opening hours?” | Weekday and Saturday hours, including the weekday break and Sunday closure. |
| “How much is teeth cleaning?” | ₹1,200–₹2,500 per session, with the final fee confirmed after examination. |
| “Do you have any cleaning appointments next Monday?” | Available times for that date in Pune time. |
| “Please book the 10:00 am slot for Asha Patil, for teeth cleaning.” | A booking confirmation and an `SD-…` ID. Choose an offered time if 10:00 am is taken. |
| “I changed my mind.” | A follow-up question asking whether you want to cancel. |
| “Yes, cancel it.” | Cancellation of the same booking, using the booking ID from the conversation. |
| “Is that time available again?” | The cancelled time is available if it is still in the future and nobody else has booked it. |

Other questions to try include “Where are you located?”, “Do you take walk-ins?”, “Can I pay by UPI?”, and “What should I bring to my first visit?”

## Run the tests

```sh
uv run --locked pytest
```

The tests use temporary SQLite files, a scripted model through the Agents SDK, and a mocked WhatsApp API. They cover signed requests, booking and cancellation, reply retries, slot conflicts, and the per-user history limit.

The `starter` Git tag contains the webhook skeleton. The `final` tag contains the complete assistant and its tests.
