from __future__ import annotations

from typing import Any, ClassVar, cast

import pytest

from swiftpy.database import ModelCollection
from swiftpy.database.orm import Field, HasMany, Model
from swiftpy.database.orm.relationships import LoadedList
from swiftpy.database.pool import DatabasePool
from swiftpy.http.response import json_response


class CollectionPost(Model):
    __table__ = "test_mc_posts"
    __guarded__: ClassVar[list[str]] = []

    id: int
    user_id: int
    title: str


class CollectionUser(Model):
    __table__ = "test_mc_users"
    __fillable__ = ["id", "name", "email", "age", "is_admin", "address", "phone_number", "tags"]
    __hidden__ = ("address", "phone_number")

    id: int
    name: str
    email: str = ""
    age: int | None = None
    is_admin: bool = False
    address: str = ""
    phone_number: str = ""
    tags: list[str] = Field(default_factory=list)
    posts = HasMany(CollectionPost, foreign_key="user_id")


class CollectionUuidItem(Model):
    __table__ = "test_mc_uuid_items"
    __primary_key__ = "uuid"
    __guarded__: ClassVar[list[str]] = []

    uuid: str
    code: Any = None


def _sample_users() -> ModelCollection[CollectionUser]:
    return ModelCollection(
        [
            CollectionUser(
                id=1,
                name="Alice",
                email="alice@example.com",
                age=30,
                is_admin=True,
                address="1 Main St",
                phone_number="555-0001",
                tags=["core", "python"],
            ),
            CollectionUser(
                id=2,
                name="Bob",
                email="bob@example.com",
                age=20,
                is_admin=False,
                address="2 Oak Ave",
                phone_number="555-0002",
                tags=["web"],
            ),
            CollectionUser(
                id=3,
                name="Carol",
                email="carol@example.com",
                age=None,
                is_admin=False,
                address="3 Pine Rd",
                phone_number="555-0003",
                tags=["core", "python"],
            ),
        ]
    )


def test_contains_scalar_model_callable_and_attribute_operators() -> None:
    users = _sample_users()

    # Primary key lookup
    assert users.contains(1) is True
    assert users.contains(99) is False
    assert users.contains(True) is False  # bool True must not collide with id=1
    assert users.contains(None) is False

    # Model lookup (class-scoped, unsaved identity safe)
    assert users.contains(CollectionUser(id=2, name="Other")) is True
    assert users.contains(CollectionUser(id=99, name="Ghost")) is False
    assert users.contains(CollectionPost(id=1, user_id=1, title="Same ID")) is False

    unsaved = CollectionUser(name="Unsaved")
    assert ModelCollection([unsaved]).contains(unsaved) is True
    assert ModelCollection([unsaved]).contains(CollectionUser(name="Unsaved")) is False

    # Callable predicate
    assert users.contains(lambda u: u.name == "Carol") is True
    assert users.contains(lambda u: u.name == "Dave") is False

    # 2-arg attribute equality
    assert users.contains("email", "bob@example.com") is True
    assert users.contains("email", "nobody@example.com") is False
    assert users.contains("age", None) is True

    # 3-arg attribute comparisons
    assert users.contains("age", "=", 30) is True
    assert users.contains("age", ">=", 30) is True
    assert users.contains("age", ">", 30) is False
    assert users.contains("age", "<", 25) is True
    assert users.contains("age", "!=", 30) is True
    assert users.contains("is_admin", "===", 1) is False
    assert users.contains("is_admin", "===", True) is True
    assert users.contains("is_admin", "!==", 1) is True
    assert users.contains("name", "in", ["Bob", "Zed"]) is True
    assert users.contains("name", "not in", ["Zed"]) is True
    assert users.contains("missing_attr", "=", 1) is False

    with pytest.raises(ValueError, match="Unsupported contains\\(\\) operator"):
        ModelCollection[CollectionUser]().contains("age", "LIKE", "%2%")
    with pytest.raises(TypeError, match="non-string iterable"):
        users.contains("name", "in", "Bob")


