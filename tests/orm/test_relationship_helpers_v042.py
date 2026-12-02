from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import asyncpg
import pytest

from swiftpy import BaseSchema, Model, ModelCollection, Pivot
from swiftpy.database import Query
from swiftpy.database.orm import (
    BelongsTo,
    BelongsToMany,
    HasMany,
    HasOne,
    LazyLoadingDisabledError,
    ModelQueryBuilder,
)
from swiftpy.database.pool import DatabasePool
from swiftpy.database.query_builder import QueryBuilder


class V042User(Model):
    __table__ = "v042_users"
    __hidden__ = ("secret_token",)
    __guarded__ = []

    id: int
    name: str
    email: str
    secret_token: str = "hidden"

    profile = HasOne("V042Profile", foreign_key="user_id")
    chaperoned_profile = HasOne("V042Profile", foreign_key="user_id").chaperone()
    posts = HasMany("V042Post", foreign_key="user_id")
    published_posts = (
        HasMany("V042Post", foreign_key="user_id")
        .where("published", True)
        .order_by("id", "DESC")
    )
    latest_post = (
        HasMany("V042Post", foreign_key="user_id")
        .where("published", True)
        .order_by("views", "DESC")
        .limit(1)
    )
    top_two_posts = (
        HasMany("V042Post", foreign_key="user_id")
        .order_by("views", "DESC")
        .limit(2)
    )
    offset_posts = (
        HasMany("V042Post", foreign_key="user_id")
        .order_by("views", "DESC")
        .offset(1)
        .limit(1)
    )
    featured_posts = HasMany("V042Post", foreign_key="user_id").with_attributes(
        {"featured": True, "status": "featured"}
    )
    silent_default_posts = HasMany("V042Post", foreign_key="user_id").with_attributes(
        {"status": "draft_note"}, as_conditions=False
    )
    chaperoned_posts = HasMany("V042Post", foreign_key="user_id").chaperone()
    alias_chaperoned_posts = HasMany("V042Post", foreign_key="user_id").chaperone(
        "creator"
    )
    badges = (
        BelongsToMany(
            "V042Badge",
            pivot_table="v042_badge_user",
            foreign_pivot_key="user_id",
            related_pivot_key="badge_id",
        )
        .with_pivot("role", "score", "awarded_at")
        .with_timestamps()
        .order_by_pivot_desc("score")
    )
    memberships = (
        BelongsToMany(
            "V042Badge",
            pivot_table="v042_badge_user",
            foreign_pivot_key="user_id",
            related_pivot_key="badge_id",
        )
        .with_pivot(["role", "score"])
        .as_("membership")
        .order_by_pivot("awarded_at", "ASC")
    )
    custom_ts_badges = (
        BelongsToMany(
            "V042Badge",
            pivot_table="v042_badge_user",
            foreign_pivot_key="user_id",
            related_pivot_key="badge_id",
        )
        .with_timestamps("custom_created", "custom_updated")
        .order_by_pivot("awarded_at", "ASC")
    )
    top_badge = (
        BelongsToMany(
            "V042Badge",
            pivot_table="v042_badge_user",
            foreign_pivot_key="user_id",
            related_pivot_key="badge_id",
        )
        .with_pivot("score")
        .order_by_pivot_desc("score")
        .limit(1)
    )


class V042Profile(Model):
    __table__ = "v042_profiles"
    __guarded__ = []

    id: int
    user_id: int
    bio: str

    user = BelongsTo(V042User, foreign_key="user_id")


class V042Post(Model):
    __table__ = "v042_posts"
    __guarded__ = []

    id: int
    user_id: int
    title: str
    status: str = "open"
    code: str | None = None
    published: bool = False
    featured: bool = False
    pinned: bool = False
    views: int = 0

    user = BelongsTo(V042User, foreign_key="user_id")
    comments = HasMany("V042Comment", foreign_key="post_id")


class V042Comment(Model):
    __table__ = "v042_comments"
    __guarded__ = []

    id: int
    post_id: int
    author_name: str
    body: str
    approved: bool = False

    post = BelongsTo(V042Post, foreign_key="post_id")


class V042Badge(Model):
    __table__ = "v042_badges"
    __guarded__ = []

    id: int
    name: str
    tier: int = 1
    secret_code: str = "internal"

    users = BelongsToMany(
        V042User,
        pivot_table="v042_badge_user",
        foreign_pivot_key="badge_id",
        related_pivot_key="user_id",
    )


class V042SecretBadge(Model):
    __table__ = "v042_badges"
    __hidden__ = ("secret_code",)
    __guarded__ = []

    id: int
    name: str
    tier: int = 1
    secret_code: str = "internal"


class V042HiddenPivotUser(Model):
    __table__ = "v042_users"
    __guarded__ = []

    id: int
    name: str
    email: str

    secret_memberships = (
        BelongsToMany(
            V042SecretBadge,
            pivot_table="v042_badge_user",
            foreign_pivot_key="user_id",
            related_pivot_key="badge_id",
        )
        .with_pivot("role", "notes")
        .with_timestamps()
        .as_("membership")
    )
    empty_pivot_badges = BelongsToMany(
        V042Badge,
        pivot_table="v042_badge_user",
        foreign_pivot_key="user_id",
        related_pivot_key="badge_id",
    ).with_pivot().with_pivot([])


class V042AmbiguousNote(Model):
    __table__ = "v042_posts"
    __guarded__ = []

    id: int
    user_id: int
    title: str

    author = BelongsTo(V042User, foreign_key="user_id")
    reviewer = BelongsTo(V042User, foreign_key="user_id")


class V042StrictLazyUser(Model):
    __table__ = "v042_users"
    prevent_lazy_loading: ClassVar[bool] = True
    __guarded__ = []

    id: int
    name: str
    email: str

    posts = HasMany(V042Post, foreign_key="user_id")


class V042Category(Model):
    __table__ = "v042_categories"
    __guarded__ = []

    id: int
    parent_id: int | None = None
    name: str
    active: bool = True

    children = HasMany("V042Category", foreign_key="parent_id")
    parent = BelongsTo("V042Category", foreign_key="parent_id")


class V042CollisionChild(Model):
    __table__ = "v042_profiles"
    __guarded__ = []

    id: int
    user_id: int
    bio: str


class PostInputSchema(BaseSchema):
    title: str
    published: bool = False
    views: int = 0
    featured: bool = False


class V042LatestHasOneUser(Model):
    __table__ = "v042_users"
    __guarded__ = []

    id: int
    name: str
    email: str

    # HasOne ordered without explicit .limit(1) must still window to 1 row per parent
    top_post = HasOne(V042Post, foreign_key="user_id").order_by("views", "DESC")


class V042PivotItem(Model):
    __table__ = "v042_pivot_items"
    __guarded__ = []

    id: int
    name: str
    pivot: str = "field-pivot"
    tier: int = 1
    created_at: datetime | None = None


class V042PivotCompatUser(Model):
    __table__ = "v042_users"
    __guarded__ = []

    id: int
    name: str
    email: str

    # Bare "created_at" in latest() and "id" in where() exist on BOTH tables
    # Default "pivot" accessor must NOT crash when target model has a literal "pivot" column
    items = (
        BelongsToMany(
            V042PivotItem,
            pivot_table="v042_pivot_item_user",
            foreign_pivot_key="user_id",
            related_pivot_key="item_id",
        )
        .with_timestamps()
        .latest("created_at")
    )
    items_with_defaults = (
        BelongsToMany(
            V042PivotItem,
            pivot_table="v042_pivot_item_user",
            foreign_pivot_key="user_id",
            related_pivot_key="item_id",
        )
        .with_attributes({"tier": 9})
        .with_timestamps()
    )
    explicit_pivot_collision = (
        BelongsToMany(
            V042PivotItem,
            pivot_table="v042_pivot_item_user",
            foreign_pivot_key="user_id",
            related_pivot_key="item_id",
        )
        .as_("pivot")
    )


