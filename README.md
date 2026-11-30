# Flowdesk AI

AI-powered product operations platform

Flowdesk is a workspace for support and product teams: customers, tickets, internal knowledge, and an operations agent in one place. The AI classifies tickets, answers from the knowledge base with sources, and chooses tools such as search, create, and update. It does not own the database.

The model proposes a classification or a tool call. Django checks the workspace, the role, and the payload, then stores the result. Sensitive writes stay pending until a person approves them.

## 1. Why Flowdesk?

Support work is split across tickets, customer records, and internal docs. A chat window on top of that data is not an operations tool: the model can invent a ticket key, skip a permission, or write a row nobody asked for.

Flowdesk keeps those workflows in the application and adds AI only where the result has a fixed shape.

**LLMs propose. The application validates. Humans approve sensitive actions.**

That line matches the code. FastAPI returns a plan or a structured analysis. Django executes reads, rejects invalid writes, and, by default, holds a valid write as a pending `AgentAction` until the same user approves it. An admin can turn that approval step off. Authorization still stays in Django.

## 2. Key Features

### AI ticket analysis

`POST /v1/analyses/tickets` returns a fixed object: category (`bug`, `feature_request`, `billing`, `general_inquiry`), suggested priority, summary, sentiment, suggested tags, and a confidence score. Django stores it as an `AIAnalysis` row. Suggested priority does not change the ticket.

Automatic analysis is off until an admin enables it. Anyone can still run Analyze ticket. If the model fails, the ticket remains and the analysis is marked failed. With no API key, a local keyword classifier (`flowdesk-local`) fills the same schema.

### RAG knowledge base

A source can be pasted text, an upload, or a public `http`/`https` URL. Uploads accept `.txt`, `.md`, `.html`, `.csv`, `.json`, `.pdf`, `.docx`, and images (`.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`), up to 8 MB. Private and loopback addresses are rejected. Django keeps the original file and, for documents, the extracted text. Images are stored with no extracted text and no chunks. A source can hold up to eight files. Adding a file does not copy that file’s text into the notes.

Click the source title to open it. The dialog is read-only until **Edit**. **Edit** turns on the title and the notes. Saving asks for confirmation. Notes are for hand edits. Saving them does not replace the stored file or its extracted text. A text-only source is the exception: its notes are the indexed body. The notes editor has headings, bold, italic, and lists. While editing, **Ask AI to add notes** drafts markdown from the source for a request you type. It does not run on its own. **Summary** writes a two- or three-line summary when you ask. It does not run when the source opens.

Click a file name to preview it in the app: PDFs use page navigation and zoom, images zoom, text, Markdown, JSON, and CSV are shown as content, and Word files are converted to HTML and sanitized before display. Other types show the file details. Every preview can download the original or open it. Those bytes are served from an authenticated endpoint. They are not a public media URL.

An agent or admin can change the title from Edit. A title change does not reindex the text. Viewers can open the source and the files. They cannot edit, add files, or delete.

A document with at least two headings, such as `EDUCATION` or `WORK EXPERIENCE`, is split on those headings. Each chunk keeps a section label (`education`, `experience`, `skills`, `projects`, `profile`, `training`, or the heading itself). A long section is split further, still under the same label. A document without those headings is split into overlapping chunks of about 700 characters, with 100 characters of overlap, up to 80 chunks, and those chunks have no section label.

PostgreSQL keeps the same vector in a `pgvector` column with an HNSW index (`vector_cosine_ops`). A question is embedded, the nearest chunks for that workspace and embedding model are loaded (up to 30), then re-ranked in Django: `0.35` cosine similarity and `0.65` lexical overlap. A section named in the question gets an extra `0.45` and is included even when it was outside the nearest 30. Chunks below `0.15` are dropped. The rank keeps the best chunk for each document and section, then the top three.

A direct question about one section is answered from that section’s text. Gemini is not called. A question that compares sections, or asks how or why, sends those top chunks to the model. A resume or CV question that does not name a section is answered from matching titles before any chunk search, so a request such as “all resumes” is not lost on a word that also appears in another document. Either way the response lists each document once, with its title, excerpt, and relevance. Brace markers left in Word extracts, such as `{Download the Gold Bet App on iOS}`, are stripped from the answer and the excerpts. If nothing is relevant enough, the answer is: “The knowledge base does not contain enough information to answer this question.”