def test_diff_and_intersect_preserve_order_and_identity() -> None:
    users = _sample_users()
    subset = ModelCollection([users[2], users[0], CollectionUser(id=99, name="Extra")])

    diffed = users.diff(subset)
    assert isinstance(diffed, ModelCollection)
    assert [u.id for u in diffed] == [2]
    assert [u.id for u in users] == [1, 2, 3]  # non-mutating

    intersected = users.intersect(subset)
    assert isinstance(intersected, ModelCollection)
    assert [u.id for u in intersected] == [1, 3]

    # Different model class with same PK does not collide
    assert users.diff([CollectionPost(id=1, user_id=1, title="P")]).only([1])[0].id == 1

    # Unsaved models match by object identity
    unsaved_a = CollectionUser(name="A")
    unsaved_b = CollectionUser(name="B")
    col = ModelCollection([unsaved_a, unsaved_b])
    assert col.diff([unsaved_a]) == [unsaved_b]
    assert col.intersect([unsaved_b]) == [unsaved_b]

    with pytest.raises(TypeError):
        users.diff(cast(Any, users[0]))
    with pytest.raises(TypeError):
        users.intersect(cast(Any, "123"))


def test_except_and_only_handle_sequences_scalars_and_string_pks() -> None:
    users = _sample_users()

    excluded = users.except_([1, 3])
    assert isinstance(excluded, ModelCollection)
    assert [u.id for u in excluded] == [2]
    assert [u.id for u in users.except_(2)] == [1, 3]
    assert [u.id for u in users.except_(None)] == [1, 2, 3]

    selected = users.only([3, 1])
    assert isinstance(selected, ModelCollection)
    assert [u.id for u in selected] == [1, 3]
    assert [u.id for u in users.only(2)] == [2]
    assert [u.id for u in users.only(None)] == [1, 2, 3]

    # String primary keys must never be iterated character by character
    items = ModelCollection(
        [
            CollectionUuidItem(uuid="abc", code="1"),
            CollectionUuidItem(uuid="a", code="2"),
            CollectionUuidItem(uuid="xyz", code="3"),
        ]
    )
    assert [i.uuid for i in items.only("abc")] == ["abc"]
    assert [i.uuid for i in items.except_("abc")] == ["a", "xyz"]


def test_make_visible_and_make_hidden_on_collection_and_model() -> None:
    users = _sample_users()

    # Hidden by default
    assert "address" not in users[0].to_dict()
    assert "phone_number" not in users[0].to_dict()

    # make_visible with list and variadic args
    res_vis = users.make_visible(["address", "phone_number"])
    assert res_vis is users
    for row in users.to_dict():
        assert "address" in row
        assert "phone_number" in row

    # make_hidden on collection hides both regular and previously visible fields
    res_hid = users.make_hidden(["address", "email"])
    assert res_hid is users
    for row in users.to_dict():
        assert "address" not in row
        assert "email" not in row
        assert "phone_number" in row

    # json_response preserves ModelCollection list encoding and hidden rules
    resp = json_response(users)
    body = resp.content.decode("utf-8")
    assert "1 Main St" not in body
    assert "555-0001" in body

    # Single Model also accepts list[str]
    single = _sample_users()[0]
    single.make_visible(["address"])
    assert single.to_dict()["address"] == "1 Main St"
    single.make_hidden(["address", "name"])
    assert "address" not in single.to_dict()
    assert "name" not in single.to_dict()


