"""Concurrency tests for multi-process proofpath runs (SQLite cache & host throttle)."""

from __future__ import annotations

import multiprocessing
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

from proofpath import polite as pl
from proofpath.cache import Cache
from proofpath.models import Label, Passage, Verdict
from proofpath.resolve import Candidate, ResolveResult, State


def _cache_worker(db_path_str: str, worker_id: int, iterations: int) -> None:
    """Hammer a shared Cache from an independent OS process."""
    db_path = Path(db_path_str)
    with Cache(db_path) as cache:
        for i in range(iterations):
            sid = f"w{worker_id}:src{i}"
            text = f"Sample biomedical evidence text for worker {worker_id} item {i}."
            cache.add_source(
                sid,
                scheme="academic",
                title=f"Title {worker_id}-{i}",
                url=f"https://example.org/{worker_id}/{i}",
                text_kind="fulltext",
                raw_text=text,
            )
            passages = [Passage(text, sid, 0)]
            vecs = np.ones((1, 4), dtype="<f4")
            cache.put_chunks(sid, "embed-v1", passages, vecs, text_sha256=f"sha-{worker_id}-{i}")
            cache.put_verdict(
                f"claim-{worker_id}-{i}",
                sid,
                "model-v1",
                Verdict(Label.SUPPORTED, 0.99, "high", passages[0], reason="match"),
            )
            cache.put_resolution(
                f"[{i}] Worker {worker_id} Reference {i}",
                ResolveResult(
                    State.RESOLVED,
                    Candidate(
                        doi=f"10.1234/w{worker_id}.{i}",
                        title=f"Title {worker_id}-{i}",
                        first_author="Doe",
                        year=2025,
                        venue="Journal",
                        provider="crossref",
                        url=f"https://doi.org/10.1234/w{worker_id}.{i}",
                    ),
                    [],
                ),
            )
            cache.put_retraction(f"10.1234/w{worker_id}.{i}", None)
            # Interleave read-then-write operations on shared rows
            cache.put_chunks(
                "shared-source",
                "embed-v1",
                [Passage(f"Shared {worker_id}-{i}", "shared-source", 0)],
                vecs,
                text_sha256=f"shared-sha-{worker_id}-{i}",
            )
            cache.expire()
            assert cache.get_raw_text(sid) == text


def _throttle_worker(
    state_dir_str: str, host: str, start_at: float, result_queue: multiprocessing.Queue[float]
) -> None:
    """Wait until ``start_at`` then call ``HostThrottle(state_dir=...).wait(host)``."""
    throttle = pl.HostThrottle(state_dir=Path(state_dir_str))
    delay = start_at - time.time()
    if delay > 0:
        time.sleep(delay)
    throttle.wait(host)
    result_queue.put(time.time())


def test_cache_configures_busy_timeout_wal_and_normal_sync(tmp_path: Path) -> None:
    db = tmp_path / "proofpath.sqlite3"
    with Cache(db) as cache:
        busy = int(cache._conn.execute("PRAGMA busy_timeout").fetchone()[0])
        mode = str(cache._conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        sync = int(cache._conn.execute("PRAGMA synchronous").fetchone()[0])
    assert busy >= 30_000
    assert mode == "wal"
    assert sync == 1  # NORMAL


def test_concurrent_processes_initialize_and_write_same_cache(tmp_path: Path) -> None:
    """Six OS processes simultaneously opening and hammering a brand-new cache DB."""
    db = tmp_path / "shared.sqlite3"
    # Pre-seed shared-source only after concurrent init, or let workers race on cold DB init
    ctx = multiprocessing.get_context("spawn")
    # First race cold init across 6 processes
    init_procs = [
        ctx.Process(target=_cold_init_worker, args=(str(db),)) for _ in range(6)
    ]
    for p in init_procs:
        p.start()
    for p in init_procs:
        p.join(timeout=30.0)
        assert p.exitcode == 0, f"cold init worker failed with exitcode={p.exitcode}"

    with Cache(db) as cache:
        cache.add_source(
            "shared-source",
            scheme="academic",
            title="Shared",
            url="https://example.org/shared",
            text_kind="fulltext",
            raw_text="Shared text",
        )

    workers = 6
    iterations = 12
    procs = [
        ctx.Process(target=_cache_worker, args=(str(db), wid, iterations))
        for wid in range(workers)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=60.0)
        assert p.exitcode == 0, f"cache worker failed with exitcode={p.exitcode}"

    with Cache(db) as cache:
        # 6 * 12 worker sources + 1 shared-source = 73
        assert len(cache.summary()) == workers * iterations + 1
        res_count, ret_count = cache.lookup_counts()
        assert res_count == workers * iterations
        assert ret_count == workers * iterations


def _cold_init_worker(db_path_str: str) -> None:
    with Cache(Path(db_path_str)):
        pass


def test_read_then_write_waits_for_active_writer_without_upgrade_deadlock(tmp_path: Path) -> None:
    """``put_chunks`` and ``expire`` must use BEGIN IMMEDIATE, not DEFERRED read->write."""
    db = tmp_path / "lock_test.sqlite3"
    with Cache(db) as cache:
        cache.add_source(
            "s1",
            scheme="academic",
            title="S1",
            url="https://example.org/s1",
            text_kind="fulltext",
            raw_text="text",
        )

    # Hold a write transaction on an external connection for 0.25s while Cache.put_chunks runs
    blocker = sqlite3.connect(str(db), isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    errors: list[Exception] = []

    def do_put() -> None:
        try:
            with Cache(db) as cache:
                cache.put_chunks(
                    "s1",
                    "embed-v1",
                    [Passage("chunk 0", "s1", 0)],
                    np.ones((1, 4), dtype="<f4"),
                    text_sha256="sha-new",
                )
        except Exception as exc:  # pragma: no cover - assertion target
            errors.append(exc)

    t = threading.Thread(target=do_put)
    t.start()
    time.sleep(0.25)
    blocker.execute("COMMIT")
    blocker.close()
    t.join(timeout=10.0)
    assert errors == []


def test_cross_process_host_throttle_spaces_concurrent_runs(tmp_path: Path) -> None:
    """Two OS processes calling HostThrottle with a shared state_dir must pace per host."""
    state_dir = tmp_path / "throttle"
    host = "api.crossref.org"
    interval = pl.MIN_INTERVAL[host]
    ctx = multiprocessing.get_context("spawn")
    q: multiprocessing.Queue[float] = ctx.Queue()
    start_at = time.time() + 0.4
    procs = [
        ctx.Process(target=_throttle_worker, args=(str(state_dir), host, start_at, q))
        for _ in range(2)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=15.0)
        assert p.exitcode == 0

    times = sorted([q.get(timeout=5.0), q.get(timeout=5.0)])
    assert times[1] - times[0] >= interval - 0.04


def test_host_throttle_reset_clears_cross_process_state(tmp_path: Path) -> None:
    state_dir = tmp_path / "throttle"
    host = "export.arxiv.org"
    t1 = pl.HostThrottle(state_dir=state_dir)
    t1.wait(host)
    t1.reset()
    t2 = pl.HostThrottle(state_dir=state_dir)
    # After reset, another throttle instance should not sleep for the 3.0s arXiv interval
    t0 = time.monotonic()
    waited = t2.wait(host)
    elapsed = time.monotonic() - t0
    assert waited == 0.0
    assert elapsed < 0.5
