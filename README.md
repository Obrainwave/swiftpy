<p align="center"><a href="https://swiftpy.net" target="_blank"><img src="./red-black.png" width="400" alt="SwiftPY Logo"></a></p>

<p align="center">
<a href="https://github.com/obrainwave/swiftpy/actions"><img src="https://github.com/obrainwave/swiftpy/actions/workflows/ci.yml/badge.svg?branch=main" alt="Build Status"></a>
<a href="https://pypi.org/project/swiftpy-framework"><img src="https://img.shields.io/pypi/dm/swiftpy-framework" alt="Monthly Downloads"></a>
<a href="https://pypi.org/project/swiftpy-framework"><img src="https://img.shields.io/pypi/v/swiftpy-framework" alt="Latest Stable Version"></a>
<a href="https://pypi.org/project/swiftpy-framework"><img src="https://img.shields.io/pypi/l/swiftpy-framework" alt="License"></a>
</p>

## About SwiftPY

SwiftPY is an async-first Python web application framework with expressive, elegant syntax built on ASGI and PostgreSQL. We believe development must be an enjoyable and creative experience to be truly fulfilling. SwiftPY takes the pain out of development by easing common tasks used in many web and AI projects, such as:

- [Simple, fast ASGI routing engine](./documentations/2026-11-15-http-routing-middleware-and-exceptions.md).
- [Powerful dependency injection container and task-isolated context](./documentations/2026-11-15-core-application-di-and-config.md).
- Multiple back-ends for [cache](./documentations/2026-11-15-cache-events-and-queues.md), [file storage, and mail](./documentations/2026-11-15-filesystem-storage-and-mail.md).
- Expressive, async [Active Record ORM and query builder](./documentations/2026-11-15-orm-models-and-relationships.md).
- Declarative PostgreSQL [schema migrations and seeders](./documentations/2026-11-19-database-schema-and-blueprint.md).
- [At-least-once background job queues](./documentations/2026-11-15-cache-events-and-queues.md) and native [task scheduling](./documentations/2026-11-22-task-scheduling.md).
- [Real-time signed event broadcasting and WebSockets](./documentations/2026-11-15-websockets-and-admin.md).
- Native [AI client, RAG pipelines, tools, vector stores, and agents](./documentations/2026-11-15-ai-subsystem.md).

SwiftPY is accessible, strictly typed (`Python 3.12+` & PEP 561), and provides the tools required for large, robust applications.

## Quick Start & Example

Install `swiftpy-framework`, scaffold a new project, and start the development server in seconds:

```bash
pip install swiftpy-framework
swiftpy new my_app
cd my_app && swiftpy start --reload
```

Routes, schema validation, Active Record models, eager loading, and native AI compose cleanly in minimal Python:

```python
from __future__ import annotations

from swiftpy import Application, BaseSchema, Request
from swiftpy.ai import AI
from swiftpy.database.orm import HasMany, Model
from swiftpy.http.response import Response, created


class Post(Model):
    __fillable__ = ("user_id", "title", "body")

    id: int | None = None
    user_id: int | None = None
    title: str = ""
    body: str = ""


class User(Model):
    __fillable__ = ("name", "email")
    __hidden__ = ("password",)

    id: int | None = None
    name: str = ""
    email: str = ""
    password: str = ""
    posts = HasMany(Post)


class CreatePostSchema(BaseSchema):
    title: str
    body: str


app = Application(title="SwiftPY Blog API")


@app.get("/users/{user_id}")
async def show_user(request: Request, user_id: int) -> dict[str, object]:
    user = await User.with_("posts").where("id", user_id).first_or_fail()
    return user.to_dict()


@app.post("/users/{user_id}/posts")
async def publish_post(user_id: int, payload: CreatePostSchema) -> Response:
    post = await Post.create(user_id=user_id, **payload.to_dict())
    return created(post)


@app.post("/posts/{post_id}/summary")
async def summarize_post(post_id: int) -> dict[str, str]:
    post = await Post.find_or_fail(post_id)
    reply = await (
        AI.chat(model="gpt-4o-mini")
        .system("Summarize the article in two concise sentences.")
        .user(post.body)
        .send()
    )
    return {"summary": reply.content}
```

## Learning SwiftPY

SwiftPY pairs its official web documentation at [swiftpy.net](https://swiftpy.net) with a complete documentation series inside this repository, making it effortless to get started:

- [Installation & Quick Start](./documentations/2026-11-14-installation-quick-start.md) — set up PostgreSQL, Redis, `.env`, and your first API endpoints.
- [Application Architecture & Project Structure](./documentations/2026-11-21-application-architecture-and-project-structure.md) — learn the lifecycle, service container, controllers, repositories, and services.
- [Active Record ORM & Relationships](./documentations/2026-11-15-orm-models-and-relationships.md) — master models, eager loading, factories, and N+1 protection.
- [Native AI Subsystem](./documentations/2026-11-15-ai-subsystem.md) — build streaming chat, vector search, RAG pipelines, prompt templates, and deterministic AI tests.

## Agentic Development

SwiftPY's predictable structure (`app/`, `config/`, `database/`, `routes/`, `prompts/`), strict PEP 561 type annotations, generator CLI, and scaffolded `AGENTS.md` (included automatically by `swiftpy new`) make it ideal for AI coding agents—while `swiftpy.ai` gives your application first-class tools, memory backends, and autonomous agent loops out of the box:

```bash
swiftpy make:model Post -m -f
swiftpy make:agent SupportAgent
swiftpy make:tool OrderLookupTool
swiftpy make:prompt support/triage
```

```python
from __future__ import annotations

from swiftpy.ai import Agent, AgentMemory, CalculatorTool, tool


@tool
async def lookup_order(order_id: int) -> dict[str, object]:
    """Look up fulfillment status for a customer order ID."""
    return {"order_id": order_id, "status": "shipped"}


async def ask_support(question: str, session_id: str = "user-7") -> str:
    agent = Agent(
        name="SupportAgent",
        system_prompt="Help customers check order statuses and calculate totals.",
        tools=[lookup_order, CalculatorTool()],
        memory=AgentMemory(),
        model="gpt-4o-mini",
    )
    reply = await agent.run(question, session_id=session_id)
    return reply.content
```

## Contributing

Thank you for considering contributing to the SwiftPY framework! The contribution guide and local verification workflow can be found in [`CONTRIBUTING.md`](./CONTRIBUTING.md).

## Code of Conduct

In order to ensure that the SwiftPY community is welcoming to all, please review and abide by the standards outlined in [`CONTRIBUTING.md`](./CONTRIBUTING.md).

## Security Vulnerabilities

If you discover a security vulnerability within SwiftPY, please send an e-mail to Akeem Salau via [akeem@swiftpy.net](mailto:akeem@swiftpy.net). All security vulnerabilities will be promptly addressed.

## License

The SwiftPY framework is open-sourced software licensed under the [MIT license](./LICENSE).
