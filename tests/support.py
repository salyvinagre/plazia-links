"""Deterministic port adapters for fast acceptance; PostgreSQL behavior has separate proof."""

import copy
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime

from shared_identity import OrganizationId
from shared_links import LinkId
from shared_messaging.unit_of_work import BaseCommandUnitOfWork

from app.contexts.access.application.dto.organization import OrganizationDto
from app.contexts.access.application.policies.organization import OrganizationAccess
from app.contexts.links.application.dto.links import (
    CommandResultDto,
    LinkDto,
    PageDto,
    PoolDto,
    PublicLinkDto,
)
from app.contexts.links.application.dto.pixels import PixelDto, PixelReadDto, PixelStatisticsDto
from app.contexts.links.application.dto.statistics import StatisticsDto
from app.contexts.links.domain.link import (
    LinkConflictError,
    LinkDraft,
    LinkNotFoundError,
    Visibility,
)
from app.contexts.links.domain.pixel import PixelConflictError, PixelNotFoundError
from app.kernel.ids import PixelId, PoolId
from app.platform.database import Scope
from tests.identity_support import ORG_A, ORG_B


class MemoryRepository:
    def __init__(self, issuer):
        self.bindings = {
            OrganizationId(org): OrganizationDto(OrganizationId(org), "Test organization", True)
            for org in (ORG_A, ORG_B)
        }
        self.issuer = issuer
        self.links = {}
        self.owners = {}
        self.pool_rows = {}
        self.subscriptions = set()
        self.language = "en"
        self.jobs = set()
        self.audits = []
        self.public_locked = False
        self.receipts = {}
        self.visits = {}
        self.pixel_rows = {}
        self.tracked_from = datetime.now(UTC)

    async def record_visit(self, link_id, code, outcome):
        row = self.links.get(link_id)
        if row is None or row.short_code != code or not row.is_active:
            return
        if (row.destination_url is not None) != (outcome == "redirect"):
            return
        redirects, waiting, _ = self.visits.get(link_id, (0, 0, None))
        self.visits[link_id] = (
            redirects + (outcome == "redirect"),
            waiting + (outcome == "waiting"),
            datetime.now(UTC),
        )

    async def statistics(self, organization_id, ids):
        result = {}
        for id in ids:
            selected = {
                row.id
                for row in self.links.values()
                if self.owners[row.id] == organization_id
                and (
                    row.id == id
                    if isinstance(id, LinkId)
                    else row.pool_id == id
                    if isinstance(id, PoolId)
                    else organization_id == id
                )
            }
            rows = [self.visits[id] for id in selected if id in self.visits]
            result[id] = StatisticsDto(
                sum(row[0] for row in rows),
                sum(row[1] for row in rows),
                sum(link_id in selected for link_id, _ in self.subscriptions),
                max((row[2] for row in rows), default=None),
                self.tracked_from,
                datetime.now(UTC),
            )
        return result

    async def replay(self, actor, action, key, fingerprint):
        from app.contexts.links.domain.link import IdempotencyConflictError

        identity = (actor.organization_id, actor.issuer, actor.subject, action, key)
        if identity not in self.receipts:
            self.receipts[identity] = (fingerprint, None)
        previous, result = self.receipts[identity]
        if fingerprint != previous:
            raise IdempotencyConflictError
        return CommandResultDto(result.value, True) if result is not None else None

    async def remember(self, actor, action, key, result):
        identity = (actor.organization_id, actor.issuer, actor.subject, action, key)
        self.receipts[identity] = (self.receipts[identity][0], CommandResultDto(result))

    async def find(self, issuer, organization_id):
        return self.bindings.get(organization_id) if issuer == self.issuer else None

    async def bind(self, issuer, organization_id, name, private_clients=(), *, initial=False):
        if initial and organization_id in self.bindings:
            return
        self.bindings[organization_id] = OrganizationDto(
            organization_id, name, True, private_clients
        )

    async def disable(self, issuer, organization_id):
        self.bindings[organization_id] = replace(self.bindings[organization_id], is_active=False)

    async def list(self, organization_id, page, page_size, pool_id=None):
        rows = [
            row
            for id, row in self.links.items()
            if self.owners[id] == organization_id and (pool_id is None or row.pool_id == pool_id)
        ]
        return PageDto(
            tuple(rows[(page - 1) * page_size : page * page_size]), len(rows), page, page_size
        )

    async def get(self, organization_id, link_id, *, lock=False):
        if self.owners.get(link_id) != organization_id:
            raise LinkNotFoundError
        return self.links[link_id]

    async def create(self, organization_id, draft):
        if any(row.short_code == draft.short_code for row in self.links.values()):
            raise LinkConflictError
        now = datetime.now(UTC)
        id = LinkId.new()
        row = LinkDto(
            id,
            draft.short_code,
            draft.destination_url,
            draft.title,
            draft.notes,
            True,
            now,
            now,
            draft.pool_id,
            draft.entropy,
            draft.visibility or Visibility.organization,
        )
        self.links[id], self.owners[id] = row, organization_id
        return row

    async def update(self, organization_id, link_id, patch):
        previous = await self.get(organization_id, link_id)
        row = replace(
            previous,
            **{name: getattr(patch, name) for name in patch.fields},
            updated_at=datetime.now(UTC),
        )
        self.links[link_id] = row
        return row

    async def delete(self, organization_id, link_id):
        await self.get(organization_id, link_id)
        del self.links[link_id], self.owners[link_id]
        self.visits.pop(link_id, None)
        self.subscriptions = {pair for pair in self.subscriptions if pair[0] != link_id}
        self.jobs = {pair for pair in self.jobs if pair[0] != link_id}

    async def delete_many(self, organization_id, ids, pool_id=None, *, all=False):
        if all:
            if pool_id is not None:
                await self.get_pool(organization_id, pool_id)
            ids = tuple(
                id
                for id, row in self.links.items()
                if self.owners[id] == organization_id
                and (pool_id is None or row.pool_id == pool_id)
            )
        for id in ids:
            row = await self.get(organization_id, id)
            if pool_id is not None and row.pool_id != pool_id:
                raise LinkNotFoundError
        for id in ids:
            await self.delete(organization_id, id)
        return ids

    async def reserve(self, organization_id, name, codes, policy=None):
        pool = PoolDto(
            PoolId.new(),
            name,
            len(codes),
            datetime.now(UTC),
            policy.entropy if policy else None,
            policy.visibility if policy else Visibility.organization,
        )
        self.pool_rows[pool.id] = (organization_id, pool)
        for code in codes:
            await self.create(
                organization_id,
                LinkDraft(
                    None,
                    short_code=code,
                    pool_id=pool.id,
                    entropy=pool.entropy,
                    visibility=pool.visibility,
                ),
            )
        return pool

    async def get_pool(self, organization_id, pool_id):
        entry = self.pool_rows.get(pool_id)
        if entry is None or entry[0] != organization_id:
            raise LinkNotFoundError
        size = sum(row.pool_id == pool_id for row in self.links.values())
        return replace(entry[1], size=size)

    async def rename_pool(self, organization_id, pool_id, name):
        pool = await self.get_pool(organization_id, pool_id)
        pool = replace(pool, name=name)
        self.pool_rows[pool_id] = (organization_id, pool)
        return pool

    async def delete_pool(self, organization_id, pool_id):
        await self.get_pool(organization_id, pool_id)
        ids = tuple(row.id for row in self.links.values() if row.pool_id == pool_id)
        for id in ids:
            await self.delete(organization_id, id)
        del self.pool_rows[pool_id]

    async def pools(self, organization_id, page, page_size):
        rows = [
            await self.get_pool(organization_id, p.id)
            for org, p in self.pool_rows.values()
            if org == organization_id
        ]
        return PageDto(
            tuple(rows[(page - 1) * page_size : page * page_size]), len(rows), page, page_size
        )

    async def public(self, short_code, *, lock=False):
        self.public_locked = lock
        for row in self.links.values():
            if row.short_code == short_code:
                return PublicLinkDto(row.id, row.short_code, row.destination_url, row.is_active)
        raise LinkNotFoundError

    async def subscribe(self, link_id, email, language="en"):
        self.language = language
        self.subscriptions.add((link_id, str(email)))

    async def ready_subscriptions(self, organization_id, link_id, context=None):
        self.jobs.update(pair for pair in self.subscriptions if pair[0] == link_id)

    async def audit(self, organization_id, action, resource_ids, context):
        self.audits.extend((organization_id, action, id, context) for id in resource_ids)


