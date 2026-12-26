from __future__ import annotations

import asyncio
from threading import Event, get_ident

from fastapi import FastAPI
import pytest
from sqlalchemy.orm import Session, sessionmaker

import app.main as main_mod
from app.scheduler import PeriodicJob, run_periodic_jobs


async def wait_for_event(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), timeout=5)


def test_enabled_jobs_run_independently_and_retry_after_error(caplog, monkeypatch):
    monkeypatch.setattr(main_mod.logger, "propagate", True)

    async def scenario():
        loop = asyncio.get_running_loop()
        retried = asyncio.Event()
        other_ran = asyncio.Event()
        calls = 0

        def sometimes_fails():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("poll failed")
            loop.call_soon_threadsafe(retried.set)

        def disabled():
            pytest.fail("A disabled job ran")

        async with run_periodic_jobs(
            PeriodicJob("retry", 0.01, sometimes_fails),
            PeriodicJob("other", 60, lambda: loop.call_soon_threadsafe(other_ran.set)),
            PeriodicJob("disabled", 60, disabled, enabled=False),
        ) as tasks:
            assert set(tasks) == {"retry", "other"}
            await wait_for_event(other_ran)
            await wait_for_event(retried)

        assert calls >= 2
        assert all(task.done() and not task.cancelled() for task in tasks.values())

    asyncio.run(scenario())
    assert "Periodic job retry failed" in caplog.messages


def test_shutdown_waits_for_active_work_and_skips_queued_job():
    async def scenario():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        exit_lifespan = asyncio.Event()
        stopping = asyncio.Event()
        release = Event()
        calls = []

        def active():
            calls.append("started")
            loop.call_soon_threadsafe(started.set)
            if release.wait(timeout=5):
                calls.append("finished")

        async def lifespan():
            async with run_periodic_jobs(
                PeriodicJob("active", 60, active),
                PeriodicJob("queued", 60, lambda: calls.append("queued")),
            ) as tasks:
                await exit_lifespan.wait()
                stopping.set()
            return tasks

        lifecycle = asyncio.create_task(lifespan())
        try:
            await wait_for_event(started)
            exit_lifespan.set()
            await wait_for_event(stopping)
            assert not lifecycle.done()
            assert calls == ["started"]
        finally:
            exit_lifespan.set()
            release.set()
            tasks = await asyncio.wait_for(lifecycle, timeout=5)

        assert calls == ["started", "finished"]
        assert all(task.done() and not task.cancelled() for task in tasks.values())

    asyncio.run(scenario())


def test_cancellation_keeps_the_permit_until_the_worker_finishes():
    async def scenario():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        next_started = asyncio.Event()
        release = Event()
        calls = []

        def active():
            calls.append("first")
            loop.call_soon_threadsafe(started.set)
            if release.wait(timeout=5):
                calls.append("finished first")

        def queued():
            calls.append("second")
            loop.call_soon_threadsafe(next_started.set)

        async with run_periodic_jobs(
            PeriodicJob("active", 60, active),
            PeriodicJob("queued", 60, queued),
        ) as tasks:
            active_task = tasks["active"]
            try:
                await wait_for_event(started)
                active_task.cancel()
                await asyncio.sleep(0)
                active_task.cancel()
                await asyncio.sleep(0)
                assert not active_task.done()
                assert calls == ["first"]
            finally:
                release.set()

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(active_task, timeout=5)
            await wait_for_event(next_started)

        assert calls == ["first", "finished first", "second"]

    asyncio.run(scenario())


def test_connector_lifespan_runs_the_poller_with_fresh_worker_sessions(db_engine, monkeypatch):
    monkeypatch.setattr(main_mod, "init_database", lambda: None)
    monkeypatch.delenv("ENABLE_BILL_CONNECTOR_SCHEDULER", raising=False)
    monkeypatch.setenv("BILL_CONNECTOR_SCHEDULER_INTERVAL_SECONDS", "0.01")
    instance = FastAPI(lifespan=main_mod.lifespan)
    opened = []
    closed = []

    async def scenario():
        loop = asyncio.get_running_loop()
        repeated = asyncio.Event()
        loop_thread = get_ident()

        class TrackedSession(Session):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                opened.append((self, get_ident()))

            def close(self):
                super().close()
                closed.append(self)
                if len(closed) == 2:
                    loop.call_soon_threadsafe(repeated.set)

        monkeypatch.setattr(main_mod, "SessionLocal", sessionmaker(db_engine, class_=TrackedSession))
        async with instance.router.lifespan_context(instance):
            assert instance.state.bill_connector_scheduler_task is None
        assert not opened

        monkeypatch.setenv("ENABLE_BILL_CONNECTOR_SCHEDULER", "yes")
        async with instance.router.lifespan_context(instance):
            task = instance.state.bill_connector_scheduler_task
            await wait_for_event(repeated)

        assert task.done() and not task.cancelled()
        assert instance.state.bill_connector_scheduler_task is None
        assert len(closed) >= 2
        assert [session for session, _ in opened] == closed
        assert len(set(closed)) == len(closed)
        assert all(thread != loop_thread for _, thread in opened)

    asyncio.run(scenario())