Indexed text is the extracted document, the notes when they differ, and text extracted from extra files. The preview shows the original file. It does not show that index text in its place.

![Education question answered from the Resume source](docs/screenshots/knowledge-education.png)

![Experience question answered from the same Resume source](docs/screenshots/knowledge-experience.png)

### Ticket screenshots

A ticket can hold up to eight images under the description, on the ticket page and on the create form. Viewers see them. Agents add and remove them. The same authenticated file endpoint is used. Screenshots are not knowledge sources and are not embedded.

### AI operations agent

`POST /v1/agent/plan` may choose only these tools:

| Tool | What Django does |
| --- | --- |
| `search_tickets` | Read. Runs immediately. |
| `get_customer` | Read. Runs immediately. |
| `search_knowledge_base` | Read. Runs immediately. |
| `create_ticket` | Write. Validated, then held for approval by default. |
| `update_ticket` | Write. Same gate. |
| `add_ticket_comment` | Write. Same gate. |

Unknown tools are ignored. At most four calls run per turn. When a tool returns data, Django writes the reply from that data, including ticket links such as `[FD-1284](/tickets/<uuid>)`. The model does not invent the ticket id.

After the model returns a plan, a short set of rules replaces a few common mistakes. A CV, resume, guide, product FAQ, or a short product question (a product name plus a topic, such as payment methods) is searched in the knowledge base. The user does not have to say “knowledge” or “docs”. Weather, jokes, poems, and coding homework stay out of scope and get a short explanation of what the agent can do. A ticket count such as “how many open tickets” uses `search_tickets` with a status and an empty query, so the word “open” is not treated as a search term. Words that only mean “ticket” or “open” are dropped from other searches. A named customer lookup uses that name and does not list the whole roster.

The planner waits 8 seconds for Gemini. If that call fails or times out, the same rules run on the local planner (`flowdesk-local-agent`) and Django still receives the plan, including the knowledge-base route for product questions. Django waits up to 30 seconds for it. If the turn still fails, the thread shows an assistant message instead of leaving the question unanswered.

The thread shows the spoken reply. Completed tool cards are hidden, so a knowledge search does not dump `search_knowledge_base` JSON under the answer. A write that needs approval still shows Approve and Cancel.

Conversations are stored per user and workspace. On a follow-up, the planner receives the last eight messages from that conversation, capped at 4,000 characters. A reply that is only a ticket key, such as `FD-1284`, is stitched onto the previous unfinished update or comment. The workspace model setting is sent with the plan, so the same choice covers ticket analysis and the agent.

### Human-in-the-loop

A valid write becomes a pending `AgentAction` for the signed-in user. Approve runs the same ticket and comment serializers as the REST API and writes an activity log with the human as the actor. Cancel stores no ticket change. Viewers can ask questions. Applying a change requires an agent role. Another user or workspace cannot approve the action.

Workspace setting `require_agent_approval` defaults to true. If an admin turns it off, a valid write runs immediately after the same validation.

### Multi-tenancy and authorization

Every domain row belongs to an organization. The client sends a JWT and `X-Organization-Id`. Membership roles rank from viewer to agent, admin, and owner. Viewers read. Agents write. Admins delete, rename the workspace, and change AI settings. Access tokens last 30 minutes. Refresh tokens rotate for 7 days.

### Notifications

Creating a ticket, replying, adding an internal note, finishing an analysis, or indexing a knowledge source writes a notification for every accepted member of that workspace. A failed index is included. A failed analysis is not: the ticket page shows that state on its own. The bell and the notifications page read the same list. Mark as read is stored on the notification.

### Account and workspace

A member can update their name, email, and timezone (`UTC`, `Asia/Yerevan`, or `America/Los_Angeles`) and change their password. Password changes go through Django’s validators. An admin or owner can rename the workspace and its URL. Automatic analysis, approval, and the model stay on the organization and apply to both ticket analysis and the agent planner.

The sidebar counts `AgentAction` rows created this calendar month. There is no quota behind that number.

## 3. Architecture