class MemoryPixelRepository:
    def __init__(self, repository):
        self.repository = repository

    async def create(self, organization_id, draft, code):
        if any(row.code == code for _, row in self.repository.pixel_rows.values()):
            raise PixelConflictError
        row = PixelDto(PixelId.new(), code, draft.reference, datetime.now(UTC))
        self.repository.pixel_rows[row.id] = (
            organization_id,
            PixelReadDto(
                id=row.id,
                code=row.code,
                reference=row.reference,
                created_at=row.created_at,
                statistics=PixelStatisticsDto(0, None, None, datetime.now(UTC)),
            ),
        )
        return row

    async def get(self, organization_id, id):
        entry = self.repository.pixel_rows.get(id)
        if entry is None or entry[0] != organization_id:
            raise PixelNotFoundError
        row = entry[1]
        return replace(row, statistics=replace(row.statistics, as_of=datetime.now(UTC)))

    async def list(self, organization_id, page, page_size):
        rows = [
            await self.get(organization_id, id)
            for id, (org, _) in self.repository.pixel_rows.items()
            if org == organization_id
        ]
        rows.sort(key=lambda row: (row.created_at, row.id), reverse=True)
        return PageDto(
            tuple(rows[(page - 1) * page_size : page * page_size]), len(rows), page, page_size
        )

    async def delete(self, organization_id, id):
        await self.get(organization_id, id)
        del self.repository.pixel_rows[id]

    async def public(self, code):
        for id, (_, row) in self.repository.pixel_rows.items():
            if row.code == code:
                return id
        raise PixelNotFoundError

    async def record(self, id, code):
        entry = self.repository.pixel_rows.get(id)
        if entry is None or entry[1].code != code:
            return
        org, row = entry
        now = datetime.now(UTC)
        self.repository.pixel_rows[id] = (
            org,
            replace(
                row,
                statistics=PixelStatisticsDto(
                    row.statistics.requests + 1, row.statistics.first_requested_at or now, now, now
                ),
            ),
        )