def _call_invalid(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    return fn(*args, **kwargs)


def _dynamic_attr(obj: object, name: str) -> Any:
    return getattr(obj, name)


def track_select_queries(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    recorded: list[str] = []
    orig_get = QueryBuilder.get

    async def _tracked_get(qb_self: QueryBuilder) -> list[dict[str, Any]]:
        sql, _ = qb_self.to_sql()
        recorded.append(sql)
        return await orig_get(qb_self)

    monkeypatch.setattr(QueryBuilder, "get", _tracked_get)
    return recorded


async def setup_v042_schema(pool_wrapper: DatabasePool) -> None:
    pool = pool_wrapper.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            DROP TABLE IF EXISTS v042_pivot_item_user CASCADE;
            DROP TABLE IF EXISTS v042_pivot_items CASCADE;
            DROP TABLE IF EXISTS v042_comments CASCADE;
            DROP TABLE IF EXISTS v042_badge_user CASCADE;
            DROP TABLE IF EXISTS v042_badges CASCADE;
            DROP TABLE IF EXISTS v042_posts CASCADE;
            DROP TABLE IF EXISTS v042_profiles CASCADE;
            DROP TABLE IF EXISTS v042_categories CASCADE;
            DROP TABLE IF EXISTS v042_users CASCADE;

            CREATE TABLE v042_users (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                secret_token TEXT NOT NULL DEFAULT 'hidden'
            );

            CREATE TABLE v042_profiles (
                id SERIAL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES v042_users(id) ON DELETE CASCADE,
                bio TEXT NOT NULL
            );

            CREATE TABLE v042_posts (
                id SERIAL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES v042_users(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                code TEXT UNIQUE,
                published BOOLEAN NOT NULL DEFAULT FALSE,
                featured BOOLEAN NOT NULL DEFAULT FALSE,
                pinned BOOLEAN NOT NULL DEFAULT FALSE,
                views INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE v042_comments (
                id SERIAL PRIMARY KEY,
                post_id INTEGER NOT NULL REFERENCES v042_posts(id) ON DELETE CASCADE,
                author_name TEXT NOT NULL,
                body TEXT NOT NULL,
                approved BOOLEAN NOT NULL DEFAULT FALSE
            );

            CREATE TABLE v042_badges (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                tier INTEGER NOT NULL DEFAULT 1,
                secret_code TEXT NOT NULL DEFAULT 'internal'
            );

            CREATE TABLE v042_badge_user (
                id SERIAL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES v042_users(id) ON DELETE CASCADE,
                badge_id INTEGER NOT NULL REFERENCES v042_badges(id) ON DELETE CASCADE,
                role TEXT NOT NULL DEFAULT 'member',
                notes TEXT,
                score INTEGER NOT NULL DEFAULT 0 CHECK (score >= 0),
                awarded_at INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ,
                updated_at TIMESTAMPTZ,
                custom_created TIMESTAMPTZ,
                custom_updated TIMESTAMPTZ
            );

            CREATE TABLE v042_categories (
                id SERIAL PRIMARY KEY,
                parent_id INTEGER REFERENCES v042_categories(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                active BOOLEAN NOT NULL DEFAULT TRUE
            );

            CREATE TABLE v042_pivot_items (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                pivot TEXT NOT NULL DEFAULT 'field-pivot',
                tier INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE TABLE v042_pivot_item_user (
                id SERIAL PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES v042_users(id) ON DELETE CASCADE,
                item_id INTEGER NOT NULL REFERENCES v042_pivot_items(id) ON DELETE CASCADE,
                created_at TIMESTAMPTZ,
                updated_at TIMESTAMPTZ
            );
            """
        )


def test_sql_generation_and_validation_v042() -> None:
    # 1. Callable where() / or_where() grouping SQL & validation
    sql, bindings = (
        Query.table("users")
        .where("active", True)
        .where(lambda q: q.where("votes", ">", 100).or_where("role", "admin"))
        .to_sql()
    )
    assert sql == (
        'SELECT * FROM "users" WHERE "active" = $1 AND ("votes" > $2 OR "role" = $3)'
    )
    assert bindings == [True, 100, "admin"]

    msql, mbindings = (
        V042User.where("name", "Alice")
        .or_where(lambda q: q.where("email", "a@x.dev").where("name", "Bob"))
        .to_sql()
    )
    assert msql == (
        'SELECT * FROM "v042_users" WHERE "name" = $1 OR ("email" = $2 AND "name" = $3)'
    )
    assert mbindings == ["Alice", "a@x.dev", "Bob"]

    async def bad_async_cb(q: object) -> None:
        return None

    with pytest.raises(TypeError, match="synchronous"):
        V042User.where(bad_async_cb)

    def _identity_qb(q: ModelQueryBuilder[V042User]) -> ModelQueryBuilder[V042User]:
        return q

    with pytest.raises(TypeError, match="does not accept"):
        _call_invalid(V042User.where, _identity_qb, 1)

    # 2. Relation modifier copy-on-chain immutability
    base_rel = HasMany(V042Post, foreign_key="user_id")
    filtered_rel = base_rel.where("published", True).with_attributes({"featured": True})
    assert len(base_rel._query_modifiers) == 0
    assert len(base_rel._pending_attributes) == 0
    assert len(filtered_rel._query_modifiers) == 2

    # 3. where_has callback grouping + relation modifiers + strip ORDER BY/LIMIT
    wh_sql, wh_bindings = V042User.where_has(
        "featured_posts",
        lambda q: q.where("views", ">", 50).or_where("pinned", True),
    ).to_sql()
    assert 'AND ("featured" = $1 AND "status" = $2)' in wh_sql
    assert 'AND ("views" > $3 OR "pinned" = $4)' in wh_sql
    assert "ORDER BY" not in wh_sql
    assert "LIMIT" not in wh_sql
    assert wh_bindings[:4] == [True, "featured", 50, True]

    # 4. Self-referential with_count / with_exists aliasing SQL
    cat_sql, cat_bindings = (
        V042Category.with_count({"children": lambda q: q.where("active", True)})
        .with_exists("children as has_child")
        .to_sql()
    )
    assert 'FROM "v042_categories" AS "__sp_agg_0"' in cat_sql
    assert '"__sp_agg_0"."parent_id" = "v042_categories"."id"' in cat_sql
    assert 'AS "children_count"' in cat_sql
    assert 'EXISTS (SELECT 1 FROM "v042_categories" AS "__sp_agg_1"' in cat_sql
    assert 'AS "has_child"' in cat_sql
    assert cat_bindings == [True]

    # 5. Validation errors across helpers
    with pytest.raises(TypeError, match="mapping"):
        _call_invalid(HasMany(V042Post).with_attributes, ["invalid"])
    with pytest.raises(TypeError, match="bool"):
        _call_invalid(
            HasMany(V042Post).with_attributes, {"a": 1}, as_conditions="yes"
        )
    with pytest.raises(ValueError, match="Invalid"):
        HasMany(V042Post).with_attributes({"bad col": 1})
    with pytest.raises(ValueError, match="cannot start with '_'"):
        HasMany(V042Post).chaperone("_secret")
    with pytest.raises(TypeError, match="only supported on HasMany and HasOne"):
        V042User(id=1, name="A", email="a@x.dev").badges.chaperone()
    with pytest.raises(ValueError, match="cannot start with '_'"):
        BelongsToMany(V042Badge).as_("_internal")
    with pytest.raises(ValueError, match="Direction"):
        BelongsToMany(V042Badge).order_by_pivot("score", "SIDEWAYS")
    with pytest.raises(TypeError, match="expects a Model or sequence of Models"):
        _call_invalid(V042Post.where_attached_to, "not-a-model")
    with pytest.raises(ValueError, match="Multiple relationships"):
        V042AmbiguousNote.where_attached_to(V042User(id=1, name="A", email="a@x.dev"))
    with pytest.raises(TypeError, match="does not|targets"):
        V042Post.where_attached_to(V042Badge(id=1, name="B"), "user")
    with pytest.raises(ValueError, match="Invalid column list"):
        V042User.with_("posts:")
    with pytest.raises(TypeError, match="synchronous"):
        V042User.with_({"posts": bad_async_cb})
    with pytest.raises(ValueError, match="not defined"):
        V042User.with_count("nonexistent")


async def test_relation_query_and_strict_lazy_loading(
    ensure_db_pool: DatabasePool,
) -> None:
    await setup_v042_schema(ensure_db_pool)

    alice = await V042User.create(name="Alice", email="alice@v042.test")
    await alice.posts.create(title="Draft", published=False, views=10)
    await alice.posts.create(title="Live A", published=True, views=100)
    await alice.posts.create(title="Live B", published=True, views=250)

    strict_user = V042StrictLazyUser._hydrate(
        {"id": alice.id, "name": alice.name, "email": alice.email}
    )
    # Normal attribute access raises LazyLoadingDisabledError
    with pytest.raises(LazyLoadingDisabledError, match="Lazy loading is disabled"):
        _ = strict_user.posts

    # Model.relation_query bypasses descriptor cache safely & supports snake/camel lookup
    live_posts = await (
        V042User.relation_query(alice, "published_posts").where("views", ">", 150).get()
    )
    assert isinstance(live_posts, ModelCollection)
    assert [p.title for p in live_posts] == ["Live B"]

    camel_latest = await V042User.relation_query(alice, "latestPost").get()
    assert [p.title for p in camel_latest] == ["Live B"]

    strict_posts = await V042StrictLazyUser.relation_query(strict_user, "posts").get()
    assert len(strict_posts) == 3

    await ensure_db_pool.get_pool().execute("SELECT 1")


async def test_chaperone_and_cycle_safe_to_dict(
    ensure_db_pool: DatabasePool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await setup_v042_schema(ensure_db_pool)

    alice = await V042User.create(name="Alice", email="chaperone@v042.test")
    await alice.posts.create(title="First", published=True)
    await alice.posts.create(title="Second", published=False)
    await V042Profile.create(user_id=alice.id, bio="Engineer")

    # 1. Eager-loaded chaperone on HasMany + HasOne
    users = await V042User.with_("chaperoned_posts", "chaperoned_profile").get()
    u = users[0]
    assert len(u.chaperoned_posts) == 2
    for post in u.chaperoned_posts:
        assert post.user is u
    assert u.chaperoned_profile is not None
    assert u.chaperoned_profile.user is u

    # Cycle-safe serialization without RecursionError; keeps __hidden__ secret_token hidden
    as_dict = u.to_dict()
    assert "secret_token" not in as_dict
    assert len(as_dict["chaperoned_posts"]) == 2
    assert "user" not in as_dict["chaperoned_posts"][0]

    # 2. Explicit non-declared inverse name ("creator") + query-time .chaperone()
    queries = track_select_queries(monkeypatch)
    creator_posts = await u.alias_chaperoned_posts.get()
    assert len(creator_posts) == 2
    assert creator_posts[0].creator is u
    assert creator_posts[0].to_dict()["creator"]["name"] == "Alice"
    assert len(queries) == 1

    # 3. Runtime query-time .chaperone() on plain relation & save/create
    p_list = await u.posts.chaperone("author").get()
    assert p_list[0].author is u
    created = await u.posts.chaperone("author").create(title="Saved Chaperoned")
    assert created.author is u

    # 4. Field collision check on chaperone()
    collision_rel = HasMany(V042CollisionChild, foreign_key="user_id").chaperone("id")
    collision_rel.owner_cls = V042User
    collision_rel.name = "bad_rel"
    with pytest.raises(ValueError, match="collides with column"):
        await collision_rel.eager_load([u])


async def test_constrained_definitions_partitioned_window_and_attributes(
    ensure_db_pool: DatabasePool,
) -> None:
    await setup_v042_schema(ensure_db_pool)

    u1 = await V042User.create(name="U1", email="u1@v042.test")
    u2 = await V042User.create(name="U2", email="u2@v042.test")
    u3 = await V042User.create(name="U3", email="u3@v042.test")

    # U1: 3 posts (2 published, 1 featured)
    await u1.posts.create(title="U1 Draft", published=False, views=500)
    await u1.posts.create(title="U1 Pub 10", published=True, views=10)
    await u1.posts.create(title="U1 Pub 90", published=True, views=90)
    await u1.featured_posts.create(title="U1 Feat", published=True, views=20)

    # U2: 2 posts (2 published, 0 featured)
    await u2.posts.create(title="U2 Pub 5", published=True, views=5)
    await u2.posts.create(title="U2 Pub 40", published=True, views=40)

    # U3: 0 featured, 1 draft
    await u3.posts.create(title="U3 Draft Only", published=False, views=1)

    # 1. Constrained eager load matches only published posts
    loaded_users = await V042User.order_by("id", "ASC").with_("published_posts").get()
    assert [p.title for p in loaded_users[0].published_posts] == [
        "U1 Feat",
        "U1 Pub 90",
        "U1 Pub 10",
    ]
    assert [p.title for p in loaded_users[1].published_posts] == [
        "U2 Pub 40",
        "U2 Pub 5",
    ]
    assert list(loaded_users[2].published_posts) == []

    # 2. Per-parent ROW_NUMBER() windowing with limit(1) and limit(2) + offset(1)
    top_one = await V042User.order_by("id", "ASC").with_("latest_post").get()
    assert [p.title for p in top_one[0].latest_post] == ["U1 Pub 90"]
    assert [p.title for p in top_one[1].latest_post] == ["U2 Pub 40"]
    assert list(top_one[2].latest_post) == []

    top_two = await V042User.order_by("id", "ASC").with_("top_two_posts").get()
    assert len(top_two[0].top_two_posts) == 2
    assert len(top_two[1].top_two_posts) == 2
    assert len(top_two[2].top_two_posts) == 1

    off_one = await V042User.order_by("id", "ASC").with_("offset_posts").get()
    assert [p.title for p in off_one[0].offset_posts] == ["U1 Pub 90"]
    assert [p.title for p in off_one[1].offset_posts] == ["U2 Pub 5"]

    # 3. where_has honors relationship definition constraints (.featured_posts)
    feat_owners = await V042User.where_has("featured_posts").get()
    assert [u.name for u in feat_owners] == ["U1"]

    # 4. with_attributes default values & override & as_conditions=False
    feat_loaded = await V042User.where("id", u1.id).with_("featured_posts").first_or_fail()
    assert [p.title for p in feat_loaded.featured_posts] == ["U1 Feat"]
    assert feat_loaded.featured_posts[0].status == "featured"

    explicit_override = await u1.featured_posts.create(
        title="Custom Status Feat", status="priority"
    )
    assert explicit_override.featured is True
    assert explicit_override.status == "priority"

    silent_created = await u1.silent_default_posts.create(title="Silent Note")
    assert silent_created.status == "draft_note"
    silent_list = await u1.silent_default_posts.get()
    # as_conditions=False does not filter out posts with other status values
    assert len(silent_list) > 1


async def test_save_save_many_and_create_many_transactions(
    ensure_db_pool: DatabasePool,
) -> None:
    await setup_v042_schema(ensure_db_pool)

    user = await V042User.create(name="Author", email="author@v042.test")
    unsaved = V042Post(title="Brand New", views=5)
    saved = await user.featured_posts.save(unsaved)
    assert saved.id is not None
    assert saved.user_id == user.id
    assert saved.featured is True
    assert saved.status == "featured"

    # Dirty existing model update via save()
    saved.views = 55
    await user.posts.save(saved)
    reloaded = await V042Post.find(saved.id)
    assert reloaded is not None and reloaded.views == 55

    # save_many returns ModelCollection and rejects invalid element type rolling back transaction
    batch = await user.posts.save_many(
        [V042Post(title="Batch 1"), V042Post(title="Batch 2")]
    )
    assert isinstance(batch, ModelCollection)
    assert len(batch) == 2

    # create() with BaseSchema & create_many()
    from_schema = await user.posts.create(PostInputSchema(title="Schema Post", views=77))
    assert from_schema.user_id == user.id
    assert from_schema.views == 77

    many = await user.posts.create_many(
        [{"title": "Many 1"}, PostInputSchema(title="Many 2", published=True)]
    )
    assert isinstance(many, ModelCollection)
    assert [m.title for m in many] == ["Many 1", "Many 2"]

    with pytest.raises(TypeError, match="expects an iterable"):
        await _call_invalid(user.posts.create_many, {"title": "Oops"})

    # Atomicity: BelongsToMany.save creates badge & attaches pivot row together
    new_badge = V042Badge(name="Architect", tier=3)
    saved_badge = await user.badges.save(new_badge, role="creator", score=99, awarded_at=5)
    assert saved_badge.id is not None
    fetched_badges = await user.badges.get()
    assert len(fetched_badges) == 1
    assert fetched_badges[0].pivot.role == "creator"

    # Genuine transaction rollback tests on mid-batch DB failures (empty start -> 0 committed rows)
    tx_user_a = await V042User.create(name="TxSaveMany", email="tx-sm@v042.test")
    assert await V042Post.where("user_id", tx_user_a.id).count() == 0
    with pytest.raises(asyncpg.UniqueViolationError):
        await tx_user_a.posts.save_many(
            [
                V042Post(title="First Valid", code="dup-save-many"),
                V042Post(title="Second Conflict", code="dup-save-many"),
            ]
        )
    assert await V042Post.where("user_id", tx_user_a.id).count() == 0

    tx_user_b = await V042User.create(name="TxCreateMany", email="tx-cm@v042.test")
    assert await V042Post.where("user_id", tx_user_b.id).count() == 0
    with pytest.raises(asyncpg.UniqueViolationError):
        await tx_user_b.posts.create_many(
            [
                {"title": "First Created", "code": "dup-create-many"},
                {"title": "Second Conflict", "code": "dup-create-many"},
            ]
        )
    assert await V042Post.where("user_id", tx_user_b.id).count() == 0

    tx_user_c = await V042User.create(name="TxBtmSave", email="tx-btm@v042.test")
    assert len(await tx_user_c.badges.get()) == 0
    with pytest.raises(asyncpg.CheckViolationError):
        await tx_user_c.badges.save(
            V042Badge(name="RollbackOnlyBadge", tier=9),
            role="invalid",
            score=-1,
        )
    assert await V042Badge.where("name", "RollbackOnlyBadge").count() == 0
    assert await Query.table("v042_badge_user").where("user_id", tx_user_c.id).count() == 0


async def test_belongs_to_many_pivot_helpers(
    ensure_db_pool: DatabasePool,
) -> None:
    await setup_v042_schema(ensure_db_pool)

    u1 = await V042User.create(name="P1", email="p1@v042.test")
    u2 = await V042User.create(name="P2", email="p2@v042.test")
    b1 = await V042Badge.create(name="Gold", tier=1)
    b2 = await V042Badge.create(name="Silver", tier=2)
    b3 = await V042Badge.create(name="Bronze", tier=3)

    await u1.badges.attach(b1, role="owner", score=10, awarded_at=30)
    await u1.badges.attach(b2, role="editor", score=50, awarded_at=10)
    await u1.badges.attach(b3, role="viewer", score=30, awarded_at=20)
    await u2.badges.attach(b2, role="lead", score=90, awarded_at=5)

    # 1. Eager-loaded with_pivot + with_timestamps + order_by_pivot_desc
    users = await V042User.order_by("id", "ASC").with_("badges").get()
    u1_badges = users[0].badges
    assert [b.name for b in u1_badges] == ["Silver", "Bronze", "Gold"]
    assert isinstance(u1_badges[0].pivot, Pivot)
    assert u1_badges[0].pivot.role == "editor"
    assert u1_badges[0].pivot["score"] == 50
    assert "score" in u1_badges[0].pivot
    assert u1_badges[0].pivot.created_at is not None
    assert u1_badges[0].pivot.updated_at is not None
    assert u1_badges[0].to_dict()["pivot"]["role"] == "editor"

    # Hide pivot from serialized output
    u1_badges.make_hidden("pivot")
    assert "pivot" not in u1_badges[0].to_dict()

    # 2. Custom accessor via .as_("membership") & ascending pivot order
    as_loaded = await V042User.where("id", u1.id).with_("memberships").first_or_fail()
    assert [b.name for b in as_loaded.memberships] == ["Silver", "Bronze", "Gold"]
    assert as_loaded.memberships[0].membership.role == "editor"
    assert as_loaded.memberships[0].to_dict()["membership"]["score"] == 50

    # 3. Custom timestamp column names via with_timestamps(created, updated)
    u3 = await V042User.create(name="CustomTS", email="cts@v042.test")
    await u3.custom_ts_badges.attach(b1, awarded_at=1)
    cts_list = await u3.custom_ts_badges.get()
    assert cts_list[0].pivot.custom_created is not None
    assert cts_list[0].pivot.custom_updated is not None

    # 4. Lazy order_by_pivot_desc / order_by_pivot
    by_awarded = await u1.memberships.order_by_pivot_desc("awarded_at").get()
    assert [b.name for b in by_awarded] == ["Gold", "Bronze", "Silver"]

    by_score_asc = await u1.memberships.order_by_pivot("score", "ASC").get()
    assert [b.name for b in by_score_asc] == ["Gold", "Bronze", "Silver"]
    assert [b.membership.score for b in by_score_asc] == [10, 30, 50]

    plain_badges = (
        BelongsToMany(
            V042Badge,
            pivot_table="v042_badge_user",
            foreign_pivot_key="user_id",
            related_pivot_key="badge_id",
        )
        .with_pivot("awarded_at")
    )
    plain_badges.owner_cls = V042User
    plain_badges.name = "plain_badges"
    asc_lazy = await plain_badges.query(u1).order_by_pivot("awarded_at", "ASC").get()
    assert [b.name for b in asc_lazy] == ["Silver", "Bronze", "Gold"]
    assert [_dynamic_attr(b, "pivot").awarded_at for b in asc_lazy] == [10, 20, 30]

    # 5. Per-parent windowed BelongsToMany with limit(1)
    top_users = await V042User.where_in("id", [u1.id, u2.id]).order_by("id", "ASC").with_("top_badge").get()
    assert [b.name for b in top_users[0].top_badge] == ["Silver"]
    assert top_users[0].top_badge[0].pivot.score == 50
    assert [b.name for b in top_users[1].top_badge] == ["Silver"]
    assert top_users[1].top_badge[0].pivot.score == 90


async def test_where_attached_to_where_relation_and_grouped_where_has(
    ensure_db_pool: DatabasePool,
) -> None:
    await setup_v042_schema(ensure_db_pool)

    u1 = await V042User.create(name="Alice", email="a@rel.test")
    u2 = await V042User.create(name="Bob", email="b@rel.test")
    u3 = await V042User.create(name="Cara", email="c@rel.test")

    await u1.posts.create(title="A Feat", published=True, featured=True, views=200)
    await u1.posts.create(title="A Draft", published=False, featured=False, views=10)
    await u2.posts.create(title="B Pinned", published=False, pinned=True, views=300)
    await u3.posts.create(title="C Quiet", published=False, featured=False, pinned=False, views=5)

    badge = await V042Badge.create(name="Core", tier=1)
    await u1.badges.attach(badge, score=10)
    await u3.badges.attach(badge, score=20)

    # 1. where_attached_to on single model, collection, empty list, OR, and BelongsToMany
    p_u1 = await V042Post.where_attached_to(u1).get()
    assert {p.title for p in p_u1} == {"A Feat", "A Draft"}

    p_coll = await V042Post.where_attached_to(ModelCollection([u1, u2])).get()
    assert len(p_coll) == 3

    p_empty = await V042Post.where_attached_to([]).get()
    assert len(p_empty) == 0

    p_or = await V042Post.where_attached_to(u1).or_where_attached_to(u3).get()
    assert {p.title for p in p_or} == {"A Feat", "A Draft", "C Quiet"}

    # BelongsToMany reverse: V042Badge.where_attached_to(u2) -> [] ; u1 -> [badge]
    assert len(await V042Badge.where_attached_to(u2).get()) == 0
    assert [b.name for b in await V042Badge.where_attached_to(u1).get()] == ["Core"]

    # 2. where_relation / or_where_relation
    featured_users = await V042User.where_relation("posts", "featured", True).get()
    assert [u.name for u in featured_users] == ["Alice"]

    high_views = await V042User.where_relation("posts", "views", ">=", 250).get()
    assert [u.name for u in high_views] == ["Bob"]

    either = (
        await V042User.where_relation("posts", "featured", True)
        .or_where_relation("posts", "pinned", True)
        .order_by("id", "ASC")
        .get()
    )
    assert [u.name for u in either] == ["Alice", "Bob"]

    # 3. Grouped callback in where_has (u1 featured OR u2 pinned; u3 excluded cleanly)
    matched = (
        await V042User.where_has(
            "posts", lambda q: q.where("featured", True).or_where("pinned", True)
        )
        .order_by("id", "ASC")
        .get()
    )
    assert [u.name for u in matched] == ["Alice", "Bob"]


async def test_aggregates_constrained_with_where_has_and_refresh(
    ensure_db_pool: DatabasePool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await setup_v042_schema(ensure_db_pool)

    u1 = await V042User.create(name="Alice", email="agg1@v042.test")
    u2 = await V042User.create(name="Bob", email="agg2@v042.test")
    await V042User.create(name="NoPosts", email="agg3@v042.test")

    p1 = await u1.posts.create(
        title="Alpha", status="pub", published=True, featured=True, views=100
    )
    p2 = await u1.posts.create(
        title="Beta", status="pub", published=True, featured=False, views=300
    )
    await u2.posts.create(
        title="Gamma", status="draft", published=False, featured=False, views=50
    )

    await V042Comment.create(post_id=p1.id, author_name="C1", body="Nice", approved=True)
    await V042Comment.create(post_id=p1.id, author_name="C2", body="Spam", approved=False)
    await V042Comment.create(post_id=p2.id, author_name="C3", body="Great", approved=True)

    # 1. Subquery aggregates without loading relationships
    queries = track_select_queries(monkeypatch)
    agg_users = (
        await V042User.order_by("id", "ASC")
        .with_count("posts", "badges")
        .with_count({"posts as published_count": lambda q: q.where("published", True)})
        .with_exists("posts")
        .with_exists({"posts as has_featured": lambda q: q.where("featured", True)})
        .with_sum("posts", "views")
        .with_min("posts as min_views", "views")
        .with_max("posts", "views")
        .with_avg("posts", "views")
        .get()
    )
    assert len(queries) == 1
    assert _dynamic_attr(agg_users[0], "posts_count") == 2
    assert _dynamic_attr(agg_users[0], "badges_count") == 0
    assert _dynamic_attr(agg_users[0], "published_count") == 2
    assert _dynamic_attr(agg_users[0], "posts_exists") is True
    assert _dynamic_attr(agg_users[0], "has_featured") is True
    assert _dynamic_attr(agg_users[0], "posts_sum_views") == 400
    assert _dynamic_attr(agg_users[0], "min_views") == 100
    assert _dynamic_attr(agg_users[0], "posts_max_views") == 300
    assert float(_dynamic_attr(agg_users[0], "posts_avg_views")) == 200.0
    assert agg_users[0].to_dict()["posts_count"] == 2

    assert _dynamic_attr(agg_users[1], "posts_count") == 1
    assert _dynamic_attr(agg_users[1], "published_count") == 0
    assert _dynamic_attr(agg_users[1], "posts_exists") is True
    assert _dynamic_attr(agg_users[1], "has_featured") is False

    assert _dynamic_attr(agg_users[2], "posts_count") == 0
    assert _dynamic_attr(agg_users[2], "posts_exists") is False
    assert _dynamic_attr(agg_users[2], "posts_sum_views") is None

    # Works cleanly with paginate()
    paged = await V042User.order_by("id", "ASC").with_count("posts").paginate(per_page=2, page=1)
    assert paged.total == 3
    assert _dynamic_attr(paged.items[0], "posts_count") == 2

    # 2. Self-referential aggregates
    root = await V042Category.create(name="Root", active=True)
    c1 = await V042Category.create(parent_id=root.id, name="Child 1", active=True)
    await V042Category.create(parent_id=root.id, name="Child 2", active=False)
    await V042Category.create(parent_id=c1.id, name="Grandchild", active=True)

    cats = (
        await V042Category.order_by("id", "ASC")
        .with_count("children")
        .with_count({"children as active_children_count": lambda q: q.where("active", True)})
        .get()
    )
    assert [_dynamic_attr(c, "children_count") for c in cats] == [2, 1, 0, 0]
    assert [_dynamic_attr(c, "active_children_count") for c in cats] == [1, 1, 0, 0]

    # 3. Widened with_(): :cols + constrained callbacks + nested path merging
    col_users = (
        await V042User.order_by("id", "ASC")
        .with_("posts:id,title", {"posts.comments": lambda q: q.where("approved", True)})
        .get()
    )
    assert len(col_users[0].posts) == 2
    assert col_users[0].posts[0].title in {"Alpha", "Beta"}
    # Unselected status column stays None/unset rather than fetched
    assert col_users[0].posts[0].status == "open" or col_users[0].posts[0].status is None
    approved_bodies = {
        c.body for p in col_users[0].posts for c in p.comments
    }
    assert approved_bodies == {"Nice", "Great"}

    # 4. with_where_has filters parents AND constrains loaded relations in single batch
    queries.clear()
    wh_users = await V042User.with_where_has(
        "posts", lambda q: q.where("featured", True)
    ).get()
    assert len(queries) == 2
    assert [u.name for u in wh_users] == ["Alice"]
    assert [p.title for p in wh_users[0].posts] == ["Alpha"]

    # 5. Model.refresh() reloads columns + previously loaded relations (with pivots)
    badge = await V042Badge.create(name="Verified", tier=1)
    await u1.badges.attach(badge, role="staff", score=10, awarded_at=1)
    loaded_u1 = (
        await V042User.where("id", u1.id).with_("posts", "badges").first_or_fail()
    )
    assert len(loaded_u1.posts) == 2
    assert len(loaded_u1.badges) == 1

    # Mutate underlying DB out-of-band
    await V042User.where("id", u1.id).update({"name": "Alice Updated"})
    await u1.posts.create(title="After Load", published=True, views=1)
    b_extra = await V042Badge.create(name="Legend", tier=2)
    await u1.badges.attach(b_extra, role="champion", score=77, awarded_at=2)

    await loaded_u1.refresh()
    assert loaded_u1.name == "Alice Updated"
    assert len(loaded_u1.posts) == 3
    assert [b.name for b in loaded_u1.badges] == ["Legend", "Verified"]
    assert loaded_u1.badges[0].pivot.score == 77


async def test_relationship_existence_and_nested_queries(
    ensure_db_pool: DatabasePool,
) -> None:
    await setup_v042_schema(ensure_db_pool)

    u_alice = await V042User.create(name="Alice", email="exists-a@v042.test")
    u_bob = await V042User.create(name="Bob", email="exists-b@v042.test")
    await V042User.create(name="Cara", email="exists-c@v042.test")

    p_alice_pub = await u_alice.posts.create(title="A Pub", published=True, views=10)
    await u_alice.posts.create(title="A Draft", published=False, views=20)
    p_bob_draft = await u_bob.posts.create(title="B Draft", published=False, views=30)

    await V042Comment.create(
        post_id=p_alice_pub.id, author_name="Reviewer", body="LGTM", approved=True
    )
    await V042Comment.create(
        post_id=p_bob_draft.id, author_name="Spammer", body="Buy", approved=False
    )

    # Explicit has(), or_has(), counts
    has_any = await V042User.has("posts").order_by("id", "ASC").get()
    assert [u.name for u in has_any] == ["Alice", "Bob"]

    has_two = await V042User.has("posts", ">=", 2).get()
    assert [u.name for u in has_two] == ["Alice"]

    or_has_res = (
        await V042User.where("name", "Cara")
        .or_has("posts", ">=", 2)
        .order_by("id", "ASC")
        .get()
    )
    assert [u.name for u in or_has_res] == ["Alice", "Cara"]

    # Explicit doesnt_have(), or_doesnt_have(), where_doesnt_have(), or_where_doesnt_have()
    no_posts = await V042User.doesnt_have("posts").get()
    assert [u.name for u in no_posts] == ["Cara"]

    or_no_posts = (
        await V042User.where("name", "Alice")
        .or_doesnt_have("posts")
        .order_by("id", "ASC")
        .get()
    )
    assert [u.name for u in or_no_posts] == ["Alice", "Cara"]

    no_pub = (
        await V042User.where_doesnt_have("posts", lambda q: q.where("published", True))
        .order_by("id", "ASC")
        .get()
    )
    assert [u.name for u in no_pub] == ["Bob", "Cara"]

    no_feat = await V042User.where_doesnt_have("featured_posts").order_by("id", "ASC").get()
    assert [u.name for u in no_feat] == ["Alice", "Bob", "Cara"]

    # Nested dot-path existence (posts.comments)
    commented_users = await V042User.has("posts.comments").order_by("id", "ASC").get()
    assert [u.name for u in commented_users] == ["Alice", "Bob"]

    approved_comment_users = await V042User.where_has(
        "posts.comments", lambda q: q.where("approved", True)
    ).get()
    assert [u.name for u in approved_comment_users] == ["Alice"]

    without_approved_comments = (
        await V042User.where_doesnt_have(
            "posts.comments", lambda q: q.where("approved", True)
        )
        .order_by("id", "ASC")
        .get()
    )
    assert [u.name for u in without_approved_comments] == ["Bob", "Cara"]

    rel_nested = await V042User.where_relation("posts.comments", "approved", True).get()
    assert [u.name for u in rel_nested] == ["Alice"]


async def test_eager_loading_edge_cases_and_pivot_edge_cases(
    ensure_db_pool: DatabasePool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await setup_v042_schema(ensure_db_pool)

    # 1. Empty parent collection triggers 1 parent query and returns empty ModelCollection
    queries = track_select_queries(monkeypatch)
    empty_parents = (
        await V042User.where("id", -1).with_("posts", "profile", "badges").get()
    )
    assert isinstance(empty_parents, ModelCollection)
    assert len(empty_parents) == 0
    assert len(queries) == 1

    # 2. Varied counts across parents (3, 1, 0), omitted FK matching, nested multi-constraint, repeated .with_()
    u_three = await V042User.create(name="Three", email="d3@v042.test")
    u_one = await V042User.create(name="One", email="d1@v042.test")
    u_zero = await V042User.create(name="Zero", email="d0@v042.test")

    await V042Profile.create(user_id=u_three.id, bio="Bio Three")
    await V042Profile.create(user_id=u_one.id, bio="Bio One")

    p1 = await u_three.posts.create(title="T1", published=True, views=300)
    p2 = await u_three.posts.create(title="T2", published=True, views=100)
    await u_three.posts.create(title="T3 Draft", published=False, views=50)
    await u_one.posts.create(title="O1", published=True, views=200)

    await V042Comment.create(post_id=p1.id, author_name="C", body="C1-old", approved=True)
    await V042Comment.create(post_id=p1.id, author_name="C", body="C1-new", approved=True)
    await V042Comment.create(post_id=p1.id, author_name="C", body="C1-hide", approved=False)
    await V042Comment.create(post_id=p2.id, author_name="C", body="C2-app", approved=True)

    # Zero / 1 / 3 counts + HasOne / HasMany / BelongsToMany empty states
    varied = (
        await V042User.order_by("id", "ASC").with_("posts", "profile", "badges").get()
    )
    assert [len(u.posts) for u in varied] == [3, 1, 0]
    assert varied[0].profile is not None and varied[0].profile.bio == "Bio Three"
    assert varied[1].profile is not None and varied[1].profile.bio == "Bio One"
    assert varied[2].profile is None
    assert [len(u.badges) for u in varied] == [0, 0, 0]

    # Omit FK in HasMany ("posts:id,title") and HasOne ("profile:id,bio") and BelongsTo ("user:name")
    queries.clear()
    fk_omitted = (
        await V042User.order_by("id", "ASC")
        .with_("posts:id", "posts:title", "profile:id,bio")
        .get()
    )
    assert [u.posts[i].title for u in fk_omitted for i in range(len(u.posts))] == [
        "T1",
        "T2",
        "T3 Draft",
        "O1",
    ]
    assert fk_omitted[0].posts[0].id == p1.id
    assert "__sp_fk" not in fk_omitted[0].posts[0].__dict__
    assert "__sp_fk" not in fk_omitted[0].posts[0]._extra_attributes
    assert fk_omitted[0].profile is not None and fk_omitted[0].profile.bio == "Bio Three"
    assert "__sp_fk" not in fk_omitted[0].profile.__dict__

    bt_omitted = await V042Post.order_by("id", "ASC").with_("user:name").get()
    assert [p.user.name for p in bt_omitted if p.user is not None] == [
        "Three",
        "Three",
        "Three",
        "One",
    ]
    assert bt_omitted[0].user is not None and "__sp_fk" not in bt_omitted[0].user.__dict__

    # Nested multi-constraint + repeated .with_() stacking multiple constraints on same relation
    stacked = (
        await V042User.order_by("id", "ASC")
        .with_({"posts": lambda q: q.where("published", True)})
        .with_({"posts": lambda q: q.where("views", ">=", 200).order_by("views", "DESC")})
        .with_({"posts.comments": lambda q: q.where("approved", True).order_by("id", "DESC")})
        .get()
    )
    assert [p.title for p in stacked[0].posts] == ["T1"]
    assert [p.title for p in stacked[1].posts] == ["O1"]
    assert list(stacked[2].posts) == []
    assert [c.body for c in stacked[0].posts[0].comments] == ["C1-new", "C1-old"]

    # 3. Pivot edge cases: empty with_pivot(), NULL pivot column, duplicates, NULL timestamps, update timestamp, alias+__hidden__
    badge_a = await V042Badge.create(name="AlphaBadge", tier=1, secret_code="TOP_SECRET")
    await u_three.badges.attach(badge_a, role="primary", notes=None, score=10, awarded_at=1)
    await u_three.badges.attach(badge_a, role="secondary", notes="note-2", score=25, awarded_at=2)

    hidden_user = await V042HiddenPivotUser.find_or_fail(u_three.id)
    empty_pv = await hidden_user.empty_pivot_badges.get()
    assert len(empty_pv) == 2
    assert isinstance(_dynamic_attr(empty_pv[0], "pivot"), Pivot)
    assert _dynamic_attr(empty_pv[0], "pivot").user_id == u_three.id

    loaded_hidden_u = (
        await V042HiddenPivotUser.where("id", u_three.id)
        .with_("secret_memberships")
        .first_or_fail()
    )
    memberships = sorted(
        loaded_hidden_u.secret_memberships,
        key=lambda item: str(_dynamic_attr(item, "membership").role),
    )
    assert len(memberships) == 2
    assert _dynamic_attr(memberships[0], "membership").notes is None
    assert _dynamic_attr(memberships[1], "membership").notes == "note-2"

    # Model __hidden__ ("secret_code") omitted, custom pivot alias ("membership") present, then make_hidden/visible
    d_default = memberships[0].to_dict()
    assert "secret_code" not in d_default
    assert d_default["membership"]["role"] == "primary"

    memberships[0].make_visible("secret_code").make_hidden("membership")
    d_toggled = memberships[0].to_dict()
    assert d_toggled["secret_code"] == "TOP_SECRET"
    assert "membership" not in d_toggled

    # Manually inserted pivot row without timestamps -> NULL created_at/updated_at hydrated as None
    await Query.table("v042_badge_user").insert(
        {"user_id": u_zero.id, "badge_id": badge_a.id, "role": "manual", "score": 5}
    )
    manual_badges = await u_zero.badges.get()
    assert len(manual_badges) == 1
    assert manual_badges[0].pivot.created_at is None
    assert manual_badges[0].pivot.updated_at is None

    # Updating existing pivot record updates score and updated_at > created_at cleanly
    older_ts = datetime.now(UTC) - timedelta(hours=1)
    newer_ts = datetime.now(UTC)
    await (
        Query.table("v042_badge_user")
        .where("user_id", u_zero.id)
        .where("badge_id", badge_a.id)
        .update({"created_at": older_ts, "updated_at": older_ts})
    )
    await (
        Query.table("v042_badge_user")
        .where("user_id", u_zero.id)
        .where("badge_id", badge_a.id)
        .update({"score": 88, "updated_at": newer_ts})
    )
    refreshed_zero_user = (
        await V042User.where("id", u_zero.id).with_("badges").first_or_fail()
    )
    assert refreshed_zero_user.badges[0].pivot.score == 88
    assert refreshed_zero_user.badges[0].pivot.updated_at > refreshed_zero_user.badges[0].pivot.created_at


@pytest.mark.asyncio
async def test_audit_fixes_regression_v042(
    ensure_db_pool: DatabasePool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await setup_v042_schema(ensure_db_pool)

    # 1. QueryBuilder.where_group returning a cloned builder preserves clauses
    group_sql, group_bindings = (
        Query.table("v042_posts")
        .where_group(lambda q: q.clone().where("published", True).or_where("views", ">", 5))
        .to_sql()
    )
    assert group_sql == 'SELECT * FROM "v042_posts" WHERE ("published" = $1 OR "views" > $2)'
    assert group_bindings == [True, 5]

    # 2. Seed users, posts, comments, categories, and pivot items
    u1 = await V042User.create(name="AuditAlice", email="audit1@v042.test", secret_token="tok-a")
    u2 = await V042User.create(name="AuditBob", email="audit2@v042.test", secret_token="tok-b")

    p1 = await u1.posts.create(title="A-Low", published=True, views=10)
    p2 = await u1.posts.create(title="A-High", published=True, views=500)
    await u2.posts.create(title="B-Low", published=True, views=20)
    p4 = await u2.posts.create(title="B-High", published=True, views=900)

    await V042Comment.create(post_id=p1.id, author_name="X", body="Unapproved", approved=False)
    await V042Comment.create(post_id=p2.id, author_name="Y", body="Approved", approved=True)

    # 3. Non-mutating to_dict(visible=..., hidden=...) + get_extra() / get_pivot()
    snap = u1.to_dict(visible=["secret_token"], hidden=["email"])
    assert snap["secret_token"] == "tok-a"
    assert "email" not in snap
    # Instance visibility state was NOT mutated
    default_dict = u1.to_dict()
    assert "secret_token" not in default_dict
    assert default_dict["email"] == "audit1@v042.test"

    # 4. with_count() + value() / pluck() + get_extra()
    counted_users = (
        await V042User.with_count({"posts as pub_count": lambda q: q.where("views", ">=", 100)})
        .order_by("id", "ASC")
        .get()
    )
    assert counted_users[0].get_extra("pub_count") == 1
    assert counted_users[0].get_extra("missing_agg", -1) == -1

    top_count = (
        await V042User.with_count("posts").order_by("posts_count", "DESC").value("posts_count")
    )
    assert top_count == 2
    plucked_counts = (
        await V042User.with_count("posts")
        .order_by("id", "ASC")
        .pluck("posts_count", "name")
    )
    assert plucked_counts == {"AuditAlice": 2, "AuditBob": 2}
    plucked_list = (
        await V042User.with_count("posts").order_by("id", "ASC").pluck("posts_count")
    )
    assert plucked_list == [2, 2]

    # 5. Dotted with_where_has("posts.comments", ...) constrains BOTH intermediate posts and leaf comments
    with_approved = (
        await V042User.with_where_has(
            "posts.comments", lambda q: q.where("approved", True)
        ).get()
    )
    assert [u.id for u in with_approved] == [u1.id]
    assert [p.title for p in with_approved[0].posts] == ["A-High"]
    assert [c.body for c in with_approved[0].posts[0].comments] == ["Approved"]

    # 6. refresh() cleans stale _extra_attributes and custom chaperone attributes from __dict__,
    #    reloads nested relations ("posts.comments"), and increment()/decrement() skip relation reloads
    user_for_refresh = (
        await V042User.where("id", u1.id)
        .with_count("posts")
        .with_("posts.comments")
        .first_or_fail()
    )
    assert user_for_refresh.get_extra("posts_count") == 2
    assert "posts_count" in user_for_refresh.__dict__

    await V042Comment.create(post_id=p2.id, author_name="Z", body="FreshComment", approved=True)
    await user_for_refresh.refresh()
    assert "posts_count" not in user_for_refresh.__dict__
    assert user_for_refresh.get_extra("posts_count") is None
    refreshed_p2 = next(p for p in user_for_refresh.posts if p.id == p2.id)
    assert len(refreshed_p2.comments) == 2

    # Custom chaperone("creator") on child post is cleaned from __dict__ on post.refresh()
    chaperoned_user = (
        await V042User.where("id", u1.id).with_("alias_chaperoned_posts").first_or_fail()
    )
    chap_post = chaperoned_user.alias_chaperoned_posts[0]
    assert "creator" in chap_post.__dict__
    await chap_post.refresh()
    assert "creator" not in chap_post.__dict__

    # increment() / decrement() call refresh(with_relations=False): no relation queries & loaded relations kept
    post_with_comments = (
        await V042Post.where("id", p2.id)
        .with_({"comments": lambda q: q.where("approved", True)})
        .first_or_fail()
    )
    queries = track_select_queries(monkeypatch)
    await post_with_comments.increment("views", 5)
    assert post_with_comments.views == 505
    # Only the single SELECT for refresh(with_relations=False) ran (no comments reload)
    assert len(queries) == 1
    assert "v042_comments" not in queries[0]
    assert len(post_with_comments.comments) == 2

    queries.clear()
    await post_with_comments.decrement("views", 5)
    assert post_with_comments.views == 500
    assert len(queries) == 1

    # 7. HasOne eager loading across multiple parents without .limit(1) windows to 1 row per parent in SQL
    executed_sql: list[str] = []
    orig_fetch = asyncpg.Connection.fetch

    async def _capture_fetch(conn_self: Any, query: str, *args: Any, **kwargs: Any) -> Any:
        executed_sql.append(query)
        return await orig_fetch(conn_self, query, *args, **kwargs)

    monkeypatch.setattr(asyncpg.Connection, "fetch", _capture_fetch)
    latest_users = await V042LatestHasOneUser.order_by("id", "ASC").with_("top_post").get()
    assert latest_users[0].top_post is not None and latest_users[0].top_post.id == p2.id
    assert latest_users[1].top_post is not None and latest_users[1].top_post.id == p4.id
    assert any("ROW_NUMBER()" in s for s in executed_sql)

    # 8. Self-referential with_count() rewrites explicit table-qualified callback predicates to inner alias
    inactive_root = await V042Category.create(name="InactiveRoot", active=False)
    await V042Category.create(parent_id=inactive_root.id, name="ActiveChild", active=True)
    await V042Category.create(parent_id=inactive_root.id, name="InactiveChild", active=False)

    cat_rows = (
        await V042Category.where("id", inactive_root.id)
        .with_count({"children as active_children_count": lambda q: q.where("v042_categories.active", True)})
        .get()
    )
    assert cat_rows[0].get_extra("active_children_count") == 1

    # 9. BelongsToMany:
    #    - Bare target columns ("created_at", "id") qualified cleanly without AmbiguousColumnError
    #    - Target model with literal `pivot` column does not crash on default accessor (explicit .as_("pivot") raises)
    #    - save() applies with_attributes()
    #    - sync() executes a single batched multi-row INSERT
    compat_u1 = await V042PivotCompatUser.find_or_fail(u1.id)
    compat_u2 = await V042PivotCompatUser.find_or_fail(u2.id)

    t1 = datetime.now(UTC) - timedelta(minutes=10)
    t2 = datetime.now(UTC) - timedelta(minutes=5)
    t3 = datetime.now(UTC) - timedelta(minutes=1)
    item1 = await V042PivotItem.create(name="Item1", pivot="keep-1", created_at=t1)
    item2 = await V042PivotItem.create(name="Item2", pivot="keep-2", created_at=t2)
    item3 = await V042PivotItem.create(name="Item3", pivot="keep-3", created_at=t3)

    # Track INSERT executions during sync() -> should be 1 batched INSERT, not 3!
    insert_sqls: list[str] = []
    orig_execute = asyncpg.Connection.execute

    async def _capture_execute(conn_self: Any, query: str, *args: Any, **kwargs: Any) -> Any:
        if query.lstrip().upper().startswith("INSERT"):
            insert_sqls.append(query)
        return await orig_execute(conn_self, query, *args, **kwargs)

    monkeypatch.setattr(asyncpg.Connection, "execute", _capture_execute)
    await compat_u1.items.sync([item1, item2, item3])
    assert len(insert_sqls) == 1
    await compat_u2.items.sync([item1])

    # Eager-load and lazy-query with bare "created_at" + "id" (ambiguous with pivot table if unqualified)
    loaded_compat = (
        await V042PivotCompatUser.order_by("id", "ASC")
        .with_({"items": lambda q: q.where("id", ">", 0)})
        .get()
    )
    assert [i.name for i in loaded_compat[0].items] == ["Item3", "Item2", "Item1"]
    assert loaded_compat[0].items[0].pivot == "keep-3"
    assert loaded_compat[0].items[0].to_dict()["pivot"] == "keep-3"
    pv = loaded_compat[0].items[0].get_pivot()
    assert pv is not None and pv.user_id == u1.id and pv.created_at is not None

    lazy_items = await compat_u1.items.where("id", ">", 0).latest("created_at").get()
    assert [i.name for i in lazy_items] == ["Item3", "Item2", "Item1"]
    assert await compat_u1.items.where("id", ">", 0).count() == 3

    # Explicit .as_("pivot") still raises ValueError on collision with real model field
    with pytest.raises(ValueError, match="collides"):
        await compat_u1.explicit_pivot_collision.get()

    # BelongsToMany.save() applies pending with_attributes()
    saved_item = await compat_u1.items_with_defaults.save(V042PivotItem(name="SavedDefault"))
    assert saved_item.tier == 9
    assert saved_item.id is not None

    # 10. Relationship create(BaseSchema) preserves with_attributes() defaults over unset schema defaults,
    #     while honoring explicitly set schema values
    schema_default_post = await u1.featured_posts.create(PostInputSchema(title="SchemaDefault"))
    assert schema_default_post.featured is True
    assert schema_default_post.status == "featured"

    schema_explicit_post = await u1.featured_posts.create(
        PostInputSchema(title="SchemaExplicitFalse", featured=False)
    )
    assert schema_explicit_post.featured is False
    assert schema_explicit_post.status == "featured"
