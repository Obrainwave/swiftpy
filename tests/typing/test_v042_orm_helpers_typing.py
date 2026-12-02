from __future__ import annotations

from typing import Any, assert_type

from swiftpy.database import ModelCollection, Pivot
from swiftpy.database.orm import (
    BelongsTo,
    BelongsToMany,
    HasMany,
    HasOne,
    Model,
    ModelQueryBuilder,
    RelationshipQueryBuilder,
    SingleRelationshipQueryBuilder,
)
from swiftpy.database.orm.relationships import LoadedList


class _TypedRole(Model):
    __table__ = "typing_v042_roles"
    __guarded__ = []
    id: int
    name: str


class _TypedProfile(Model):
    __table__ = "typing_v042_profiles"
    __guarded__ = []
    id: int
    user_id: int
    bio: str


class _TypedPost(Model):
    __table__ = "typing_v042_posts"
    __guarded__ = []
    id: int
    user_id: int
    title: str
    views: int = 0
    published: bool = False


class _TypedUser(Model):
    __table__ = "typing_v042_users"
    __guarded__ = []
    id: int
    name: str

    posts = HasMany(_TypedPost, foreign_key="user_id").where("published", True).chaperone()
    profile = HasOne(_TypedProfile, foreign_key="user_id").chaperone()
    roles = (
        BelongsToMany(_TypedRole, pivot_table="typing_v042_role_user")
        .with_pivot("role")
        .with_timestamps()
        .as_("membership")
        .order_by_pivot_desc("role")
    )
    parent = BelongsTo("_TypedUser", foreign_key="id")


async def _verify_v042_orm_helpers_static_types(user: _TypedUser, post: _TypedPost) -> None:
    """Static typing contract for v0.4.2 ORM collections, relations, aggregates, and persistence."""
    # 1. ModelCollection[T] return types & set/visibility helpers
    all_users = assert_type(await _TypedUser.all(), ModelCollection[_TypedUser])
    queried_users = assert_type(await _TypedUser.query().get(), ModelCollection[_TypedUser])
    sliced_users = assert_type(queried_users[0:1], ModelCollection[_TypedUser])
    assert_type(all_users.diff([user]), ModelCollection[_TypedUser])
    assert_type(all_users.except_([1]), ModelCollection[_TypedUser])
    assert_type(all_users.intersect([user]), ModelCollection[_TypedUser])
    assert_type(all_users.only([1]), ModelCollection[_TypedUser])
    assert_type(all_users.unique(lambda u: u.name), ModelCollection[_TypedUser])
    assert_type(all_users.contains(lambda u: u.name == "Alice"), bool)
    assert_type(sliced_users.make_visible("name").make_hidden("id"), ModelCollection[_TypedUser])
    assert_type(sliced_users.to_dict(), list[dict[str, Any]])

    # 2. LoadedList[T] relationship results
    loaded_posts: LoadedList[_TypedPost] = LoadedList([post])
    assert_type(await loaded_posts, LoadedList[_TypedPost])
    assert_type(loaded_posts[0:1], ModelCollection[_TypedPost])
    assert_type(loaded_posts.only([1]), ModelCollection[_TypedPost])

    # 3. Relationship query builder type preservation
    assert_type(user.posts, RelationshipQueryBuilder[_TypedPost])
    assert_type(user.profile, SingleRelationshipQueryBuilder[_TypedProfile])
    assert_type(user.roles, RelationshipQueryBuilder[_TypedRole])

    filtered_posts_qb = assert_type(
        user.posts.where(lambda q: q.where("published", True).or_where("views", ">", 10))
        .or_where(lambda q: q.where("title", "Featured"))
        .chaperone("author")
        .where_relation("comments", "approved", True),
        RelationshipQueryBuilder[_TypedPost],
    )
    assert_type(await filtered_posts_qb.get(), ModelCollection[_TypedPost])
    assert_type(
        await user.roles.order_by_pivot("role", "ASC").order_by_pivot_desc("created_at").get(),
        ModelCollection[_TypedRole],
    )

    # 4. Aggregate & existence methods preserve parent ModelQueryBuilder[T]
    agg_qb = assert_type(
        _TypedUser.with_count("posts")
        .with_exists("posts")
        .with_sum("posts", "views")
        .with_avg("posts", "views")
        .with_min("posts", "views")
        .with_max("posts", "views")
        .with_where_has("posts", lambda q: q.where("published", True))
        .has("posts", ">=", 1)
        .or_has("profile")
        .doesnt_have("roles")
        .or_doesnt_have("posts")
        .where_doesnt_have("posts", lambda q: q.where("views", 0))
        .where_attached_to(post)
        .or_where_attached_to([post])
        .where_relation("posts", "published", True)
        .or_where_relation("posts", "views", ">=", 100),
        ModelQueryBuilder[_TypedUser],
    )
    assert_type(await agg_qb.get(), ModelCollection[_TypedUser])

    # 5. save(), save_many(), create_many(), refresh(), get_pivot(), get_extra(), to_dict()
    assert_type(await user.posts.save(_TypedPost()), _TypedPost)
    assert_type(await user.posts.save_many([_TypedPost()]), ModelCollection[_TypedPost])
    assert_type(await user.posts.create(title="One"), _TypedPost)
    assert_type(await user.posts.create_many([{"title": "Two"}]), ModelCollection[_TypedPost])
    assert_type(await user.refresh(), _TypedUser)
    assert_type(await user.refresh(with_relations=False), _TypedUser)
    assert_type(user.get_pivot(), Pivot | None)
    assert_type(user.get_pivot("membership"), Pivot | None)
    assert_type(user.get_extra("posts_count"), Any)
    assert_type(user.to_dict(visible=["name"], hidden=["id"]), dict[str, Any])
    assert_type(user.posts[0:1], ModelCollection[_TypedPost])
    assert_type(Pivot({"role": "admin"}).to_dict(), dict[str, Any])


async def test_v042_typing_loaded_list_and_collection_runtime() -> None:
    """Minimal runtime execution sanity check accompanying the static typing contracts."""
    user = _TypedUser(id=1, name="Alice")
    post = _TypedPost(id=10, user_id=1, title="Hello", views=5, published=True)
    loaded: LoadedList[_TypedPost] = LoadedList([post])

    awaited = await loaded
    assert isinstance(awaited, ModelCollection)
    assert awaited.contains(lambda p: p.title == "Hello") is True
    assert ModelCollection([user]).only([1])[0].name == "Alice"