class MemoryDatabase:
    def __init__(self, repository):
        self.repository = repository
        self.pixels = MemoryPixelRepository(repository)
        self.scope_count = 0
        self.commit_failure = False

    @asynccontextmanager
    async def scope(self, organization_id=None, *, readonly=True, actor=None):
        self.scope_count += 1
        yield Scope(
            self.repository, self.repository, OrganizationAccess(self.repository), self.pixels
        )


class MemoryUow(BaseCommandUnitOfWork):
    def __init__(self, database):
        super().__init__(
            scope=Scope(
                database.repository,
                database.repository,
                OrganizationAccess(database.repository),
                database.pixels,
            )
        )
        self.database = database

    async def _enter(self):
        self.snapshot = copy.deepcopy(self.database.repository.__dict__)

    async def _commit(self):
        if self.database.commit_failure:
            raise RuntimeError("Fixture commit failure")

    async def _rollback(self):
        self.database.repository.__dict__.update(self.snapshot)


class MemoryUowFactory:
    def __init__(self, database):
        self.database = database

    async def start(self, envelope):
        return MemoryUow(self.database)


class FixtureAuthority:
    def __init__(self):
        self.allowed = True
        self.calls = []

    async def require(self, attempt):
        from app.contexts.access.contracts import AccessDeniedError

        attempt.actor.require(attempt.permission)
        self.calls.append(attempt)
        if not self.allowed:
            raise AccessDeniedError("organization_authority")