```mermaid
flowchart LR
  UI["React, TypeScript, Vite"]
  API["Django REST Framework"]
  DB[("PostgreSQL 17")]
  VEC["pgvector HNSW"]
  AI["FastAPI AI service"]
  MODELS["Gemini or local models"]

  UI -->|"JWT, X-Organization-Id"| API
  API --> DB
  DB --> VEC
  API -->|"analysis, embeddings, answers, tool plans"| AI
  AI --> MODELS
```

FastAPI does not write application tables. Django calls it and decides what is stored. Redis holds the background queue for knowledge indexing and ticket analysis. A worker process takes jobs with `BRPOP` and writes the result back through Django.

In production, nginx serves the built frontend and proxies `/api`, `/admin`, and `/static` to Django, so the browser uses one origin. In development, Vite proxies the API to Django.

### Frontend

React 18, TypeScript, and Vite. Styled Components for the UI. React Query for server state. The app covers sign-in, a workspace shell, dashboard, tickets, customers, knowledge, the agent, notifications, and settings. Ticket search lives on the tickets page.

### Django API

Django owns authentication, workspace membership, business rules, and persistence: organizations, customers, tickets, comments, tags, knowledge documents and chunks, analyses, agent conversations, agent actions, and notifications. Serializers and role checks run before a write. Request logs include a request id, method, path, status, and duration. `/api/v1/health/` checks the process. `/api/v1/ready/` checks PostgreSQL.

### FastAPI AI service

The AI service exposes ticket analysis, embeddings, grounded answers, and agent planning. Each endpoint returns a structured result. `/health` and `/ready` are used as container checks in production.

### PostgreSQL and pgvector

Relational data lives in PostgreSQL 17. Knowledge chunk embeddings are also stored as `vector(128)` so retrieval can use an HNSW cosine index. A JSON copy of the embedding stays on the chunk for the hybrid re-rank.

### AI models

With `GEMINI_API_KEY` set, analysis and planning call Gemini (`generateContent` with a JSON schema). Embeddings call `gemini-embedding-001` at 128 dimensions. The default chat model is `gemma-4-26b-a4b-it`. Admins can also select `gemini-3.6-flash`. Django sends that workspace choice for ticket analysis and for the agent planner. A stored value outside those two models is sent as `gemma-4-26b-a4b-it`.

Embeddings need the key and have no local fallback. Each chunk is embedded with the `RETRIEVAL_DOCUMENT` task type and each question with `RETRIEVAL_QUERY`. Gemini returns unit-length vectors only at 3072 dimensions, so the AI service normalizes the 128-dimension vectors itself. Without a key, or when the call fails, indexing marks the source as failed with that reason, and a knowledge question returns a 503 (the agent tool says search is unavailable). A resume or CV title lookup needs no embedding and still works.

With an empty key, analysis uses keyword rules, answers are extractive, and the agent uses a rule planner (`flowdesk-local-agent`). If a Gemini plan call fails, the planner falls back to the rule planner. A plan waits 8 seconds before that fallback, so a slow model does not outlast Django’s 30 second wait. Ticket analysis does not fall back: a Gemini failure is stored as a failed analysis. A simple section lookup stays extractive even when a key is set, so that question does not spend a generation call.

## 4. AI architecture

### Ticket analysis pipeline

```text
Ticket title, description, customer
        →  Django
        →  FastAPI  POST /v1/analyses/tickets
        →  JSON schema (category, priority, summary, sentiment, tags, confidence)
        →  Pydantic validation
        →  AIAnalysis row
        →  Ticket page
```

Structured output keeps the model inside an enum and a schema. Django can store the row, render it, and count it on the dashboard without parsing free text. The ticket's own priority, status, assignee, and tags stay under the user.

### RAG pipeline

```text
Document, file, or URL
        →  original bytes stored privately; images stop here
        →  text extraction, private-URL rejection
        →  notes stay separate from that extracted text
        →  section split when the document has headings, otherwise size-based chunks
        →  128-d embedding (gemini-embedding-001)
        →  PostgreSQL + pgvector HNSW
        →  cosine candidates, plus any chunk in a named section
        →  hybrid rank (0.35 cosine, 0.65 lexical) and a 0.45 section boost
        →  best chunk per document and section, top three
        →  a resume or CV catalog question: match titles first
        →  one section: return that text
        →  a comparison or a how/why question: Gemini, then discard a draft
        →  strip Word brace markers from the answer
        →  one citation per document
```