def test_unique_default_attribute_callable_strict_and_unhashable() -> None:
    u1 = CollectionUser(id=1, name="Alice", email="a@x.com", tags=["core"])
    u1_dup = CollectionUser(id=1, name="Alice Copy", email="a@x.com", tags=["web"])
    u2 = CollectionUser(id=2, name="Bob", email="a@x.com", tags=["core"])
    u3 = CollectionUser(id=3, name="Carol", email="c@x.com", tags=["ops"])

    col = ModelCollection([u1, u1_dup, u2, u3])

    by_pk = col.unique()
    assert isinstance(by_pk, ModelCollection)
    assert [u.name for u in by_pk] == ["Alice", "Bob", "Carol"]

    by_email = col.unique("email")
    assert [u.id for u in by_email] == [1, 3]

    by_fn = col.unique(lambda u: u.email.split("@")[0])
    assert [u.id for u in by_fn] == [1, 3]

    # Unhashable list attributes deduplicate cleanly
    by_tags = col.unique("tags")
    assert [u.id for u in by_tags] == [1, 1, 3]
    assert [u.name for u in by_tags] == ["Alice", "Alice Copy", "Carol"]

    # Strict mode distinguishes 1 vs "1" vs True
    mixed = ModelCollection(
        [
            CollectionUuidItem(uuid="1", code=1),
            CollectionUuidItem(uuid="2", code=True),
            CollectionUuidItem(uuid="3", code=1.0),
            CollectionUuidItem(uuid="4", code="1"),
        ]
    )
    assert [i.uuid for i in mixed.unique("code", strict=False)] == ["1", "2", "4"]
    assert [i.uuid for i in mixed.unique("code", strict=True)] == ["1", "2", "3", "4"]

    # Slicing preserves ModelCollection
    sliced = col[1:3]
    assert isinstance(sliced, ModelCollection)
    assert len(sliced) == 2

    # LoadedList inherits ModelCollection helpers
    loaded = LoadedList([u1, u2, u1_dup])
    assert isinstance(loaded, ModelCollection)
    assert loaded.contains(2) is True
    assert [u.id for u in loaded.unique()] == [1, 2]

    # Private/internal attributes cannot be probed via string key lookup
    with pytest.raises(ValueError, match="private or dunder"):
        col.contains("_original", {})
    with pytest.raises(ValueError, match="private or dunder"):
        col.unique("_original")


@pytest.fixture
async def setup_mc_schema(ensure_db_pool: DatabasePool) -> None:
    pool = ensure_db_pool.get_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            DROP TABLE IF EXISTS test_mc_posts, test_mc_users CASCADE;
            CREATE TABLE test_mc_users (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL DEFAULT '',
                age INTEGER,
                is_admin BOOLEAN NOT NULL DEFAULT FALSE,
                address TEXT NOT NULL DEFAULT '',
                phone_number TEXT NOT NULL DEFAULT '',
                tags JSONB NOT NULL DEFAULT '[]'::jsonb
            );
            CREATE TABLE test_mc_posts (
                id SERIAL PRIMARY KEY,
                user_id INTEGER REFERENCES test_mc_users(id) ON DELETE CASCADE,
                title TEXT NOT NULL
            );
            """
        )


@pytest.mark.asyncio
async def test_queries_and_eager_loads_return_model_collection(
    setup_mc_schema: None,
) -> None:
    u1 = await CollectionUser.create(name="Alice", email="a@x.com", address="Hidden1")
    u2 = await CollectionUser.create(name="Bob", email="b@x.com", address="Hidden2")
    await CollectionPost.create(user_id=u1.id, title="P1")
    await CollectionPost.create(user_id=u1.id, title="P2")

    all_users = await CollectionUser.all()
    assert isinstance(all_users, list)
    assert isinstance(all_users, ModelCollection)
    assert all_users.contains(u1.id)
    assert [u.id for u in all_users.except_([u1.id])] == [u2.id]
    assert [u.id for u in all_users.only([u1.id])] == [u1.id]

    eager_users = await CollectionUser.with_("posts").order_by("id").get()
    assert isinstance(eager_users, ModelCollection)
    assert isinstance(eager_users[0].posts, ModelCollection)
    assert eager_users[0].posts.contains("title", "P1")

    lazy_posts = await u1.posts
    assert isinstance(lazy_posts, ModelCollection)
    assert len(lazy_posts.unique()) == 2
