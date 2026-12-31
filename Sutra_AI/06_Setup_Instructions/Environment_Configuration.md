# Environment Configuration Guide (`.env`)

Copy `.env.example` to `.env` before running. **Never commit `.env` or real secrets to GitHub.**

## Core Application
| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_ENV` | `development` | Set to `production` when deploying |
| `DEMO_MODE` | `true` | Marks prototype synthetic data banner |
| `DEMO_AUTH_ENABLED` | `true` | Set to **`false`** in production |
| `CORS_ORIGINS` | `localhost:3000,5173` | Allowed frontend origins |
| `JWT_SECRET` | *(blank)* | 32+ char random HMAC secret (required in prod) |

## Database (`PostgreSQL / pgvector` + SQLite fallback)
| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | *(blank)* | Pooled PostgreSQL / Neon URL (blank = SQLite offline) |
| `DATABASE_URL_UNPOOLED` | *(blank)* | Direct URL for Alembic DDL migrations |
| `DB_FALLBACK_TO_SQLITE` | `true` | Set to `false` in strict production |

## AI, Voice & Observability
| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | `auto` | `auto` / `qwen` / `gemini` / `mock` |
| `QWEN_API_KEY` | *(blank)* | Groq API key for Qwen LLM |
| `QWEN_BASE_URL` | `https://api.groq.com/openai/v1` | OpenAI-compatible Groq endpoint |
| `QWEN_MODEL` | `qwen/qwen3.8-27b` | Primary LLM model ID |
| `GOOGLE_API_KEY` | *(blank)* | Optional Gemini fallback key |
| `VOICE_STT_PROVIDER` | `auto` | `auto` / `sarvam` / `gemini` / `mock` |
| `SARVAM_API_KEY` | *(blank)* | Sarvam AI key for EN/HI/MR speech-to-text & translation |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | *(blank)* | Optional Langfuse tracing |
| `SENSITIVE_CLASSIFIER_ENABLED` | `true` | Local `ComplementNB` safety guardrail (`233 KB`, no key) |

## Notifications (Email & WhatsApp)
| Variable | Default | Purpose |
| --- | --- | --- |
| `EMAIL_PROVIDER` | `disabled` | `disabled` / `console` / `smtp` / `resend` |
| `RESEND_API_KEY` | *(blank)* | Resend API key (free tier sends to signup email only) |
| `EMAIL_FROM` | `noreply@sutra-ai.local` | Verified sender address |
| `WHATSAPP_PROVIDER` | `disabled` | `disabled` / `console` / `twilio` |
| `TWILIO_ACCOUNT_SID` | *(blank)* | Twilio Account SID (`AC...`) |
| `TWILIO_AUTH_TOKEN` | *(blank)* | Twilio Auth Token |
| `TWILIO_WHATSAPP_FROM` | `whatsapp:+14155238886` | Assigned Twilio WhatsApp sender number |
| `TWILIO_CONTENT_SID` | *(blank)* | Twilio template ID (`HX...`) required on trial accounts |
| `WHATSAPP_DEFAULT_RECIPIENT` | *(blank)* | Comma-separated E.164 recipient numbers (`+91...`) |
| `WHATSAPP_VERIFY_SIGNATURE` | `true` | Validates `X-Twilio-Signature` HMAC-SHA1 on webhooks |

> **No Redis required:** Sutra AI uses an in-memory TTL cache, in-memory sliding-window rate limiter, and single-worker APScheduler (`--workers 1`).