The answer prompt asks for the final answer only. A reply that contains a draft, a constraint check, or a self-correction is discarded and replaced with the matching source sentences. Citations stay on the source list, beside the answer. Seeding waits up to a minute for the AI service, because the demo sources need its embeddings. If it never answers, the sources stay unindexed and the next `seed_demo` run indexes them.

### Agent and tool-calling pipeline

```text
User message
        →  Django  (length check, workspace, role)
        →  FastAPI  POST /v1/agent/plan
        →  Gemini, or the local planner if that call fails within 8 seconds
        →  revise the plan (product or document question, ticket count, customer name, filler words)
        →  tool name + arguments, limited to the six tools
        →  Django executes reads immediately
        →  Django validates writes
        →  pending AgentAction, unless approval is turned off
        →  Approve or Cancel
        →  ticket serializers, then the database
```

The model never receives a database connection. Ticket keys in the reply come from rows Django already loaded.

## 5. Human-in-the-loop safety model

```text
LLM
  ↓
Proposed tool call
  ↓
Django validation and role check
  ↓
Pending AgentAction
  ↓
Human approval when require_agent_approval is on
  ↓
Same serializers as the REST API
  ↓
Database and activity log
```

This split is what makes the agent usable in an interview discussion:

- The model cannot insert or update rows on its own.
- Permission checks stay in Django, next to the rest of the API.
- A write has an actor, a tool name, arguments, a status, and a result.
- Approve and cancel are explicit. Cancel does not change the ticket.
- Reads still do not wait. Search and lookup return immediately, built from the database.

Approval is the default, not a hard-coded law. The workspace flag exists so an admin can let validated writes run immediately. Invalid writes are explained and are not stored as pending actions.

## 6. Engineering highlights

- Split inference from authority: FastAPI returns structured results, Django persists them.
- Ticket analysis uses a JSON schema and Pydantic models, with a local classifier when no API key is set.
- Knowledge ingestion covers text, HTML, CSV, JSON, PDF, Word, images, and public URLs. Original files stay private and are previewed in the app. Notes stay separate from extracted text. A title rename does not reindex. A checksum rejects the same content twice.
- Embeddings are `gemini-embedding-001` only (128 dimensions, `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`). There is no local hashed vector. Indexing and search fail clearly when the key is missing.
- Retrieval uses pgvector HNSW for candidates, a hybrid cosine plus lexical rank, and a section match. A single-section question is answered from that section. Each document is cited once. Brace markers from Word extracts are stripped from answers.
- Redis is the job queue. Indexing a source and analyzing a ticket are pushed with `LPUSH` and finished by a worker, so those calls do not block the request.
- The agent planner is constrained to six tools. Product questions, document lookups, ticket counts, and named customers are corrected after the model replies. A failed Gemini plan falls back within 8 seconds, and Django writes the reply from the tool result. The thread shows that reply, not a completed tool dump.
- Writes go through a pending `AgentAction`, the existing serializers, and an activity log.
- Organizations isolate data. Roles gate reads, writes, deletes, workspace rename, and AI settings. JWTs rotate.
- Profile, password, and workspace name persist. Ticket, reply, analysis, and knowledge events become notifications. The sidebar counts this month’s agent actions.
- Development and production Compose projects are separate. Production refuses a debug flag, a wildcard host list, or a short or placeholder secret.
- Health and readiness checks, request ids, and GitHub Actions cover the Django suite, the AI-service tests, the frontend, and a PostgreSQL migration job.

## 7. Tech stack

**Frontend**

- React 18
- TypeScript
- Vite
- Styled Components
- TanStack Query
- `react-pdf` for PDF preview, `mammoth` for Word preview, DOMPurify before that HTML is shown

**Backend**

- Django
- Django REST Framework
- SimpleJWT
- drf-spectacular
- FastAPI
- Pydantic

**AI**

- Gemini structured output (`responseJsonSchema`)
- Tool planning
- RAG over retrieved chunks
- Embeddings (`gemini-embedding-001`, 128 dimensions)
- Local fallbacks for classification, answers, and planning (embeddings have none)

**Database**

- PostgreSQL 17
- pgvector
- HNSW (`vector_cosine_ops`)

**Infrastructure**

- Docker and Docker Compose
- nginx
- Gunicorn
- Uvicorn
- GitHub Actions

**Security**

