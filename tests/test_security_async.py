from concurrent.futures import Future
from uuid import uuid4

import security


def test_visit_counter_can_be_scheduled_and_polled_without_waiting(monkeypatch):
    class FakeExecutor:
        def __init__(self):
            self.future = Future()
            self.submitted = []

        def submit(self, function, token):
            self.submitted.append((function, token))
            return self.future

    executor = FakeExecutor()
    monkeypatch.setattr(security, "_VISIT_EXECUTOR", executor)
    monkeypatch.setattr(security, "_VISIT_FUTURES", {})
    monkeypatch.setattr(security, "_VISIT_STARTED_AT", {})
    token = str(uuid4())

    assert security.start_visit_counter_async(token)
    assert executor.submitted == [(security.increment_visit_counter, token)]
    assert security.poll_visit_counter(token) == (False, None)

    executor.future.set_result(246)
    assert security.poll_visit_counter(token) == (True, 246)


def test_failed_background_visit_counter_is_finished_without_retry(monkeypatch):
    class FakeExecutor:
        def __init__(self):
            self.future = Future()

        def submit(self, function, token):
            return self.future

    executor = FakeExecutor()
    monkeypatch.setattr(security, "_VISIT_EXECUTOR", executor)
    monkeypatch.setattr(security, "_VISIT_FUTURES", {})
    monkeypatch.setattr(security, "_VISIT_STARTED_AT", {})
    token = str(uuid4())

    assert security.start_visit_counter_async(token)
    executor.future.set_result(None)

    assert security.poll_visit_counter(token) == (True, None)
    assert security.poll_visit_counter(token) == (True, None)


def test_new_visit_does_not_discard_another_sessions_completed_result(monkeypatch):
    class FakeExecutor:
        def submit(self, function, token):
            future = Future()
            future.set_result(101 if token == first_token else 202)
            return future

    monkeypatch.setattr(security, "_VISIT_EXECUTOR", FakeExecutor())
    monkeypatch.setattr(security, "_VISIT_FUTURES", {})
    monkeypatch.setattr(security, "_VISIT_STARTED_AT", {})
    first_token = str(uuid4())
    second_token = str(uuid4())

    assert security.start_visit_counter_async(first_token)
    assert security.start_visit_counter_async(second_token)
    assert security.has_visit_counter_job(first_token)
    assert security.poll_visit_counter(first_token) == (True, 101)
    assert security.poll_visit_counter(second_token) == (True, 202)


def test_counter_job_can_be_rescheduled_after_process_restart(monkeypatch):
    class FakeExecutor:
        def __init__(self):
            self.future = Future()

        def submit(self, function, token):
            return self.future

    monkeypatch.setattr(security, "_VISIT_EXECUTOR", FakeExecutor())
    monkeypatch.setattr(security, "_VISIT_FUTURES", {})
    monkeypatch.setattr(security, "_VISIT_STARTED_AT", {})
    token = str(uuid4())
    assert not security.has_visit_counter_job(token)
    assert security.start_visit_counter_async(token)
    assert security.has_visit_counter_job(token)