- JWT access and rotating refresh tokens
- Organization tenancy
- Role checks (viewer, agent, admin, owner)
- Human approval for agent writes, on by default

Redis 8 is the broker for background jobs in both Compose files. Django pushes `index_document` and `analyze_ticket` onto the list `flowdesk:jobs`. The `worker` service runs `python manage.py work`. Tests run the same jobs inline, so the suite does not need a Redis server. Uploaded files live on the `media_data` volume, mounted at `/app/media` for the backend and the worker. That directory is not served as a public URL.

## 8. Quick start

You need Docker Desktop with Docker Compose. The first start builds images, migrates, and loads the demo workspace. Later starts reuse that database.

```bash
git clone https://github.com/koryun2/Flowdesk-AI.git
cd Flowdesk-AI
cp .env.example .env
docker compose up --build
```

PowerShell:

```powershell
git clone https://github.com/koryun2/Flowdesk-AI.git
cd Flowdesk-AI
Copy-Item .env.example .env
docker compose up --build
```

The API is ready when the backend log says the development server is listening on port 8000. Open http://localhost:5173.

Demo login: `koryun@flowdesk.ai` / `flowdesk`, workspace Flowdesk Labs.

| Service | URL |
| --- | --- |
| Web app | http://localhost:5173 |
| Django health | http://localhost:8000/api/v1/health/ |
| Django readiness | http://localhost:8000/api/v1/ready/ |
| API reference | http://localhost:8000/api/v1/docs/ |
| Django admin | http://localhost:8000/admin/ |
| FastAPI health | http://localhost:8001/health |
| FastAPI reference | http://localhost:8001/docs |

Knowledge indexing and search need `GEMINI_API_KEY`. Leave it empty only to run ticket analysis and the agent on the local models. To use Gemini, set the key in `.env` and recreate the AI container:

```bash
docker compose up -d --no-deps --force-recreate ai-service
```

Compose reads `.env`. A variable already set in the terminal wins. If this terminal was used for the production stack, clear `POSTGRES_PASSWORD` and `DJANGO_SECRET_KEY` first. The development database password is `flowdesk`.

```powershell
Remove-Item Env:POSTGRES_PASSWORD -ErrorAction SilentlyContinue
Remove-Item Env:DJANGO_SECRET_KEY -ErrorAction SilentlyContinue
```

```bash
unset POSTGRES_PASSWORD DJANGO_SECRET_KEY
```

`docker compose down` stops the stack and keeps the database. `docker compose down -v` deletes it. The next start seeds the demo again.

A short walkthrough once you are signed in:

1. Open ticket FD-1284 and read the stored category, summary, and sentiment.
2. On Knowledge, click a source title, then Edit. Notes stay off the stored file. Click a file name to preview it.
3. Ask how a customer should export a dataset over 50,000 rows and check the cited source.
4. On Agent, ask `Find unresolved export bugs`.
5. Ask a product or document question, such as how exports over 50,000 rows work. The reply is the answer, not a tool dump.
6. Ask for a ticket change, then Cancel. Nothing is written until Approve.

### Production

`compose.prod.yaml` is a separate Compose project (`flowdesk-prod`) with its own database volume. It does not mount source and does not publish PostgreSQL or Redis. Use a different terminal from development.

```bash
export DJANGO_SECRET_KEY="replace-with-your-own-secret-at-least-32-chars"
export POSTGRES_PASSWORD="replace-with-a-database-password"
export SEED_DEMO=true
docker compose -f compose.prod.yaml up --build
```

```powershell
$env:DJANGO_SECRET_KEY = "replace-with-your-own-secret-at-least-32-chars"
$env:POSTGRES_PASSWORD = "replace-with-a-database-password"
$env:SEED_DEMO = "true"
docker compose -f compose.prod.yaml up --build
```

The app is at http://localhost:8080. Leave `SEED_DEMO` unset for an empty database. Set it to `true` only when you want the demo account.

## 9. Configuration

Copy `.env.example` to `.env`. Do not commit `.env` or a real API key.

| Variable | Role |
| --- | --- |
| `DJANGO_SECRET_KEY` | Django secret. Production rejects placeholders and values shorter than 32 characters. |
| `DJANGO_DEBUG` | Development default is true. Production forces false. |
| `DJANGO_ALLOWED_HOSTS` | Host allowlist. Production rejects an empty list or `*`. |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Database. Development default password is `flowdesk`. Production requires `POSTGRES_PASSWORD`. |
| `GEMINI_API_KEY` | Required for embeddings (knowledge indexing and search). Empty keeps the local classifier and planner. |
| `GEMINI_MODEL` | Default chat model inside the AI service. Default `gemma-4-26b-a4b-it`. Ticket analysis and the agent planner use the workspace model instead. |
| `GEMINI_EMBEDDING_MODEL` | Default `gemini-embedding-001`. |
| `WEB_ORIGIN` | Public origin for the production stack. Default `http://localhost:8080`. |
| `WEB_PORT` | Published nginx port. Default `8080`. |
| `DJANGO_SECURE_COOKIES` | Set `true` behind TLS. |
| `SEED_DEMO` | Production only. `true` loads the demo workspace. |

Workspace AI settings are stored on the organization, not in `.env`: automatic analysis (default off), require agent approval (default on), and the model used for analysis and the agent planner (`gemma-4-26b-a4b-it` or `gemini-3.6-flash`).

## 10. Production architecture

```text
Browser
   │
   ▼
nginx :8080
   ├──  built React app
   ├──  /api, /admin, /static  →  Gunicorn (Django)
   └──  security headers (nosniff, Referrer-Policy, X-Frame-Options)
                │
                ├──  PostgreSQL 17 + pgvector   (not published)
                └──  Uvicorn (FastAPI)           (not published)
```

Production Compose runs Django under Gunicorn (2 workers) and the AI service under Uvicorn without reload. Images are built, not bind-mounted. Backend and AI containers define health checks against `/api/v1/ready/` and `/ready`. nginx is checked with a local GET. The Django process calls `validate_production_settings` and will not start when debug is on, the secret is a known placeholder or shorter than 32 characters, or `ALLOWED_HOSTS` is empty or `*`.

Behind TLS, set `WEB_ORIGIN` to the public `https` origin, `DJANGO_ALLOWED_HOSTS` to the host name, and `DJANGO_SECURE_COOKIES=true`.

This is a production-oriented layout for a portfolio deployment. It is not a claim that the product is a hosted, operated service.

## 11. API / documentation

- Django OpenAPI UI: http://localhost:8000/api/v1/docs/ and `/api/v1/schema/`
- FastAPI reference: http://localhost:8001/docs
- [flowdesk_ai_documentation.md](flowdesk_ai_documentation.md) — short notes on the same boundaries as this README
- [Flowdesk AI - Product & Technical Blueprint.pdf](<Flowdesk AI - Product & Technical Blueprint.pdf>) — earlier product and technical blueprint

Where the blueprint and the code disagree, the code is the source of truth. In particular, automatic ticket analysis now defaults to off, and the provider is Gemini.

## 12. Project status

**Implemented**

- Profile, workspace name, and password changes
- Notifications for new tickets, replies, finished analyses, and knowledge sources
- Sidebar count of agent actions created this month
- Workspace auth, registration, and role-based access
- Customers, tickets, comments, tags, and ticket search
- Optional ticket analysis and a manual analyze action
- Knowledge ingestion, source notes, extra files, on-demand summaries, and an in-app preview for PDF, images, text, and Word
- Gemini embeddings (`gemini-embedding-001`) with no local fallback, section-aware retrieval, title lookup for resumes and CVs, and one citation per document
- Private file storage and ticket screenshots under the description
- Redis queue for source indexing and ticket analysis, with a worker in Compose
- Agent planning, with product-question, document, ticket-count, and customer corrections, immediate reads, approval-gated writes, and saved conversations
- Agent thread shows the spoken reply; completed tool cards stay hidden; Approve and Cancel still show for writes
- Workspace AI settings for analysis, approval, and the analysis model
- Development and production Compose stacks, health checks, and CI

**Limits**

- Photo upload, two-factor authentication, and third-party integrations are not in the product
- Analysis suggestions are stored and shown. They do not change the ticket

**Intentionally out of the request path**

- The agent planner sees the recent saved conversation (last eight messages), not an unbounded transcript

## 13. Roadmap

Nothing in this list is required for the operations loop. Sensible next steps:

- Apply or dismiss analysis suggestions from the ticket page
